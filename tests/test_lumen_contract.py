"""Unit tests for the pure-stdlib Lumen Phase 1 coordinate and schema contract."""

import copy
import hashlib
import math

import pytest

from planner.carm_geometry import angle_label
from planner.lumen_contract import (
    LUMEN_ALGORITHM_VERSION,
    LUMEN_METHOD,
    LUMEN_SOURCE_COMMIT,
    MAX_CANDIDATE_ROUTES,
    MAX_LUMEN_OUTPUT_BYTES,
    MAX_ROUTE_POINTS,
    MAX_TREE_EDGE_POINTS,
    MAX_TREE_EDGES,
    affine_ras_to_lps,
    encoded,
    lps_to_ras,
    ras_to_lps,
    validate_access_routes_result,
)


def _sample_job(*, entry_ras=None, guide_radius_mm=None, max_routes=3):
    return {
        "kind": "lumen-access-routes",
        "case_id": "case-test-01",
        "image_sha256": "a" * 64,
        "artifact_version": "1",
        "reference_revision": "rev-1",
        "source_id": "synthetic-source",
        "dependencies": {
            "case_id": "case-test-01",
            "image_sha256": "a" * 64,
            "artifact_version": "1",
            "source_revision": "rev-1",
            "algorithm_version": LUMEN_ALGORITHM_VERSION,
            "masks": {
                "vessel": {
                    "candidate_id": "cand-1",
                    "mask_sha256": "b" * 64,
                    "segmentation_revision": 1,
                }
            },
        },
        "parameters": {
            "target_ras": [10.0, 20.0, 40.0],
            "entry_ras": entry_ras,
            "guide_radius_mm": guide_radius_mm,
            "max_routes": max_routes,
        },
    }


def _sample_result(job):
    job_sha = hashlib.sha256(encoded(job).encode()).hexdigest()
    guide_r = job["parameters"]["guide_radius_mm"]
    entry_src = "operator" if job["parameters"]["entry_ras"] is not None else "auto_caudal"
    comps = {
        "length_term": 0.4,
        "caliber_term": 0.1,
        "tortuosity_term": 0.25,
        "bend_term": 0.5,
        "junction_term": 0.6,
    }
    return {
        "job_sha256": job_sha,
        "method": LUMEN_METHOD,
        "lumen_commit": LUMEN_SOURCE_COMMIT,
        "clinical_validation": False,
        "device_calibrated": False,
        "operator_confirmation_required": True,
        "spatial_units": "mm",
        "coordinate_system": "RAS",
        "grid_shape": [40, 40, 60],
        "target_ras": [10.0, 20.0, 40.0],
        "snapped_target_ras": [10.0, 20.0, 40.0],
        "target_snap_distance_mm": 0.0,
        "wall_error_mm": {"median_mm": 0.2, "p95_mm": 0.5, "max_mm": 1.1},
        "tree_summary": {
            "node_count": 3,
            "edge_count": 2,
            "total_length_mm": 45.0,
            "cache_hit": False,
            "edges": [
                {
                    "edge_id": "e0",
                    "node_a": "n0",
                    "node_b": "n1",
                    "length_mm": 25.0,
                    "median_diameter_mm": 6.0,
                    "polyline_ras": [[0.0, 0.0, 0.0], [0.0, 0.0, 25.0]],
                },
                {
                    "edge_id": "e1",
                    "node_a": "n1",
                    "node_b": "n2",
                    "length_mm": 20.0,
                    "median_diameter_mm": 3.4,
                    "polyline_ras": [[0.0, 0.0, 25.0], [10.0, 20.0, 40.0]],
                },
            ],
        },
        "routes": [
            {
                "rank": 1,
                "entry_node_id": "n0",
                "entry_ras": [0.0, 0.0, 0.0],
                "entry_source": entry_src,
                "edge_ids": ["e0", "e1"],
                "polyline_ras": [[0.0, 0.0, 0.0], [0.0, 0.0, 25.0], [10.0, 20.0, 40.0]],
                "length_mm": 45.0,
                "chord_mm": 45.0,
                "tortuosity_index": 1.0,
                "min_lumen_diameter_mm": 3.2,
                "median_lumen_diameter_mm": 4.8,
                "narrowest_point_ras": [5.0, 10.0, 32.5],
                "tightest_bend_radius_mm": 8.0,
                "tightest_bend_point_ras": [0.0, 0.0, 25.0],
                "junction_count": 1,
                "worst_junction_angle_deg": 27.0,
                "worst_junction_ras": [0.0, 0.0, 25.0],
                "guide_parking": {
                    "mode": "explicit_mm" if guide_r is not None else "auto",
                    "guide_radius_mm": 2.5 if guide_r is None else guide_r,
                    "park_ras": [0.0, 0.0, 25.0],
                    "distance_from_entry_mm": 25.0,
                    "distal_micro_travel_mm": 20.0,
                },
                "working_view": {
                    "focus_kind": "worst_junction",
                    "isocenter_ras": [0.0, 0.0, 25.0],
                    "primary_deg": 30.0,
                    "secondary_deg": -10.0,
                    "foreshortening_percent": 4.2,
                    "angle_label": angle_label(30.0, -10.0),
                },
                "score": round(sum(comps.values()), 6),
                "score_components": comps,
            }
        ],
    }


