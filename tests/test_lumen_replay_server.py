"""HTTP, ledger, invalidation, and local-brief tests for Lumen Phase 2 nav-replay API."""

import hashlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from test_phase1_context import ready

from planner import lumen_replay_server
from planner.lumen_contract import LUMEN_SOURCE_COMMIT, encoded
from planner.lumen_replay_contract import (
    LUMEN_REPLAY_METHOD,
    NEWTON_SOURCE_COMMIT,
    PHYSICS_DISCLOSURE,
    WARP_VERSION,
)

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


def _fake_replay_output(job, *, grid_shape=None):
    params = job["parameters"]
    target = [float(v) for v in params["target_ras"]]
    entry = [float(v) for v in params["entry_ras"]] if params.get("entry_ras") else [0.0, 0.0, 4.0]
    guide_r = params.get("guide_radius_mm")
    entry_src = "operator" if params.get("entry_ras") is not None else "auto_caudal"
    wire_req = params["wire"]
    wire_res = "0.035" if wire_req == "0.035" else "micro"
    dev_r = 0.45 if wire_res == "0.035" else 0.2
    mid = [(entry[i] + target[i]) / 2.0 for i in range(3)]
    length_mm = round(sum((target[i] - entry[i]) ** 2 for i in range(3)) ** 0.5, 3)

    def wire_nodes_at(frac):
        pts = []
        for k in range(6):
            u = max(0.0, min(1.0, frac - 0.05 * (5 - k)))
            pts.append([round(entry[d] + u * (target[d] - entry[d]), 4) for d in range(3)])
        return pts

    nodes0 = wire_nodes_at(0.3)
    nodes1 = wire_nodes_at(0.65)
    nodes2 = wire_nodes_at(1.0)
    frames = [
        {
            "step": 0,
            "nodes_ras": nodes0,
            "tip_ras": list(nodes0[-1]),
            "action": [0.0, 0.0],
            "left_mm": round(0.7 * length_mm, 2),
            "overlap_mm": 0.0,
            "off_route": False,
            "wall_n": 0.0,
            "bend_r_mm": 9.5,
            "hub_deg": 0.0,
            "tip_deg": 0.0,
            "torque_lag_deg": 0.0,
        },
        {
            "step": 1,
            "nodes_ras": nodes1,
            "tip_ras": list(nodes1[-1]),
            "action": [-1.0, 0.0],
            "left_mm": round(0.35 * length_mm, 2),
            "overlap_mm": 0.04,
            "off_route": True,
            "wall_n": 0.245,
            "bend_r_mm": 3.4,
            "hub_deg": 45.0,
            "tip_deg": 38.0,
            "torque_lag_deg": 7.0,
        },
        {
            "step": 2,
            "nodes_ras": nodes2,
            "tip_ras": list(nodes2[-1]),
            "action": [1.0, 0.0],
            "left_mm": 0.5,
            "overlap_mm": 0.01,
            "off_route": False,
            "wall_n": 0.11,
            "bend_r_mm": 5.2,
            "hub_deg": 45.0,
            "tip_deg": 42.5,
            "torque_lag_deg": 2.5,
        },
    ]
    return {
        "job_sha256": hashlib.sha256(encoded(job).encode()).hexdigest(),
        "method": LUMEN_REPLAY_METHOD,
        "lumen_commit": LUMEN_SOURCE_COMMIT,
        "newton_commit": NEWTON_SOURCE_COMMIT,
        "warp_version": WARP_VERSION,
        "clinical_validation": False,
        "device_calibrated": False,
        "operator_confirmation_required": True,
        "spatial_units": "mm",
        "coordinate_system": "RAS",
        "grid_shape": list(grid_shape or _MOCK_GRID["shape"]),
        "tree_cache_hit": True,
        "wall_error_mm": {"median_mm": 0.16, "p95_mm": 0.41, "max_mm": 0.88},
        "target_ras": target,
        "snapped_target_ras": target,
        "target_snap_distance_mm": 0.0,
        "entry_source": entry_src,
        "entry_ras": entry,
        "wire_start_ras": entry,
        "guide_mode": "explicit_mm" if guide_r is not None else "auto",
        "guide_radius_mm": 2.5 if guide_r is None else float(guide_r),
        "wire_requested": wire_req,
        "wire_resolved": wire_res,
        "device_radius_mm": dev_r,
        "wire_nodes": 6,
        "dt_s": 0.02,
        "max_steps": params["max_steps"],
        "route_length_mm": length_mm,
        "route_polyline_ras": [entry, mid, target],
        "outcome": {
            "reached": True,
            "diverged": False,
            "steps": 2,
            "left_mm": 0.5,
            "max_overlap_mm": 0.04,
            "peak_wall_force_n": 0.245,
            "tightest_bend_mm": 3.4,
            "off_route_steps": 1,
            "stall_count": 1,
            "max_torque_lag_deg": 7.0,
        },
        "hotspots": {
            "peak_wall_force": {"step": 1, "point_ras": list(nodes1[3]), "wall_n": 0.245},
            "tightest_bend": {"step": 1, "point_ras": list(nodes1[4]), "bend_r_mm": 3.4},
            "stalls": [
                {
                    "step": 1,
                    "point_ras": list(nodes1[-1]),
                    "reason": "off_route",
                    "left_mm": frames[1]["left_mm"],
                }
            ],
        },
        "frames": frames,
        "physics_disclosure": list(PHYSICS_DISCLOSURE),
    }


