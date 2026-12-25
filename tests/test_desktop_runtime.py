import sys
from pathlib import Path

import pytest

from statsplusplus import runtime


def test_configured_data_dir_is_independent_of_bundle(monkeypatch, tmp_path):
    monkeypatch.setenv("STATSPP_DATA_DIR", str(tmp_path / "persistent"))
    assert runtime.data_root() == tmp_path / "persistent"


def test_frozen_worker_uses_console_helper_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "OOTP Dominator.exe"))
    script = tmp_path / "bundle/src/statsplusplus/data/refresh.py"
    assert runtime.worker_command(script, "1956") == [str(tmp_path / "Dominator Worker.exe"),
        "--worker", "src/statsplusplus/data/refresh.py", "1956"]


def test_worker_dispatch_rejects_arbitrary_script():
    with pytest.raises(ValueError):
        runtime.worker_command(runtime.resource_root() / "scripts/other.py")
