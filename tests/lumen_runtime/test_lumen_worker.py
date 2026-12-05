"""End-to-end subprocess and security-guard tests for planner.lumen_worker."""

import hashlib
import json
import os

import pytest

if os.environ.get("SELDINGER_RUN_LUMEN_TESTS") != "1":
    pytest.skip("Requires isolated Lumen runtime", allow_module_level=True)

import nibabel as nib
import numpy as np

from planner.lumen_contract import LUMEN_ALGORITHM_VERSION, validate_access_routes_result
from planner.lumen_worker import compute_lumen_job, run_local_lumen


def _make_installed_vessel_job(tmp_path, monkeypatch):
    from planner import image_source
    from planner.segmentation_worker import _source_bundle

    root = tmp_path / "installed" / "synthetic-lumen-source"
    root.mkdir(parents=True)
    monkeypatch.setattr(image_source, "INSTALLED_SOURCES_ROOT", root.parent)

    shape = (44, 40, 56)
    affine = np.array(
        [
            [1.0, 0.0, 0.0, -22.0],
            [0.0, 1.0, 0.0, -20.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=float,
    )
    vessel = np.zeros(shape, dtype=np.uint8)
    # Build a curved L-like / branching synthetic vessel in RAS space.
    gx, gy, gz = np.meshgrid(
        np.arange(shape[0]) - 22.0,
        np.arange(shape[1]) - 20.0,
        np.arange(shape[2]),
        indexing="ij",
    )
    # Vertical trunk: x=0, y=0, z in [4, 28], r=3.5
    vessel |= ((gx**2 + gy**2 <= 3.5**2) & (gz >= 4) & (gz <= 28)).astype(np.uint8)
    # Branch 1 toward +x: (0,0,28) -> (12,0,48), r=2.2
    t = np.clip((gz - 28.0) / 20.0, 0.0, 1.0)
    cx = 12.0 * t
    vessel |= (((gx - cx) ** 2 + gy**2 <= 2.2**2) & (gz >= 28) & (gz <= 48)).astype(np.uint8)
    # Branch 2 toward -x: (0,0,28) -> (-12,0,46), r=2.0
    t2 = np.clip((gz - 28.0) / 18.0, 0.0, 1.0)
    cx2 = -12.0 * t2
    vessel |= (((gx - cx2) ** 2 + gy**2 <= 2.0**2) & (gz >= 28) & (gz <= 46)).astype(np.uint8)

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
        "kind": "lumen-access-routes",
        "case_id": "case-lumen-1",
        "image_sha256": src_sha,
        "artifact_version": "1",
        "reference_revision": revision,
        "source_id": root.name,
        "dependencies": {
            "case_id": "case-lumen-1",
            "image_sha256": src_sha,
            "artifact_version": "1",
            "source_revision": revision,
            "algorithm_version": LUMEN_ALGORITHM_VERSION,
            "masks": {
                "vessel": {
                    "candidate_id": "cand-vessel-1",
                    "mask_sha256": mask_sha,
                    "segmentation_revision": 1,
                }
            },
        },
        "parameters": {
            "target_ras": [11.0, 0.0, 46.0],
            "entry_ras": [0.0, 0.0, 6.0],
            "guide_radius_mm": None,
            "max_routes": 2,
        },
    }
    return job, blob_dir, mask_sha


def test_compute_lumen_job_validates_and_caches(tmp_path, monkeypatch):
    job, blob_dir, _mask_sha = _make_installed_vessel_job(tmp_path, monkeypatch)
    first = compute_lumen_job(job, blob_dir=blob_dir)
    validate_access_routes_result(first, job)
    assert first["tree_summary"]["cache_hit"] is False
    assert first["routes"][0]["rank"] == 1

    second = compute_lumen_job(job, blob_dir=blob_dir)
    validate_access_routes_result(second, job)
    assert second["tree_summary"]["cache_hit"] is True


def test_compute_lumen_job_rejects_tampered_mask_and_symlink(tmp_path, monkeypatch):
    job, blob_dir, mask_sha = _make_installed_vessel_job(tmp_path, monkeypatch)
    mask_file = blob_dir / "blobs" / f"{mask_sha}.nii.gz"
    backup = tmp_path / "real-mask.nii.gz"
    mask_file.rename(backup)
    mask_file.symlink_to(backup)
    with pytest.raises(ValueError, match="nonsymlink"):
        compute_lumen_job(job, blob_dir=blob_dir)

    mask_file.unlink()
    mask_file.write_bytes(b"corrupted-bytes")
    with pytest.raises(ValueError, match="hash"):
        compute_lumen_job(job, blob_dir=blob_dir)


def test_run_local_lumen_missing_runtime_fails_closed(tmp_path, monkeypatch):
    from planner import lumen_worker

    monkeypatch.setattr(lumen_worker, "LUMEN_PYTHON", tmp_path / "missing-python")
    with pytest.raises(RuntimeError, match="not installed"):
        run_local_lumen({"kind": "lumen-access-routes"}, blob_dir=tmp_path)


def test_lumen_worker_subprocess_rejects_bad_envelope_cleanly():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "planner.lumen_worker"],
        input=b'{"unexpected": 1}',
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 1
    assert proc.stdout == b""
    assert b"failed" in proc.stderr.lower()
