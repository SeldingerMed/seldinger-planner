"""Synthetic 3D vessel-mask tests for Lumen Phase 1 tree extraction and route ranking."""

import hashlib
import os

import pytest

if os.environ.get("SELDINGER_RUN_LUMEN_TESTS") != "1":
    pytest.skip("Requires isolated Lumen runtime", allow_module_level=True)

import numpy as np

from planner.carm_geometry import foreshortening_fraction, view_frame
from planner.lumen_contract import (
    LUMEN_ALGORITHM_VERSION,
    encoded,
    validate_access_routes_result,
)
from planner.lumen_routes import rank_access_routes


def _paint_tube(mask, affine, p0_ras, p1_ras, radius_mm):
    """Rasterize a capped cylinder between two RAS millimeter endpoints."""
    p0 = np.asarray(p0_ras, dtype=float)
    p1 = np.asarray(p1_ras, dtype=float)
    seg = p1 - p0
    length = float(np.linalg.norm(seg))
    inv = np.linalg.inv(affine)
    corners = np.array(
        [
            [min(p0[0], p1[0]) - radius_mm - 2, max(p0[0], p1[0]) + radius_mm + 2],
            [min(p0[1], p1[1]) - radius_mm - 2, max(p0[1], p1[1]) + radius_mm + 2],
            [min(p0[2], p1[2]) - radius_mm - 2, max(p0[2], p1[2]) + radius_mm + 2],
        ]
    )
    ijk_corners = np.array(
        [
            (inv @ np.array([x, y, z, 1.0]))[:3]
            for x in corners[0]
            for y in corners[1]
            for z in corners[2]
        ]
    )
    lo = np.maximum(0, np.floor(ijk_corners.min(axis=0)).astype(int))
    hi = np.minimum(np.array(mask.shape) - 1, np.ceil(ijk_corners.max(axis=0)).astype(int))
    xs = np.arange(lo[0], hi[0] + 1)
    ys = np.arange(lo[1], hi[1] + 1)
    zs = np.arange(lo[2], hi[2] + 1)
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    pts = (
        affine[0:3, 0] * gx[..., None]
        + affine[0:3, 1] * gy[..., None]
        + affine[0:3, 2] * gz[..., None]
        + affine[0:3, 3]
    )
    rel = pts - p0
    if length <= 1e-6:
        dist2 = np.sum(rel**2, axis=-1)
    else:
        t = np.clip(np.sum(rel * seg, axis=-1) / (length * length), 0.0, 1.0)
        proj = p0 + t[..., None] * seg
        dist2 = np.sum((pts - proj) ** 2, axis=-1)
    mask[lo[0] : hi[0] + 1, lo[1] : hi[1] + 1, lo[2] : hi[2] + 1] |= (
        dist2 <= radius_mm * radius_mm
    ).astype(np.uint8)


