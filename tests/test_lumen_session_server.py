"""HTTP, lifecycle, TTL, concurrency, and drift tests for Lumen Phase 3 interactive nav API."""

import base64
import hashlib
import json
import struct
import threading
import zlib

from fastapi.testclient import TestClient
from test_source_registry import CALIBRATED_HASH, Provider
from test_source_registry import case as source_case

from planner import lumen_session_server
from planner.carm_geometry import angle_label
from planner.lumen_contract import LUMEN_SOURCE_COMMIT, encoded
from planner.lumen_replay_contract import (
    NEWTON_SOURCE_COMMIT,
    PHYSICS_DISCLOSURE,
    WARP_VERSION,
)
from planner.lumen_session_contract import LUMEN_SESSION_METHOD
from planner.lumen_session_worker import SessionWorkerError
from planner.segmentation_server import _INFERENCE_GATE
from planner.segmentation_state import SegmentationLedger
from planner.server import build_app

_MOCK_GRID = {
    "shape": [56, 77, 50],
    "affine": [
        [-0.5, 0.0, 0.0, 1.0],
        [0.0, -0.5, 0.0, 2.0],
        [0.0, 0.0, 0.625, 3.0],
        [0.0, 0.0, 0.0, 1.0],
    ],
    "units": "mm",
}
_REF_REV = "b" * 64


def _tiny_png_b64() -> str:
    raw = b"".join(b"\x00" + bytes([120] * 8) for _ in range(8))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode("ascii")


