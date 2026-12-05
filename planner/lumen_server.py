"""Local case/source-bound HTTP interface for Lumen Phase 1 access routes."""

import json
import math
import sqlite3
from typing import Annotated

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator

from planner.geometry_server import GeometryComputeRequest
from planner.geometry_state import GeometryConflict
from planner.lumen_contract import (
    MAX_CANDIDATE_ROUTES,
    MAX_COORD_MM,
    MAX_GUIDE_RADIUS_MM,
    MIN_GUIDE_RADIUS_MM,
    validate_access_routes_result,
)
from planner.lumen_state import LumenLedger
from planner.native_grid import native_voxel
from planner.native_grid import trusted_grid as _trusted_grid
from planner.planning_context import freeze

Number = Annotated[StrictFloat, Field(allow_inf_nan=False)]
Point = tuple[Number, Number, Number]
_NO_STORE = {"Cache-Control": "no-store"}


class AccessRoutesParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_ras: Point
    entry_ras: Point | None = None
    guide_radius_mm: Number | None = Field(
        default=None, ge=MIN_GUIDE_RADIUS_MM, le=MAX_GUIDE_RADIUS_MM
    )
    max_routes: StrictInt = Field(default=3, ge=1, le=MAX_CANDIDATE_ROUTES)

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


class AccessRoutesRequest(GeometryComputeRequest):
    parameters: AccessRoutesParameters


def default_lumen_runner():
    from planner.lumen_worker import run_local_lumen

    return run_local_lumen


def register_lumen_routes(app, db_path, sources, read_case, results_dir, runner=None):
    ledger = LumenLedger(db_path)

    def bound(case_id):
        case = freeze(read_case(case_id))
        bundle = sources.load_for_case(case)
        if case["spatial_units"] != "mm" or bundle[0].get("spatial_units") != "mm":
            raise HTTPException(409, "Confirmed millimeter source geometry is required")
        identity = {key: case[key] for key in ("case_id", "image_sha256", "artifact_version")}
        return identity | {"reference_revision": bundle[1]}, bundle

    def _validate_with_grid(value, job, grid):
        validated = validate_access_routes_result(value, job)
        if validated["grid_shape"] != grid["shape"]:
            raise ValueError("Lumen result grid_shape does not match trusted source")
        return freeze(validated)

    def _read(case_id):
        before, bundle = bound(case_id)
        try:
            current = freeze(ledger.current(case_id, before["reference_revision"]))
            # Deliberate second read: reject evidence changed during this read.
            latest = freeze(ledger.current(case_id, before["reference_revision"]))
            after, _bundle = bound(case_id)
            if after != before or latest != current:
                raise HTTPException(
                    409, "Lumen access-route evidence changed while reading; reload"
                )
            if current["status"] == "current":
                parameters = AccessRoutesParameters.model_validate(
                    current["parameters"]
                ).model_dump(mode="json")
                job = {
                    "kind": "lumen-access-routes",
                    **before,
                    "source_id": bundle[0]["source_id"],
                    "dependencies": current["dependencies"],
                    "parameters": parameters,
                }
                _validate_with_grid(current["result"], job, _trusted_grid(bundle))
        except GeometryConflict:
            try:
                after, _ = bound(case_id)
            except (ValueError, TypeError, KeyError, OSError, OverflowError):
                raise HTTPException(
                    503, "Stored Lumen access-route evidence is unavailable"
                ) from None
            if after != before:
                raise HTTPException(
                    409, "Lumen access-route evidence changed while reading; reload"
                ) from None
            raise HTTPException(503, "Stored Lumen access-route evidence is unavailable") from None
        except (ValueError, TypeError, KeyError, OSError, OverflowError):
            raise HTTPException(503, "Stored Lumen access-route evidence is unavailable") from None
        return JSONResponse(
            before | {"kind": "lumen-access-routes", "current": current},
            headers=_NO_STORE,
        )

    def read(case_id):
        try:
            return _read(case_id)
        except (sqlite3.Error, ValueError, TypeError, KeyError, OSError, OverflowError, EOFError):
            raise HTTPException(
                503, "Lumen access-route evidence is unavailable; reload saved results"
            ) from None

    def _compute(case_id, payload: AccessRoutesRequest):
        before, bundle = bound(case_id)
        if (
            before["artifact_version"] != payload.artifact_version
            or before["reference_revision"] != payload.reference_revision
        ):
            raise HTTPException(409, "Case or source revision changed")
        try:
            snapshot = freeze(ledger.snapshot(case_id, before["reference_revision"]))
        except GeometryConflict as exc:
            raise HTTPException(409, str(exc)) from None
        if snapshot["artifact_version"] != payload.artifact_version:
            raise HTTPException(409, "Lumen access-route dependencies changed")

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
            "kind": "lumen-access-routes",
            **before,
            "source_id": bundle[0]["source_id"],
            "dependencies": snapshot,
            "parameters": parameters,
        }
        from planner.segmentation_server import _INFERENCE_GATE

        if not _INFERENCE_GATE.acquire(blocking=False):
            raise HTTPException(429, "Another native computation is already running")
        try:
            try:
                raw_result = (runner or default_lumen_runner())(job, blob_dir=results_dir)
                result = _validate_with_grid(raw_result, job, grid)
            except Exception as exc:
                raise HTTPException(
                    503, "Lumen access-route computation failed; no result was stored"
                ) from exc
            after, _bundle = bound(case_id)
            if after != before:
                raise HTTPException(409, "Case or source changed during Lumen computation")
            try:
                current = ledger.store(
                    case_id, before["reference_revision"], snapshot, parameters, result
                )
            except GeometryConflict:
                raise HTTPException(
                    409, "Lumen access-route dependencies changed before persistence"
                ) from None
            latest, _bundle = bound(case_id)
            try:
                recheck = ledger.snapshot(case_id, before["reference_revision"])
            except GeometryConflict:
                raise HTTPException(
                    409, "Lumen access-route evidence changed; reload saved results"
                ) from None
            if latest != before or recheck != snapshot:
                raise HTTPException(
                    409, "Lumen access-route evidence changed; reload saved results"
                )
            return JSONResponse(
                before | {"kind": "lumen-access-routes", "current": current},
                headers=_NO_STORE,
            )
        finally:
            _INFERENCE_GATE.release()

    def compute(case_id, payload: AccessRoutesRequest):
        try:
            return _compute(case_id, payload)
        except (sqlite3.Error, ValueError, TypeError, KeyError, OSError, OverflowError, EOFError):
            raise HTTPException(
                503, "Lumen access-route evidence is unavailable; reload saved results"
            ) from None

    @app.post("/api/cases/{case_id}/lumen/access-routes")
    def compute_access_routes(case_id: str, payload: AccessRoutesRequest):
        return compute(case_id, payload)

    @app.get("/api/cases/{case_id}/lumen/access-routes")
    def read_access_routes(case_id: str):
        return read(case_id)

    return lambda case_id: json.loads(read(case_id).body)
