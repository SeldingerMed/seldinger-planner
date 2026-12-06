"""Physics engine and C-arm RAS/LPS parity tests for planner.lumen_session."""

import base64
import hashlib
import os

import pytest

if os.environ.get("SELDINGER_RUN_LUMEN_SOLVER_TESTS") != "1":
    pytest.skip("Requires isolated Lumen solver runtime", allow_module_level=True)

import numpy as np

from planner.carm_geometry import view_frame
from planner.lumen_contract import encoded, ras_to_lps
from planner.lumen_session import InteractiveNavSession
from planner.lumen_session_contract import (
    LUMEN_SESSION_ALGORITHM_VERSION,
    validate_session_snapshot,
)


def _synthetic_bifurcation_mask():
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
    vessel |= ((gx**2 + gy**2 <= 3.0**2) & (gz >= 3) & (gz <= 28)).astype(np.uint8)
    t1 = np.clip((gz - 28.0) / 26.0, 0.0, 1.0)
    vessel |= (((gx - 13.0 * t1) ** 2 + gy**2 <= 2.2**2) & (gz >= 28) & (gz <= 54)).astype(np.uint8)
    t2 = np.clip((gz - 28.0) / 22.0, 0.0, 1.0)
    vessel |= (((gx + 12.0 * t2) ** 2 + gy**2 <= 2.0**2) & (gz >= 28) & (gz <= 50)).astype(np.uint8)
    return vessel, affine


def _job_for_params(**params):
    return {
        "kind": "lumen-nav-session",
        "case_id": "case-unit-1",
        "image_sha256": "a" * 64,
        "artifact_version": "1",
        "reference_revision": "rev-1",
        "source_id": "src-1",
        "dependencies": {
            "case_id": "case-unit-1",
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
        "parameters": params,
    }


def test_carm_view_axes_match_lumen_render_under_ras_to_lps():
    """Verify exact sign parity between Planner RAS view_frame and Lumen LPS render.View."""
    from lumen.agent import render

    for lao in (-90.0, -45.0, -15.0, 0.0, 30.0, 60.0, 90.0):
        for cra in (-45.0, -20.0, 0.0, 15.0, 45.0):
            u_ras, v_ras, d_ras = view_frame(lao, cra)
            u_lps_expected = np.asarray(ras_to_lps(u_ras), dtype=float)
            v_lps_expected = np.asarray(ras_to_lps(v_ras), dtype=float)
            d_lps_expected = np.asarray(ras_to_lps(d_ras), dtype=float)

            d_lumen = render.view_direction(lao, cra)
            right_lumen, up_lumen = render._image_axes(d_lumen)
            assert np.allclose(d_lumen, d_lps_expected, atol=1e-6)
            assert np.allclose(right_lumen, u_lps_expected, atol=1e-6)
            assert np.allclose(up_lumen, v_lps_expected, atol=1e-6)


def test_interactive_session_move_view_and_false_claim_lifecycle():
    vessel, affine = _synthetic_bifurcation_mask()
    params = {
        "target_ras": [11.5, 0.0, 50.0],
        "entry_ras": [0.0, 0.0, 5.0],
        "wire": "micro",
        "guide_radius_mm": None,
        "max_steps": 80,
        "initial_lao_deg": 0.0,
        "initial_cra_deg": 0.0,
    }
    job = _job_for_params(**params)
    job_sha = hashlib.sha256(encoded(job).encode()).hexdigest()

    sess = InteractiveNavSession(
        vessel,
        affine,
        job_sha256=job_sha,
        **params,
    )
    snap0 = sess.snapshot()
    validate_session_snapshot(snap0, job)
    assert snap0["done"] is False
    assert snap0["step"] == 0
    assert snap0["command_count"] == 0
    assert snap0["view"]["angle_label"] == "LAO/RAO 0.0 / CRA/CAU 0.0"
    png0 = base64.b64decode(snap0["fluoro_png_base64"])
    assert png0.startswith(b"\x89PNG\r\n\x1a\n")

    # No-op move consumes zero steps/commands and reuses the cached PNG frame.
    snap_noop = sess.move(0.0, 0.0)
    validate_session_snapshot(snap_noop, job)
    assert snap_noop["step"] == 0
    assert snap_noop["command_count"] == 0
    assert snap_noop["fluoro_png_base64"] == snap0["fluoro_png_base64"]

    # Small push + rotate advances simulation steps without reaching the target yet.
    snap1 = sess.move(1.0, 30.0)
    validate_session_snapshot(snap1, job)
    assert snap1["done"] is False
    assert snap1["step"] > 0
    assert snap1["command_count"] == 1
    assert snap1["hub_deg"] != 0.0
    assert snap1["tip_ras"] != snap0["tip_ras"]

    # Swinging the C-arm costs zero simulation steps and updates the road-map view.
    step_before_view = snap1["step"]
    snap2 = sess.set_view(30.0, 15.0, 60.0)
    validate_session_snapshot(snap2, job)
    assert snap2["step"] == step_before_view
    assert snap2["view"]["lao_deg"] == 30.0
    assert snap2["view"]["cra_deg"] == 15.0
    assert snap2["view"]["field_mm"] == 60.0
    assert snap2["view"]["angle_label"] == "LAO 30.0 / CRA 15.0"
    assert snap2["fluoro_png_base64"] != snap1["fluoro_png_base64"]

    # Claiming reached before the tip arrives is judged by the simulator as a false claim.
    snap3 = sess.finish(True)
    validate_session_snapshot(snap3, job)
    assert snap3["done"] is True
    assert snap3["claimed_reached"] is True
    assert snap3["reached"] is False
    assert snap3["false_claim"] is True

    # Subsequent moves after finish are no-ops and preserve terminal state.
    snap4 = sess.move(2.0, 0.0)
    validate_session_snapshot(snap4, job)
    assert snap4["step"] == snap3["step"]
    assert snap4["done"] is True


def test_interactive_session_auto_caudal_and_validation_guards():
    vessel, affine = _synthetic_bifurcation_mask()
    params = {
        "target_ras": [11.5, 0.0, 50.0],
        "entry_ras": None,
        "wire": "auto",
        "guide_radius_mm": 2.5,
        "max_steps": 60,
        "initial_lao_deg": -20.0,
        "initial_cra_deg": 10.0,
    }
    job = _job_for_params(**params)
    job_sha = hashlib.sha256(encoded(job).encode()).hexdigest()

    sess = InteractiveNavSession(vessel, affine, job_sha256=job_sha, **params)
    snap = sess.snapshot()
    validate_session_snapshot(snap, job)
    assert snap["entry_source"] == "auto_caudal"
    assert snap["guide_mode"] == "explicit_mm"
    assert snap["guide_radius_mm"] == 2.5
    assert snap["view"]["angle_label"] == "RAO 20.0 / CRA 10.0"

    with pytest.raises(ValueError, match="advance_mm"):
        sess.move(999.0, 0.0)
    with pytest.raises(ValueError, match="lao_deg"):
        sess.set_view(120.0, 0.0)
    with pytest.raises(ValueError, match="boolean"):
        sess.finish("yes")  # type: ignore[arg-type]
