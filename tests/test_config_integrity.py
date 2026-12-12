"""Configuration round trips, failure safety and the browser trust boundary."""
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml

from taiyi.config import load_config, save_config, write_config_text
from taiyi.gateway import AuthPolicy, GatewayApp, build_gateway, build_gateway_from_config
from taiyi.llm import OpenAICompatProvider


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("TAIYI_"):
            monkeypatch.delenv(key)


@pytest.fixture
def app(tmp_path):
    app = GatewayApp(build_gateway())
    app.config_path = str(tmp_path / "taiyi.yaml")
    return app


@pytest.mark.parametrize("bad", [
    "[]", "provider: onlien", "provider: openai_compat", "auth_tokens: secret",
    "auth_tokens: [null]", "auth_tokens: ['']", "auth_tokens: [secret]\nauth_tokens: []",
    "external_git_validation: 'false'", "sandbox_backend: typo", "executor: fake",
    "operating_mode: balance", "port: true", "port: 65536", "max_rounds: 0",
    "skills_dirs: ./oops", "base_url: https://user:secret@example.org",
    "base_url: https://example.org/?token=secret", "api_key: [secret",
])
def test_bad_config_never_silently_changes_policy_or_echoes_values(tmp_path, bad):
    path = tmp_path / "taiyi.yaml"
    path.write_text(bad)
    with pytest.raises(ValueError) as exc:
        load_config(path)
    assert "secret" not in str(exc.value)


def test_env_lists_and_invalid_values(monkeypatch):
    monkeypatch.setenv("TAIYI_AUTH_TOKENS", "one, two")
    assert load_config().auth_tokens == ("one", "two")
    monkeypatch.setenv("TAIYI_AUTH_TOKENS", ",")
    with pytest.raises(ValueError, match="auth_tokens"):
        load_config()
    monkeypatch.delenv("TAIYI_AUTH_TOKENS")
    monkeypatch.setenv("TAIYI_EXTERNAL_GIT_VALIDATION", "oops")
    with pytest.raises(ValueError, match="TAIYI_EXTERNAL_GIT_VALIDATION"):
        load_config()


def test_private_creation_and_update_preserve_unrelated_fields(tmp_path):
    path = tmp_path / "new" / "taiyi.yaml"
    write_config_text(path, "mode: workflow\napi_key: secret\ncustom: kept\n")
    with pytest.raises(FileExistsError):
        write_config_text(path, "{}")
    assert load_config(path).runtime_mode == "workflow"
    assert "secret" not in repr(load_config(path))
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
    save_config(path, {"mode": "agent"})
    assert yaml.safe_load(path.read_text())["custom"] == "kept"
    assert load_config(path).runtime_mode == "agent"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_racing_initializers_and_concurrent_web_edits(tmp_path):
    path = tmp_path / "settings.yml"

    def create(i):
        try:
            write_config_text(path, f"model: test-{i}")
        except FileExistsError:
            return None
        return f"test-{i}"

    with ThreadPoolExecutor(4) as pool:
        winners = [x for x in pool.map(create, range(8)) if x]
        assert winners == [load_config(path).model]
        fields = ("quality_model", "balanced_model", "efficiency_model")
        list(pool.map(lambda name: save_config(path, {name: name}), fields))
    assert all(getattr(load_config(path), name) == name for name in fields)
    assert list(tmp_path.iterdir()) == [path]


