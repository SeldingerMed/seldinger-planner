"""End-to-end subprocess and security-guard tests for planner.lumen_replay_worker."""

import hashlib
import json
import os
import subprocess
import sys

import pytest

if os.environ.get("SELDINGER_RUN_LUMEN_SOLVER_TESTS") != "1":
    pytest.skip("Requires isolated Lumen solver runtime", allow_module_level=True)

import nibabel as nib
import numpy as np

from planner.lumen_replay_contract import (
    LUMEN_REPLAY_ALGORITHM_VERSION,
    validate_nav_replay_result,
)
from planner.lumen_replay_worker import compute_lumen_replay_job, run_local_lumen_replay


def _make_installed_replay_job(tmp_path, monkeypatch):
    from planner import image_source
    from planner.segmentation_worker import _source_bundle

    root = tmp_path / "installed" / "synthetic-replay-source"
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
        "kind": "lumen-nav-replay",
        "case_id": "case-replay-1",
        "image_sha256": src_sha,
        "artifact_version": "1",
        "reference_revision": revision,
        "source_id": root.name,
        "dependencies": {
            "case_id": "case-replay-1",
            "image_sha256": src_sha,
            "artifact_version": "1",
            "source_revision": revision,
            "algorithm_version": LUMEN_REPLAY_ALGORITHM_VERSION,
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
            "max_steps": 30,
        },
    }
    return job, blob_dir, mask_sha


def test_compute_lumen_replay_job_validates_and_shares_phase1_cache(tmp_path, monkeypatch):
    from planner.lumen_contract import LUMEN_ALGORITHM_VERSION
    from planner.lumen_worker import compute_lumen_job

    job, blob_dir, mask_sha = _make_installed_replay_job(tmp_path, monkeypatch)

    # First run Phase 1 access-routes to populate the shared lumen-cache entry.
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
    assert (blob_dir / "lumen-cache" / f"{mask_sha}.json.gz").is_file()

    # Phase 2 replay must immediately hit the cached VascularTree from Phase 1.
    replay_res = compute_lumen_replay_job(job, blob_dir=blob_dir)
    validate_nav_replay_result(replay_res, job)
    assert replay_res["tree_cache_hit"] is True


def test_compute_lumen_replay_job_rejects_tampered_mask_and_symlink(tmp_path, monkeypatch):
    job, blob_dir, mask_sha = _make_installed_replay_job(tmp_path, monkeypatch)
    mask_file = blob_dir / "blobs" / f"{mask_sha}.nii.gz"
    backup = tmp_path / "real-mask.nii.gz"
    mask_file.rename(backup)
    mask_file.symlink_to(backup)
    with pytest.raises(ValueError, match="nonsymlink"):
        compute_lumen_replay_job(job, blob_dir=blob_dir)

    mask_file.unlink()
    mask_file.write_bytes(b"corrupted-bytes")
    with pytest.raises(ValueError, match="hash"):
        compute_lumen_replay_job(job, blob_dir=blob_dir)


def test_run_local_lumen_replay_missing_runtime_fails_closed(tmp_path, monkeypatch):
    from planner import lumen_replay_worker

    monkeypatch.setattr(lumen_replay_worker, "LUMEN_SOLVER_PYTHON", tmp_path / "missing-python")
    with pytest.raises(RuntimeError, match="not installed"):
        run_local_lumen_replay({"kind": "lumen-nav-replay"}, blob_dir=tmp_path)


def test_lumen_replay_worker_subprocess_rejects_bad_envelope_cleanly():
    proc = subprocess.run(
        [sys.executable, "-m", "planner.lumen_replay_worker"],
        input=b'{"unexpected": 1}',
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 1
    assert proc.stdout == b""
    assert b"failed" in proc.stderr.lower()


def test_lumen_replay_worker_subprocess_emits_clean_json_without_warp_banner(tmp_path, monkeypatch):
    from planner.lumen_contract import encoded

    job, blob_dir, _mask_sha = _make_installed_replay_job(tmp_path, monkeypatch)
    installed_root = tmp_path / "installed"
    payload = encoded({"job": job, "blob_dir": str(blob_dir)}).encode("utf-8")
    driver = (
        "import pathlib, planner.image_source as s; "
        f"s.INSTALLED_SOURCES_ROOT = pathlib.Path({str(installed_root)!r}); "
        "from planner.lumen_replay_worker import main; "
        "raise SystemExit(main())"
    )
    proc = subprocess.run(
        [sys.executable, "-c", driver],
        input=payload,
        capture_output=True,
        check=False,
        timeout=90,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    parsed = json.loads(proc.stdout.decode("utf-8"))
    validate_nav_replay_result(parsed, job)
    assert parsed["outcome"]["steps"] > 0