class _FakeSessionClient:
    """In-memory deterministic fake implementing LocalLumenSessionClient's interface."""

    def __init__(
        self,
        *,
        grid_shape=None,
        tamper_fn=None,
        move_gate: threading.Event | None = None,
        move_started: threading.Event | None = None,
        raise_on_move=None,
        raise_on_start=None,
        start_done: bool = False,
    ):
        self._grid_shape = list(grid_shape or _MOCK_GRID["shape"])
        self._tamper_fn = tamper_fn
        self._move_gate = move_gate
        self._move_started = move_started
        self._raise_on_move = raise_on_move
        self._raise_on_start = raise_on_start
        self._start_done = start_done
        self.alive = False
        self.closed_count = 0
        self._job = None
        self._step = 0
        self._command_count = 0
        self._hub_deg = 0.0
        self._lao = 0.0
        self._cra = 0.0
        self._field = 90.0
        self._done = False
        self._reached = False
        self._claimed = None
        self._ended_by = None

    def _snapshot(self, msg: str) -> dict:
        job = self._job
        assert job is not None
        params = job["parameters"]
        target = [float(v) for v in params["target_ras"]]
        entry = (
            [float(v) for v in params["entry_ras"]]
            if params.get("entry_ras") is not None
            else [-10.0, -10.0, 10.0]
        )
        wire_req = params["wire"]
        wire_res = "0.035" if wire_req == "0.035" else "micro"
        dev_r = 0.45 if wire_res == "0.035" else 0.2
        guide_r = params.get("guide_radius_mm")
        frac = min(1.0, 0.3 + 0.1 * self._step)
        nodes = [
            [
                round(entry[d] + max(0.0, frac - 0.04 * (5 - k)) * (target[d] - entry[d]), 4)
                for d in range(3)
            ]
            for k in range(6)
        ]
        mid = [round((entry[d] + target[d]) / 2.0, 4) for d in range(3)]
        length_mm = round(sum((target[d] - entry[d]) ** 2 for d in range(3)) ** 0.5, 3)
        tip_deg = round(self._hub_deg * 0.9, 1)
        lag = round(abs(self._hub_deg - tip_deg), 1)
        snap = {
            "job_sha256": hashlib.sha256(encoded(job).encode()).hexdigest(),
            "method": LUMEN_SESSION_METHOD,
            "lumen_commit": LUMEN_SOURCE_COMMIT,
            "newton_commit": NEWTON_SOURCE_COMMIT,
            "warp_version": WARP_VERSION,
            "clinical_validation": False,
            "device_calibrated": False,
            "operator_confirmation_required": True,
            "spatial_units": "mm",
            "coordinate_system": "RAS",
            "grid_shape": list(self._grid_shape),
            "tree_cache_hit": True,
            "wall_error_mm": {"median_mm": 0.15, "p95_mm": 0.4, "max_mm": 0.85},
            "target_ras": target,
            "snapped_target_ras": target,
            "target_snap_distance_mm": 0.0,
            "entry_source": "operator" if params.get("entry_ras") is not None else "auto_caudal",
            "entry_ras": entry,
            "wire_start_ras": entry,
            "guide_mode": "explicit_mm" if guide_r is not None else "auto",
            "guide_radius_mm": 2.5 if guide_r is None else float(guide_r),
            "wire_requested": wire_req,
            "wire_resolved": wire_res,
            "device_radius_mm": dev_r,
            "wire_nodes": 6,
            "max_steps": params["max_steps"],
            "route_length_mm": length_mm,
            "route_polyline_ras": [entry, mid, target],
            "done": self._done,
            "reached": self._reached,
            "diverged": False,
            "ended_by": self._ended_by,
            "claimed_reached": self._claimed,
            "false_claim": bool(self._claimed) and not self._reached if self._done else False,
            "step": self._step,
            "command_count": self._command_count,
            "wire_fed_mm": round(self._step * 2.0, 2),
            "left_mm": round(max(0.0, length_mm * (1.0 - frac)), 2),
            "progress": 1.0 if self._reached else round(frac, 3),
            "overlap_mm": 0.02,
            "max_overlap_mm": 0.04,
            "wall_n": 0.05,
            "peak_wall_force_n": 0.08,
            "bend_r_mm": 5.5,
            "tightest_bend_mm": 4.2,
            "hub_deg": self._hub_deg,
            "tip_deg": tip_deg,
            "torque_lag_deg": lag,
            "max_torque_lag_deg": lag,
            "off_route": False,
            "nodes_ras": nodes,
            "tip_ras": list(nodes[-1]),
            "view": {
                "lao_deg": self._lao,
                "cra_deg": self._cra,
                "field_mm": self._field,
                "angle_label": angle_label(self._lao, self._cra),
            },
            "fluoro_png_base64": _tiny_png_b64(),
            "last_message": msg,
            "physics_disclosure": list(PHYSICS_DISCLOSURE),
        }
        if self._tamper_fn is not None:
            self._tamper_fn(snap)
        return snap

    def start(self, job: dict, *, blob_dir) -> dict:
        if self._raise_on_start is not None:
            raise self._raise_on_start
        self._job = job
        self._lao = float(job["parameters"].get("initial_lao_deg", 0.0))
        self._cra = float(job["parameters"].get("initial_cra_deg", 0.0))
        self.alive = True
        if self._start_done:
            self._done = True
            self._reached = True
            self._ended_by = "reached the target"
        return self._snapshot("Interactive session ready.")

    def move(self, *, advance_mm: float, rotate_deg: float) -> dict:
        if self._move_started is not None:
            self._move_started.set()
        if self._move_gate is not None:
            self._move_gate.wait(timeout=5)
        if self._raise_on_move is not None:
            exc = self._raise_on_move
            self._raise_on_move = None
            raise exc
        if advance_mm != 0.0 or rotate_deg != 0.0:
            self._step += 1
            self._command_count += 1
            self._hub_deg = round(self._hub_deg + rotate_deg, 1)
        return self._snapshot(f"Moved {advance_mm:+.1f} mm, turned {rotate_deg:+.0f} deg.")

    def set_view(self, *, lao_deg: float, cra_deg: float, field_mm=None) -> dict:
        self._lao = round(lao_deg, 2)
        self._cra = round(cra_deg, 2)
        if field_mm is not None:
            self._field = round(field_mm, 1)
        return self._snapshot("C-arm updated.")

    def finish(self, *, reached: bool) -> dict:
        self._done = True
        self._claimed = reached
        self._ended_by = "claimed" if reached else "gave up"
        self._command_count += 1
        return self._snapshot("Attempt ended.")

    def close(self) -> None:
        self.alive = False
        self.closed_count += 1


