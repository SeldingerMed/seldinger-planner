"""Isolated Lumen worker subprocess boundary. No imaging or Lumen imports in API."""

import hashlib
import json
import math
import re
from pathlib import Path

from planner.lumen_contract import (
    LUMEN_ALGORITHM_VERSION,
    MAX_LUMEN_INPUT_BYTES,
    MAX_LUMEN_OUTPUT_BYTES,
    encoded,
)

ROOT = Path(__file__).resolve().parents[1]
LUMEN_PYTHON = ROOT / ".runtime/lumen-runtime/bin/python"
DEADLINE_SECONDS = 120


def _load_vessel_mask(
    job,
    *,
    blob_dir: Path,
    expected_algorithm_version: str = LUMEN_ALGORITHM_VERSION,
):
    from typing import Any, cast

    import numpy as np

    from planner.image_source import _validate_installed_nifti
    from planner.native_inputs import decode_bytes, verified_bytes
    from planner.segmentation_worker import _source_bundle

    deps = job["dependencies"]
    if (
        deps.get("algorithm_version") != expected_algorithm_version
        or any(deps.get(k) != job.get(k) for k in ("case_id", "image_sha256", "artifact_version"))
        or deps.get("source_revision") != job.get("reference_revision")
    ):
        raise ValueError("Lumen job dependency identity mismatch")
    masks = deps.get("masks")
    if not isinstance(masks, dict) or set(masks) != {"vessel"}:
        raise ValueError("Lumen access-routes job requires an accepted vessel mask")
    digest = masks["vessel"].get("mask_sha256")
    if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
        raise ValueError("Invalid vessel mask hash")

    data, revision, source_path, units = _source_bundle(job)
    if (
        units != "mm"
        or revision != job["reference_revision"]
        or data["image"]["sha256"] != job["image_sha256"]
    ):
        raise ValueError("Native source identity or units mismatch")
    source_bytes = verified_bytes(source_path, job["image_sha256"])
    _validate_installed_nifti(source_bytes, data["image"])
    source = decode_bytes(source_bytes)
    affine = np.asarray(source.affine, dtype=float)
    if (
        source.header.get_xyzt_units()[0] != "mm"
        or affine.shape != (4, 4)
        or not np.isfinite(affine).all()
        or not np.array_equal(affine[3], [0, 0, 0, 1])
        or not math.isfinite(float(np.linalg.det(affine)))
        or abs(float(np.linalg.det(affine))) < 1e-12
    ):
        raise ValueError("Invalid native source calibration")

    mask_path = Path(blob_dir) / "blobs" / f"{digest}.nii.gz"
    mask = decode_bytes(verified_bytes(mask_path, digest))
    if (
        mask.shape != source.shape
        or not np.array_equal(cast(np.ndarray, mask.affine), affine)
        or mask.header.get_xyzt_units() != source.header.get_xyzt_units()
        or mask.get_data_dtype() != np.uint8
        or cast(Any, mask.dataobj).slope != 1
        or cast(Any, mask.dataobj).inter != 0
    ):
        raise ValueError("Vessel mask calibration or scalar type mismatch")
    array = np.asanyarray(mask.dataobj)
    if not np.isin(array, [0, 1]).all():
        raise ValueError("Vessel mask is not binary")
    return array.copy(), affine.copy(), digest


def compute_lumen_job(job, *, blob_dir):
    if job.get("kind") != "lumen-access-routes":
        raise ValueError("Unknown Lumen worker job kind")
    from planner.lumen_routes import rank_access_routes

    blob_root = Path(blob_dir)
    vessel_mask, affine_ras, mask_sha256 = _load_vessel_mask(job, blob_dir=blob_root)
    params = job["parameters"]
    cache_path = blob_root / "lumen-cache" / f"{mask_sha256}.json.gz"
    result = rank_access_routes(
        vessel_mask,
        affine_ras,
        target_ras=params["target_ras"],
        entry_ras=params.get("entry_ras"),
        guide_radius_mm=params.get("guide_radius_mm"),
        max_routes=params["max_routes"],
        spatial_units="mm",
        mask_sha256=mask_sha256,
        cache_path=cache_path,
    )
    result["job_sha256"] = hashlib.sha256(encoded(job).encode()).hexdigest()
    encoded(result)
    return result


def _worker_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    import os

    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "TEMP")
        if key in os.environ
    }
    env["PYTHONPATH"] = str(ROOT)
    for key in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        env[key] = "1"
    if extra_env:
        env.update(extra_env)
    return env


