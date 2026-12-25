"""Paths and child jobs shared by source and standalone installations."""
from __future__ import annotations

import os
from pathlib import Path
import sys


def resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def data_root() -> Path:
    """Desktop launchers set an external, persistent data directory."""
    configured = os.environ.get("STATSPP_DATA_DIR")
    return Path(configured).expanduser().resolve() if configured else resource_root() / "data"


WORKER_SCRIPTS = frozenset({
    "src/statsplusplus/data/refresh.py",
    "src/statsplusplus/data/calibrate.py",
    "src/statsplusplus/data/fv_calc.py",
    "scripts/falsone_draft_runner.py",
})


def worker_command(script: Path, *args: str, isolated: bool = False) -> list[str]:
    relative = script.resolve().relative_to(resource_root()).as_posix()
    if relative not in WORKER_SCRIPTS:
        raise ValueError("Unknown background job")
    if getattr(sys, "frozen", False):
        # Windows GUI executables have no stdout. A console worker shares the
        # same bundled libraries and supports the existing progress pipes.
        executable = Path(sys.executable)
        if sys.platform == "win32":
            executable = executable.with_name("Dominator Worker.exe")
        return [str(executable), "--worker", relative, *map(str, args)]
    return [sys.executable, *( ["-I"] if isolated else ["-u"] ), str(script), *map(str, args)]


def worker_options() -> dict:
    if sys.platform == "win32":
        import subprocess
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    if os.environ.get("DOMINATOR_DESKTOP") == "1" and not os.environ.get("DOMINATOR_WORKER"):
        return {"start_new_session": True}
    return {}


_children = []


def start_job(*args, **kwargs):
    import subprocess
    if os.environ.get("DOMINATOR_DESKTOP") == "1" and kwargs.get("text"):
        kwargs.setdefault("encoding", "utf-8")
        kwargs.setdefault("errors", "replace")
    process = subprocess.Popen(*args, **kwargs)
    _children[:] = [p for p in _children if p.poll() is None]
    _children.append(process)
    return process


def run_job(*args, **kwargs):
    import subprocess
    if not os.environ.get("DOMINATOR_DESKTOP"):
        return subprocess.run(*args, **kwargs)
    timeout = kwargs.pop("timeout", None)
    if kwargs.pop("capture_output", False):
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with start_job(*args, **kwargs) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException:
            process.kill()
            process.wait()
            raise
        return subprocess.CompletedProcess(args[0], process.returncode, stdout, stderr)


def stop_jobs():
    import subprocess
    import signal
    for process in list(_children):
        if process.poll() is not None:
            continue
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               **worker_options())
            elif process.pid == os.getpgid(process.pid):
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