def test_failed_write_preserves_original_and_cleans_up(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    old = "api_key: secret\n"
    path.write_text(old)

    def fail(*_):
        raise OSError("disk error")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        save_config(path, {"model": "other"})
    assert path.read_text() == old
    assert list(tmp_path.iterdir()) == [path]


def test_malformed_file_refuses_overwrite(app, tmp_path):
    path = tmp_path / "taiyi.yaml"
    bad = "api_key: [secret"
    path.write_text(bad)
    status, body = app.handle("PUT", "/v1/config", {}, '{"model":"new"}')
    assert status == 400 and "secret" not in str(body)
    assert path.read_text() == bad


def test_gateway_json_and_metrics_requirements(app):
    app.auth = AuthPolicy(("secret",))
    auth = {"Authorization": "Bearer secret"}
    assert app.handle("GET", "/healthz", {}, "")[0] == 200
    for path in ("/metrics", "/v1/metrics.json"):
        assert app.handle("GET", path, {}, "")[0] == 401
        assert app.handle("GET", path, auth, "")[0] == 200
    for path, data in (
        ("/v1/tasks", "[]"), ("/v1/config/test", "null"), ("/v1/tasks", '{"prompt":42}'),
        ("/v1/chat/completions", '{"messages":[null]}'), ("/v1/tasks", "[" * 2000),
    ):
        assert app.handle("POST", path, auth, data)[0] == 400


def test_stale_browser_cannot_submit_to_another_executor(app):
    body = '{"expected_executor": "sandbox", "prompt": "commit my changes"}'
    assert app.handle("POST", "/v1/tasks", {}, body)[0] == 409
    assert app.handle("POST", "/v1/tasks", {}, body.replace("sandbox", "mock"))[0] == 200


def test_saved_values_are_distinct_from_runtime_and_never_contain_credentials(app):
    write_config_text(app.config_path, "auth_tokens: [private]\napi_key: secret\n")
    status, _ = app.handle("PUT", "/v1/config", {}, '{"api_key":"","operating_mode":"quality"}')
    assert status == 200
    assert load_config(app.config_path).api_key == "secret"
    status, config = app.handle("GET", "/v1/config", {}, "")
    assert status == 200
    assert config["operating_mode"] == "balanced"
    assert config["executor"] == "mock"
    assert config["saved"]["operating_mode"] == "quality"
    assert config["saved"]["api_key_set"] is True
    assert "secret" not in str(config) and "private" not in str(config)
    assert app.handle("PUT", "/v1/config", {}, '{"api_key":null}')[0] == 200
    assert load_config(app.config_path).api_key is None


def test_workflow_runtime_exposes_its_live_provider_through_router(tmp_path):
    path = tmp_path / "settings.yaml"
    write_config_text(path, "runtime_mode: workflow\nprovider: openai_compat\n"
                           "base_url: https://example.org/v1\napi_key: secret\n")
    app = GatewayApp(build_gateway_from_config(load_config(path)))
    status, body = app.handle("GET", "/v1/config", {}, "")
    assert status == 200 and body["provider"] == "live:openai_compat"
    assert body["api_key_set"] and "secret" not in str(body)


@pytest.mark.parametrize("changes", [
    {"auth_tokens": []}, {"executor": "sandbox"}, {"api_key_env": "HOME"},
    {"host": "0.0.0.0", "provider": "offline"}, {"runtime_mode": "unknown"},
    {"quality_model": []}, {"base_url": "https://new.example/v1", "api_key": ""},
])
def test_rejected_edits_do_not_partially_apply(app, changes):
    write_config_text(app.config_path, "api_key: secret\nbase_url: https://old.example/v1\n")
    assert app.handle("PUT", "/v1/config", {}, json.dumps(changes))[0] == 400
    cfg = load_config(app.config_path)
    assert cfg.base_url == "https://old.example/v1" and cfg.api_key == "secret"


def test_environment_key_cannot_be_redirected_or_used_in_probe(app, monkeypatch):
    monkeypatch.setenv("TAIYI_API_KEY", "private")
    write_config_text(app.config_path, "base_url: https://old.example/v1\n")
    body = '{"base_url":"https://new.example/v1","api_key":"replacement"}'
    assert app.handle("PUT", "/v1/config", {}, body)[0] == 400
    assert app.handle("GET", "/v1/config", {}, "")[1]["saved"]["api_key_managed"]
    keys = []

    def fake(self, *args):
        keys.append(self.api_key_set)
        raise RuntimeError("private replacement")

    monkeypatch.setattr(OpenAICompatProvider, "complete", fake)
    for payload in ('{"base_url":"https://new.example/v1"}', body):
        status, response = app.handle("POST", "/v1/config/test", {}, payload)
        assert status == 200 and not response["ok"]
        assert "private" not in str(response) and "replacement" not in str(response)
    assert keys == [False, True]


def test_file_can_defer_endpoint_to_environment_without_persisting_it(app, monkeypatch):
    monkeypatch.setenv("TAIYI_BASE_URL", "https://models.example/v1")
    write_config_text(app.config_path, "provider: openai_compat\n")
    assert load_config(app.config_path).base_url == "https://models.example/v1"
    assert app.handle("PUT", "/v1/config", {}, '{"operating_mode":"quality"}')[0] == 200
    status, response = app.handle("GET", "/v1/config", {}, "")
    assert status == 200 and response["saved"]["api_key_managed"]
    assert response["saved"]["base_url"] is None


def test_broken_external_edit_disables_form_but_not_runtime_status(app, tmp_path):
    (tmp_path / "taiyi.yaml").write_text("api_key: [secret")
    status, payload = app.handle("GET", "/v1/config", {}, "")
    assert status == 200 and payload["saved"] is None and payload["executor"] == "mock"
    assert "secret" not in str(payload)
