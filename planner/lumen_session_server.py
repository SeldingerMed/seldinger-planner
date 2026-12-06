"""Local case/source-bound HTTP interface for Lumen Phase 3 interactive navigation."""

from __future__ import annotations

import math
import re
import sqlite3
import time
from contextlib import closing
from typing import Annotated, Literal

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

from planner.geometry_server import GeometryComputeRequest
from planner.geometry_state import GeometryConflict, GeometryLedger
from planner.lumen_contract import MAX_COORD_MM, MAX_GUIDE_RADIUS_MM, MIN_GUIDE_RADIUS_MM
from planner.lumen_session_contract import (
    DEFAULT_SESSION_MAX_STEPS,
    LUMEN_SESSION_ALGORITHM_VERSION,
    MAX_ADVANCE_MM,
    MAX_CRA_DEG,
    MAX_FIELD_MM,
    MAX_LAO_DEG,
    MAX_ROTATE_DEG,
    MAX_SESSION_MAX_STEPS,
    MIN_CRA_DEG,
    MIN_FIELD_MM,
    MIN_LAO_DEG,
    MIN_SESSION_MAX_STEPS,
    validate_session_snapshot,
)
from planner.lumen_session_manager import (
    HARD_TTL_SECONDS,
    IDLE_TTL_SECONDS,
    LumenSessionManager,
    SessionBusyError,
    SessionCommandInvalidError,
    SessionConflictError,
    SessionExecutionError,
    SessionNotFoundError,
)
from planner.native_grid import native_voxel
from planner.native_grid import trusted_grid as _trusted_grid
from planner.planning_context import freeze
from planner.workspace import _connect

Number = Annotated[StrictFloat, Field(allow_inf_nan=False)]
Point = tuple[Number, Number, Number]
WirePreset = Literal["auto", "micro", "0.035"]
_NO_STORE = {"Cache-Control": "no-store"}
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class NavSessionStartParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_ras: Point
    entry_ras: Point | None = None
    wire: WirePreset = "auto"
    guide_radius_mm: Number | None = Field(
        default=None, ge=MIN_GUIDE_RADIUS_MM, le=MAX_GUIDE_RADIUS_MM
    )
    max_steps: StrictInt = Field(
        default=DEFAULT_SESSION_MAX_STEPS,
        ge=MIN_SESSION_MAX_STEPS,
        le=MAX_SESSION_MAX_STEPS,
    )
    initial_lao_deg: Number = Field(default=0.0, ge=MIN_LAO_DEG, le=MAX_LAO_DEG)
    initial_cra_deg: Number = Field(default=0.0, ge=MIN_CRA_DEG, le=MAX_CRA_DEG)

    @model_validator(mode="after")
    def validate_points(self):
        for label, pt in (("target_ras", self.target_ras), ("entry_ras", self.entry_ras)):
            if pt is None:
                continue
            if any(not math.isfinite(coord) or abs(coord) > MAX_COORD_MM for coord in pt):
                raise ValueError(f"Out-of-range {label}")
        if self.entry_ras is not None and self.entry_ras == self.target_ras:
            raise ValueError("Entry and target anchors must be distinct")
        return self


class NavSessionStartRequest(GeometryComputeRequest):
    parameters: NavSessionStartParameters


class NavSessionMoveRequest(GeometryComputeRequest):
    advance_mm: Number = Field(ge=-MAX_ADVANCE_MM, le=MAX_ADVANCE_MM)
    rotate_deg: Number = Field(ge=-MAX_ROTATE_DEG, le=MAX_ROTATE_DEG)


class NavSessionViewRequest(GeometryComputeRequest):
    lao_deg: Number = Field(ge=MIN_LAO_DEG, le=MAX_LAO_DEG)
    cra_deg: Number = Field(ge=MIN_CRA_DEG, le=MAX_CRA_DEG)
    field_mm: Number | None = Field(default=None, ge=MIN_FIELD_MM, le=MAX_FIELD_MM)


class NavSessionFinishRequest(GeometryComputeRequest):
    reached: StrictBool


def _capture_session_dependencies(db_path, geometry: GeometryLedger, case_id: str, source_revision):
    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN")
        case = geometry._case(conn, case_id)
        if case["spatial_units"] != "mm":
            raise GeometryConflict("Confirmed millimeter source geometry is required")
        row = conn.execute(
            "SELECT * FROM segmentation_candidates WHERE case_id=? AND role='vessel' "
            "AND status='accepted' ORDER BY segmentation_revision DESC LIMIT 1",
            (case_id,),
        ).fetchone()
        if (
            row is None
            or row["image_sha256"] != case["image_sha256"]
            or row["reference_revision"] != source_revision
        ):
            raise GeometryConflict("A current accepted vessel mask is required")
        return {
            "case_id": case_id,
            "image_sha256": case["image_sha256"],
            "artifact_version": str(case["artifact_version"]),
            "source_revision": source_revision,
            "algorithm_version": LUMEN_SESSION_ALGORITHM_VERSION,
            "masks": {
                "vessel": {
                    key: row[key]
                    for key in ("candidate_id", "mask_sha256", "segmentation_revision")
                }
            },
        }


