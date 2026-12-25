"""Build a clean native bundle and a downloadable archive on the current OS."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def smoke_test(executable, tmp):
    subprocess.run([str(executable), "--smoke-test", "--data-dir", tmp], check=True, timeout=90)
    # Exercise the frozen console-worker path without contacting StatsPlus.
    env = dict(os.environ, STATSPP_DATA_DIR=tmp, STATSPP_LEAGUE="desktopcheck")
    process = subprocess.run([str(executable), "--worker", "src/statsplusplus/data/refresh.py",
                              "state", "1956-01-01", "1956"], env=env,
                             capture_output=True, text=True, timeout=90)
    if process.returncode:
        raise RuntimeError("Bundled worker failed: " + process.stderr[-2000:])
    state = json.loads((Path(tmp) / "desktopcheck/config/state.json").read_text())
    if state.get("game_date") != "1956-01-01":
        raise RuntimeError("Bundled worker did not write into its external data folder")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-model-cache", action="store_true")
    args = parser.parse_args()
    if sys.platform not in ("darwin", "win32"):
        raise SystemExit("Build on macOS or Windows for that operating system")
    if not args.skip_model_cache:
        subprocess.run([sys.executable, str(ROOT / "scripts/cache_falsone_model.py")], check=True)
    output = ROOT / "output/desktop"
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(output / "dist"), "--workpath", str(output / "build"),
                    str(ROOT / "desktop/dominator.spec")], cwd=ROOT, check=True)
    artifacts = output / "downloads"
    artifacts.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        app = output / "dist/OOTP Dominator.app"
        executable = app / "Contents/MacOS/OOTP Dominator"
        with tempfile.TemporaryDirectory(prefix="dominator-smoke-") as tmp:
            smoke_test(executable, tmp)
        archive = artifacts / f"OOTP-Dominator-macOS-{platform.machine()}.zip"
        subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app), str(archive)], check=True)
    else:
        folder = output / "dist/OOTP Dominator"
        shutil.copy2(output / "dist/OOTP Dominator.exe", folder / "OOTP Dominator.exe")
        archive = Path(shutil.make_archive(str(artifacts / "OOTP-Dominator-Windows-x64"), "zip",
                                           root_dir=folder.parent, base_dir=folder.name))
        # Exercise the actual shipped archive, including the Windows download
        # marks Explorer can propagate to files. Never remove marks or alter
        # .NET's trust settings on the user's computer.
        with tempfile.TemporaryDirectory(prefix="dominator-download-") as tmp:
            extracted = Path(tmp) / "extracted"
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(extracted)
            installed = extracted / "OOTP Dominator"
            for path in installed.rglob("*"):
                if path.is_file() and path.suffix.lower() in (".exe", ".dll", ".pyd"):
                    mark = Path(str(path) + ":Zone.Identifier")
                    mark.write_text("[ZoneTransfer]\r\nZoneId=3\r\n", encoding="ascii")
            print("Testing downloaded Windows bundle (ZoneId=3)", flush=True)
            print("Testing console worker and dashboard HTTP routes", flush=True)
            smoke_test(installed / "Dominator Worker.exe", str(Path(tmp) / "worker-data"))
            print("Testing actual native WebView2 window", flush=True)
            gui_data = Path(tmp) / "gui-data"
            subprocess.run([str(installed / "OOTP Dominator.exe"), "--gui-smoke-test",
                            "--data-dir", str(gui_data)], check=True, timeout=150)
            if not (gui_data / "gui-smoke-passed").is_file():
                raise RuntimeError("Native window smoke test did not confirm a loaded dashboard")
            print("Downloaded Windows GUI smoke test passed", flush=True)
    (artifacts / (archive.name + ".sha256")).write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + "  " + archive.name + "\n")
    print(f"Download: {archive}")


if __name__ == "__main__":
    main()
