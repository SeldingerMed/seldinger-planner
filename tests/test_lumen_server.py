"""HTTP, ledger, invalidation, and local-brief tests for Lumen Phase 1 API routes."""

import hashlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from test_phase1_context import ready

from planner import lumen_server
from planner.carm_geometry import angle_label
from planner.lumen_contract import (
    LUMEN_METHOD,
    LUMEN_SOURCE_COMMIT,
    encoded,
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


def _fake_lumen_output(job, *, grid_shape=None):
    params = job["parameters"]
    target = [float(v) for v in params["target_ras"]]
    entry = [float(v) for v in params["entry_ras"]] if params.get("entry_ras") else [0.0, 0.0, 4.0]
    guide_r = params.get("guide_radius_mm")
    entry_src = "operator" if params.get("entry_ras") is not None else "auto_caudal"
    mid = [(entry[i] + target[i]) / 2.0 for i in range(3)]
    comps = {
        "length_term": 0.12,
        "caliber_term": 0.15,
        "tortuosity_term": 0.0,
        "bend_term": 0.0,
        "junction_term": 0.4,
    }
    length_mm = round(sum((target[i] - entry[i]) ** 2 for i in range(3)) ** 0.5, 3)
    return {
        "job_sha256": hashlib.sha256(encoded(job).encode()).hexdigest(),
        "method": LUMEN_METHOD,
        "lumen_commit": LUMEN_SOURCE_COMMIT,
        "clinical_validation": False,
        "device_calibrated": False,
        "operator_confirmation_required": True,
        "spatial_units": "mm",
        "coordinate_system": "RAS",
        "grid_shape": list(grid_shape or _MOCK_GRID["shape"]),
        "target_ras": target,
        "snapped_target_ras": target,
        "target_snap_distance_mm": 0.0,
        "wall_error_mm": {"median_mm": 0.18, "p95_mm": 0.44, "max_mm": 0.92},
        "tree_summary": {
            "node_count": 3,
            "edge_count": 2,
            "total_length_mm": length_mm,
            "cache_hit": False,
            "edges": [
                {
                    "edge_id": "e0",
                    "node_a": "n0",
                    "node_b": "n1",
                    "length_mm": round(length_mm / 2.0, 3),
                    "median_diameter_mm": 5.2,
                    "polyline_ras": [entry, mid],
                },
                {
                    "edge_id": "e1",
                    "node_a": "n1",
                    "node_b": "n2",
                    "length_mm": round(length_mm / 2.0, 3),
                    "median_diameter_mm": 3.4,
                    "polyline_ras": [mid, target],
                },
            ],
        },
        "routes": [
            {
                "rank": 1,
                "entry_node_id": "n0",
                "entry_ras": entry,
                "entry_source": entry_src,
                "edge_ids": ["e0", "e1"],
                "polyline_ras": [entry, mid, target],
                "length_mm": length_mm,
                "chord_mm": length_mm,
                "tortuosity_index": 1.0,
                "min_lumen_diameter_mm": 3.1,
                "median_lumen_diameter_mm": 4.3,
                "narrowest_point_ras": mid,
                "tightest_bend_radius_mm": None,
                "tightest_bend_point_ras": None,
                "junction_count": 1,
                "worst_junction_angle_deg": 18.0,
                "worst_junction_ras": mid,
                "guide_parking": {
                    "mode": "explicit_mm" if guide_r is not None else "auto",
                    "guide_radius_mm": 2.5 if guide_r is None else float(guide_r),
                    "park_ras": mid,
                    "distance_from_entry_mm": round(length_mm / 2.0, 3),
                    "distal_micro_travel_mm": round(length_mm / 2.0, 3),
                },
                "working_view": {
                    "focus_kind": "worst_junction",
                    "isocenter_ras": mid,
                    "primary_deg": 25.0,
                    "secondary_deg": 10.0,
                    "foreshortening_percent": 3.5,
                    "angle_label": angle_label(25.0, 10.0),
                },
                "score": round(sum(comps.values()), 6),
                "score_components": comps,
            }
        ],
    }


def _fixture(tmp_path, monkeypatch, runner=None):
    monkeypatch.setattr(lumen_server, "_trusted_grid", lambda _bundle: _MOCK_GRID)
    monkeypatch.setattr(
        lumen_server,
        "default_lumen_runner",
        lambda: runner or (lambda job, **_: _fake_lumen_output(job)),
    )
    client, cid, version = ready(tmp_path)
    route = f"/api/cases/{cid}/lumen/access-routes"
    body = {
        "artifact_version": version,
        "reference_revision": "b" * 64,
        "parameters": {
            "target_ras": [0.0, 0.0, 12.0],
            "entry_ras": [0.0, 0.0, 5.0],
            "guide_radius_mm": None,
            "max_routes": 3,
        },
    }
    return client, cid, route, body


def test_lumen_access_routes_compute_read_brief_and_invalidation(tmp_path, monkeypatch):
    client, cid, route, body = _fixture(tmp_path, monkeypatch)

    before = client.get(route)
    assert before.status_code == 200
    assert before.headers["Cache-Control"] == "no-store"
    assert before.json()["current"] == {"status": "not_computed", "result": None}

    # Integer JSON tokens must be accepted.
    body["parameters"]["target_ras"] = [0, 0, 12]
    body["parameters"]["entry_ras"] = [0, 0, 5]
    body["parameters"]["guide_radius_mm"] = 3
    raw = json.dumps(body, separators=(",", ":"))
    posted = client.post(route, content=raw, headers={"Content-Type": "application/json"})
    assert posted.status_code == 200, posted.text
    assert posted.headers["Cache-Control"] == "no-store"
    payload = posted.json()
    assert payload["kind"] == "lumen-access-routes"
    assert payload["current"]["status"] == "current"
    assert payload["current"]["result"]["clinical_validation"] is False
    assert payload["current"]["result"]["device_calibrated"] is False
    assert payload["current"]["result"]["routes"][0]["guide_parking"]["mode"] == "explicit_mm"

    reread = client.get(route)
    assert reread.status_code == 200
    assert reread.json()["current"] == payload["current"]

    # Accepting a newer vessel segmentation invalidates stored routes to stale.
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


def test_lumen_access_routes_in_local_brief_scalars_only(tmp_path, monkeypatch):
    from test_territory_workflow_server import configured

    monkeypatch.setattr(
        lumen_server,
        "default_lumen_runner",
        lambda: lambda job, **_: _fake_lumen_output(job, grid_shape=[32, 32, 32]),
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
                "cand-vessel-brief",
                cid,
                case["image_sha256"],
                case["artifact_version"],
                reference,
                "synthetic-vessel-v1",
                "vessel",
                "d" * 64,
                json.dumps({"scope": "synthetic", "clinical_validation": False}),
                "accepted",
                1,
            ),
        )
    posted = client.post(
        f"/api/cases/{cid}/lumen/access-routes",
        json={
            "artifact_version": case["artifact_version"],
            "reference_revision": reference,
            "parameters": {
                "target_ras": [16.0, 16.0, 24.0],
                "entry_ras": [16.0, 16.0, 6.0],
                "guide_radius_mm": 2.5,
                "max_routes": 2,
            },
        },
    )
    assert posted.status_code == 200, posted.text

    brief = client.get(f"/api/cases/{cid}/local-brief")
    assert brief.status_code == 200, brief.text
    brief_json = brief.json()
    lumen_brief = brief_json["lumen_access_routes"]
    assert lumen_brief["status"] == "current"
    assert lumen_brief["result_id"] == posted.json()["current"]["result_id"]
    assert lumen_brief["route_count"] == 1
    assert lumen_brief["routes"][0]["working_view_angle_label"] == "LAO 25.0 / CRA 10.0"
    assert "## Lumen vascular-tree access routes" in brief_json["markdown"]
    assert "polyline_ras" not in brief.text

    # A corrupted Lumen row degrades local-brief to unavailable rather than failing the whole brief.
    with sqlite3.connect(tmp_path.resolve() / "case.sqlite3") as conn:
        conn.execute(
            "UPDATE lumen_route_results SET result=? WHERE case_id=?",
            ('{"corrupt":true}', cid),
        )
    degraded = client.get(f"/api/cases/{cid}/local-brief")
    assert degraded.status_code == 200, degraded.text
    assert degraded.json()["lumen_access_routes"] == {"status": "unavailable"}