def _fixture(tmp_path, monkeypatch, factory=None, *, accept_vessel=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(lumen_session_server, "_trusted_grid", lambda _bundle: _MOCK_GRID)
    created: list[_FakeSessionClient] = []

    def default_factory():
        inst = _FakeSessionClient()
        created.append(inst)
        return inst

    db = tmp_path / "case.sqlite3"
    app = build_app(
        db,
        reference_dir=tmp_path / "missing",
        calibrated_source_store=Provider(CALIBRATED_HASH, "mm"),
        inference_results_dir=tmp_path / "inference-results",
        lumen_session_factory=factory or default_factory,
    )
    client = TestClient(app)
    seed = source_case()
    seed.pop("case_id")
    case = client.post("/api/cases", json={"title": "Interactive nav case", **seed}).json()
    ledger = SegmentationLedger(db)
    if accept_vessel:
        entry = ledger.preview(
            case["case_id"],
            case["artifact_version"],
            reference_revision=_REF_REV,
            producer="owned_vessel",
            role="vessel",
            mask_sha256="c" * 64,
            provenance={"synthetic_fixture": True},
        )
        ledger.decide(case["case_id"], entry["candidate_id"], case["artifact_version"], "accept")
        case = client.get(f"/api/cases/{case['case_id']}").json()
    return app, client, case, ledger, created


def _start_payload(case, **overrides):
    params = {
        "target_ras": [-5.0, -5.0, 20.0],
        "entry_ras": [-10.0, -10.0, 10.0],
        "wire": "micro",
        "guide_radius_mm": 2.5,
        "max_steps": 120,
        "initial_lao_deg": 0.0,
        "initial_cra_deg": 0.0,
    }
    params.update(overrides)
    return {
        "artifact_version": case["artifact_version"],
        "reference_revision": _REF_REV,
        "parameters": params,
    }


def test_interactive_session_full_lifecycle_and_auto_close_on_finish(tmp_path, monkeypatch):
    _app, client, case, _ledger, created = _fixture(tmp_path, monkeypatch)
    cid = case["case_id"]

    # Integer JSON tokens must be accepted by Pydantic strict numeric fields.
    raw_start = json.dumps(
        _start_payload(
            case,
            target_ras=[-5, -5, 20],
            entry_ras=[-10, -10, 10],
            guide_radius_mm=3,
            initial_lao_deg=0,
            initial_cra_deg=0,
        ),
        separators=(",", ":"),
    )
    r0 = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions",
        content=raw_start,
        headers={"Content-Type": "application/json"},
    )
    assert r0.status_code == 200, r0.text
    assert r0.headers["cache-control"] == "no-store"
    body0 = r0.json()
    assert body0["kind"] == "lumen-nav-session"
    assert body0["active"] is True
    assert body0["state"]["done"] is False
    sid = body0["session_id"]
    assert len(created) == 1
    assert created[0].alive is True

    r1 = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/move",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": _REF_REV,
            "advance_mm": 4,
            "rotate_deg": 30,
        },
    )
    assert r1.status_code == 200, r1.text
    assert r1.headers["cache-control"] == "no-store"
    assert r1.json()["state"]["step"] == 1
    assert r1.json()["state"]["hub_deg"] == 30.0

    r2 = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/view",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": _REF_REV,
            "lao_deg": 30,
            "cra_deg": 15,
            "field_mm": 75,
        },
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["state"]["view"]["angle_label"] == "LAO 30.0 / CRA 15.0"
    assert r2.json()["state"]["step"] == 1

    r3 = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/finish",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": _REF_REV,
            "reached": True,
        },
    )
    assert r3.status_code == 200, r3.text
    body3 = r3.json()
    assert body3["active"] is False
    assert body3["state"]["done"] is True
    assert body3["state"]["false_claim"] is True
    assert created[0].alive is False
    assert created[0].closed_count == 1

    # Because finish auto-closed the worker, a new session can start immediately.
    r4 = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    assert r4.status_code == 200, r4.text
    assert r4.json()["session_id"] != sid
    assert len(created) == 2


