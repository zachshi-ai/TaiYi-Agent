"""Run with a clean venv's Python after installing the wheel, without pytest or Node."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

CLI = Path(sys.executable).with_name("taiyi")
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("TAIYI_", "PYTHON"))}
HTTP = build_opener(ProxyHandler({}))


@contextmanager
def gateway(root: Path, *, desktop: bool = False):
    log = root / "startup.log"
    args = ["start", "--no-browser"] if desktop else ["serve", "--config", "taiyi.yaml"]
    with log.open("w") as out, subprocess.Popen(
        [CLI, *args, "--port", "0"],
        cwd=root, env={**ENV, "HOME": str(root)}, stdout=out, stderr=subprocess.STDOUT,
    ) as proc:
        try:
            deadline = time.monotonic() + 30
            while proc.poll() is None and time.monotonic() < deadline:
                match = re.search(r"http://127\.0\.0\.1:[1-9]\d*", log.read_text())
                if match:
                    yield match.group()
                    return
                time.sleep(0.1)
            raise RuntimeError(f"Gateway did not start. Output: {log.read_text()}")
        finally:
            if proc.poll() is None:
                proc.terminate()
                assert proc.wait(timeout=20) == 0


def fetch(url, data=None):
    req = Request(url, data=json.dumps(data).encode() if data is not None else None,
                  headers={"Content-Type": "application/json"})
    with HTTP.open(req, timeout=15) as res:
        assert res.status == 200
        return res.read(), res.headers.get_content_type()


def smoke(root: Path):
    for args in (["--version"], ["init", "-y"], ["verify-skills"]):
        subprocess.run([CLI, *args], check=True, cwd=root, env=ENV, timeout=30)

    with gateway(root) as url:
        assert json.loads(fetch(url + "/healthz")[0])["status"] == "ok"
        html, mime = fetch(url + "/")
        assert mime == "text/html" and b'id="root"' in html
        assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html.decode())
        assert {"js", "css"} <= {asset.rsplit(".", 1)[1] for asset in assets}
        for asset in assets:
            body, mime = fetch(url + asset)
            assert body and ("javascript" in mime if asset.endswith(".js") else mime == "text/css")
        skills = json.loads(fetch(url + "/v1/skills")[0])["skills"]
        assert "git_safe_commit" in {s["name"] for s in skills if s["runtime_eligible"]}
        task = json.loads(fetch(url + "/v1/tasks", {"prompt": "commit my changes"})[0])
        assert (task["state"], task["execution_environment"]) == ("SIMULATED", "mock")
        fetch(url + "/v1/tasks", {"prompt": "hello", "session_id": "wheel-smoke"})
        held = json.loads(fetch(url + "/v1/tasks", {"prompt": "帮我生成上周周报", "scenario": "ops.report"})[0])
        assert held["state"] == "NEEDS_REVIEW" and held["approval_id"]
        pending = json.loads(fetch(url + "/v1/approvals")[0])["pending"]
        assert [p["approval_id"] for p in pending] == [held["approval_id"]]
    with gateway(root) as url:
        messages = json.loads(fetch(url + "/v1/sessions/wheel-smoke/messages")[0])["messages"]
        assert any(m["role"] == "user" for m in messages)
        assert json.loads(fetch(url + "/v1/approvals")[0])["pending"] == [dict(pending[0], recovered=True)]
        resumed = json.loads(fetch(url + "/v1/approvals/resolve", {
            "approval_id": held["approval_id"], "decision": "approve",
        })[0])
        assert resumed["task_id"] == held["task_id"] and resumed["state"] == "SIMULATED"
        assert json.loads(fetch(url + "/v1/approvals")[0])["pending"] == []
    with gateway(root) as url:
        assert json.loads(fetch(url + "/v1/approvals")[0])["pending"] == []
    with gateway(root, desktop=True) as url:
        profile = json.loads(fetch(url + "/v1/config")[0])
        assert Path(profile["config_path"]).resolve().is_relative_to(root.resolve())
        assert profile["saved"]["provider"] == "offline"
    subprocess.run([CLI, "doctor"], cwd=root, env={**ENV, "HOME": str(root)}, check=True, timeout=30)
    print("PASS: installed CLI, UI assets, Skill gates, simulation, approval recovery and persistence")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="taiyi smoke ") as directory:
        smoke(Path(directory))
