"""Pure contract and size-bound tests for planner.lumen_session_contract."""

import base64
import copy
import hashlib
import struct
import zlib

import pytest

from planner.carm_geometry import angle_label
from planner.lumen_contract import LUMEN_SOURCE_COMMIT, MAX_ROUTE_POINTS, encoded
from planner.lumen_replay_contract import (
    MAX_WIRE_NODES,
    NEWTON_SOURCE_COMMIT,
    PHYSICS_DISCLOSURE,
    WARP_VERSION,
)
from planner.lumen_session_contract import (
    LUMEN_SESSION_ALGORITHM_VERSION,
    LUMEN_SESSION_METHOD,
    MAX_SESSION_RESPONSE_BYTES,
    validate_session_snapshot,
)


def _tiny_png_b64(width: int = 8, height: int = 8) -> str:
    raw = b"".join(b"\x00" + bytes([128] * width) for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode("ascii")


def _sample_job(
    *,
    entry_ras=None,
    guide_radius_mm=None,
    wire="auto",
    max_steps=120,
    initial_lao_deg=0.0,
    initial_cra_deg=0.0,
):
    return {
        "kind": "lumen-nav-session",
        "case_id": "case-session-1",
        "image_sha256": "a" * 64,
        "artifact_version": "1",
        "reference_revision": "rev-1",
        "source_id": "src-1",
        "dependencies": {
            "case_id": "case-session-1",
            "image_sha256": "a" * 64,
            "artifact_version": "1",
            "source_revision": "rev-1",
            "algorithm_version": LUMEN_SESSION_ALGORITHM_VERSION,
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
            "initial_lao_deg": initial_lao_deg,
            "initial_cra_deg": initial_cra_deg,
        },
    }


def _sample_snapshot(job, *, done=False, reached=False, diverged=False, claimed=None):
    nodes = [[0.5, 0.0, float(k * 2 + 2)] for k in range(8)]
    lao = float(job["parameters"].get("initial_lao_deg", 0.0))
    cra = float(job["parameters"].get("initial_cra_deg", 0.0))
    return {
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
        "grid_shape": [44, 40, 60],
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
        "max_steps": job["parameters"]["max_steps"],
        "route_length_mm": 40.75,
        "route_polyline_ras": [[0.0, 0.0, 0.0], [5.0, 0.0, 20.0], [10.0, 0.0, 39.5]],
        "done": done,
        "reached": reached,
        "diverged": diverged,
        "ended_by": ("diverged" if diverged else "claimed" if claimed is True else "gave up")
        if done
        else None,
        "claimed_reached": claimed if done else None,
        "false_claim": bool(claimed) and not reached if done else False,
        "step": 4,
        "command_count": 2,
        "wire_fed_mm": 6.2,
        "left_mm": 24.5,
        "progress": 1.0 if reached else 0.28,
        "overlap_mm": 0.04,
        "max_overlap_mm": 0.08,
        "wall_n": 0.032,
        "peak_wall_force_n": 0.055,
        "bend_r_mm": 6.5,
        "tightest_bend_mm": 4.8,
        "hub_deg": 30.0,
        "tip_deg": 24.5,
        "torque_lag_deg": 5.5,
        "max_torque_lag_deg": 7.0,
        "off_route": False,
        "nodes_ras": nodes,
        "tip_ras": list(nodes[-1]),
        "view": {
            "lao_deg": lao,
            "cra_deg": cra,
            "field_mm": 90.0,
            "angle_label": angle_label(lao, cra),
        },
        "fluoro_png_base64": None if diverged else _tiny_png_b64(),
        "last_message": "Moved +4.0 mm, turned +30 deg.",
        "physics_disclosure": list(PHYSICS_DISCLOSURE),
    }


def test_validate_session_snapshot_accepts_active_finished_and_diverged():
    job = _sample_job(entry_ras=[0.0, 0.0, 0.0], guide_radius_mm=2.5, wire="micro")
    active = _sample_snapshot(job)
    assert validate_session_snapshot(active, job) is active

    false_claim = _sample_snapshot(job, done=True, reached=False, claimed=True)
    assert validate_session_snapshot(false_claim, job) is false_claim

    diverged = _sample_snapshot(job, done=True, reached=False, diverged=True, claimed=None)
    assert validate_session_snapshot(diverged, job) is diverged


def test_validate_session_snapshot_rejects_tampered_fields():
    job = _sample_job(entry_ras=[0.0, 0.0, 0.0], wire="micro", guide_radius_mm=2.5)
    base = _sample_snapshot(job)
    validate_session_snapshot(base, job)

    # Non-PNG base64 payload
    bad = copy.deepcopy(base)
    bad["fluoro_png_base64"] = base64.b64encode(b"not-a-png-header-at-all").decode("ascii")
    with pytest.raises(ValueError, match="PNG"):
        validate_session_snapshot(bad, job)

    # Missing PNG when not diverged
    bad = copy.deepcopy(base)
    bad["fluoro_png_base64"] = None
    with pytest.raises(ValueError, match="Missing fluoroscopy PNG"):
        validate_session_snapshot(bad, job)

    # Clinical validation flag tampered
    bad = copy.deepcopy(base)
    bad["clinical_validation"] = True
    with pytest.raises(ValueError, match="provenance"):
        validate_session_snapshot(bad, job)

    # Angle label mismatch
    bad = copy.deepcopy(base)
    bad["view"]["angle_label"] = "LAO 90.0 / CRA 0.0"
    with pytest.raises(ValueError, match="angle_label"):
        validate_session_snapshot(bad, job)

    # Active session carrying reached=True
    bad = copy.deepcopy(base)
    bad["reached"] = True
    with pytest.raises(ValueError, match="Active session"):
        validate_session_snapshot(bad, job)

    # Completed session false_claim contradiction
    bad = _sample_snapshot(job, done=True, reached=False, claimed=True)
    bad["false_claim"] = False
    with pytest.raises(ValueError, match="false_claim"):
        validate_session_snapshot(bad, job)

    # Peak wall force below current wall force
    bad = copy.deepcopy(base)
    bad["peak_wall_force_n"] = 0.001
    with pytest.raises(ValueError, match="telemetry"):
        validate_session_snapshot(bad, job)

    # Torque lag disagrees with hub/tip
    bad = copy.deepcopy(base)
    bad["torque_lag_deg"] = 45.0
    with pytest.raises(ValueError, match="torque lag"):
        validate_session_snapshot(bad, job)

    # Tip differs from final wire node
    bad = copy.deepcopy(base)
    bad["tip_ras"] = [99.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="tip_ras"):
        validate_session_snapshot(bad, job)

    # Extra key rejected
    bad = copy.deepcopy(base)
    bad["unexpected_extra"] = 1
    with pytest.raises(ValueError, match="fields"):
        validate_session_snapshot(bad, job)


def test_worst_case_session_snapshot_fits_byte_bound():
    route_poly = [
        [round(-120.1234 + i * 0.9, 4), round(-100.4321 + i * 0.5, 4), round(10.0 + i * 1.1, 4)]
        for i in range(MAX_ROUTE_POINTS)
    ]
    target_pt = [round(route_poly[-1][0] + 0.5, 4), route_poly[-1][1], route_poly[-1][2]]
    job = _sample_job(max_steps=400)
    job["parameters"]["target_ras"] = target_pt
    nodes = [
        [round(-100.0 + 0.2 * i, 4), round(-50.0 + 0.1 * i, 4), round(20.0 + 0.3 * i, 4)]
        for i in range(MAX_WIRE_NODES)
    ]
    snap = _sample_snapshot(job)
    snap["target_ras"] = list(target_pt)
    snap["snapped_target_ras"] = list(route_poly[-1])
    snap["entry_ras"] = list(route_poly[0])
    snap["wire_start_ras"] = list(route_poly[0])
    snap["route_polyline_ras"] = route_poly
    snap["wire_nodes"] = MAX_WIRE_NODES
    snap["nodes_ras"] = nodes
    snap["tip_ras"] = list(nodes[-1])
    snap["fluoro_png_base64"] = _tiny_png_b64(320, 320)
    assert len(encoded(snap).encode()) < MAX_SESSION_RESPONSE_BYTES
    validate_session_snapshot(snap, job)
