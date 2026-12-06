"""End-to-end persistent NDJSON subprocess tests for planner.lumen_session_worker."""

import hashlib
import json
import os
import stat
import subprocess
import sys

import pytest

if os.environ.get("SELDINGER_RUN_LUMEN_SOLVER_TESTS") != "1":
    pytest.skip("Requires isolated Lumen solver runtime", allow_module_level=True)

import nibabel as nib
import numpy as np

from planner.lumen_session_contract import (
    LUMEN_SESSION_ALGORITHM_VERSION,
    validate_session_snapshot,
)
from planner.lumen_session_worker import (
    LocalLumenSessionClient,
    SessionWorkerError,
    _start_session_from_job,
)


def _make_installed_session_job(tmp_path, monkeypatch):
    from planner import image_source
    from planner.segmentation_worker import _source_bundle

    root = tmp_path / "installed" / "synthetic-session-source"
    root.mkdir(parents=True)
    monkeypatch.setattr(image_source, "INSTALLED_SOURCES_ROOT", root.parent)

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

    def save_nifti(array, path):
        obj = nib.Nifti1Image(array, affine)
        obj.header.set_xyzt_units("mm", "sec")
        nib.save(obj, path)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    src_path = root / "context-cta.nii.gz"
    src_sha = save_nifti(np.zeros(shape, dtype=np.int16), src_path)
    manifest = {
        "clinical_validation": False,
        "source_provenance": {"scope": "synthetic"},
        "image": {
            "filename": src_path.name,
            "sha256": src_sha,
            "bytes": src_path.stat().st_size,
            "shape_xyz": list(shape),
            "dtype": "int16",
            "spatial_units": "mm",
            "affine_ras": affine.tolist(),
        },
    }
    (root / "manifest.json").write_text(json.dumps(manifest))
    _, revision, _, _ = _source_bundle({"source_id": root.name})

    blob_dir = tmp_path / "results"
    blobs = blob_dir / "blobs"
    blobs.mkdir(parents=True)
    tmp_mask = tmp_path / "vessel.nii.gz"
    mask_sha = save_nifti(vessel, tmp_mask)
    tmp_mask.rename(blobs / f"{mask_sha}.nii.gz")

    job = {
        "kind": "lumen-nav-session",
        "case_id": "case-session-1",
        "image_sha256": src_sha,
        "artifact_version": "1",
        "reference_revision": revision,
        "source_id": root.name,
        "dependencies": {
            "case_id": "case-session-1",
            "image_sha256": src_sha,
            "artifact_version": "1",
            "source_revision": revision,
            "algorithm_version": LUMEN_SESSION_ALGORITHM_VERSION,
            "masks": {
                "vessel": {
                    "candidate_id": "cand-vessel-1",
                    "mask_sha256": mask_sha,
                    "segmentation_revision": 1,
                }
            },
        },
        "parameters": {
            "target_ras": [11.5, 0.0, 50.0],
            "entry_ras": [0.0, 0.0, 5.0],
            "wire": "micro",
            "guide_radius_mm": None,
            "max_steps": 80,
            "initial_lao_deg": 0.0,
            "initial_cra_deg": 0.0,
        },
    }
    return job, blob_dir, mask_sha


