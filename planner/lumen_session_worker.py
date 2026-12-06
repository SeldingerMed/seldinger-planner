"""Persistent bounded NDJSON subprocess boundary for Lumen Phase 3 interactive nav.

No imaging, Lumen, Warp, or Newton imports in the lightweight API process.
"""

from __future__ import annotations

import hashlib
import json
import os
import selectors
import signal
import subprocess
import threading
import time
from pathlib import Path

from planner.lumen_contract import encoded
from planner.lumen_replay_worker import LUMEN_SOLVER_PYTHON, ROOT, _safe_warp_cache_dir
from planner.lumen_session_contract import (
    LUMEN_SESSION_ALGORITHM_VERSION,
    MAX_SESSION_REQUEST_BYTES,
    MAX_SESSION_RESPONSE_BYTES,
)
from planner.lumen_worker import _load_vessel_mask, _worker_env

START_DEADLINE_SECONDS = 120
COMMAND_DEADLINE_SECONDS = 60
MAX_STDERR_BYTES = 65536


class SessionWorkerError(RuntimeError):
    """Sanitized error raised when the interactive session worker fails."""


class LocalLumenSessionClient:
    """Thread-safe handle to one persistent ``.runtime/lumen-solver-runtime`` child."""

    def __init__(self, *, python_path: Path | None = None):
        self._python_path = python_path or LUMEN_SOLVER_PYTHON
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._closed = False
        self._stderr_bytes = 0
        self._stdout_buf = bytearray()

    @property
    def alive(self) -> bool:
        return not self._closed and self._process is not None and self._process.poll() is None

    def _spawn(self) -> None:
        if not self._python_path.is_file():
            raise SessionWorkerError("Isolated Lumen solver runtime is not installed")
        warp_cache = _safe_warp_cache_dir()
        extra_env = {"WARP_CACHE_DIR": warp_cache} if warp_cache is not None else None
        env = _worker_env(extra_env)
        try:
            self._process = subprocess.Popen(
                [str(self._python_path), "-m", "planner.lumen_session_worker"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=ROOT,
                env=env,
                shell=False,
                start_new_session=True,
            )
        except OSError:
            raise SessionWorkerError("Unable to launch Lumen interactive session worker") from None
        assert (
            self._process.stdin is not None
            and self._process.stdout is not None
            and self._process.stderr is not None
        )
        os.set_blocking(self._process.stdin.fileno(), False)
        os.set_blocking(self._process.stdout.fileno(), False)
        os.set_blocking(self._process.stderr.fileno(), False)

    def _exchange(self, request: dict, *, deadline_seconds: int) -> dict:
        if self._closed or self._process is None:
            raise SessionWorkerError("Interactive session is closed")
        proc = self._process
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        raw_line = (encoded(request) + "\n").encode("utf-8")
        if len(raw_line) > MAX_SESSION_REQUEST_BYTES:
            raise ValueError("Interactive session command exceeds request size bound")

        if self._stdout_buf:
            self._terminate_unlocked()
            raise SessionWorkerError("Lumen interactive worker emitted unsolicited output")

        deadline = time.monotonic() + deadline_seconds
        selector = selectors.DefaultSelector()
        offset = 0
        try:
            selector.register(proc.stdin, selectors.EVENT_WRITE, "stdin")
            selector.register(proc.stdout, selectors.EVENT_READ, "stdout")
            selector.register(proc.stderr, selectors.EVENT_READ, "stderr")

            while True:
                if offset == len(raw_line):
                    newline_pos = self._stdout_buf.find(b"\n")
                    if newline_pos != -1:
                        line = bytes(self._stdout_buf[:newline_pos])
                        del self._stdout_buf[: newline_pos + 1]
                        if self._stdout_buf:
                            raise SessionWorkerError(
                                "Lumen interactive worker emitted extra output after response"
                            )
                        break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SessionWorkerError("Lumen interactive worker exceeded its deadline")
                events = selector.select(remaining)
                if not events:
                    raise SessionWorkerError("Lumen interactive worker exceeded its deadline")
                for key, _mask in events:
                    role = key.data
                    if role == "stdin":
                        try:
                            written = os.write(proc.stdin.fileno(), memoryview(raw_line)[offset:])
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            raise SessionWorkerError(
                                "Lumen interactive worker exited unexpectedly"
                            ) from None
                        offset += written
                        if offset == len(raw_line):
                            selector.unregister(proc.stdin)
                    elif role == "stdout":
                        try:
                            chunk = os.read(
                                proc.stdout.fileno(),
                                min(16384, MAX_SESSION_RESPONSE_BYTES + 2 - len(self._stdout_buf)),
                            )
                        except BlockingIOError:
                            continue
                        if not chunk:
                            raise SessionWorkerError(
                                "Lumen interactive worker closed its output stream"
                            )
                        self._stdout_buf.extend(chunk)
                        if len(self._stdout_buf) > MAX_SESSION_RESPONSE_BYTES + 1:
                            raise SessionWorkerError(
                                "Lumen interactive worker exceeded its response bound"
                            )
                    else:
                        try:
                            chunk = os.read(proc.stderr.fileno(), 4096)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(proc.stderr)
                            continue
                        self._stderr_bytes += len(chunk)
                        if self._stderr_bytes > MAX_STDERR_BYTES:
                            raise SessionWorkerError(
                                "Lumen interactive worker exceeded its stderr bound"
                            )
        except BaseException:
            self._terminate_unlocked()
            raise
        finally:
            selector.close()

        if len(line) > MAX_SESSION_RESPONSE_BYTES:
            self._terminate_unlocked()
            raise SessionWorkerError("Lumen interactive worker exceeded its response bound")
        try:
            response = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._terminate_unlocked()
            raise SessionWorkerError("Lumen interactive worker returned malformed JSON") from None
        if not isinstance(response, dict) or type(response.get("ok")) is not bool:
            self._terminate_unlocked()
            raise SessionWorkerError("Lumen interactive worker returned invalid envelope")
        if not response["ok"]:
            code = response.get("code")
            if code == "invalid_request":
                raise ValueError("Invalid interactive navigation command")
            self._terminate_unlocked()
            raise SessionWorkerError("Lumen interactive navigation command failed")
        return response

    def start(self, job: dict, *, blob_dir: str | Path) -> dict:
        with self._lock:
            if self._closed:
                raise SessionWorkerError("Interactive session client is already closed")
            if self._process is not None:
                raise ValueError("Interactive session already started")
            self._spawn()
            try:
                resp = self._exchange(
                    {"op": "start", "job": job, "blob_dir": str(Path(blob_dir).absolute())},
                    deadline_seconds=START_DEADLINE_SECONDS,
                )
            except ValueError:
                self._terminate_unlocked()
                raise
            state = resp.get("state")
            if not isinstance(state, dict):
                self._terminate_unlocked()
                raise SessionWorkerError("Interactive session did not return initial state")
            return state

    def move(self, *, advance_mm: float, rotate_deg: float) -> dict:
        with self._lock:
            resp = self._exchange(
                {"op": "move", "advance_mm": advance_mm, "rotate_deg": rotate_deg},
                deadline_seconds=COMMAND_DEADLINE_SECONDS,
            )
            state = resp.get("state")
            if not isinstance(state, dict):
                self._terminate_unlocked()
                raise SessionWorkerError("Interactive session did not return state after move")
            return state

    def set_view(
        self,
        *,
        lao_deg: float,
        cra_deg: float,
        field_mm: float | None = None,
    ) -> dict:
        with self._lock:
            resp = self._exchange(
                {
                    "op": "set_view",
                    "lao_deg": lao_deg,
                    "cra_deg": cra_deg,
                    "field_mm": field_mm,
                },
                deadline_seconds=COMMAND_DEADLINE_SECONDS,
            )
            state = resp.get("state")
            if not isinstance(state, dict):
                self._terminate_unlocked()
                raise SessionWorkerError("Interactive session did not return state after set_view")
            return state

    def finish(self, *, reached: bool) -> dict:
        with self._lock:
            resp = self._exchange(
                {"op": "finish", "reached": reached},
                deadline_seconds=COMMAND_DEADLINE_SECONDS,
            )
            state = resp.get("state")
            if not isinstance(state, dict):
                self._terminate_unlocked()
                raise SessionWorkerError("Interactive session did not return state after finish")
            return state

    def _terminate_unlocked(self) -> None:
        self._closed = True
        proc = self._process
        self._process = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def close(self) -> None:
        with self._lock:
            proc = self._process
            if not self._closed and proc is not None and proc.poll() is None:
                try:
                    self._exchange({"op": "close"}, deadline_seconds=5)
                except (SessionWorkerError, ValueError, OSError):
                    pass
                else:
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
            self._terminate_unlocked()


def _start_session_from_job(job: dict, *, blob_dir: str | Path):
    if job.get("kind") != "lumen-nav-session":
        raise ValueError("Unknown Lumen session worker job kind")
    from planner.lumen_session import InteractiveNavSession

    blob_root = Path(blob_dir)
    vessel_mask, affine_ras, mask_sha256 = _load_vessel_mask(
        job,
        blob_dir=blob_root,
        expected_algorithm_version=LUMEN_SESSION_ALGORITHM_VERSION,
    )
    params = job.get("parameters")
    if not isinstance(params, dict) or any(
        k not in params for k in ("target_ras", "wire", "max_steps")
    ):
        raise ValueError("Invalid interactive session parameters")
    cache_path = blob_root / "lumen-cache" / f"{mask_sha256}.json.gz"
    job_sha256 = hashlib.sha256(encoded(job).encode()).hexdigest()
    return InteractiveNavSession(
        vessel_mask,
        affine_ras,
        job_sha256=job_sha256,
        target_ras=params["target_ras"],
        entry_ras=params.get("entry_ras"),
        wire=params["wire"],
        guide_radius_mm=params.get("guide_radius_mm"),
        max_steps=params["max_steps"],
        initial_lao_deg=params.get("initial_lao_deg", 0.0),
        initial_cra_deg=params.get("initial_cra_deg", 0.0),
        spatial_units="mm",
        mask_sha256=mask_sha256,
        cache_path=cache_path,
    )


def main() -> int:
    import sys

    from nibabel.filebasedimages import ImageFileError
    from nibabel.spatialimages import HeaderDataError, HeaderTypeError

    saved_stdout_fd = os.dup(1)
    protocol_out = os.fdopen(saved_stdout_fd, "wb")
    try:
        # Redirect C-level fd 1 to devnull so Warp/Newton init banners never corrupt NDJSON.
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull_fd, 1)
        finally:
            os.close(devnull_fd)

        def emit(payload: dict) -> None:
            line = (encoded(payload) + "\n").encode("utf-8")
            if len(line) > MAX_SESSION_RESPONSE_BYTES + 1:
                raise ValueError("Session response exceeded byte bound")
            protocol_out.write(line)
            protocol_out.flush()

        session = None
        stdin_buf = sys.stdin.buffer
        while True:
            raw = stdin_buf.readline(MAX_SESSION_REQUEST_BYTES + 1)
            if not raw:
                break
            if len(raw) > MAX_SESSION_REQUEST_BYTES or not raw.endswith(b"\n"):
                emit({"ok": False, "code": "invalid_request", "error": "Request exceeded bound"})
                return 1
            try:
                req = json.loads(raw.decode("utf-8"))
                if not isinstance(req, dict):
                    emit(
                        {"ok": False, "code": "invalid_request", "error": "Invalid session command"}
                    )
                    if session is None:
                        return 1
                    continue
                op = req.get("op")
                if op == "close":
                    emit({"ok": True})
                    return 0
                if op == "start":
                    if session is not None:
                        raise ValueError("Session already started")
                    if set(req) != {"op", "job", "blob_dir"} or not isinstance(req["job"], dict):
                        raise ValueError("Invalid start envelope")
                    session = _start_session_from_job(req["job"], blob_dir=req["blob_dir"])
                    emit({"ok": True, "state": session.snapshot()})
                elif session is None:
                    raise ValueError("Session must be started before sending commands")
                elif op == "move":
                    if set(req) != {"op", "advance_mm", "rotate_deg"}:
                        raise ValueError("Invalid move parameters")
                    state = session.move(req["advance_mm"], req["rotate_deg"])
                    emit({"ok": True, "state": state})
                elif op == "set_view":
                    if set(req) != {"op", "lao_deg", "cra_deg", "field_mm"}:
                        raise ValueError("Invalid view parameters")
                    state = session.set_view(req["lao_deg"], req["cra_deg"], req["field_mm"])
                    emit({"ok": True, "state": state})
                elif op == "finish":
                    if set(req) != {"op", "reached"}:
                        raise ValueError("Invalid finish parameters")
                    state = session.finish(req["reached"])
                    emit({"ok": True, "state": state})
                else:
                    raise ValueError("Unknown interactive session op")
            except ValueError:
                emit({"ok": False, "code": "invalid_request", "error": "Invalid session command"})
                if session is None:
                    return 1
            except (
                OSError,
                RuntimeError,
                TypeError,
                KeyError,
                ImageFileError,
                HeaderDataError,
                HeaderTypeError,
            ):
                emit({"ok": False, "code": "worker_error", "error": "Session execution failed"})
                return 1
    finally:
        try:
            protocol_out.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