def _fixture(tmp_path, monkeypatch, runner=None):
    monkeypatch.setattr(lumen_replay_server, "_trusted_grid", lambda _bundle: _MOCK_GRID)
    monkeypatch.setattr(
        lumen_replay_server,
        "default_lumen_replay_runner",
        lambda: runner or (lambda job, **_: _fake_replay_output(job)),
    )
    client, cid, version = ready(tmp_path)
    route = f"/api/cases/{cid}/lumen/nav-replay"
    body = {
        "artifact_version": version,
        "reference_revision": "b" * 64,
        "parameters": {
            "target_ras": [0.0, 0.0, 12.0],
            "entry_ras": [0.0, 0.0, 5.0],
            "wire": "auto",
            "guide_radius_mm": None,
            "max_steps": 120,
        },
    }
    return client, cid, route, body


def test_lumen_nav_replay_compute_read_and_invalidation(tmp_path, monkeypatch):
    client, cid, route, body = _fixture(tmp_path, monkeypatch)

    before = client.get(route)
    assert before.status_code == 200
    assert before.headers["Cache-Control"] == "no-store"
    assert before.json()["current"] == {"status": "not_computed", "result": None}

    # Integer JSON tokens must be accepted.
    body["parameters"]["target_ras"] = [0, 0, 12]
    body["parameters"]["entry_ras"] = [0, 0, 5]
    body["parameters"]["guide_radius_mm"] = 3
    body["parameters"]["wire"] = "micro"
    body["parameters"]["max_steps"] = 60
    raw = json.dumps(body, separators=(",", ":"))
    posted = client.post(route, content=raw, headers={"Content-Type": "application/json"})
    assert posted.status_code == 200, posted.text
    assert posted.headers["Cache-Control"] == "no-store"
    payload = posted.json()
    assert payload["kind"] == "lumen-nav-replay"
    assert payload["current"]["status"] == "current"
    assert payload["current"]["result"]["clinical_validation"] is False
    assert payload["current"]["result"]["device_calibrated"] is False
    assert payload["current"]["result"]["guide_mode"] == "explicit_mm"
    assert payload["current"]["result"]["wire_resolved"] == "micro"

    reread = client.get(route)
    assert reread.status_code == 200
    assert reread.json()["current"] == payload["current"]

    # Accepting a newer vessel segmentation invalidates stored replay to stale.
    with sqlite3.connect(tmp_path / "case.sqlite3") as conn:
        conn.execute(
            "UPDATE segmentation_candidates SET segmentation_revision = segmentation_revision + 1 "
            "WHERE case_id=? AND role='vessel' AND status='accepted'",
            (cid,),
        )
    stale = client.get(route)
    assert stale.status_code == 200
    assert stale.json()["current"]["status"] == "stale"
    assert stale.json()["current"]["result"] is None