def _make_worker_shim(tmp_path, installed_root):
    shim = tmp_path / "session-worker-shim.py"
    shim.write_text(
        f"#!{sys.executable}\n"
        "import os, pathlib, sys\n"
        "sys.path.insert(0, os.getcwd())\n"
        "import planner.image_source as image_source\n"
        f"image_source.INSTALLED_SOURCES_ROOT = pathlib.Path({str(installed_root)!r})\n"
        "from planner.lumen_session_worker import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


def test_session_worker_shares_phase1_cache_and_rejects_tampered_mask(tmp_path, monkeypatch):
    from planner.lumen_contract import LUMEN_ALGORITHM_VERSION
    from planner.lumen_worker import compute_lumen_job

    job, blob_dir, mask_sha = _make_installed_session_job(tmp_path, monkeypatch)

    phase1_job = {
        **job,
        "kind": "lumen-access-routes",
        "dependencies": {
            **job["dependencies"],
            "algorithm_version": LUMEN_ALGORITHM_VERSION,
        },
        "parameters": {
            "target_ras": [11.5, 0.0, 50.0],
            "entry_ras": [0.0, 0.0, 5.0],
            "guide_radius_mm": None,
            "max_routes": 2,
        },
    }
    phase1_res = compute_lumen_job(phase1_job, blob_dir=blob_dir)
    assert phase1_res["tree_summary"]["cache_hit"] is False

    sess = _start_session_from_job(job, blob_dir=blob_dir)
    snap = sess.snapshot()
    validate_session_snapshot(snap, job)
    assert snap["tree_cache_hit"] is True

    # Symlinked mask is rejected fail-closed.
    mask_file = blob_dir / "blobs" / f"{mask_sha}.nii.gz"
    backup = tmp_path / "real-mask.nii.gz"
    mask_file.rename(backup)
    mask_file.symlink_to(backup)
    with pytest.raises(ValueError, match="nonsymlink"):
        _start_session_from_job(job, blob_dir=blob_dir)

    # Corrupted hash is rejected fail-closed.
    mask_file.unlink()
    mask_file.write_bytes(b"corrupted-bytes")
    with pytest.raises(ValueError, match="hash"):
        _start_session_from_job(job, blob_dir=blob_dir)


def test_local_session_client_missing_runtime_fails_closed(tmp_path):
    client = LocalLumenSessionClient(python_path=tmp_path / "missing-python")
    with pytest.raises(SessionWorkerError, match="not installed"):
        client.start({"kind": "lumen-nav-session"}, blob_dir=tmp_path)
    assert client.alive is False


def test_local_session_client_end_to_end_persistent_subprocess(tmp_path, monkeypatch):
    job, blob_dir, _mask_sha = _make_installed_session_job(tmp_path, monkeypatch)
    shim = _make_worker_shim(tmp_path, tmp_path / "installed")
    client = LocalLumenSessionClient(python_path=shim)
    try:
        snap0 = client.start(job, blob_dir=blob_dir)
        validate_session_snapshot(snap0, job)
        assert client.alive is True
        assert snap0["step"] == 0

        snap1 = client.move(advance_mm=1.0, rotate_deg=30.0)
        validate_session_snapshot(snap1, job)
        assert snap1["done"] is False
        assert snap1["step"] > 0
        assert snap1["command_count"] == 1

        # Invalid move command returns ValueError without tearing down the live worker.
        with pytest.raises(ValueError, match="Invalid interactive navigation command"):
            client.move(advance_mm=999.0, rotate_deg=0.0)
        assert client.alive is True

        snap2 = client.set_view(lao_deg=30.0, cra_deg=15.0, field_mm=70.0)
        validate_session_snapshot(snap2, job)
        assert snap2["view"]["angle_label"] == "LAO 30.0 / CRA 15.0"
        assert snap2["step"] == snap1["step"]

        snap3 = client.finish(reached=False)
        validate_session_snapshot(snap3, job)
        assert snap3["done"] is True
        assert snap3["claimed_reached"] is False
        assert snap3["false_claim"] is False
    finally:
        client.close()
    assert client.alive is False


def test_session_worker_subprocess_rejects_bad_envelope_cleanly():
    proc = subprocess.run(
        [sys.executable, "-m", "planner.lumen_session_worker"],
        input=b'{"op": "move", "advance_mm": 2.0, "rotate_deg": 0.0}\n',
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 1
    parsed = json.loads(proc.stdout.decode("utf-8"))
    assert parsed["ok"] is False
    assert parsed["code"] == "invalid_request"
