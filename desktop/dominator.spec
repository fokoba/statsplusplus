"""Allowlisted desktop bundle: no runtime leagues, credentials or reports."""
from pathlib import Path
import json
import sys
import sysconfig
from importlib.metadata import distributions
from PyInstaller.utils.hooks import collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
datas = []
for directory, patterns in (("web", ("*.py",)), ("scripts", ("*.py",)),
                            ("src", ("*.py",)), ("web/templates", ("*.html",)),
                            ("web/static", ("*",))):
    for pattern in patterns:
        for path in (ROOT / directory).rglob(pattern):
            if not path.is_file() or path.is_symlink() or "__pycache__" in path.parts:
                continue
            # Only frontend assets belong in the recursively collected static tree.
            if directory == "web/static" and path.suffix not in (".css", ".js", ".png", ".ico", ".svg", ".jpg", ".woff2"):
                continue
            datas.append((str(path), str(path.relative_to(ROOT).parent)))
datas.append((str(ROOT / "LICENSE"), "."))
# The pinned public comparison model is code, not a league data directory.
cache = ROOT / "data/upstream/falsone"
metadata = json.loads((cache / "current.json").read_text())
datas.append((str(cache / "current.json"), "upstream/falsone"))
source = cache / metadata["sha"]
for path in source.rglob("*"):
    if path.is_file() and not path.is_symlink() and (path.suffix == ".py" or path.name in ("LICENSE", "pyproject.toml")):
        datas.append((str(path), str(Path("upstream/falsone") / metadata["sha"] / path.relative_to(source).parent)))
datas += copy_metadata("pywebview") + copy_metadata("flask")
# Retain dependency license notices in the distributable.
for distribution in distributions():
    for file in distribution.files or ():
        relative = Path(str(file))
        if ".." in relative.parts or not any(p.endswith(".dist-info") for p in relative.parts):
            continue
        if any(p.lower() in ("license", "licenses") for p in relative.parts) or relative.name.lower().startswith(("license", "copying", "notice")):
            path = Path(distribution.locate_file(file))
            if path.is_file():
                datas.append((str(path), str(Path("licenses") / relative.parent)))
for path in (Path(sys.base_prefix) / "LICENSE.txt", Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"):
    if path.is_file():
        datas.append((str(path), "licenses/python"))
legacy = sorted({p.stem for base in ("web", "scripts") for p in (ROOT / base).glob("*.py")
                 if p.stem not in ("app", "__init__")})
a = Analysis([str(ROOT / "desktop/launch.py")],
    pathex=[str(ROOT / "src"), str(ROOT / "web"), str(ROOT / "scripts")],
    binaries=[], datas=datas,
    hiddenimports=collect_submodules("statsplusplus") + legacy + ["webview.platforms.cocoa" if sys.platform == "darwin" else "webview.platforms.edgechromium"],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "gtk", "gi", "tkinter", "pytest", "IPython", "matplotlib"],
    noarchive=False)
pyz = PYZ(a.pure)
if sys.platform == "win32":
    # The browser-downloaded ZIP can mark each extracted DLL as internet-origin.
    # .NET Framework then rejects Python.Runtime.dll before the window opens.
    # The native GUI instead unpacks its own dependencies via PyInstaller's
    # one-file bootloader, retaining Windows' normal executable trust prompts.
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="OOTP Dominator",
              debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
              console=False, icon=str(ROOT / "web/static/assets/favicon.ico"))
    # Keep the console worker onedir: frequent jobs need not unpack a second
    # bundle, and the worker does not initialize the Windows GUI/CLR.
    worker = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Dominator Worker", console=True,
                 debug=False, strip=False, upx=False)
    coll = COLLECT(worker, a.binaries, a.datas, strip=False, upx=False, name="OOTP Dominator")
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="OOTP Dominator", debug=False,
              bootloader_ignore_signals=False, strip=False, upx=False, console=False)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="OOTP Dominator")
if sys.platform == "darwin":
    app = BUNDLE(coll, name="OOTP Dominator.app", bundle_identifier="net.dominator.desktop",
                 info_plist={"CFBundleName": "OOTP Dominator", "CFBundleShortVersionString": "1.14.0",
                             "NSHighResolutionCapable": True,
                             "NSLocalNetworkUsageDescription": "Read league snapshots from your selected network folder.",
                             "NSDocumentsFolderUsageDescription": "Import league files selected by you.",
                             "NSDownloadsFolderUsageDescription": "Import and save league backups selected by you."})
