"""Isolated Lumen Phase 2 solver worker subprocess boundary.

No imaging, Lumen, Warp, or Newton imports in the lightweight API process.
"""

import hashlib
import json
from pathlib import Path

from planner.lumen_contract import encoded
from planner.lumen_replay_contract import (
    LUMEN_REPLAY_ALGORITHM_VERSION,
    MAX_REPLAY_INPUT_BYTES,
    MAX_REPLAY_OUTPUT_BYTES,
)
from planner.lumen_worker import _load_vessel_mask, _run_bounded_worker

ROOT = Path(__file__).resolve().parents[1]
LUMEN_SOLVER_PYTHON = ROOT / ".runtime/lumen-solver-runtime/bin/python"
DEADLINE_SECONDS = 180


def compute_lumen_replay_job(job, *, blob_dir):
    if job.get("kind") != "lumen-nav-replay":
        raise ValueError("Unknown Lumen replay worker job kind")
    from planner.lumen_replay import run_nav_replay

    blob_root = Path(blob_dir)
    vessel_mask, affine_ras, mask_sha256 = _load_vessel_mask(
        job,
        blob_dir=blob_root,
        expected_algorithm_version=LUMEN_REPLAY_ALGORITHM_VERSION,
    )
    params = job["parameters"]
    cache_path = blob_root / "lumen-cache" / f"{mask_sha256}.json.gz"
    result = run_nav_replay(
        vessel_mask,
        affine_ras,
        target_ras=params["target_ras"],
        entry_ras=params.get("entry_ras"),
        wire=params["wire"],
        guide_radius_mm=params.get("guide_radius_mm"),
        max_steps=params["max_steps"],
        spatial_units="mm",
        mask_sha256=mask_sha256,
        cache_path=cache_path,
    )
    result["job_sha256"] = hashlib.sha256(encoded(job).encode()).hexdigest()
    encoded(result)
    return result


def _safe_warp_cache_dir() -> str | None:
    """Return a non-symlink directory for caching compiled Warp CPU kernels."""
    import os

    candidate = LUMEN_SOLVER_PYTHON.parent.parent / ".warp-cache"
    if candidate.is_symlink() or any(p.is_symlink() for p in candidate.parents):
        return None
    if candidate.exists() and not candidate.is_dir():
        return None
    if os.access(candidate.parent, os.W_OK):
        return str(candidate)
    return None


def run_local_lumen_replay(job, *, blob_dir):
    warp_cache = _safe_warp_cache_dir()
    extra_env = {"WARP_CACHE_DIR": warp_cache} if warp_cache is not None else None
    return _run_bounded_worker(
        python_path=LUMEN_SOLVER_PYTHON,
        module_name="planner.lumen_replay_worker",
        job=job,
        blob_dir=blob_dir,
        max_input_bytes=MAX_REPLAY_INPUT_BYTES,
        max_output_bytes=MAX_REPLAY_OUTPUT_BYTES,
        deadline_seconds=DEADLINE_SECONDS,
        runtime_label="Isolated Lumen solver runtime",
        worker_label="Lumen solver worker",
        extra_env=extra_env,
    )


def main():
    import os
    import sys

    from nibabel.filebasedimages import ImageFileError
    from nibabel.spatialimages import HeaderDataError, HeaderTypeError

    saved_stdout_fd = os.dup(1)
    try:
        # Redirect C-level fd 1 to devnull while running Warp/Newton so native
        # solver init banners or warnings can never corrupt the JSON stdout pipe.
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull_fd, 1)
        finally:
            os.close(devnull_fd)
        raw = sys.stdin.buffer.read(MAX_REPLAY_INPUT_BYTES + 1)
        if not 0 < len(raw) <= MAX_REPLAY_INPUT_BYTES:
            raise ValueError("Lumen replay input exceeds its bound")
        request = json.loads(raw.decode("utf-8"))
        if not isinstance(request, dict) or set(request) != {"job", "blob_dir"}:
            raise ValueError("Invalid Lumen replay worker request envelope")
        result = compute_lumen_replay_job(request["job"], blob_dir=request["blob_dir"])
        output = encoded(result).encode("utf-8")
        if len(output) > MAX_REPLAY_OUTPUT_BYTES:
            raise ValueError("Lumen replay output exceeds its bound")
        sys.stdout.flush()
        os.dup2(saved_stdout_fd, 1)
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
        sys.stderr.write("Lumen navigation replay computation failed\n")
        return 1
    finally:
        os.close(saved_stdout_fd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