def test_delete_session_and_cross_case_isolation(tmp_path, monkeypatch):
    _app, client, case, _ledger, created = _fixture(tmp_path, monkeypatch)
    cid = case["case_id"]
    r0 = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    assert r0.status_code == 200
    sid = r0.json()["session_id"]

    # Create a second case and confirm it cannot close case 1's session.
    seed = source_case()
    seed.pop("case_id")
    other = client.post("/api/cases", json={"title": "Other Case", **seed}).json()
    other_del = client.delete(f"/api/cases/{other['case_id']}/lumen/nav-sessions/{sid}")
    assert other_del.status_code == 200
    assert other_del.json()["closed"] is False
    assert created[0].alive is True

    # Invalid session_id format returns 404.
    bad_id = client.delete(f"/api/cases/{cid}/lumen/nav-sessions/bad$id")
    assert bad_id.status_code == 404

    # Closing from the owning case terminates the worker and is idempotent.
    del1 = client.delete(f"/api/cases/{cid}/lumen/nav-sessions/{sid}")
    assert del1.status_code == 200
    assert del1.headers["cache-control"] == "no-store"
    assert del1.json()["closed"] is True
    assert created[0].alive is False

    del2 = client.delete(f"/api/cases/{cid}/lumen/nav-sessions/{sid}")
    assert del2.status_code == 200
    assert del2.json()["closed"] is False

    # Commands after close return 404.
    after = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/move",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": _REF_REV,
            "advance_mm": 2.0,
            "rotate_deg": 0.0,
        },
    )
    assert after.status_code == 404


def test_mid_session_revision_and_mask_drift_closes_worker_with_409(tmp_path, monkeypatch):
    _app, client, case, ledger, created = _fixture(tmp_path, monkeypatch)
    cid = case["case_id"]
    r0 = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    assert r0.status_code == 200
    sid = r0.json()["session_id"]

    # Stale request revision against unchanged case returns 409 WITHOUT killing the valid session.
    stale_req = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/move",
        json={
            "artifact_version": "999",
            "reference_revision": _REF_REV,
            "advance_mm": 2.0,
            "rotate_deg": 0.0,
        },
    )
    assert stale_req.status_code == 409
    assert created[0].alive is True

    # Accepting a newer vessel segmentation mask drifts the session's bound dependencies.
    entry2 = ledger.preview(
        cid,
        case["artifact_version"],
        reference_revision=_REF_REV,
        producer="owned_vessel",
        role="vessel",
        mask_sha256="e" * 64,
        provenance={"synthetic_fixture": True},
    )
    ledger.decide(cid, entry2["candidate_id"], case["artifact_version"], "accept")
    refreshed = client.get(f"/api/cases/{cid}").json()

    drifted = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/move",
        json={
            "artifact_version": refreshed["artifact_version"],
            "reference_revision": _REF_REV,
            "advance_mm": 2.0,
            "rotate_deg": 0.0,
        },
    )
    assert drifted.status_code == 409
    assert created[0].alive is False
    assert created[0].closed_count == 1


def test_ttl_expiration_closes_idle_session_and_allows_new_start(tmp_path, monkeypatch):
    clock = [1000.0]
    created: list[_FakeSessionClient] = []

    def factory():
        inst = _FakeSessionClient()
        created.append(inst)
        return inst

    orig_register = lumen_session_server.register_lumen_session_routes

    def patched_register(*args, **kwargs):
        kwargs["idle_ttl_seconds"] = 10.0
        kwargs["hard_ttl_seconds"] = 30.0
        kwargs["monotonic"] = lambda: clock[0]
        return orig_register(*args, **kwargs)

    monkeypatch.setattr(lumen_session_server, "register_lumen_session_routes", patched_register)
    _app, client, case, _ledger, _ = _fixture(tmp_path, monkeypatch, factory=factory)
    cid = case["case_id"]

    r0 = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    assert r0.status_code == 200
    sid = r0.json()["session_id"]

    # Advance past idle TTL -> command returns 404 and worker is closed.
    clock[0] += 15.0
    expired = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/move",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": _REF_REV,
            "advance_mm": 1.0,
            "rotate_deg": 0.0,
        },
    )
    assert expired.status_code == 404
    assert created[0].alive is False

    # A fresh session can now start cleanly, and hard TTL caps total duration even with activity.
    r1 = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    assert r1.status_code == 200
    sid2 = r1.json()["session_id"]
    assert len(created) == 2

    for _ in range(3):
        clock[0] += 8.0
        step_resp = client.post(
            f"/api/cases/{cid}/lumen/nav-sessions/{sid2}/move",
            json={
                "artifact_version": case["artifact_version"],
                "reference_revision": _REF_REV,
                "advance_mm": 1.0,
                "rotate_deg": 0.0,
            },
        )
        assert step_resp.status_code == 200

    # At +32s since creation (within 10s idle TTL, past 30s hard TTL), session must expire.
    clock[0] += 8.0
    hard_expired = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid2}/move",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": _REF_REV,
            "advance_mm": 1.0,
            "rotate_deg": 0.0,
        },
    )
    assert hard_expired.status_code == 404
    assert created[1].alive is False