def _y_bifurcation_mask():
    """Wide trunk splitting into an ipsilateral wide branch and a narrower angled branch."""
    shape = (56, 48, 72)
    affine = np.array(
        [
            [1.0, 0.0, 0.0, -28.0],
            [0.0, 1.0, 0.0, -24.0],
            [0.0, 0.0, 1.0, -10.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=float,
    )
    mask = np.zeros(shape, dtype=np.uint8)
    # Wide proximal trunk (r=3.5 mm -> diameter 7 mm, allows 2.5 mm auto guide park)
    _paint_tube(mask, affine, [0.0, 0.0, -4.0], [0.0, 0.0, 26.0], 3.5)
    # Left/right branches (r=2.0 mm -> diameter 4 mm, narrower than 2.5 mm guide radius)
    _paint_tube(mask, affine, [0.0, 0.0, 26.0], [16.0, 4.0, 52.0], 2.0)
    _paint_tube(mask, affine, [0.0, 0.0, 26.0], [-14.0, -6.0, 50.0], 1.8)
    return mask, affine


def _dual_feeder_mask():
    """Two caudal feeders meeting at one superior target: one straight/wide, one narrow/angled."""
    shape = (64, 48, 72)
    affine = np.array(
        [
            [1.0, 0.0, 0.0, -32.0],
            [0.0, 1.0, 0.0, -24.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=float,
    )
    mask = np.zeros(shape, dtype=np.uint8)
    # Feeder A (right side, +x): straight and wide (radius 3.2 mm)
    _paint_tube(mask, affine, [14.0, 0.0, 6.0], [10.0, 0.0, 38.0], 3.2)
    _paint_tube(mask, affine, [10.0, 0.0, 38.0], [0.0, 0.0, 54.0], 2.6)
    # Feeder B (left side, -x): longer, sharp bend, narrower caliber (radius 1.7 mm)
    _paint_tube(mask, affine, [-16.0, 0.0, 6.0], [-22.0, 12.0, 28.0], 1.7)
    _paint_tube(mask, affine, [-22.0, 12.0, 28.0], [-14.0, -10.0, 42.0], 1.7)
    _paint_tube(mask, affine, [-14.0, -10.0, 42.0], [0.0, 0.0, 54.0], 1.7)
    # Short apical dome at top target
    _paint_tube(mask, affine, [0.0, 0.0, 54.0], [0.0, 0.0, 64.0], 2.2)
    return mask, affine


def _wrap_job(target_ras, *, entry_ras=None, guide_radius_mm=None, max_routes=3):
    return {
        "kind": "lumen-access-routes",
        "case_id": "synthetic-case",
        "image_sha256": "1" * 64,
        "artifact_version": "1",
        "reference_revision": "rev-1",
        "source_id": "synthetic-src",
        "dependencies": {
            "case_id": "synthetic-case",
            "image_sha256": "1" * 64,
            "artifact_version": "1",
            "source_revision": "rev-1",
            "algorithm_version": LUMEN_ALGORITHM_VERSION,
            "masks": {
                "vessel": {
                    "candidate_id": "c1",
                    "mask_sha256": "2" * 64,
                    "segmentation_revision": 1,
                }
            },
        },
        "parameters": {
            "target_ras": list(target_ras),
            "entry_ras": list(entry_ras) if entry_ras is not None else None,
            "guide_radius_mm": guide_radius_mm,
            "max_routes": max_routes,
        },
    }


def test_y_bifurcation_route_metrics_ras_parity_and_cache(tmp_path):
    mask, affine = _y_bifurcation_mask()
    mask_hash = hashlib.sha256(mask.tobytes()).hexdigest()
    cache_path = tmp_path / "lumen-cache" / f"{mask_hash}.json.gz"
    target_ras = [15.0, 3.8, 50.0]

    result = rank_access_routes(
        mask,
        affine,
        target_ras=target_ras,
        entry_ras=[0.0, 0.0, -2.0],
        guide_radius_mm=None,
        max_routes=3,
        mask_sha256=mask_hash,
        cache_path=cache_path,
        error_samples=15_000,
    )
    job = _wrap_job(target_ras, entry_ras=[0.0, 0.0, -2.0], max_routes=3)
    result["job_sha256"] = hashlib.sha256(encoded(job).encode()).hexdigest()
    validate_access_routes_result(result, job)

    assert result["tree_summary"]["cache_hit"] is False
    assert cache_path.is_file()
    assert result["tree_summary"]["edge_count"] >= 3
    assert result["target_snap_distance_mm"] < 3.0
    # Verify RAS sign preservation: target is at +x (~15), +y (~4), +z (~50).
    assert result["snapped_target_ras"][0] > 10.0
    assert result["snapped_target_ras"][1] > 1.0
    assert result["snapped_target_ras"][2] > 45.0

    best = result["routes"][0]
    assert best["entry_ras"][2] < 5.0
    assert best["junction_count"] >= 1
    assert best["worst_junction_angle_deg"] is not None
    assert 10.0 < best["worst_junction_angle_deg"] < 80.0
    # Auto guide parks near the bifurcation along the wide 3.5 mm radius trunk.
    assert best["guide_parking"]["mode"] == "auto"
    assert best["guide_parking"]["guide_radius_mm"] == 2.5
    assert best["guide_parking"]["distance_from_entry_mm"] > 15.0
    assert best["guide_parking"]["distal_micro_travel_mm"] >= 10.0

    # Working view matches Planner's C-arm foreshortening calculation.
    wv = best["working_view"]
    _u, _v, direction = view_frame(wv["primary_deg"], wv["secondary_deg"])
    assert 0.0 <= foreshortening_fraction(best["polyline_ras"], direction) <= 1.0

    # Second query on same mask (different target & explicit guide radius) hits disk cache.
    second_target = [-13.0, -5.5, 48.0]
    second = rank_access_routes(
        mask,
        affine,
        target_ras=second_target,
        entry_ras=None,
        guide_radius_mm=3.0,
        max_routes=2,
        mask_sha256=mask_hash,
        cache_path=cache_path,
        error_samples=15_000,
    )
    job2 = _wrap_job(second_target, entry_ras=None, guide_radius_mm=3.0, max_routes=2)
    second["job_sha256"] = hashlib.sha256(encoded(job2).encode()).hexdigest()
    validate_access_routes_result(second, job2)
    assert second["tree_summary"]["cache_hit"] is True
    assert second["snapped_target_ras"][0] < -8.0
    assert second["routes"][0]["guide_parking"]["mode"] == "explicit_mm"
    assert second["routes"][0]["guide_parking"]["guide_radius_mm"] == 3.0


def test_dual_feeder_ranks_wider_straighter_route_first():
    mask, affine = _dual_feeder_mask()
    target_ras = [0.0, 0.0, 62.0]
    result = rank_access_routes(
        mask,
        affine,
        target_ras=target_ras,
        entry_ras=None,
        guide_radius_mm=None,
        max_routes=3,
        error_samples=15_000,
    )
    job = _wrap_job(target_ras, max_routes=3)
    result["job_sha256"] = hashlib.sha256(encoded(job).encode()).hexdigest()
    validate_access_routes_result(result, job)

    assert len(result["routes"]) >= 2
    best, alt = result["routes"][0], result["routes"][1]
    assert best["score"] < alt["score"]
    # Best route enters through the wide straight +x feeder; alternative enters through -x feeder.
    assert best["entry_ras"][0] > 5.0
    assert alt["entry_ras"][0] < -5.0
    assert best["min_lumen_diameter_mm"] > alt["min_lumen_diameter_mm"]


def test_rank_access_routes_rejects_far_target_and_non_mm():
    mask, affine = _y_bifurcation_mask()
    with pytest.raises(ValueError, match="spatial units|Spatial units"):
        rank_access_routes(mask, affine, target_ras=[0.0, 0.0, 20.0], spatial_units="unknown")
    with pytest.raises(ValueError, match="too far"):
        rank_access_routes(mask, affine, target_ras=[120.0, 120.0, 120.0], error_samples=5_000)


def test_corrupt_cache_file_falls_back_to_reextraction(tmp_path):
    mask, affine = _y_bifurcation_mask()
    mask_hash = hashlib.sha256(mask.tobytes()).hexdigest()
    cache_path = tmp_path / "lumen-cache" / f"{mask_hash}.json.gz"
    cache_path.parent.mkdir(parents=True)
    # Write a truncated gzip stream (raises EOFError/zlib.error on read).
    cache_path.write_bytes(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff\xab\x56")

    result = rank_access_routes(
        mask,
        affine,
        target_ras=[15.0, 3.8, 50.0],
        entry_ras=[0.0, 0.0, -2.0],
        mask_sha256=mask_hash,
        cache_path=cache_path,
        error_samples=10_000,
    )
    assert result["tree_summary"]["cache_hit"] is False
    # After recovery, a fresh valid cache file is written and hits on the next call.
    second = rank_access_routes(
        mask,
        affine,
        target_ras=[15.0, 3.8, 50.0],
        entry_ras=[0.0, 0.0, -2.0],
        mask_sha256=mask_hash,
        cache_path=cache_path,
        error_samples=10_000,
    )
    assert second["tree_summary"]["cache_hit"] is True


def test_guide_parking_stops_at_first_narrow_intermediate_segment():
    from planner.lumen_routes import _guide_parking_for_segments

    # Prefix traversed-span mean radii [3.5, 1.0, 3.5] followed by target segment [1.5]:
    # a 2.5 mm guide must stop after segment 0, never crossing the 1.0 mm stenosis.
    seg_mean_radii = [3.5, 1.0, 3.5, 1.5]
    seg_lengths = [10.0, 8.0, 12.0, 15.0]
    seg_pts_lps = [
        np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 10.0]]),
        np.array([[0.0, 0.0, 10.0], [0.0, 0.0, 18.0]]),
        np.array([[0.0, 0.0, 18.0], [0.0, 0.0, 30.0]]),
        np.array([[0.0, 0.0, 30.0], [0.0, 0.0, 45.0]]),
    ]
    parking = _guide_parking_for_segments(
        seg_mean_radii, seg_lengths, seg_pts_lps, 45.0, guide_radius_mm=2.5
    )
    assert parking["distance_from_entry_mm"] == 10.0
    assert parking["distal_micro_travel_mm"] == 35.0
    assert parking["park_ras"] == [0.0, 0.0, 10.0]


def test_evaluate_route_skips_degenerate_zero_diameter_and_uses_partial_span_radius():
    from types import SimpleNamespace

    from lumen.core.frame import CenterlineFrame

    from planner.lumen_routes import _evaluate_route_segments

    pts0 = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 20.0]], dtype=float)
    pts1 = np.array([[0.0, 0.0, 20.0], [0.0, 0.0, 40.0]], dtype=float)
    e0 = SimpleNamespace(id="e0", frame=CenterlineFrame(pts0))
    e1 = SimpleNamespace(id="e1", frame=CenterlineFrame(pts1))

    # Degenerate zero radius must drop candidate rather than emit min_diam == 0.
    zero_tree = SimpleNamespace(
        edges=[e0],
        _degree={"n0": 1, "n1": 1},
        blended_R_grid=lambda ei, s, th: np.zeros((len(s), len(th)), dtype=float),
    )
    assert (
        _evaluate_route_segments(
            zero_tree,
            entry_node_id="n0",
            entry_source="operator",
            segments=[(0, 0.0, 20.0)],
            shared_nodes=[],
            guide_radius_mm=None,
        )
        is None
    )

    # Edge 0 is wide (5.0 mm) on s in [0, 10] but narrow (1.2 mm) on traversed s in [10, 20].
    # Guide parking (radius 2.5 mm) must use only the traversed span [10, 20] and NOT advance.
    def graded_r(ei, s, th):
        if ei == 0:
            r = np.where(np.asarray(s) < 10.0, 5.0, 1.2)
            return np.broadcast_to(r[:, None], (len(s), len(th))).copy()
        return np.full((len(s), len(th)), 1.5, dtype=float)

    partial_tree = SimpleNamespace(
        edges=[e0, e1],
        _degree={"n0": 1, "n1": 2, "n2": 1},
        blended_R_grid=graded_r,
    )
    evaluated = _evaluate_route_segments(
        partial_tree,
        entry_node_id="n0",
        entry_source="operator",
        segments=[(0, 10.0, 20.0), (1, 0.0, 20.0)],
        shared_nodes=["n1"],
        guide_radius_mm=2.5,
    )
    assert evaluated is not None
    assert evaluated["guide_parking"]["distance_from_entry_mm"] == 0.0
    assert evaluated["guide_parking"]["distal_micro_travel_mm"] == evaluated["length_mm"]
