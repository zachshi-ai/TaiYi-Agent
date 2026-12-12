"""Exercise the same command parser as the installed entry point."""
import os
import socket
from types import SimpleNamespace

import pytest
import yaml

from taiyi import cli
from taiyi.config import load_config


@pytest.fixture(autouse=True)
def clean_profile(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("TAIYI_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)


def test_init_roundtrip_and_private_profile(tmp_path, capsys):
    assert cli.main(["init", "-y"]) == 0
    path = tmp_path / "taiyi.yaml"
    assert not path.stat().st_mode & 0o077
    assert cli.main(["init", "-y"]) != 0
    assert load_config(path).auth_tokens == ()
    settings = cli._defaults(str(tmp_path / "本机 #1: 空格"))
    settings.update(auth_tokens=['test"one'], api_key='00123 # literal')
    assert yaml.safe_load(cli._render_config(settings))["api_key"] == settings["api_key"]
    assert cli.main(["doctor", "--config", str(path)]) == 0
    assert "PASS" in capsys.readouterr().out


def test_first_run_persists_and_anchors_relative_paths(tmp_path):
    args = SimpleNamespace(port=0)
    cfg = cli._local_config(args, create=True)
    home = cli._home()
    assert cfg.base_dir == str(home)
    assert cfg.port == 0
    path = home / "taiyi.yaml"
    assert path.exists() and load_config(path).port == 8080
    path.write_text("operating_mode: quality\nbase_dir: data\nsandbox_dir: project\n")
    again = cli._local_config(SimpleNamespace(), create=True)
    assert again.base_dir == str(home / "data")
    assert again.sandbox_dir == str(home / "project")
    assert again.operating_mode == "quality"


def test_doctor_does_not_initialize_or_print_secrets(monkeypatch, capsys):
    monkeypatch.setenv("TAIYI_API_KEY", "private-secret")
    monkeypatch.setenv("TAIYI_AUTH_TOKENS", "private-token")
    assert cli.main(["doctor"]) == 0
    assert not cli._home().exists()
    monkeypatch.setenv("TAIYI_PORT", "private-port")
    assert cli.main(["doctor"]) == 2
    captured = capsys.readouterr()
    assert "private-" not in captured.out + captured.err


def test_external_listener_requires_auth_before_runtime_creation(monkeypatch, capsys):
    monkeypatch.setattr(cli, "build_gateway_from_config", lambda _: pytest.fail("built runtime"))
    for host in ("0.0.0.0", "localhost.example", "192.0.2.3"):
        assert cli.main(["serve", "--host", host]) == 2
    assert "TAIYI_AUTH_TOKENS" in capsys.readouterr().err
    monkeypatch.setenv("TAIYI_HOST", "0.0.0.0")
    assert cli.main(["serve"]) == 2
    monkeypatch.setenv("TAIYI_AUTH_TOKENS", "one")
    assert cli.main(["start", "--no-browser"]) == 2


def test_flags_override_environment_override_yaml(monkeypatch, tmp_path):
    path = tmp_path / "taiyi.yaml"
    path.write_text("port: 8081\nhost: localhost\nauth_tokens: [file-key]\n")
    monkeypatch.setenv("TAIYI_PORT", "8181")
    monkeypatch.setenv("TAIYI_AUTH_TOKENS", "env-key")
    monkeypatch.setenv("TAIYI_HOST", "0.0.0.0")
    monkeypatch.setenv("TAIYI_BASE_DIR", "/data")
    seen = []

    def capture(cfg):
        seen.append(cfg)
        raise OSError("stop before binding")

    monkeypatch.setattr(cli, "build_gateway_from_config", capture)
    assert cli.main(["serve"]) == 2
    assert seen[0].port == 8181 and seen[0].host == "0.0.0.0"
    assert seen[0].base_dir == "/data" and seen[0].auth_tokens == ("env-key",)
    assert cli.main(["serve", "--config", str(path), "--port", "0", "--token", "flag",
                     "--base-dir", "custom", "--operating-mode", "quality"]) == 2
    assert seen[1].port == 0 and seen[1].host == "0.0.0.0"
    assert seen[1].auth_tokens == ("flag",) and seen[1].base_dir == "custom"
    assert seen[1].operating_mode == "quality"


def test_busy_port_does_not_open_browser(monkeypatch):
    monkeypatch.setattr("webbrowser.open", lambda _: pytest.fail("opened wrong service"))
    with socket.socket() as used:
        used.bind(("127.0.0.1", 0))
        used.listen()
        assert cli.main(["start", "--port", str(used.getsockname()[1])]) == 2


def test_http_real_execution_requires_auth_even_on_loopback(monkeypatch):
    monkeypatch.setenv("TAIYI_EXECUTOR", "sandbox")
    monkeypatch.setattr(cli, "build_gateway_from_config", lambda _: pytest.fail("runtime created"))
    assert cli.main(["start", "--no-browser"]) == 2
    assert cli.main(["serve"]) == 2


def test_missing_environment_key_refuses_live_startup(monkeypatch, capsys):
    monkeypatch.setenv("TAIYI_PROVIDER", "openai_compat")
    monkeypatch.setenv("TAIYI_BASE_URL", "https://models.example/v1")
    monkeypatch.setenv("TAIYI_API_KEY_ENV", "TAIYI_TEST_MISSING")
    assert cli.main(["doctor"]) == 2
    assert cli.main(["run", "hello"]) == 2
    assert "api_key_env" in capsys.readouterr().err