def test_lumen_access_routes_validation_and_grid_bounds(tmp_path, monkeypatch):
    client, _cid, route, body = _fixture(tmp_path, monkeypatch)

    # Target outside native grid -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["target_ras"] = [500.0, 0.0, 12.0]
    assert client.post(route, json=bad).status_code == 422

    # Entry equal to target -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["entry_ras"] = list(bad["parameters"]["target_ras"])
    assert client.post(route, json=bad).status_code == 422

    # Out-of-range guide radius -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["guide_radius_mm"] = 0.1
    assert client.post(route, json=bad).status_code == 422

    # Extra unknown field -> 422.
    bad = json.loads(json.dumps(body))
    bad["parameters"]["unexpected"] = 1
    assert client.post(route, json=bad).status_code == 422


def test_lumen_access_routes_conflicts_busy_and_sanitized_errors(tmp_path, monkeypatch):
    from planner.segmentation_server import _INFERENCE_GATE

    # Wrong artifact version -> 409.
    client, cid, route, body = _fixture(tmp_path, monkeypatch)
    stale_body = {**body, "artifact_version": "999"}
    assert client.post(route, json=stale_body).status_code == 409

    # Held inference gate -> 429.
    assert _INFERENCE_GATE.acquire(blocking=False)
    try:
        assert client.post(route, json=body).status_code == 429
    finally:
        _INFERENCE_GATE.release()

    # Tampered worker output (wrong grid_shape or clinical claim) -> 503 and nothing stored.
    def bad_runner(job, **_):
        out = _fake_lumen_output(job)
        out["grid_shape"] = [10, 10, 10]
        return out

    monkeypatch.setattr(lumen_server, "default_lumen_runner", lambda: bad_runner)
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


