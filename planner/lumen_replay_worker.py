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
from planner.lumen_worker import _load_vessel_mask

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


def _capture_worker(payload: bytes, env: dict[str, str]):
    """POSIX bounded pipes: service input and both output streams concurrently."""
    import os
    import selectors
    import signal
    import subprocess
    import time

    deadline = time.monotonic() + DEADLINE_SECONDS
    selector = selectors.DefaultSelector()
    try:
        process = subprocess.Popen(
            [str(LUMEN_SOLVER_PYTHON), "-m", "planner.lumen_replay_worker"],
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
                raise RuntimeError("Lumen solver worker exceeded its deadline")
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
                            min(8192, MAX_REPLAY_OUTPUT_BYTES + 1 - counts[name]),
                        )
                    except BlockingIOError:
                        continue
                    if not chunk:
                        close_stream(stream)
                        continue
                    counts[name] += len(chunk)
                    if counts[name] > MAX_REPLAY_OUTPUT_BYTES:
                        raise RuntimeError("Lumen solver worker exceeded its output bound")
                    if name == "stdout":
                        stdout.extend(chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("Lumen solver worker exceeded its deadline")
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


def _safe_warp_cache_dir() -> str | None:
    """Return a non-symlink directory for caching compiled Warp CPU kernels."""
    import os

    candidate = LUMEN_SOLVER_PYTHON.parent.parent / ".warp-cache"
    if candidate.is_symlink() or any(p.is_symlink() for p in candidate.parents):
        return None
    if os.access(candidate.parent, os.W_OK):
        return str(candidate)
    return None


def run_local_lumen_replay(job, *, blob_dir):
    import os
    import subprocess

    if not LUMEN_SOLVER_PYTHON.is_file():
        raise RuntimeError("Isolated Lumen solver runtime is not installed")
    payload = encoded({"job": job, "blob_dir": str(Path(blob_dir).absolute())})
    if len(payload.encode()) > MAX_REPLAY_INPUT_BYTES:
        raise ValueError("Lumen replay job exceeds its input bound")
    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "TEMP")
        if key in os.environ
    }
    env["PYTHONPATH"] = str(ROOT)
    warp_cache = _safe_warp_cache_dir()
    if warp_cache is not None:
        env["WARP_CACHE_DIR"] = warp_cache
    for key in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        env[key] = "1"
    try:
        returncode, stdout = _capture_worker(payload.encode(), env)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("Lumen solver worker failed or exceeded its deadline") from None
    if returncode != 0:
        raise RuntimeError("Lumen solver worker failed")
    try:
        result = json.loads(stdout)
        if not isinstance(result, dict):
            raise TypeError("Invalid Lumen replay response")
        encoded(result)
    except (ValueError, TypeError):
        raise RuntimeError("Lumen solver worker returned invalid evidence") from None
    return result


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
