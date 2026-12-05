"""Pure contract and size-bound tests for planner.lumen_replay_contract."""

import copy
import hashlib

import pytest

from planner.lumen_contract import LUMEN_SOURCE_COMMIT, MAX_ROUTE_POINTS, encoded
from planner.lumen_replay_contract import (
    LUMEN_REPLAY_ALGORITHM_VERSION,
    LUMEN_REPLAY_METHOD,
    MAX_REPLAY_OUTPUT_BYTES,
    MAX_STALL_HOTSPOTS,
    MAX_STORED_FRAMES,
    MAX_WIRE_NODES,
    NEWTON_SOURCE_COMMIT,
    PHYSICS_DISCLOSURE,
    WARP_VERSION,
    validate_nav_replay_result,
)


def _sample_job(*, entry_ras=None, guide_radius_mm=None, wire="auto", max_steps=60):
    return {
        "kind": "lumen-nav-replay",
        "case_id": "case-replay-1",
        "image_sha256": "a" * 64,
        "artifact_version": "1",
        "reference_revision": "rev-1",
        "source_id": "src-1",
        "dependencies": {
            "case_id": "case-replay-1",
            "image_sha256": "a" * 64,
            "artifact_version": "1",
            "source_revision": "rev-1",
            "algorithm_version": LUMEN_REPLAY_ALGORITHM_VERSION,
            "masks": {
                "vessel": {
                    "candidate_id": "cand-1",
                    "mask_sha256": "b" * 64,
                    "segmentation_revision": 1,
                }
            },
        },
        "parameters": {
            "target_ras": [10.0, 0.0, 40.0],
            "entry_ras": entry_ras,
            "wire": wire,
            "guide_radius_mm": guide_radius_mm,
            "max_steps": max_steps,
        },
    }