def test_lumen_access_routes_sanitizes_sqlite_errors(tmp_path, monkeypatch):
    from planner.lumen_state import LumenLedger

    client, _cid, route, _body = _fixture(tmp_path, monkeypatch)

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("locked /private/sensitive/db.sqlite")

    monkeypatch.setattr(LumenLedger, "current", broken)
    api = TestClient(client.app, raise_server_exceptions=False)
    resp = api.get(route)
    assert resp.status_code == 503
    assert "/private" not in resp.text and "Traceback" not in resp.text


def test_lumen_access_routes_tampered_stored_row_fails_closed(tmp_path, monkeypatch):
    client, _cid, route, body = _fixture(tmp_path, monkeypatch)
    assert client.post(route, json=body).status_code == 200
    with sqlite3.connect(tmp_path / "case.sqlite3") as conn:
        conn.execute(
            "UPDATE lumen_route_results SET result=?",
            ('{"private_path":"/private/secret"}',),
        )
    resp = client.get(route)
    assert resp.status_code == 503
    assert "/private" not in resp.text


@pytest.mark.parametrize("change,status", [("delete", 404), ("units", 409)])
def test_lumen_concurrent_case_eligibility_change(tmp_path, monkeypatch, change, status):
    from planner.lumen_state import LumenLedger

    client, cid, route, body = _fixture(tmp_path, monkeypatch)
    assert client.post(route, json=body).status_code == 200
    actual = LumenLedger.current

    def changed(self, *args, **kwargs):
        with sqlite3.connect(tmp_path / "case.sqlite3") as conn:
            if change == "delete":
                conn.execute("DELETE FROM cases WHERE case_id=?", (cid,))
            else:
                conn.execute("UPDATE cases SET spatial_units='unknown' WHERE case_id=?", (cid,))
        return actual(self, *args, **kwargs)

    monkeypatch.setattr(LumenLedger, "current", changed)
    resp = client.get(route)
    assert resp.status_code == status, resp.text
    assert "Traceback" not in resp.text