def register_lumen_session_routes(
    app,
    db_path,
    sources,
    read_case,
    results_dir,
    *,
    session_factory=None,
    idle_ttl_seconds: float = IDLE_TTL_SECONDS,
    hard_ttl_seconds: float = HARD_TTL_SECONDS,
    monotonic=time.monotonic,
):
    geometry = GeometryLedger(db_path)
    manager = LumenSessionManager(
        client_factory=session_factory,
        idle_ttl_seconds=idle_ttl_seconds,
        hard_ttl_seconds=hard_ttl_seconds,
        monotonic=monotonic,
    )
    app.router.on_shutdown.append(manager.close_all)

    def bound(case_id: str):
        case = freeze(read_case(case_id))
        bundle = sources.load_for_case(case)
        if case["spatial_units"] != "mm" or bundle[0].get("spatial_units") != "mm":
            raise HTTPException(409, "Confirmed millimeter source geometry is required")
        identity = {key: case[key] for key in ("case_id", "image_sha256", "artifact_version")}
        return identity | {"reference_revision": bundle[1]}, bundle

    def _dependencies(case_id: str, reference_revision):
        try:
            return freeze(
                _capture_session_dependencies(db_path, geometry, case_id, reference_revision)
            )
        except GeometryConflict as exc:
            raise HTTPException(409, str(exc)) from None

    def _validate_with_grid(raw_state: dict, job: dict, grid_shape: list[int]) -> dict:
        validated = validate_session_snapshot(raw_state, job)
        if validated["grid_shape"] != grid_shape:
            raise ValueError("Lumen session snapshot grid_shape does not match trusted source")
        return freeze(validated)

    def _check_session_id(session_id: str) -> None:
        if not _SESSION_ID_RE.match(session_id):
            raise HTTPException(404, "Interactive navigation session not found or expired")

    def _verify_unchanged(case_id: str, expected_identity: dict, expected_deps: dict) -> bool:
        try:
            latest, _ = bound(case_id)
            if latest != expected_identity:
                return False
            deps = freeze(
                _capture_session_dependencies(
                    db_path, geometry, case_id, expected_identity["reference_revision"]
                )
            )
            return deps == expected_deps
        except (
            HTTPException,
            GeometryConflict,
            sqlite3.Error,
            ValueError,
            TypeError,
            KeyError,
            OSError,
        ):
            return False

    def _start_session(case_id: str, payload: NavSessionStartRequest):
        before, bundle = bound(case_id)
        if (
            before["artifact_version"] != payload.artifact_version
            or before["reference_revision"] != payload.reference_revision
        ):
            raise HTTPException(409, "Case or source revision changed")
        deps = _dependencies(case_id, before["reference_revision"])
        if deps["artifact_version"] != payload.artifact_version:
            raise HTTPException(409, "Interactive navigation dependencies changed")

        parameters = payload.parameters.model_dump(mode="json")
        grid = _trusted_grid(bundle)
        for key in ("target_ras", "entry_ras"):
            pt = parameters.get(key)
            if pt is None:
                continue
            voxel = native_voxel(grid["affine"], pt)
            if any(
                not math.isfinite(v) or not 0 <= v <= n - 1
                for v, n in zip(voxel, grid["shape"], strict=True)
            ):
                raise HTTPException(422, f"Operator {key} is outside the native source grid")

        job = {
            "kind": "lumen-nav-session",
            **before,
            "source_id": bundle[0]["source_id"],
            "dependencies": deps,
            "parameters": parameters,
        }
        from planner.segmentation_server import _INFERENCE_GATE

        if not _INFERENCE_GATE.acquire(blocking=False):
            raise HTTPException(429, "Another native computation is already running")
        try:
            session_id, state, active = manager.start(
                case_id=case_id,
                identity=before,
                dependencies=deps,
                parameters=parameters,
                job=job,
                grid_shape=list(grid["shape"]),
                blob_dir=results_dir,
                validate_snapshot=_validate_with_grid,
                verify_unchanged=lambda: _verify_unchanged(case_id, before, deps),
            )
        except SessionBusyError as exc:
            raise HTTPException(429, str(exc)) from None
        except SessionConflictError as exc:
            raise HTTPException(409, str(exc)) from None
        except SessionCommandInvalidError as exc:
            raise HTTPException(422, str(exc)) from None
        except SessionExecutionError as exc:
            raise HTTPException(503, str(exc)) from None
        finally:
            _INFERENCE_GATE.release()

        return JSONResponse(
            before
            | {
                "kind": "lumen-nav-session",
                "session_id": session_id,
                "active": active,
                "dependencies": deps,
                "parameters": parameters,
                "state": state,
            },
            headers=_NO_STORE,
        )

    def _run_command(
        case_id: str,
        session_id: str,
        payload: GeometryComputeRequest,
        action,
    ):
        _check_session_id(session_id)
        before, _bundle = bound(case_id)
        if (
            before["artifact_version"] != payload.artifact_version
            or before["reference_revision"] != payload.reference_revision
        ):
            # Only close the session if the case/source actually drifted away from its bound identity.
            manager.close_if_drifted(
                session_id=session_id,
                case_id=case_id,
                expected_identity=before,
            )
            raise HTTPException(409, "Case or source revision changed")
        try:
            deps = freeze(
                _capture_session_dependencies(
                    db_path, geometry, case_id, before["reference_revision"]
                )
            )
        except GeometryConflict as exc:
            try:
                manager.close(session_id=session_id, case_id=case_id)
            except SessionBusyError:
                pass
            raise HTTPException(409, str(exc)) from None

        from planner.segmentation_server import _INFERENCE_GATE

        if not _INFERENCE_GATE.acquire(blocking=False):
            raise HTTPException(429, "Another native computation is already running")
        try:
            deps_out, params_out, state, active = manager.command(
                session_id=session_id,
                case_id=case_id,
                expected_identity=before,
                expected_dependencies=deps,
                action=action,
                validate_snapshot=_validate_with_grid,
                verify_unchanged=lambda: _verify_unchanged(case_id, before, deps),
            )
        except SessionNotFoundError as exc:
            raise HTTPException(404, str(exc)) from None
        except SessionBusyError as exc:
            raise HTTPException(429, str(exc)) from None
        except SessionConflictError as exc:
            raise HTTPException(409, str(exc)) from None
        except SessionCommandInvalidError as exc:
            raise HTTPException(422, str(exc)) from None
        except SessionExecutionError as exc:
            raise HTTPException(503, str(exc)) from None
        finally:
            _INFERENCE_GATE.release()

        return JSONResponse(
            before
            | {
                "kind": "lumen-nav-session",
                "session_id": session_id,
                "active": active,
                "dependencies": deps_out,
                "parameters": params_out,
                "state": state,
            },
            headers=_NO_STORE,
        )

    @app.post("/api/cases/{case_id}/lumen/nav-sessions")
    def start_nav_session(case_id: str, payload: NavSessionStartRequest):
        try:
            return _start_session(case_id, payload)
        except (sqlite3.Error, ValueError, TypeError, KeyError, OSError, OverflowError, EOFError):
            raise HTTPException(503, "Interactive navigation session is unavailable") from None

    @app.post("/api/cases/{case_id}/lumen/nav-sessions/{session_id}/move")
    def move_nav_session(case_id: str, session_id: str, payload: NavSessionMoveRequest):
        try:
            return _run_command(
                case_id,
                session_id,
                payload,
                lambda client: client.move(
                    advance_mm=float(payload.advance_mm),
                    rotate_deg=float(payload.rotate_deg),
                ),
            )
        except (sqlite3.Error, ValueError, TypeError, KeyError, OSError, OverflowError, EOFError):
            raise HTTPException(503, "Interactive navigation session is unavailable") from None

    @app.post("/api/cases/{case_id}/lumen/nav-sessions/{session_id}/view")
    def view_nav_session(case_id: str, session_id: str, payload: NavSessionViewRequest):
        try:
            return _run_command(
                case_id,
                session_id,
                payload,
                lambda client: client.set_view(
                    lao_deg=float(payload.lao_deg),
                    cra_deg=float(payload.cra_deg),
                    field_mm=None if payload.field_mm is None else float(payload.field_mm),
                ),
            )
        except (sqlite3.Error, ValueError, TypeError, KeyError, OSError, OverflowError, EOFError):
            raise HTTPException(503, "Interactive navigation session is unavailable") from None

    @app.post("/api/cases/{case_id}/lumen/nav-sessions/{session_id}/finish")
    def finish_nav_session(case_id: str, session_id: str, payload: NavSessionFinishRequest):
        try:
            return _run_command(
                case_id,
                session_id,
                payload,
                lambda client: client.finish(reached=payload.reached),
            )
        except (sqlite3.Error, ValueError, TypeError, KeyError, OSError, OverflowError, EOFError):
            raise HTTPException(503, "Interactive navigation session is unavailable") from None

    @app.delete("/api/cases/{case_id}/lumen/nav-sessions/{session_id}")
    def close_nav_session(case_id: str, session_id: str):
        _check_session_id(session_id)
        try:
            read_case(case_id)
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "Interactive navigation session is unavailable") from None
        try:
            closed = manager.close(session_id=session_id, case_id=case_id)
        except SessionBusyError as exc:
            raise HTTPException(429, str(exc)) from None
        return JSONResponse(
            {
                "kind": "lumen-nav-session",
                "case_id": case_id,
                "session_id": session_id,
                "closed": closed,
            },
            headers=_NO_STORE,
        )

    return manager
