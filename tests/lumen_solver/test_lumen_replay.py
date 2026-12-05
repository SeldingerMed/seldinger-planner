"""Physics and geometry tests for planner.lumen_replay inside lumen-solver-runtime."""

import hashlib
import os

import pytest

if os.environ.get("SELDINGER_RUN_LUMEN_SOLVER_TESTS") != "1":
    pytest.skip("Requires isolated Lumen solver runtime", allow_module_level=True)

import numpy as np

from planner.lumen_contract import encoded
from planner.lumen_replay import _split_asset_at_sites, run_nav_replay
from planner.lumen_replay_contract import (
    LUMEN_REPLAY_ALGORITHM_VERSION,
    validate_nav_replay_result,
)


def _synthetic_branching_vessel():
    """Create a 3D branching vessel in RAS mm with trunk + two curved daughter branches."""
    shape = (44, 40, 60)
    affine = np.array(
        [
            [1.0, 0.0, 0.0, -22.0],
            [0.0, 1.0, 0.0, -20.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=float,
    )
    gx, gy, gz = np.meshgrid(
        np.arange(shape[0]) - 22.0,
        np.arange(shape[1]) - 20.0,
        np.arange(shape[2]),
        indexing="ij",
    )
    vessel = np.zeros(shape, dtype=np.uint8)
    # Trunk: x=0, y=0, z in [3, 28], r=3.0 mm
    vessel |= ((gx**2 + gy**2 <= 3.0**2) & (gz >= 3) & (gz <= 28)).astype(np.uint8)
    # Right (+x) daughter branch: (0,0,28) -> (13,0,54), r=2.2 mm
    t1 = np.clip((gz - 28.0) / 26.0, 0.0, 1.0)
    cx1 = 13.0 * t1
    vessel |= (((gx - cx1) ** 2 + gy**2 <= 2.2**2) & (gz >= 28) & (gz <= 54)).astype(np.uint8)
    # Left (-x) daughter branch: (0,0,28) -> (-12,0,50), r=2.0 mm
    t2 = np.clip((gz - 28.0) / 22.0, 0.0, 1.0)
    cx2 = -12.0 * t2
    vessel |= (((gx - cx2) ** 2 + gy**2 <= 2.0**2) & (gz >= 28) & (gz <= 50)).astype(np.uint8)
    return vessel, affine


def _job_for(params):
    return {
        "kind": "lumen-nav-replay",
        "case_id": "case-replay-test",
        "image_sha256": "a" * 64,
        "artifact_version": "1",
        "reference_revision": "rev-1",
        "source_id": "src-1",
        "dependencies": {
            "case_id": "case-replay-test",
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
        "parameters": params,
    }


def test_split_asset_preserves_non_axisymmetric_lumen_field():
    from lumen.assets.schema import Asset, DeviceSpawn, Edge, Frame, Node
    from lumen.core.frame import CenterlineFrame
    from lumen.core.tree import VascularTree

    # Curved quarter-circle centerline with elliptical R(theta) = 2.0 + 0.5*cos(2*theta)
    ang = np.linspace(0.0, 0.5 * np.pi, 31)
    pts = np.column_stack([20.0 * np.sin(ang), 6.0 * np.sin(2.0 * ang), 20.0 * (1.0 - np.cos(ang))])
    frame = CenterlineFrame(pts)
    theta = np.linspace(-np.pi, np.pi, 32, endpoint=False)
    r_grid = np.tile((2.0 + 0.5 * np.cos(2.0 * theta))[None, :], (len(frame.cum_s), 1))
    asset = Asset(
        frame=Frame(name="world_mm"),
        nodes=[Node("start", tuple(pts[0].tolist())), Node("end", tuple(pts[-1].tolist()))],
        edges=[
            Edge(
                id="e0",
                node_a="start",
                node_b="end",
                centerline_mm=pts.tolist(),
                s_grid=frame.cum_s.tolist(),
                theta_grid=theta.tolist(),
                R=r_grid.tolist(),
            )
        ],
        device_spawn=DeviceSpawn(node_id="start"),
    )
    orig_tree = VascularTree(asset, blend_len=0.0)
    split_asset, resolved = _split_asset_at_sites(asset, [("mid", 0, 0.5 * frame.length)])
    assert len(split_asset.edges) == 2
    assert resolved["mid"].startswith("__site_mid")
    split_tree = VascularTree(split_asset, blend_len=0.0)

    # Probe points past the split point around the circumference in world space.
    probe_idx = 22
    center = pts[probe_idx]
    m1 = frame.m1[probe_idx]
    m2 = frame.m2[probe_idx]
    for phi in np.linspace(0.0, 2.0 * np.pi, 8, endpoint=False):
        q = center + 1.0 * (np.cos(phi) * m1 + np.sin(phi) * m2)
        orig_r = orig_tree.project(q).R
        split_r = split_tree.project(q).R
        assert abs(orig_r - split_r) < 0.08


def test_run_nav_replay_executes_cpu_rollout_and_reuses_cache(tmp_path):
    vessel, affine = _synthetic_branching_vessel()
    cache_path = tmp_path / "lumen-cache" / ("c" * 64 + ".json.gz")
    params = {
        "target_ras": [11.5, 0.0, 50.0],
        "entry_ras": [0.0, 0.0, 5.0],
        "wire": "micro",
        "guide_radius_mm": 4.0,
        "max_steps": 45,
    }
    job = _job_for(params)

    first = run_nav_replay(
        vessel,
        affine,
        target_ras=params["target_ras"],
        entry_ras=params["entry_ras"],
        wire=params["wire"],
        guide_radius_mm=params["guide_radius_mm"],
        max_steps=params["max_steps"],
        mask_sha256="c" * 64,
        cache_path=cache_path,
    )
    first["job_sha256"] = hashlib.sha256(encoded(job).encode()).hexdigest()
    validate_nav_replay_result(first, job)

    assert first["tree_cache_hit"] is False
    assert first["wire_resolved"] == "micro"
    assert first["coordinate_system"] == "RAS"
    assert first["clinical_validation"] is False
    assert first["device_calibrated"] is False
    assert first["operator_confirmation_required"] is True
    assert first["outcome"]["steps"] > 0
    assert len(first["frames"]) == first["outcome"]["steps"] + 1
    # Verify RAS orientation: target sits at positive +x and superior +z.
    assert first["snapped_target_ras"][0] > 7.0
    assert first["snapped_target_ras"][2] > 42.0
    assert first["entry_ras"][2] < 10.0
    assert first["frames"][-1]["tip_ras"][2] > first["frames"][0]["tip_ras"][2]
    # Real Newton/Warp contact dynamics produce non-zero bend and wall telemetry.
    assert first["outcome"]["tightest_bend_mm"] is not None
    assert first["hotspots"]["tightest_bend"] is not None

    # Second call with auto_caudal entry must hit the cached VascularTree.
    params2 = {
        "target_ras": [-10.0, 0.0, 46.0],
        "entry_ras": None,
        "wire": "auto",
        "guide_radius_mm": None,
        "max_steps": 30,
    }
    job2 = _job_for(params2)
    second = run_nav_replay(
        vessel,
        affine,
        target_ras=params2["target_ras"],
        entry_ras=None,
        wire="auto",
        guide_radius_mm=None,
        max_steps=30,
        mask_sha256="c" * 64,
        cache_path=cache_path,
    )
    second["job_sha256"] = hashlib.sha256(encoded(job2).encode()).hexdigest()
    validate_nav_replay_result(second, job2)
    assert second["tree_cache_hit"] is True
    assert second["entry_source"] == "auto_caudal"
    assert second["guide_mode"] == "auto"
    assert second["guide_radius_mm"] == 2.5
    assert second["snapped_target_ras"][0] < -6.0


def test_run_nav_replay_rejects_nan_and_malformed_anchors():
    vessel, affine = _synthetic_branching_vessel()
    with pytest.raises(ValueError, match="target_ras"):
        run_nav_replay(vessel, affine, target_ras=[float("nan"), 0.0, 40.0])
    with pytest.raises(ValueError, match="entry_ras"):
        run_nav_replay(
            vessel,
            affine,
            target_ras=[11.5, 0.0, 50.0],
            entry_ras=[0.0, float("inf"), 5.0],
        )
