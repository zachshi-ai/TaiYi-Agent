"""Check a fresh Mac app install and relaunches without opening a browser.

Run with the system's Python 3. No repository imports or dependencies are needed
for the default (packaged app) test. --source exercises the same flow on Linux.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def running(command, home):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TAIYI_", "PYTHON"))}
    env.update(HOME=str(home), TAIYI_NO_BROWSER="1", TAIYI_PORT=str(port))
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, method="GET", body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with client.open(req, timeout=5) as res:
            payload = res.read()
            if res.headers.get_content_type() == "application/json":
                return json.loads(payload)
            return payload.decode("utf-8")

    proc = subprocess.Popen(command, cwd=home, env=env)
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Taiyi exited during startup with status {proc.returncode}")
            try:
                if request("/healthz")["status"] == "ok":
                    break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            raise TimeoutError("Taiyi failed to become healthy within 45s")
        yield request
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
    if proc.returncode != 0:
        raise RuntimeError(f"Taiyi exited with status {proc.returncode}")


def smoke(command, home: Path) -> None:
    support = home / "Library" / "Application Support" / "Taiyi"
    path = support / "taiyi.yaml"
    with running(command, home) as request:
        cfg = request("/v1/config")
        assert Path(cfg["config_path"]) == path and Path(cfg["base_dir"]) == support
        assert path.is_file() and not path.stat().st_mode & 0o077
        assert cfg["provider"] == "offline" and cfg["operating_mode"] == "balanced"
        html = request("/")
        assert '<div id="root">' in html
        assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
        assert any(name.endswith(".js") for name in assets)
        assert any(name.endswith(".css") for name in assets)
        for name in assets:
            data = request(name)
            assert data.strip() and data != html, f"Missing asset {name}"
        skills = request("/v1/skills")["skills"]
        assert any(s["name"] == "git_safe_commit" and s["runtime_eligible"] for s in skills)
        task = request("/v1/tasks", "POST", {"prompt": "commit my changes"})
        assert task["state"] == "SIMULATED" and task["execution_environment"] == "mock"
        held = request("/v1/tasks", "POST", {"prompt": "帮我生成上周周报", "scenario": "ops.report"})
        assert held["state"] == "NEEDS_REVIEW" and held["approval_id"]
        pending = request("/v1/approvals")["pending"]
        assert [p["approval_id"] for p in pending] == [held["approval_id"]]
        saved = request("/v1/config", "PUT", {"operating_mode": "efficiency"})
        assert saved["restart_required"]

    assert (support / "taiyi.db").is_file() and (support / "iteration.db").is_file()
    with running(command, home) as request:
        assert request("/v1/config")["operating_mode"] == "efficiency"
        assert request("/v1/report")["tasks"] >= 1
        assert request("/v1/approvals")["pending"] == [dict(pending[0], recovered=True)]
        resumed = request("/v1/approvals/resolve", "POST", {
            "approval_id": held["approval_id"], "decision": "approve",
        })
        assert resumed["task_id"] == held["task_id"] and resumed["state"] == "SIMULATED"
        assert request("/v1/approvals")["pending"] == []
    with running(command, home) as request:
        assert request("/v1/approvals")["pending"] == []
    print("PASS: fresh launch, UI, Skill, simulated task, saved settings, approval recovery and exit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--app", type=Path, default=ROOT / "dist" / "Taiyi.app")
    group.add_argument("--source", action="store_true")
    args = parser.parse_args()
    if args.source:
        command = [sys.executable, str(Path(__file__).with_name("taiyi_launcher.py").resolve())]
    else:
        command = [str(args.app.resolve() / "Contents" / "MacOS" / "Taiyi")]
    with tempfile.TemporaryDirectory(prefix="taiyi install ") as directory:
        smoke(command, Path(directory).resolve())
