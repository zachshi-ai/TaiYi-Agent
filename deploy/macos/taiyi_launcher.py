"""Finder entry point for Taiyi. Keep all user data outside the app bundle."""
from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path


def _support_dir() -> Path:
    support = Path.home() / "Library" / "Application Support" / "Taiyi"
    support.mkdir(mode=0o700, parents=True, exist_ok=True)
    return support


class LaunchError(Exception):
    """An actionable message that is safe to show even with secrets in the YAML."""


def _load_settings(support: Path):
    from taiyi.cli import default_config_text
    from taiyi.config import load_config, validate_listener, write_config_text

    path = support / "taiyi.yaml"
    if not path.exists():
        write_config_text(path, default_config_text(base_dir=str(support)))
    # Apply env overrides on the first launch too. Never replace a broken config.
    cfg = load_config(path)
    if cfg.host not in ("127.0.0.1", "localhost"):
        raise LaunchError("桌面版仅支持本机访问，请将 host 设为 127.0.0.1。")

    try:
        validate_listener(cfg)
    except ValueError as exc:
        raise LaunchError("真实执行需要访问令牌，请先在配置文件中设置 auth_tokens。") from exc

    # A Finder launch has no useful working directory. Resolve relative paths
    # against Application Support, including paths from older config files.
    def local(value: str) -> str:
        return str(support / Path(value).expanduser())

    cfg.base_dir = local(cfg.base_dir or ".")
    if cfg.sandbox_dir:
        cfg.sandbox_dir = local(cfg.sandbox_dir)
    for field in ("rules_dirs", "scenarios_dirs", "skills_dirs"):
        setattr(cfg, field, tuple(local(item) for item in getattr(cfg, field)))
    return cfg


def _create_server(support: Path):
    from taiyi.cli import bundled_ui
    from taiyi.gateway import AuthPolicy, GatewayApp, build_gateway_from_config
    from taiyi.gateway.server import make_server

    try:
        static = bundled_ui()
    except FileNotFoundError as exc:
        raise LaunchError("找不到内置网页，请重新安装 Taiyi。") from exc
    cfg = _load_settings(support)
    app = GatewayApp(build_gateway_from_config(cfg), auth=AuthPolicy(tuple(cfg.auth_tokens)))
    app.config_path = cfg.config_path
    try:
        return make_server(app, host="127.0.0.1", port=cfg.port, static_dir=static)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise LaunchError(
                f"端口 {cfg.port} 已被占用。请退出占用端口的程序，或修改配置中的 port 后重试。"
            ) from exc
        raise


def _report_failure(message: str) -> None:
    message += "\n配置文件位于 ~/Library/Application Support/Taiyi/taiyi.yaml"
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    if sys.platform == "darwin" and os.environ.get("TAIYI_NO_BROWSER") != "1":
        # A double-click launch has no terminal. Pass the text as data to a
        # fixed AppleScript, without interpolating the message into source.
        subprocess.run([
            "/usr/bin/osascript", "-e", 'on run argv\n'
            'display alert "Taiyi 无法启动" message (item 1 of argv) as critical\n'
            'end run', message,
        ], check=False)


def main() -> int:
    try:
        server = _create_server(_support_dir())
    except LaunchError as exc:
        _report_failure(str(exc))
        return 1
    except Exception as exc:
        # YAML parser errors can include the entire line containing an API key.
        _report_failure(f"请检查配置和数据目录的读写权限。错误类型为 {type(exc).__name__}。")
        return 1

    with server:
        # make_server has bound and activated our own socket at this point.
        url = f"http://127.0.0.1:{server.server_port}/"
        previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            if os.environ.get("TAIYI_NO_BROWSER") != "1":
                threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == "__main__":
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    sys.exit(main())