def test_ras_lps_round_trip_and_signs():
    pt = (12.5, -34.25, 88.0)
    lps = ras_to_lps(pt)
    assert lps == (-12.5, 34.25, 88.0)
    assert lps_to_ras(lps) == pt
    assert ras_to_lps((0.0, 0.0, 0.0)) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize(
    "bad",
    [
        [1.0, 2.0],
        [True, 0.0, 0.0],
        [math.nan, 0.0, 0.0],
        [math.inf, 0.0, 0.0],
        [2e6, 0.0, 0.0],
    ],
)
def test_ras_to_lps_rejects_invalid_points(bad):
    with pytest.raises(ValueError):
        ras_to_lps(bad)


def test_affine_ras_to_lps_preserves_determinant_and_flips_xy():
    ras = [
        [0.8, 0.0, 0.0, -10.0],
        [0.0, 0.9, 0.0, 15.0],
        [0.0, 0.0, 1.2, -5.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
    lps = affine_ras_to_lps(ras)
    assert lps == [
        [-0.8, 0.0, 0.0, 10.0],
        [0.0, -0.9, 0.0, -15.0],
        [0.0, 0.0, 1.2, -5.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
    # Applying twice recovers the exact RAS affine.
    assert affine_ras_to_lps(lps) == ras


def test_affine_ras_to_lps_rejects_singular_and_bad_bottom_row():
    singular = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
    with pytest.raises(ValueError, match="Singular"):
        affine_ras_to_lps(singular)
    bad_row = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0, 1.0],
    ]
    with pytest.raises(ValueError, match="bottom row"):
        affine_ras_to_lps(bad_row)


def test_validate_access_routes_result_accepts_valid_payload():
    job = _sample_job()
    res = _sample_result(job)
    assert validate_access_routes_result(res, job) is res


def test_validate_access_routes_result_enforces_safety_and_consistency():
    job = _sample_job()
    base = _sample_result(job)

    # Clinical validation claim is always rejected.
    bad = copy.deepcopy(base)
    bad["clinical_validation"] = True
    with pytest.raises(ValueError):
        validate_access_routes_result(bad, job)

    # Device calibrated claim is always rejected.
    bad = copy.deepcopy(base)
    bad["device_calibrated"] = True
    with pytest.raises(ValueError):
        validate_access_routes_result(bad, job)

    # Score must match sum of score_components.
    bad = copy.deepcopy(base)
    bad["routes"][0]["score"] = 9.99
    with pytest.raises(ValueError, match="score_components"):
        validate_access_routes_result(bad, job)

    # Route edge_ids must exist in tree_summary.
    bad = copy.deepcopy(base)
    bad["routes"][0]["edge_ids"] = ["e0", "missing"]
    with pytest.raises(ValueError, match="edge_ids"):
        validate_access_routes_result(bad, job)

    # Angle label must match primary/secondary degrees.
    bad = copy.deepcopy(base)
    bad["routes"][0]["working_view"]["angle_label"] = "RAO 30.0 / CRA 10.0"
    with pytest.raises(ValueError, match="angle_label"):
        validate_access_routes_result(bad, job)

    # Zero junctions cannot carry a worst_junction_angle_deg.
    bad = copy.deepcopy(base)
    bad["routes"][0]["junction_count"] = 0
    with pytest.raises(ValueError, match="zero junctions"):
        validate_access_routes_result(bad, job)

    # Guide parking mode must match requested guide_radius_mm.
    explicit_job = _sample_job(guide_radius_mm=3.0)
    explicit_res = _sample_result(explicit_job)
    validate_access_routes_result(explicit_res, explicit_job)
    explicit_res["routes"][0]["guide_parking"]["mode"] = "auto"
    with pytest.raises(ValueError, match="guide_parking mode"):
        validate_access_routes_result(explicit_res, explicit_job)

    # Non-monotonic route scores rejected.
    r2 = copy.deepcopy(base["routes"][0])
    r2["rank"] = 2
    r2["score_components"]["length_term"] = 0.05
    r2["score"] = round(sum(r2["score_components"].values()), 6)
    bad = copy.deepcopy(base)
    bad["routes"].append(r2)
    with pytest.raises(ValueError, match="non-decreasing"):
        validate_access_routes_result(bad, job)

    # Tampered target_snap_distance_mm rejected.
    bad = copy.deepcopy(base)
    bad["target_snap_distance_mm"] = 2.5
    with pytest.raises(ValueError, match="target_snap_distance_mm"):
        validate_access_routes_result(bad, job)


def test_worst_case_tree_and_routes_fit_within_output_bound():
    job = _sample_job(max_routes=MAX_CANDIDATE_ROUTES)
    res = _sample_result(job)
    res["tree_summary"]["node_count"] = MAX_TREE_EDGES + 1
    res["tree_summary"]["edge_count"] = MAX_TREE_EDGES
    res["tree_summary"]["edges"] = [
        {
            "edge_id": f"e{idx:03d}",
            "node_a": f"n{idx:03d}",
            "node_b": f"n{idx + 1:03d}",
            "length_mm": 12.345,
            "median_diameter_mm": 3.456,
            "polyline_ras": [
                [round(-123.4567 + step * 0.5, 4), round(234.5678, 4), round(-345.6789, 4)]
                for step in range(MAX_TREE_EDGE_POINTS)
            ],
        }
        for idx in range(MAX_TREE_EDGES)
    ]
    base_route = res["routes"][0]
    route_poly = [
        [
            round(10.0 * k / (MAX_ROUTE_POINTS - 1), 4),
            round(20.0 * k / (MAX_ROUTE_POINTS - 1), 4),
            round(40.0 * k / (MAX_ROUTE_POINTS - 1), 4),
        ]
        for k in range(MAX_ROUTE_POINTS)
    ]
    routes = []
    for rank in range(1, MAX_CANDIDATE_ROUTES + 1):
        r = copy.deepcopy(base_route)
        r["rank"] = rank
        r["edge_ids"] = [f"e{i:03d}" for i in range(12)]
        r["polyline_ras"] = copy.deepcopy(route_poly)
        r["entry_ras"] = list(route_poly[0])
        routes.append(r)
    res["routes"] = routes
    encoded_bytes = len(encoded(res).encode("utf-8"))
    assert encoded_bytes <= MAX_LUMEN_OUTPUT_BYTES
    validate_access_routes_result(res, job)
