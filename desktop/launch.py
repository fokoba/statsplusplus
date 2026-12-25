"""PyInstaller entry point. Child jobs never start a GUI."""
from pathlib import Path
import os
import runpy
import shutil
import sys
import tempfile

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "web"), str(ROOT / "scripts")]


def worker():
    os.environ["DOMINATOR_WORKER"] = "1"
    from statsplusplus.runtime import WORKER_SCRIPTS
    if len(sys.argv) < 3 or sys.argv[2] not in WORKER_SCRIPTS:
        raise SystemExit("Unknown background job")
    script = ROOT / sys.argv[2]
    sys.argv = [str(script), *sys.argv[3:]]
    os.environ["PYTHONUNBUFFERED"] = "1"
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    if script.name == "falsone_draft_runner.py" and getattr(sys, "frozen", False):
        # Keep stock imports outside PyInstaller's frozen package namespace.
        # The upstream runner asserts the origin of every model module.
        with tempfile.TemporaryDirectory(prefix="dominator-stock-") as tmp:
            source = Path(tmp) / "source"
            shutil.copytree(sys.argv[1], source)
            sys.argv[1] = str(source)
            for name in list(sys.modules):
                if name == "statsplusplus" or name.startswith("statsplusplus."):
                    del sys.modules[name]
            sys.path[:0] = [str(source / "src"), str(source / "scripts")]
            runpy.run_path(str(script), run_name="__main__")
    else:
        runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker()
    else:
        from statsplusplus.desktop.app import main
        main()