def _sample_result(job):
    frames = [
        {
            "step": 0,
            "nodes_ras": [[0.0, 0.0, float(k * 2)] for k in range(8)],
            "tip_ras": [0.0, 0.0, 14.0],
            "action": [0.0, 0.0],
            "left_mm": 30.0,
            "overlap_mm": 0.0,
            "off_route": False,
            "wall_n": 0.0,
            "bend_r_mm": 12.5,
            "hub_deg": 0.0,
            "tip_deg": 0.0,
            "torque_lag_deg": 0.0,
        },
        {
            "step": 1,
            "nodes_ras": [[0.5, 0.0, float(k * 2 + 2)] for k in range(8)],
            "tip_ras": [0.5, 0.0, 16.0],
            "action": [1.0, 0.0],
            "left_mm": 28.0,
            "overlap_mm": 0.05,
            "off_route": False,
            "wall_n": 0.12345,
            "bend_r_mm": 4.2,
            "hub_deg": 30.0,
            "tip_deg": 24.5,
            "torque_lag_deg": 5.5,
        },
        {
            "step": 2,
            "nodes_ras": [[1.0, 0.0, float(k * 2 + 4)] for k in range(8)],
            "tip_ras": [1.0, 0.0, 18.0],
            "action": [-1.0, 0.0],
            "left_mm": 27.5,
            "overlap_mm": 0.02,
            "off_route": True,
            "wall_n": 0.08,
            "bend_r_mm": 6.0,
            "hub_deg": 30.0,
            "tip_deg": 27.0,
            "torque_lag_deg": 3.0,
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
        "grid_shape": [44, 40, 56],
        "tree_cache_hit": True,
        "wall_error_mm": {"median_mm": 0.12, "p95_mm": 0.35, "max_mm": 0.62},
        "target_ras": [10.0, 0.0, 40.0],
        "snapped_target_ras": [10.0, 0.0, 39.5],
        "target_snap_distance_mm": 0.5,
        "entry_source": "auto_caudal" if job["parameters"]["entry_ras"] is None else "operator",
        "entry_ras": [0.0, 0.0, 0.0],
        "wire_start_ras": [0.0, 0.0, 0.0],
        "guide_mode": "auto" if job["parameters"]["guide_radius_mm"] is None else "explicit_mm",
        "guide_radius_mm": job["parameters"]["guide_radius_mm"],
        "wire_requested": job["parameters"]["wire"],
        "wire_resolved": "0.035" if job["parameters"]["wire"] == "0.035" else "micro",
        "device_radius_mm": 0.45 if job["parameters"]["wire"] == "0.035" else 0.2,
        "wire_nodes": 8,
        "dt_s": 0.02,
        "max_steps": job["parameters"]["max_steps"],
        "route_length_mm": 40.75,
        "route_polyline_ras": [[0.0, 0.0, 0.0], [5.0, 0.0, 20.0], [10.0, 0.0, 39.5]],
        "outcome": {
            "reached": False,
            "diverged": False,
            "steps": 2,
            "left_mm": 27.5,
            "max_overlap_mm": 0.05,
            "peak_wall_force_n": 0.12345,
            "tightest_bend_mm": 4.2,
            "off_route_steps": 1,
            "stall_count": 1,
            "max_torque_lag_deg": 5.5,
        },
        "hotspots": {
            "peak_wall_force": {"step": 1, "point_ras": [0.5, 0.0, 12.0], "wall_n": 0.12345},
            "tightest_bend": {"step": 1, "point_ras": [0.5, 0.0, 14.0], "bend_r_mm": 4.2},
            "stalls": [
                {"step": 2, "point_ras": [1.0, 0.0, 18.0], "reason": "off_route", "left_mm": 27.5}
            ],
        },
        "frames": frames,
        "physics_disclosure": list(PHYSICS_DISCLOSURE),
    }


def test_validate_nav_replay_result_accepts_valid_payload():
    job = _sample_job()
    result = _sample_result(job)
    assert validate_nav_replay_result(result, job) is result


def test_validate_nav_replay_result_rejects_tampered_fields():
    job = _sample_job(wire="micro", guide_radius_mm=2.5)
    base = _sample_result(job)
    validate_nav_replay_result(base, job)

    # Clinical validation flag tampered
    bad = copy.deepcopy(base)
    bad["clinical_validation"] = True
    with pytest.raises(ValueError, match="provenance"):
        validate_nav_replay_result(bad, job)

    # Missing physics disclosure statement
    bad = copy.deepcopy(base)
    bad["physics_disclosure"] = bad["physics_disclosure"][:-1]
    with pytest.raises(ValueError, match="physics disclosure"):
        validate_nav_replay_result(bad, job)

    # Wire mismatch with explicit request
    bad = copy.deepcopy(base)
    bad["wire_resolved"] = "0.035"
    bad["device_radius_mm"] = 0.45
    with pytest.raises(ValueError, match="wire_resolved"):
        validate_nav_replay_result(bad, job)

    # Frame tip_ras tampered
    bad = copy.deepcopy(base)
    bad["frames"][1]["tip_ras"] = [99.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="tip_ras"):
        validate_nav_replay_result(bad, job)

    # Torque lag tampered
    bad = copy.deepcopy(base)
    bad["frames"][1]["torque_lag_deg"] = 99.0
    with pytest.raises(ValueError, match="torque_lag_deg"):
        validate_nav_replay_result(bad, job)

    # Hotspot step not in stored frames
    bad = copy.deepcopy(base)
    bad["hotspots"]["peak_wall_force"]["step"] = 99
    with pytest.raises(ValueError, match="not present in stored frames"):
        validate_nav_replay_result(bad, job)

    # Outcome reached and diverged simultaneously
    bad = copy.deepcopy(base)
    bad["outcome"]["reached"] = True
    bad["outcome"]["diverged"] = True
    with pytest.raises(ValueError, match="both reached and diverged"):
        validate_nav_replay_result(bad, job)

    # Snap distance mismatch
    bad = copy.deepcopy(base)
    bad["target_snap_distance_mm"] = 5.0
    with pytest.raises(ValueError, match="target_snap_distance_mm"):
        validate_nav_replay_result(bad, job)

    # Warp version mismatch
    bad = copy.deepcopy(base)
    bad["warp_version"] = "0.0.0"
    with pytest.raises(ValueError, match="provenance"):
        validate_nav_replay_result(bad, job)

    # Operator entry_ras drifts past snap tolerance
    op_job = _sample_job(entry_ras=[0.0, 0.0, 0.0], wire="micro")
    op_res = _sample_result(op_job)
    validate_nav_replay_result(op_res, op_job)
    bad = copy.deepcopy(op_res)
    bad["entry_ras"] = [50.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="entry_ras"):
        validate_nav_replay_result(bad, op_job)


def test_worst_case_replay_payload_fits_output_byte_bound():
    route_poly = [
        [round(-120.1234 + i * 0.9, 4), round(-100.4321 + i * 0.5, 4), round(10.0 + i * 1.1, 4)]
        for i in range(MAX_ROUTE_POINTS)
    ]
    target_pt = [
        round(route_poly[-1][0] + 0.5, 4),
        route_poly[-1][1],
        route_poly[-1][2],
    ]
    job = _sample_job(max_steps=300)
    job["parameters"]["target_ras"] = target_pt
    frames = []
    for step_idx in range(MAX_STORED_FRAMES):
        step = step_idx * 2
        nodes = [
            [
                round(-123.4567 + 0.01 * step_idx + 0.001 * n, 4),
                round(-111.2345 + 0.01 * n, 4),
                round(150.1234 + 0.2 * n, 4),
            ]
            for n in range(MAX_WIRE_NODES)
        ]
        frames.append(
            {
                "step": step,
                "nodes_ras": nodes,
                "tip_ras": list(nodes[-1]),
                "action": [1.0, -0.5],
                "left_mm": round(max(0.0, 120.0 - 0.5 * step_idx), 2),
                "overlap_mm": 0.123 if step_idx == 10 else 0.012,
                "off_route": step_idx in (5, 15, 25, 35, 45),
                "wall_n": 0.98765 if step_idx == 20 else 0.11111,
                "bend_r_mm": 1.23 if step_idx == 30 else 8.76,
                "hub_deg": round(360.0 + 3.1 * step_idx, 1),
                "tip_deg": round(310.0 + 2.7 * step_idx, 1),
                "torque_lag_deg": round(
                    abs((360.0 + 3.1 * step_idx) - (310.0 + 2.7 * step_idx)), 1
                ),
            }
        )
    stalls = [
        {
            "step": frames[i]["step"],
            "point_ras": list(frames[i]["tip_ras"]),
            "reason": "off_route",
            "left_mm": frames[i]["left_mm"],
        }
        for i in (5, 15, 25, 35, 45)[:MAX_STALL_HOTSPOTS]
    ]
    payload = {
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
        "grid_shape": [512, 512, 512],
        "tree_cache_hit": True,
        "wall_error_mm": {"median_mm": 0.1234, "p95_mm": 0.4567, "max_mm": 0.9876},
        "target_ras": list(target_pt),
        "snapped_target_ras": list(route_poly[-1]),
        "target_snap_distance_mm": 0.5,
        "entry_source": "auto_caudal",
        "entry_ras": list(route_poly[0]),
        "wire_start_ras": list(route_poly[0]),
        "guide_mode": "auto",
        "guide_radius_mm": 2.5,
        "wire_requested": "auto",
        "wire_resolved": "micro",
        "device_radius_mm": 0.2,
        "wire_nodes": MAX_WIRE_NODES,
        "dt_s": 0.02,
        "max_steps": 300,
        "route_length_mm": 180.5,
        "route_polyline_ras": route_poly,
        "outcome": {
            "reached": False,
            "diverged": False,
            "steps": frames[-1]["step"],
            "left_mm": frames[-1]["left_mm"],
            "max_overlap_mm": 0.123,
            "peak_wall_force_n": 0.98765,
            "tightest_bend_mm": 1.23,
            "off_route_steps": 5,
            "stall_count": 7,
            "max_torque_lag_deg": max(f["torque_lag_deg"] for f in frames),
        },
        "hotspots": {
            "peak_wall_force": {
                "step": frames[20]["step"],
                "point_ras": list(frames[20]["tip_ras"]),
                "wall_n": 0.98765,
            },
            "tightest_bend": {
                "step": frames[30]["step"],
                "point_ras": list(frames[30]["tip_ras"]),
                "bend_r_mm": 1.23,
            },
            "stalls": stalls,
        },
        "frames": frames,
        "physics_disclosure": list(PHYSICS_DISCLOSURE),
    }
    raw_bytes = len(encoded(payload).encode())
    assert raw_bytes < MAX_REPLAY_OUTPUT_BYTES
    validate_nav_replay_result(payload, job)
