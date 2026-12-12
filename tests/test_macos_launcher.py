"""Mac app entry point checks which also run in Linux CI."""
import importlib.util
import os
import socket
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parents[1] / "deploy" / "macos" / "taiyi_launcher.py"
spec = importlib.util.spec_from_file_location("taiyi_launcher", ENTRY)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


@pytest.fixture
def home(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("TAIYI_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TAIYI_NO_BROWSER", "1")
    return tmp_path / "Library" / "Application Support" / "Taiyi"


def test_first_run_uses_the_same_settings_as_relaunch(home, monkeypatch):
    monkeypatch.setenv("TAIYI_PORT", "8383")
    cfg = launcher._load_settings(launcher._support_dir())
    path = home / "taiyi.yaml"
    assert path.stat().st_mode & 0o077 == 0
    assert home.stat().st_mode & 0o077 == 0
    assert cfg.config_path == str(path)
    assert cfg.base_dir == str(home)
    assert cfg.sandbox_dir == str(home / "sandbox")
    assert cfg.port == 8383
    assert cfg.provider == "offline" and cfg.executor == "mock"
    monkeypatch.delenv("TAIYI_PORT")
    assert launcher._load_settings(home).port == 8080


def test_preserve_user_config_and_anchor_relative_paths(home):
    path = launcher._support_dir() / "taiyi.yaml"
    text = "base_dir: data\nsandbox_dir: work\nrules_dirs: [custom]\noperating_mode: quality\n"
    path.write_text(text)
    cfg = launcher._load_settings(home)
    assert cfg.base_dir == str(home / "data")
    assert cfg.sandbox_dir == str(home / "work")
    assert cfg.rules_dirs == (str(home / "custom"),)
    assert cfg.operating_mode == "quality"
    assert path.read_text() == text


def test_busy_port_never_opens_another_service(home, monkeypatch, capsys):
    monkeypatch.delenv("TAIYI_NO_BROWSER")
    monkeypatch.setattr(launcher.webbrowser, "open", lambda *_: pytest.fail("unexpected browser"))
    monkeypatch.setattr(launcher.subprocess, "run", lambda *args, **kwargs: None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = str(sock.getsockname()[1])
        monkeypatch.setenv("TAIYI_PORT", port)
        assert launcher.main() == 1
        assert port in capsys.readouterr().err


def test_reject_nonlocal_bind(home, monkeypatch):
    monkeypatch.setenv("TAIYI_HOST", "0.0.0.0")
    assert launcher.main() == 1


def test_broken_yaml_not_replaced_or_logged(home, capsys):
    path = launcher._support_dir() / "taiyi.yaml"
    broken = "api_key: [private-api-key"
    path.write_text(broken)
    assert launcher.main() == 1
    assert path.read_text() == broken
    assert "private-api-key" not in capsys.readouterr().err