def test_lumen_nav_replay_in_local_brief_scalars_only_and_503_degradation(tmp_path, monkeypatch):
    from test_territory_workflow_server import configured

    monkeypatch.setattr(
        lumen_replay_server,
        "default_lumen_replay_runner",
        lambda: lambda job, **_: _fake_replay_output(job, grid_shape=[32, 32, 32]),
    )
    client, case, reference = configured(tmp_path, monkeypatch)
    cid = case["case_id"]
    with sqlite3.connect(tmp_path.resolve() / "case.sqlite3") as conn:
        conn.execute(
            "INSERT INTO segmentation_candidates("
            "candidate_id,case_id,image_sha256,produced_artifact_version,reference_revision,"
            "producer,role,mask_sha256,provenance,status,segmentation_revision"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "cand-vessel-replay",
                cid,
                case["image_sha256"],
                case["artifact_version"],
                reference,
                "synthetic-vessel-v1",
                "vessel",
                "e" * 64,
                json.dumps({"scope": "synthetic", "clinical_validation": False}),
                "accepted",
                1,
            ),
        )
    posted = client.post(
        f"/api/cases/{cid}/lumen/nav-replay",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": reference,
            "parameters": {
                "target_ras": [16.0, 16.0, 24.0],
                "entry_ras": [16.0, 16.0, 6.0],
                "wire": "0.035",
                "guide_radius_mm": 2.5,
                "max_steps": 80,
            },
        },
    )
    assert posted.status_code == 200, posted.text

    brief = client.get(f"/api/cases/{cid}/local-brief")
    assert brief.status_code == 200, brief.text
    brief_json = brief.json()
    replay_brief = brief_json["lumen_nav_replay"]
    assert replay_brief["status"] == "current"
    assert replay_brief["result_id"] == posted.json()["current"]["result_id"]
    assert replay_brief["wire_resolved"] == "0.035"
    assert replay_brief["outcome"]["reached"] is True
    assert replay_brief["outcome"]["peak_wall_force_n"] == 0.245
    assert replay_brief["hotspot_summary"] == {
        "peak_wall_force_step": 1,
        "tightest_bend_step": 1,
        "stall_hotspot_count": 1,
    }
    assert "## Lumen navigation replay" in brief_json["markdown"]
    # Strictly scalar-only: no frame, wire node, or coordinate arrays in brief output.
    for forbidden in ("nodes_ras", "tip_ras", "route_polyline_ras", "point_ras"):
        assert forbidden not in brief.text

    # A corrupted replay row degrades local-brief to unavailable rather than failing the brief.
    with sqlite3.connect(tmp_path.resolve() / "case.sqlite3") as conn:
        conn.execute(
            "UPDATE lumen_replay_results SET result=? WHERE case_id=?",
            ('{"corrupt":true}', cid),
        )
    degraded = client.get(f"/api/cases/{cid}/local-brief")
    assert degraded.status_code == 200, degraded.text
    assert degraded.json()["lumen_nav_replay"] == {"status": "unavailable"}


def test_lumen_nav_replay_validation_and_grid_bounds(tmp_path, monkeypatch):
    client, _cid, route, body = _fixture(tmp_path, monkeypatch)

    # Target outside native grid -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["target_ras"] = [500.0, 0.0, 12.0]
    assert client.post(route, json=bad).status_code == 422

    # Entry equal to target -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["entry_ras"] = list(bad["parameters"]["target_ras"])
    assert client.post(route, json=bad).status_code == 422

    # Invalid wire preset -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["wire"] = "0.014"
    assert client.post(route, json=bad).status_code == 422

    # Out-of-range max_steps -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["max_steps"] = 5
    assert client.post(route, json=bad).status_code == 422

    bad = json.loads(json.dumps(body))
    bad["parameters"]["max_steps"] = 500
    assert client.post(route, json=bad).status_code == 422

    # Extra unknown field -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["unexpected"] = 1
    assert client.post(route, json=bad).status_code == 422