def test_concurrency_429_and_inference_gate_and_start_done_releases_slot(tmp_path, monkeypatch):
    gate = threading.Event()
    started = threading.Event()
    created: list[_FakeSessionClient] = []

    def factory():
        inst = _FakeSessionClient(move_gate=gate, move_started=started)
        created.append(inst)
        return inst

    _app, client, case, _ledger, _ = _fixture(tmp_path / "busy", monkeypatch, factory=factory)
    cid = case["case_id"]

    r0 = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    assert r0.status_code == 200
    sid = r0.json()["session_id"]

    # Second concurrent session start returns 429.
    r_dup = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    assert r_dup.status_code == 429

    # Holding _INFERENCE_GATE causes move to return 429 immediately.
    assert _INFERENCE_GATE.acquire(blocking=False)
    try:
        r_gate = client.post(
            f"/api/cases/{cid}/lumen/nav-sessions/{sid}/move",
            json={
                "artifact_version": case["artifact_version"],
                "reference_revision": _REF_REV,
                "advance_mm": 2.0,
                "rotate_deg": 0.0,
            },
        )
        assert r_gate.status_code == 429
    finally:
        _INFERENCE_GATE.release()

    # In-flight move blocks DELETE with 429 until complete.
    result_box: list = []

    def run_move():
        result_box.append(
            client.post(
                f"/api/cases/{cid}/lumen/nav-sessions/{sid}/move",
                json={
                    "artifact_version": case["artifact_version"],
                    "reference_revision": _REF_REV,
                    "advance_mm": 2.0,
                    "rotate_deg": 0.0,
                },
            )
        )

    t = threading.Thread(target=run_move)
    t.start()
    assert started.wait(timeout=5)
    try:
        del_busy = client.delete(f"/api/cases/{cid}/lumen/nav-sessions/{sid}")
        assert del_busy.status_code == 429
    finally:
        gate.set()
        t.join(timeout=5)
    assert result_box[0].status_code == 200

    # Immediate done=True on start must release _in_flight so another session can start.
    client.delete(f"/api/cases/{cid}/lumen/nav-sessions/{sid}")
    done_clients: list[_FakeSessionClient] = []

    def done_factory():
        inst = _FakeSessionClient(start_done=True)
        done_clients.append(inst)
        return inst

    _app2, client2, case2, _ledger2, _ = _fixture(
        tmp_path / "done_case", monkeypatch, factory=done_factory
    )
    d1 = client2.post(
        f"/api/cases/{case2['case_id']}/lumen/nav-sessions",
        json=_start_payload(case2),
    )
    assert d1.status_code == 200
    assert d1.json()["active"] is False
    d2 = client2.post(
        f"/api/cases/{case2['case_id']}/lumen/nav-sessions",
        json=_start_payload(case2),
    )
    assert d2.status_code == 200
    assert len(done_clients) == 2


