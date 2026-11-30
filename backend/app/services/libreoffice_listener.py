"""Persistent LibreOffice listener for fast field refresh.

Starts once at uvicorn startup, reused by all template renders via UNO.
Sets the ``REPORTGEN_LO_LISTENER_PORT`` env var so the renderer skips
its per-call ``subprocess.Popen`` cold start (each cold start is ~5–8 s).

Non-fatal: if the listener fails to start (no soffice, port busy, etc.),
the renderer falls back to spawning a fresh listener per call.
"""
from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

from reportgen.utils.libreoffice_profile import initialize_libreoffice_profile
from reportgen.utils.process_lock import exclusive_file_lock

_log = logging.getLogger("reportgen-web.lo-listener")

_DEFAULT_PORT = 2202
_DEFAULT_PROFILE_DIR = Path("/tmp/reportgen_lo_persistent_profile")
_listener_proc: Optional[subprocess.Popen] = None
_profile_dir: Optional[Path] = None
_attached_port: Optional[int] = None
_lock = threading.Lock()  # serialize UNO calls from this Python process


def _resolve_profile_root(profile_root: Optional[Path] = None) -> Path:
    if profile_root is not None:
        return Path(profile_root)
    env_dir = str(os.environ.get("REPORTGEN_LO_PROFILE_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    return _DEFAULT_PROFILE_DIR


def _port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        return False
    else:
        return True
    finally:
        s.close()


def _port_listening(port: int, timeout: float = 0.5) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False
    finally:
        s.close()


def _find_owned_listener_pids(
    port: int,
    profile_markers: tuple[str, ...],
) -> list[int]:
    """Find soffice/oosplash processes owned by current UID for our listener port."""
    if os.name != "posix":
        return []
    current_uid = os.getuid()
    current_pid = os.getpid()
    port_token = f"port={port}"
    pids: list[int] = []

    proc_root = Path("/proc")
    if proc_root.is_dir():
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == current_pid:
                continue
            try:
                if entry.stat().st_uid != current_uid:
                    continue
                cmdline = (
                    (entry / "cmdline")
                    .read_bytes()
                    .replace(b"\x00", b" ")
                    .decode("utf-8", "ignore")
                )
            except OSError:
                continue
            if ("soffice" not in cmdline and "oosplash" not in cmdline) or (
                port_token not in cmdline
            ):
                continue
            if not profile_markers or any(marker in cmdline for marker in profile_markers):
                pids.append(pid)
        return sorted(pids)

    try:
        proc = subprocess.run(
            ["ps", "-u", str(current_uid), "-o", "pid=,args="],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid == current_pid:
            continue
        cmdline = parts[1]
        if ("soffice" not in cmdline and "oosplash" not in cmdline) or (
            port_token not in cmdline
        ):
            continue
        if not profile_markers or any(marker in cmdline for marker in profile_markers):
            pids.append(pid)
    return sorted(pids)


def _terminate_pids(pids: list[int], *, grace_seconds: float = 4.0) -> None:
    if not pids or os.name != "posix":
        return
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + max(0.2, grace_seconds)
    remaining = set(pids)
    while remaining and time.monotonic() < deadline:
        for pid in list(remaining):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                remaining.discard(pid)
            except OSError:
                remaining.discard(pid)
        if remaining:
            time.sleep(0.15)
    for pid in list(remaining):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    if remaining:
        time.sleep(0.2)


def _reclaim_stale_listener(port: int, profile_root: Path) -> bool:
    """Reclaim orphaned reportgen LibreOffice processes occupying ``port``."""
    markers = tuple(
        dict.fromkeys(
            marker
            for marker in (
                str(profile_root.resolve()),
                "reportgen_lo_persistent_profile",
                "lo-profile",
            )
            if marker
        )
    )
    stale_pids = _find_owned_listener_pids(port, markers)
    if not stale_pids:
        return False
    _log.warning(
        "Reclaiming stale LibreOffice listener process(es) on port %d: %s",
        port,
        stale_pids,
    )
    with listener_access_lock():
        _terminate_pids(stale_pids)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if _port_free(port):
            return True
        time.sleep(0.15)
    return _port_free(port)


def start_listener(
    *,
    port: int = _DEFAULT_PORT,
    profile_root: Optional[Path] = None,
    reclaim_stale: bool = True,
) -> None:
    """Start a persistent LibreOffice listener (idempotent, non-fatal on failure)."""
    global _listener_proc, _profile_dir, _attached_port

    if _listener_proc is not None and _listener_proc.poll() is None:
        os.environ["REPORTGEN_LO_LISTENER_PORT"] = str(_attached_port or port)
        return  # already running

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        _log.warning("soffice not found on PATH; persistent LO listener disabled")
        return

    resolved_profile = _resolve_profile_root(profile_root)

    if not _port_free(port):
        reclaimed = _reclaim_stale_listener(port, resolved_profile) if reclaim_stale else False
        if not reclaimed:
            # If an external/existing LibreOffice listener on the same port is
            # alive and accepting connections, attach to it rather than silently
            # downgrading every report to cold-start mode.
            if _find_owned_listener_pids(port, ()) and _port_listening(port):
                _attached_port = port
                os.environ["REPORTGEN_LO_LISTENER_PORT"] = str(port)
                _log.info(
                    "Attached to existing LibreOffice listener on port %d",
                    port,
                )
                return
            _log.warning(
                "port %d busy; persistent LO listener disabled (will fallback to per-call)",
                port,
            )
            return

    resolved_profile.mkdir(parents=True, exist_ok=True)
    try:
        initialize_libreoffice_profile(resolved_profile, require_available=True)
    except Exception as exc:
        _log.warning(
            "deterministic LibreOffice profile initialization failed: %s", exc
        )
        return
    _profile_dir = resolved_profile

    cmd = [
        soffice,
        f"-env:UserInstallation={resolved_profile.resolve().as_uri()}",
        "--headless",
        "--nologo",
        "--nolockcheck",
        "--nodefault",
        "--norestore",
        f"--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext",
    ]
    try:
        _listener_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=(os.name == "posix"),
        )
    except Exception as exc:
        _log.warning("failed to start LO listener: %s", exc)
        return

    _attached_port = port
    os.environ["REPORTGEN_LO_LISTENER_PORT"] = str(port)
    _log.info(
        "LibreOffice persistent listener started on port %d (pid %d, profile %s)",
        port,
        _listener_proc.pid,
        resolved_profile,
    )


def stop_listener() -> None:
    """Terminate the persistent LO listener (and its process group) if running."""
    global _listener_proc, _attached_port
    proc = _listener_proc
    _listener_proc = None
    _attached_port = None
    os.environ.pop("REPORTGEN_LO_LISTENER_PORT", None)
    if proc is None:
        return
    try:
        if os.name == "posix" and proc.pid:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                proc.terminate()
        else:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if os.name == "posix" and proc.pid:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
            else:
                proc.kill()
            proc.wait(timeout=5)
    except Exception as exc:
        _log.warning("error stopping LO listener: %s", exc)
    finally:
        _log.info("LibreOffice persistent listener stopped")


def is_alive() -> bool:
    if _listener_proc is not None and _listener_proc.poll() is None:
        return True
    if _attached_port is not None:
        return _port_listening(_attached_port)
    return False


def get_listener_status(*, default_port: int = _DEFAULT_PORT) -> dict[str, Any]:
    """Return accurate listener status including whether this process is attached."""
    env_port_raw = str(os.environ.get("REPORTGEN_LO_LISTENER_PORT") or "").strip()
    env_port = int(env_port_raw) if env_port_raw.isdigit() else None
    target_port = env_port or _attached_port or default_port
    managed_alive = _listener_proc is not None and _listener_proc.poll() is None
    port_listening = _port_listening(target_port)
    running = managed_alive or port_listening
    attached = bool(env_port is not None and running)
    return {
        "checked": True,
        "running": running,
        "attached": attached,
        "port": env_port if attached else (target_port if running else None),
        "managed_pid": _listener_proc.pid if managed_alive else None,
        "fallback_mode": not attached,
    }


def get_lock() -> threading.Lock:
    """Module-level lock to serialize concurrent UNO calls against the shared listener."""
    return _lock


@contextlib.contextmanager
def listener_access_lock():
    """Serialize warmup and report refreshes across threads and worker processes."""
    lock_path = Path(
        os.environ.get("REPORTGEN_LO_LOCK_FILE", "/tmp/reportgen_lo_listener.lock")
    )
    with _lock:
        with exclusive_file_lock(lock_path):
            yield


def warmup_async(*, port: int = _DEFAULT_PORT, timeout: float = 60.0) -> None:
    """Spawn a daemon thread that exercises the listener once.

    Without this, the first real report after server start pays a ~28 s warmup
    cost while LO lazy-loads Writer/text/index modules. By touching those
    modules eagerly (load+close a blank Writer doc), the first user request
    arrives to a fully-warm listener.

    Fire-and-forget: the service can start accepting requests immediately;
    if a request races warmup, it just waits as before.
    """
    env_port_raw = str(os.environ.get("REPORTGEN_LO_LISTENER_PORT") or "").strip()
    if not env_port_raw.isdigit():
        _log.info("LO warmup skipped: persistent listener is not attached")
        return
    effective_port = int(env_port_raw) if port == _DEFAULT_PORT else port

    def _do_warmup() -> None:
        import shutil
        import subprocess

        soffice_python = "/usr/bin/python3"
        if not Path(soffice_python).exists():
            soffice_python = shutil.which("python3") or ""
        if not soffice_python:
            _log.warning("warmup skipped: no python3 with uno on PATH")
            return

        # Inline UNO script — load a blank Writer doc and close it. That forces
        # the listener to fully initialize Writer module + text/field machinery.
        warmup_code = (
            "import uno\n"
            "from com.sun.star.beans import PropertyValue\n"
            "ctx = uno.getComponentContext()\n"
            "resolver = ctx.ServiceManager.createInstanceWithContext("
            "'com.sun.star.bridge.UnoUrlResolver', ctx)\n"
            f"rctx = resolver.resolve('uno:socket,host=127.0.0.1,port={effective_port};"
            "urp;StarOffice.ComponentContext')\n"
            "desktop = rctx.ServiceManager.createInstanceWithContext("
            "'com.sun.star.frame.Desktop', rctx)\n"
            "def _prop(n,v):\n"
            "    p = PropertyValue(); p.Name=n; p.Value=v; return p\n"
            "doc = desktop.loadComponentFromURL("
            "'private:factory/swriter', '_blank', 0, (_prop('Hidden', True),))\n"
            "try:\n"
            "    doc.refresh()\n"
            "    doc.TextFields.refresh()\n"
            "finally:\n"
            "    doc.close(True)\n"
        )

        # Listener may still be coming up; UNO resolve() in the script will
        # retry naturally via exception (script does not retry, so we retry here)
        start = time.time()
        deadline = start + timeout
        last_err = ""
        with listener_access_lock():
            while time.time() < deadline:
                try:
                    proc = subprocess.run(
                        [soffice_python, "-c", warmup_code],
                        capture_output=True,
                        text=True,
                        timeout=min(30, deadline - time.time() + 1),
                    )
                    if proc.returncode == 0:
                        _log.info(
                            "LibreOffice listener warmup completed in %.1f s",
                            time.time() - start,
                        )
                        return
                    last_err = (proc.stderr or proc.stdout or "").strip().splitlines()
                    last_err = last_err[-1] if last_err else "unknown"
                except subprocess.TimeoutExpired:
                    last_err = "subprocess timeout"
                time.sleep(1)
        _log.warning("LO warmup did not complete in %.0fs: %s", timeout, last_err)

    t = threading.Thread(target=_do_warmup, name="lo-warmup", daemon=True)
    t.start()