def test_lumen_nav_replay_conflicts_busy_and_sanitized_errors(tmp_path, monkeypatch):
    from planner.segmentation_server import _INFERENCE_GATE

    client, cid, route, body = _fixture(tmp_path, monkeypatch)
    stale_body = {**body, "artifact_version": "999"}
    assert client.post(route, json=stale_body).status_code == 409

    # Held inference gate -> 429.
    assert _INFERENCE_GATE.acquire(blocking=False)
    try:
        assert client.post(route, json=body).status_code == 429
    finally:
        _INFERENCE_GATE.release()

    # Tampered worker output (wrong grid_shape) -> 503 and nothing stored.
    def bad_runner(job, **_):
        out = _fake_replay_output(job)
        out["grid_shape"] = [10, 10, 10]
        return out

    monkeypatch.setattr(lumen_replay_server, "default_lumen_replay_runner", lambda: bad_runner)
    resp = client.post(route, json=body)
    assert resp.status_code == 503
    assert client.get(route).json()["current"]["status"] == "not_computed"

    # Missing accepted vessel mask -> 409.
    with sqlite3.connect(tmp_path / "case.sqlite3") as conn:
        conn.execute(
            "UPDATE segmentation_candidates SET status='rejected' WHERE case_id=? AND role='vessel'",
            (cid,),
        )
    assert client.post(route, json=body).status_code == 409


def test_lumen_nav_replay_sanitizes_sqlite_errors(tmp_path, monkeypatch):
    from planner.lumen_replay_state import LumenReplayLedger

    client, _cid, route, _body = _fixture(tmp_path, monkeypatch)

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("locked /private/sensitive/db.sqlite")

    monkeypatch.setattr(LumenReplayLedger, "current", broken)
    api = TestClient(client.app, raise_server_exceptions=False)
    resp = api.get(route)
    assert resp.status_code == 503
    assert "/private" not in resp.text and "Traceback" not in resp.text


def test_lumen_nav_replay_tampered_stored_row_fails_closed(tmp_path, monkeypatch):
    client, _cid, route, body = _fixture(tmp_path, monkeypatch)
    assert client.post(route, json=body).status_code == 200
    with sqlite3.connect(tmp_path / "case.sqlite3") as conn:
        conn.execute(
            "UPDATE lumen_replay_results SET result=?",
            ('{"private_path":"/private/secret"}',),
        )
    resp = client.get(route)
    assert resp.status_code == 503
    assert "/private" not in resp.text


@pytest.mark.parametrize("change,status", [("delete", 404), ("units", 409)])
def test_lumen_nav_replay_concurrent_case_eligibility_change(tmp_path, monkeypatch, change, status):
    from planner.lumen_replay_state import LumenReplayLedger

    client, cid, route, body = _fixture(tmp_path, monkeypatch)
    assert client.post(route, json=body).status_code == 200
    actual = LumenReplayLedger.current

    def changed(self, *args, **kwargs):
        with sqlite3.connect(tmp_path / "case.sqlite3") as conn:
            if change == "delete":
                conn.execute("DELETE FROM cases WHERE case_id=?", (cid,))
            else:
                conn.execute("UPDATE cases SET spatial_units='unknown' WHERE case_id=?", (cid,))
        return actual(self, *args, **kwargs)

    monkeypatch.setattr(LumenReplayLedger, "current", changed)
    resp = client.get(route)
    assert resp.status_code == status, resp.text
    assert "Traceback" not in resp.text
