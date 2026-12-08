"""Parsing outside the gateway process (sh-docs; architecture §B, §K "Malicious attachments").

The gateway holds the provider keys; parsers (PDF, Office, LibreOffice, ffmpeg, Whisper, Pillow)
read hostile bytes. So the parsers run in a separate process per document
(``secure_hermes.attachments.worker``) that never has a key:

* environment scrubbed: only PATH (system folders and the converters' folders), HOME and TMPDIR
  (its own temporary folder), the offline model cache and a locale; no ``SH_*``, no provider key;
* macOS: wrapped in ``sandbox-exec`` with a profile that denies all network, denies writes outside
  its job folder, denies reads in the user's home folder except Python, this package and the model
  cache (so ``.env`` and ``var/`` are unreadable), and denies signals to other processes;
* Linux: ``unshare`` into new user, network and PID namespaces when the kernel permits it, else
  resource limits only; the gateway then marks itself non-dumpable, so the worker cannot read the
  gateway's memory or environment through ``/proc``. ``mode`` says which one runs (``/readyz``);
* resource limits: CPU seconds, address space (Linux), file size, no core files; a wall-clock
  timeout kills the whole process group;
* results come back as JSON and are re-checked (``Parsed.from_json``); pictures come back as PNG,
  which is all the gateway process then decodes.

A crash, a timeout, a sandbox refusal or a malformed result blocks the document with a message
(FR4: fail closed). Processes are started ahead of time (``spares``), so a document does not wait
for Python and the parsers to load; each one reads a single document and exits.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

from .extract import Limits
from .parse import Parsed, parse_tree
from .types import AttachmentError

log = logging.getLogger(__name__)

MODE_OFF = "off"
MODE_SANDBOX = "sandbox-exec"
MODE_UNSHARE = "unshare (user, network, pid namespaces)"
MODE_UNSHARE_NET = "unshare (user, network namespaces)"
MODE_RLIMITS = "rlimits-only"

_BOOT = "; ".join(  # sys.path first: the package this gateway runs, not another installed copy
    (
        "import sys",
        "sys.path.insert(0, sys.argv[1])",
        "from secure_hermes.attachments.worker import main",
        "main(sys.argv[2:])",
    )
)
_PKG_DIR = Path(__file__).resolve().parent.parent  # .../secure_hermes
_TOOLS = ("soffice", "libreoffice", "ffmpeg", "ffprobe", "tesseract")
_SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
_LOCALE = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
_UNSHARE = {
    MODE_UNSHARE: ["unshare", "--user", "--map-root-user", "--net", "--pid", "--fork", "--mount-proc"],
    MODE_UNSHARE_NET: ["unshare", "--user", "--map-root-user", "--net"],
}

# Later rules win. Reads stay open outside the home folder (system libraries, LibreOffice, Tesseract
# data), except the folders of other jobs. LibreOffice insists on its single-instance socket,
# /tmp/OSL_PIPE_<uid>_..., whatever TMPDIR says: that one name pattern is the only socket allowed.
_PROFILE = """(version 1)
(allow default)
(deny network*)
(allow network* (regex #"^(/private)?/tmp/OSL_PIPE_"))
(deny file-write*)
(allow file-write* (subpath (param "JOB_DIR")) (literal "/private/tmp") (regex #"^(/private)?/tmp/OSL_PIPE_"))
(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))
(deny file-read* (subpath (param "HOME_DIR")){extra_denies})
(allow file-read* {allowed_reads})
(deny file-read* (subpath (param "BASE_DIR")))
(allow file-read* (subpath (param "JOB_DIR")))
(allow file-read-metadata)
(deny signal (target others))
"""


@dataclass(frozen=True)
class WorkerLimits:
    """Per-document limits of the parse worker. The architecture's job budget is 120 s (I2)."""

    timeout_s: float = 120.0  # wall clock, from the moment the document is handed over
    cpu_s: int = 150  # RLIMIT_CPU, including the second or two of imports
    memory_mb: int = 4096  # RLIMIT_AS on Linux (macOS does not let a process lower it)
    file_mb: int = 1024  # RLIMIT_FSIZE: largest file the worker or LibreOffice may write
    max_output_mb: int = 512  # largest JSON result accepted


class InProcessParser:
    """Isolation off (``SH_DOC_ISOLATION=off``): the parsers run in the gateway process, in a thread."""

    mode = MODE_OFF
    isolated = False
    verified: bool | None = None

    async def parse(self, name: str, data: bytes, limits: Limits, transcriber) -> Parsed:
        """Parse in this process (raises AttachmentError as the parsers do)."""
        return await asyncio.to_thread(parse_tree, name, data, limits, transcriber)

    def warm(self, verify: bool = False) -> None:
        """Nothing to start."""

    def describe(self) -> dict:
        """For /readyz."""
        return {"mode": self.mode}

    def close(self) -> None:
        """Nothing to stop."""


@dataclass
class _Worker:
    proc: subprocess.Popen
    job_dir: str
    started: float


class _Failed(Exception):
    """The worker gave no usable result: ``reason`` says why (timeout, crash, exit status...)."""

    def __init__(self, reason: str, code: str = "SH_DOC_PARSER_FAILED"):
        super().__init__(reason)
        self.reason, self.code = reason, code


class IsolatedParser:
    """Runs each document's parsing in its own sandboxed worker process (see the module docstring)."""

    isolated = True

    def __init__(
        self,
        limits: WorkerLimits | None = None,
        *,
        spares: int = 2,
        max_parallel: int = 4,
        deny_read: tuple[str, ...] = (),
        chaos: dict | None = None,
        python: str | None = None,
    ):
        self.limits = limits or WorkerLimits()
        self.spares = max(0, spares)
        self.chaos = chaos  # fault injection for every parse job (chaos tests only; never in a deployment)
        self.verified: bool | None = None  # set by the self-check: network and writes refused?
        self._python = python or sys.executable
        self._deny_read = tuple(os.path.realpath(p) for p in deny_read)
        self._base = os.path.realpath(tempfile.mkdtemp(prefix="sh-parse-"))
        self._spare_pool: deque[_Worker] = deque()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(max(1, max_parallel))
        self._closed = False
        self.mode = _detect_mode()
        if self.mode != MODE_SANDBOX and sys.platform.startswith("linux"):
            _not_dumpable()

    # ------------------------------------------------------------ public

    async def parse(self, name: str, data: bytes, limits: Limits, transcriber) -> Parsed:
        """Parse ``data`` in a worker. Raises AttachmentError for a refused or unreadable file, and
        when the worker crashes, times out or returns nothing usable (the document is blocked)."""
        header = {
            "op": "parse",
            "name": name,
            "limits": asdict(limits),
            "transcription_model": getattr(transcriber, "model_name", "small"),
        }
        if self.chaos:
            header["chaos"] = self.chaos
        result = await asyncio.to_thread(self._job, header, data, name)
        try:
            if not result.get("ok"):
                e = result["error"]
                raise AttachmentError(int(e["status"]), str(e["code"]), str(e["message"]))
            return Parsed.from_json(result["parsed"])
        except (KeyError, TypeError, ValueError) as exc:
            raise _blocked(name, _Failed("returned a malformed result")) from exc

    def ocr(self, png: bytes, langs: str) -> str:
        """Tesseract in a worker (the vision fallback); "" when it fails, so the image counts as unread."""
        try:
            result = self._job({"op": "ocr", "langs": langs}, png, "image")
        except AttachmentError:
            return ""
        return str(result.get("text") or "") if result.get("ok") else ""

    def selfcheck(self, write: str | None = None, read: str | None = None) -> dict:
        """Ask a worker to connect to a listener this process opens, write ``write`` and read ``read``;
        returns what it could do. Used at start-up (``warm``) and by the tests."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            header = {"op": "selfcheck", "connect": list(srv.getsockname()), "write": write, "read": read}
            result = self._job(header, b"", "selfcheck")
        return result.get("checks", {})

    def warm(self, verify: bool = False) -> None:
        """Start the spare workers now; with ``verify``, run the self-check in the background and
        log whether the network and writes outside the job folder are really refused."""
        with self._lock:
            self._fill()
        if verify:
            threading.Thread(target=self._verify, name="sh-docs-selfcheck", daemon=True).start()

    def describe(self) -> dict:
        """For /readyz: the isolation mode and whether the self-check confirmed it."""
        return {"mode": self.mode, "verified": self.verified, "spares": len(self._spare_pool)}

    def close(self) -> None:
        """Stop the spare workers and remove the temporary folders. A later document still gets a
        worker (started on demand), so a service that kept this parser keeps working."""
        with self._lock:
            self._closed = True
            spares, self._spare_pool = list(self._spare_pool), deque()
        for w in spares:
            _discard(w)
        shutil.rmtree(self._base, ignore_errors=True)

    # ------------------------------------------------------------ jobs

    def _job(self, header: dict, payload: bytes, name: str) -> dict:
        header = {**header, "size": len(payload)}
        frame = json.dumps(header).encode() + b"\n" + payload
        t0 = time.perf_counter()
        with self._slots:
            w = self._take()
            try:
                raw = _exchange(w.proc, frame, self.limits.timeout_s, self.limits.max_output_mb << 20)
            except _Failed as failed:
                log.warning("sh-docs worker failed (%s, %s): document blocked", header["op"], failed.reason)
                raise _blocked(name, failed) from None
            finally:
                _discard(w)
        try:
            result = json.loads(raw)
        except ValueError as exc:
            raise _blocked(name, _Failed("returned a result that was not JSON")) from exc
        if not isinstance(result, dict):
            raise _blocked(name, _Failed("returned a malformed result"))
        log.debug("sh-docs worker %s in %.0f ms", header["op"], (time.perf_counter() - t0) * 1000)
        return result

    def _take(self) -> _Worker:
        """A started worker: a warm spare if one is alive, else a new one. The spares are topped up
        in the background, so starting the next one is not on this document's path."""
        found, dead = None, []
        with self._lock:
            while self._spare_pool and found is None:
                w = self._spare_pool.popleft()
                if w.proc.poll() is None:
                    found = w
                else:
                    dead.append(w)  # it died while waiting (e.g. could not start); the job gets another
        for w in dead:
            _discard(w)
        if self.spares and not self._closed:
            threading.Thread(target=self._refill, name="sh-docs-spares", daemon=True).start()
        return found or self._spawn()

    def _refill(self) -> None:
        with self._lock:
            self._fill()

    def _fill(self) -> None:
        while not self._closed and len(self._spare_pool) < self.spares:
            self._spare_pool.append(self._spawn())

    def _spawn(self) -> _Worker:
        os.makedirs(self._base, mode=0o700, exist_ok=True)
        job_dir = os.path.realpath(tempfile.mkdtemp(prefix="job-", dir=self._base))
        args = ["--cpu", str(self.limits.cpu_s), "--memory-mb", str(self.limits.memory_mb)]
        args += ["--file-mb", str(self.limits.file_mb)] + (["--chaos"] if self.chaos else [])
        cmd = self._wrap(job_dir) + [self._python, "-I", "-B", "-c", _BOOT, str(_PKG_DIR.parent), *args]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,  # a traceback could quote the document; not logged
            env=_scrubbed_env(job_dir),
            cwd=job_dir,
            start_new_session=True,  # its own process group: a timeout kills LibreOffice too
            close_fds=True,
        )
        return _Worker(proc, job_dir, time.monotonic())

    def _wrap(self, job_dir: str) -> list[str]:
        if self.mode == MODE_SANDBOX:
            return ["/usr/bin/sandbox-exec", "-p", self._profile(), *self._profile_params(job_dir)]
        return list(_UNSHARE.get(self.mode, [])) + (["--"] if self.mode in _UNSHARE else [])

    def _profile(self) -> str:
        denies = "".join(f' (subpath (param "DENY_{i}"))' for i in range(len(self._deny_read)))
        allowed = " ".join(f'(subpath (param "ALLOW_{i}"))' for i in range(len(self._read_roots())))
        return _PROFILE.format(extra_denies=denies, allowed_reads=allowed + ' (literal (param "PKG_PARENT"))')

    def _read_roots(self) -> list[str]:
        """What the worker may read inside the home folder: Python, the virtualenv, this package,
        the model cache and the converters (when installed there)."""
        roots = [sys.base_prefix, sys.prefix, str(_PKG_DIR), _hf_home()]
        roots += [os.path.dirname(os.path.dirname(os.path.realpath(t))) for t in map(shutil.which, _TOOLS) if t]
        if os.environ.get("TESSDATA_PREFIX"):
            roots.append(os.environ["TESSDATA_PREFIX"])
        return [os.path.realpath(r) for r in roots]

    def _profile_params(self, job_dir: str) -> list[str]:
        params = {
            "JOB_DIR": job_dir,
            "BASE_DIR": self._base,
            "HOME_DIR": os.path.realpath(os.path.expanduser("~")),
            "PKG_PARENT": str(_PKG_DIR.parent),
        }
        params.update({f"DENY_{i}": p for i, p in enumerate(self._deny_read)})
        params.update({f"ALLOW_{i}": p for i, p in enumerate(self._read_roots())})
        return [arg for k, v in params.items() for arg in ("-D", f"{k}={v}")]

    def _verify(self) -> None:
        probe = os.path.join(self._base, "outside-the-job-folder")
        try:
            checks = self.selfcheck(write=probe)
        except AttachmentError as exc:
            self.verified = False
            log.error("sh-docs: the parse worker failed its self-check (%s); documents will be blocked", exc.message)
            return
        refused = checks.get("connect", "").startswith("refused")
        denied = checks.get("write", "").startswith("denied")
        leaked = [k for k in checks.get("env", []) if k.startswith("SH_") or "KEY" in k or "TOKEN" in k]
        self.verified = refused and (denied or self.mode != MODE_SANDBOX) and not leaked
        level = logging.INFO if self.verified else logging.WARNING
        log.log(level, "sh-docs parse worker: %s; network %s; write outside %s", self.mode, checks.get("connect"),
                checks.get("write"))  # fmt: skip


# ---------------------------------------------------------------- helpers


def _blocked(name: str, failed: _Failed) -> AttachmentError:
    code = "SH_DOC_PARSE_TIMEOUT" if failed.reason.startswith("timed out") else failed.code
    return AttachmentError(
        422,
        code,
        f"{name}: the file could not be read safely (the isolated reader {failed.reason}), so it was blocked "
        "and nothing from it was used.",
    )


def _exchange(proc: subprocess.Popen, frame: bytes, timeout_s: float, cap: int) -> bytes:
    """Send the job, collect the result. Raises _Failed on timeout, crash, exit or oversize."""
    deadline = time.monotonic() + timeout_s
    stdin, stdout = proc.stdin, proc.stdout
    assert stdin is not None and stdout is not None  # started with PIPE for both

    def feed() -> None:
        try:
            stdin.write(frame)
            stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass  # it exited early: the exit status says why

    writer = threading.Thread(target=feed, name="sh-docs-feed", daemon=True)
    writer.start()
    chunks, total = [], 0
    fd = stdout.fileno()
    with selectors.DefaultSelector() as sel:
        sel.register(fd, selectors.EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise _Failed(f"timed out after {timeout_s:.0f} s")
            if not sel.select(min(left, 1.0)):
                continue
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                raise _Failed("returned more output than allowed")
            chunks.append(chunk)
    try:
        status = proc.wait(max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise _Failed(f"timed out after {timeout_s:.0f} s") from None
    if status < 0:
        raise _Failed(f"crashed ({signal.Signals(-status).name})")
    if status != 0 or not chunks:
        raise _Failed(f"exited with status {status}" if status else "returned no result")
    return b"".join(chunks)


def _discard(w: _Worker) -> None:
    """Kill the worker's whole process group (LibreOffice included) and remove its folder."""
    try:
        os.killpg(w.proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    for stream in (w.proc.stdin, w.proc.stdout):
        try:
            if stream is not None:
                stream.close()
        except (OSError, ValueError):
            pass
    try:
        w.proc.wait(5)
    except subprocess.TimeoutExpired:
        log.error("sh-docs worker %d did not exit after SIGKILL", w.proc.pid)
    shutil.rmtree(w.job_dir, ignore_errors=True)


def _scrubbed_env(job_dir: str) -> dict[str, str]:
    """The worker's whole environment: nothing inherited except where the converters and models are."""
    path = list(_SYSTEM_PATH)
    for tool in _TOOLS:
        found = shutil.which(tool)
        if found and os.path.dirname(found) not in path:
            path.append(os.path.dirname(found))
    env = {
        "PATH": os.pathsep.join(path),
        "HOME": job_dir,
        "TMPDIR": job_dir,
        "TMP": job_dir,
        "TEMP": job_dir,
        "LANG": _LOCALE,
        "LC_ALL": _LOCALE,
        "HF_HOME": _hf_home(),
        "HF_HUB_OFFLINE": "1",  # Whisper from the local cache only (there is no network anyway)
        "TRANSFORMERS_OFFLINE": "1",
    }
    if os.environ.get("TESSDATA_PREFIX"):
        env["TESSDATA_PREFIX"] = os.environ["TESSDATA_PREFIX"]
    return env


def _hf_home() -> str:
    if os.environ.get("HF_HOME"):
        return os.environ["HF_HOME"]
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(cache, "huggingface")


_mode_cache: str | None = None


def _detect_mode() -> str:
    """sandbox-exec on macOS; on Linux the strongest ``unshare`` the kernel permits; else rlimits."""
    global _mode_cache
    if _mode_cache is not None:
        return _mode_cache
    mode = MODE_RLIMITS
    if sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec"):
        mode = MODE_SANDBOX
    elif sys.platform.startswith("linux") and shutil.which("unshare"):
        for candidate, cmd in _UNSHARE.items():
            try:
                ok = subprocess.run([*cmd, "true"], capture_output=True, timeout=10).returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
            if ok:
                mode = candidate
                break
    if mode == MODE_RLIMITS:
        log.warning("sh-docs: no sandbox available here; the parse worker runs with resource limits only")
    _mode_cache = mode
    return mode


def _not_dumpable() -> None:
    """Linux: forbid same-user processes (the parse worker included) to read this process's memory
    and environment through /proc or ptrace."""
    try:
        import ctypes

        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 4
    except (OSError, AttributeError):
        log.warning("sh-docs: could not mark the gateway process non-dumpable")
