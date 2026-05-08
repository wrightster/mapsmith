"""
Tiny process manager exposed to the settings panel.

Tracks three named subprocesses spawned from the mapsmith repo root:
  - "build"  — `npm run build` (one-shot)
  - "dev"    — `npm run dev`  (long-running)
  - "python" — refers to the running mapsmith server itself

Restart of "python" re-execs the current Python interpreter via os.execv,
so the parent process (Mapsmith) replaces itself in place.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any


_REPO_ROOT = Path(__file__).resolve().parent.parent


class _Proc:
    __slots__ = ("name", "cmd", "cwd", "popen", "lock")

    def __init__(self, name: str, cmd: list[str], cwd: Path) -> None:
        self.name = name
        self.cmd = cmd
        self.cwd = cwd
        self.popen: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def status(self) -> dict[str, Any]:
        with self.lock:
            p = self.popen
            if p is None:
                return {"name": self.name, "running": False, "pid": None, "exit_code": None}
            rc = p.poll()
            return {
                "name": self.name,
                "running": rc is None,
                "pid": p.pid if rc is None else None,
                "exit_code": rc,
            }

    def start(self) -> dict[str, Any]:
        with self.lock:
            if self.popen and self.popen.poll() is None:
                return {"name": self.name, "running": True, "pid": self.popen.pid, "started": False}
            self.popen = subprocess.Popen(
                self.cmd,
                cwd=str(self.cwd),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"name": self.name, "running": True, "pid": self.popen.pid, "started": True}

    def stop(self) -> dict[str, Any]:
        with self.lock:
            p = self.popen
            if not p or p.poll() is not None:
                self.popen = None
                return {"name": self.name, "running": False, "stopped": False}
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait(timeout=2)
            self.popen = None
            return {"name": self.name, "running": False, "stopped": True}


_PROCS: dict[str, _Proc] = {
    "build": _Proc("build", ["npm", "run", "build"], _REPO_ROOT),
    "dev": _Proc("dev", ["npm", "run", "dev"], _REPO_ROOT),
}


def list_status() -> list[dict[str, Any]]:
    out = [p.status() for p in _PROCS.values()]
    out.append({"name": "python", "running": True, "pid": os.getpid(), "exit_code": None})
    return out


def act(name: str, action: str) -> dict[str, Any]:
    if name == "python":
        if action == "stop":
            threading.Timer(0.25, lambda: os._exit(0)).start()
            return {"name": "python", "stopping": True}
        if action == "restart":
            argv = [sys.executable, "-m", "server.mapsmith_server"]
            threading.Timer(0.25, lambda: os.execv(sys.executable, argv)).start()
            return {"name": "python", "restarting": True}
        if action == "start":
            return {"name": "python", "running": True, "pid": os.getpid(), "started": False}
        raise ValueError(f"unknown action for python: {action}")

    proc = _PROCS.get(name)
    if not proc:
        raise ValueError(f"unknown process: {name}")
    if action == "start":
        return proc.start()
    if action == "stop":
        return proc.stop()
    if action == "restart":
        proc.stop()
        return proc.start()
    raise ValueError(f"unknown action: {action}")