def test_validation_422_and_sanitized_503_on_tampered_or_failing_worker(tmp_path, monkeypatch):
    # Missing vessel mask -> 409.
    _app_no_v, client_no_v, case_no_v, _l0, _ = _fixture(
        tmp_path / "no_vessel", monkeypatch, accept_vessel=False
    )
    no_v = client_no_v.post(
        f"/api/cases/{case_no_v['case_id']}/lumen/nav-sessions",
        json=_start_payload(case_no_v),
    )
    assert no_v.status_code == 409

    # Out-of-grid anchor -> 422.
    _app, client, case, _l1, _ = _fixture(tmp_path / "val", monkeypatch)
    cid = case["case_id"]
    out_of_grid = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions",
        json=_start_payload(case, target_ras=[400.0, 0.0, 0.0]),
    )
    assert out_of_grid.status_code == 422

    # Identical entry and target -> 422.
    same_pt = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions",
        json=_start_payload(case, entry_ras=[-5.0, -5.0, 20.0]),
    )
    assert same_pt.status_code == 422

    # Non-boolean reached -> 422.
    r_live = client.post(f"/api/cases/{cid}/lumen/nav-sessions", json=_start_payload(case))
    sid = r_live.json()["session_id"]
    bad_finish = client.post(
        f"/api/cases/{cid}/lumen/nav-sessions/{sid}/finish",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": _REF_REV,
            "reached": "yes",
        },
    )
    assert bad_finish.status_code == 422
    client.delete(f"/api/cases/{cid}/lumen/nav-sessions/{sid}")

    # Worker returning ValueError while alive -> 422 without tearing down worker.
    live_err_clients: list[_FakeSessionClient] = []

    def live_err_factory():
        inst = _FakeSessionClient(raise_on_move=ValueError("bad move"))
        live_err_clients.append(inst)
        return inst

    _app_le, client_le, case_le, _l2, _ = _fixture(
        tmp_path / "live_err", monkeypatch, factory=live_err_factory
    )
    s_le = client_le.post(
        f"/api/cases/{case_le['case_id']}/lumen/nav-sessions",
        json=_start_payload(case_le),
    ).json()["session_id"]
    bad_move = client_le.post(
        f"/api/cases/{case_le['case_id']}/lumen/nav-sessions/{s_le}/move",
        json={
            "artifact_version": case_le["artifact_version"],
            "reference_revision": _REF_REV,
            "advance_mm": 2.0,
            "rotate_deg": 0.0,
        },
    )
    assert bad_move.status_code == 422
    assert live_err_clients[0].alive is True

    # Tampered worker snapshot (clinical_validation=True) -> 503 and worker closed.
    tampered_clients: list[_FakeSessionClient] = []

    def tampered_factory():
        inst = _FakeSessionClient(tamper_fn=lambda s: s.__setitem__("clinical_validation", True))
        tampered_clients.append(inst)
        return inst

    _app_t, client_t, case_t, _l3, _ = _fixture(
        tmp_path / "tampered", monkeypatch, factory=tampered_factory
    )
    r_tamper = client_t.post(
        f"/api/cases/{case_t['case_id']}/lumen/nav-sessions",
        json=_start_payload(case_t),
    )
    assert r_tamper.status_code == 503
    assert tampered_clients[0].alive is False

    # Worker failure with secret path -> sanitized 503 without leaking path.
    def secret_err_factory():
        return _FakeSessionClient(
            raise_on_start=SessionWorkerError("/secret/private/path/traceback.py")
        )

    _app_s, client_s, case_s, _l4, _ = _fixture(
        tmp_path / "secret", monkeypatch, factory=secret_err_factory
    )
    r_secret = client_s.post(
        f"/api/cases/{case_s['case_id']}/lumen/nav-sessions",
        json=_start_payload(case_s),
    )
    assert r_secret.status_code == 503
    assert "/secret/private/path" not in r_secret.text

    # Factory exception (e.g. ImportError) is normalized to sanitized 503.
    def broken_factory():
        raise ImportError("missing optional module /private/path")

    _app_f, client_f, case_f, _l5, _ = _fixture(
        tmp_path / "broken_factory", monkeypatch, factory=broken_factory
    )
    r_factory = client_f.post(
        f"/api/cases/{case_f['case_id']}/lumen/nav-sessions",
        json=_start_payload(case_f),
    )
    assert r_factory.status_code == 503
    assert "/private/path" not in r_factory.text


def test_app_shutdown_closes_active_session(tmp_path, monkeypatch):
    created: list[_FakeSessionClient] = []

    def factory():
        inst = _FakeSessionClient()
        created.append(inst)
        return inst

    app, _client, case, _ledger, _ = _fixture(tmp_path, monkeypatch, factory=factory)
    with TestClient(app) as client:
        r0 = client.post(
            f"/api/cases/{case['case_id']}/lumen/nav-sessions",
            json=_start_payload(case),
        )
        assert r0.status_code == 200
        assert created[0].alive is True
    assert created[0].alive is False
    assert created[0].closed_count == 1