def _capture_worker_process(
    cmd: list[str],
    payload: bytes,
    env: dict[str, str],
    *,
    deadline_seconds: int,
    max_output_bytes: int,
    worker_label: str,
):
    """POSIX bounded pipes: service input and both output streams concurrently."""
    import os
    import selectors
    import signal
    import subprocess
    import time

    deadline = time.monotonic() + deadline_seconds
    selector = selectors.DefaultSelector()
    try:
        process = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=ROOT,
            env=env,
            shell=False,
            start_new_session=True,
        )
    except BaseException:
        selector.close()
        raise
    completed = False
    stdout = bytearray()
    counts = {"stdout": 0, "stderr": 0}
    offset = 0
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    streams = (process.stdin, process.stdout, process.stderr)

    def close_stream(stream):
        selector.unregister(stream)
        stream.close()

    try:
        for name, stream in zip(("stdin", "stdout", "stderr"), streams, strict=True):
            os.set_blocking(stream.fileno(), False)
            selector.register(
                stream,
                selectors.EVENT_WRITE if name == "stdin" else selectors.EVENT_READ,
                (name, stream),
            )
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"{worker_label} exceeded its deadline")
            for key, _events in selector.select(remaining):
                name, stream = key.data
                if name == "stdin":
                    try:
                        offset += os.write(stream.fileno(), memoryview(payload)[offset:])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        close_stream(stream)
                        continue
                    if offset == len(payload):
                        close_stream(stream)
                else:
                    try:
                        chunk = os.read(
                            stream.fileno(),
                            min(8192, max_output_bytes + 1 - counts[name]),
                        )
                    except BlockingIOError:
                        continue
                    if not chunk:
                        close_stream(stream)
                        continue
                    counts[name] += len(chunk)
                    if counts[name] > max_output_bytes:
                        raise RuntimeError(f"{worker_label} exceeded its output bound")
                    if name == "stdout":
                        stdout.extend(chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"{worker_label} exceeded its deadline")
        code = process.wait(timeout=remaining)
        completed = True
        return code, bytes(stdout)
    finally:
        selector.close()
        try:
            if not completed:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            for stream in streams:
                stream.close()


def _run_bounded_worker(
    *,
    python_path: Path,
    module_name: str,
    job,
    blob_dir,
    max_input_bytes: int,
    max_output_bytes: int,
    deadline_seconds: int,
    runtime_label: str,
    worker_label: str,
    extra_env: dict[str, str] | None = None,
):
    import subprocess

    if not python_path.is_file():
        raise RuntimeError(f"{runtime_label} is not installed")
    payload = encoded({"job": job, "blob_dir": str(Path(blob_dir).absolute())})
    if len(payload.encode()) > max_input_bytes:
        raise ValueError(f"{worker_label} job exceeds its input bound")
    env = _worker_env(extra_env)
    try:
        returncode, stdout = _capture_worker_process(
            [str(python_path), "-m", module_name],
            payload.encode(),
            env,
            deadline_seconds=deadline_seconds,
            max_output_bytes=max_output_bytes,
            worker_label=worker_label,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(f"{worker_label} failed or exceeded its deadline") from None
    if returncode != 0:
        raise RuntimeError(f"{worker_label} failed")
    try:
        result = json.loads(stdout)
        if not isinstance(result, dict):
            raise TypeError(f"Invalid {worker_label} response")
        encoded(result)
    except (ValueError, TypeError):
        raise RuntimeError(f"{worker_label} returned invalid evidence") from None
    return result


def run_local_lumen(job, *, blob_dir):
    return _run_bounded_worker(
        python_path=LUMEN_PYTHON,
        module_name="planner.lumen_worker",
        job=job,
        blob_dir=blob_dir,
        max_input_bytes=MAX_LUMEN_INPUT_BYTES,
        max_output_bytes=MAX_LUMEN_OUTPUT_BYTES,
        deadline_seconds=DEADLINE_SECONDS,
        runtime_label="Isolated Lumen runtime",
        worker_label="Lumen worker",
    )


def main():
    import sys

    from nibabel.filebasedimages import ImageFileError
    from nibabel.spatialimages import HeaderDataError, HeaderTypeError

    try:
        raw = sys.stdin.buffer.read(MAX_LUMEN_INPUT_BYTES + 1)
        if not 0 < len(raw) <= MAX_LUMEN_INPUT_BYTES:
            raise ValueError("Lumen input exceeds its bound")
        request = json.loads(raw.decode("utf-8"))
        if not isinstance(request, dict) or set(request) != {"job", "blob_dir"}:
            raise ValueError("Invalid Lumen worker request envelope")
        result = compute_lumen_job(request["job"], blob_dir=request["blob_dir"])
        output = encoded(result).encode("utf-8")
        if len(output) > MAX_LUMEN_OUTPUT_BYTES:
            raise ValueError("Lumen output exceeds its bound")
        sys.stdout.buffer.write(output)
        sys.stdout.buffer.flush()
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        RuntimeError,
        ImageFileError,
        HeaderDataError,
        HeaderTypeError,
    ):
        sys.stderr.write("Lumen access-route computation failed\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
