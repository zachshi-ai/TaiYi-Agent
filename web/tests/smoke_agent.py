"""Browser to model integration with a local OpenAI-compatible HTTP fixture.

Install taiyi[live] and Playwright, then run python web/tests/smoke_agent.py.
The model fixture can respond only after observing the real document tools.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from taiyi.cli import bundled_ui
from taiyi.config import TaiyiConfig
from taiyi.gateway import GatewayApp
from taiyi.gateway.core import build_gateway_from_config
from taiyi.gateway.server import make_server


@contextmanager
def serve(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def tool(name, /, **args):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": name, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }]}


def main():
    turns = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer test-only"
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert data["model"] == "test-model"
            turns.append(data)
            last = data["messages"][-1]
            if len(turns) == 1:
                assert last["role"] == "user" and "概括会议目标" in last["content"]
                assert "交付记录.md" in last["content"] and "序号 A739" not in last["content"]
                msg = tool("read_file", name="交付记录.md")
            elif len(turns) == 2:
                assert last["tool_call_id"] == "read_file" and "序号 A739" in last["content"]
                msg = tool("save_artifact", name="验收.md", content="# 验收报告\n\n序号 A739 通过。")
            else:
                assert last["tool_call_id"] == "save_artifact" and "已生成" in last["content"]
                msg = {"role": "assistant", "content": "验收报告已经生成，请核对序号。"}
            raw = json.dumps({"choices": [{"message": msg}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with serve(ThreadingHTTPServer(("127.0.0.1", 0), Model)) as endpoint, tempfile.TemporaryDirectory() as tmp:
        config = TaiyiConfig(base_dir=tmp, provider="openai_compat", base_url=endpoint + "/v1",
                             model="test-model", api_key="test-only")
        app = GatewayApp(build_gateway_from_config(config))
        with serve(make_server(app, port=0, static_dir=bundled_ui())) as url, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("TAIYI_TEST_CHROMIUM"))
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(error))
            page.set_default_timeout(8000)
            page.goto(url + "/plugins")
            page.get_by_role("button", name="预览技能示例").click()
            page.get_by_role("button", name="确认安装技能").click()
            expect(page.get_by_role("switch", name="技能 meeting-review")).to_be_checked()
            page.get_by_role("link", name="工作台", exact=True).click()
            page.get_by_role("button", name="模型 Agent").click()
            page.get_by_label("选择模型技能").select_option("meeting-review")
            expect(page.locator(".dk-disclosure")).to_contain_text(endpoint)
            page.get_by_label("选择文件").set_input_files({
                "name": "交付记录.md", "mimeType": "text/markdown", "buffer": "本周验收\n序号 A739 通过".encode(),
            })
            page.get_by_label("任务描述").fill("核对这份文件并导出一份验收报告。")
            page.get_by_role("button", name="开始执行").click()
            expect(page.get_by_role("status")).to_contain_text("已完成")
            with page.expect_download() as pending:
                page.get_by_role("button", name="导出 Word 验收.md").click()
            assert pending.value.suggested_filename == "验收.docx"
            with zipfile.ZipFile(pending.value.path()) as report:
                assert "序号 A739" in report.read("word/document.xml").decode()
            assert len(turns) == 3 and not errors
            assert all(b"test-only" not in p.read_bytes() for p in Path(tmp).rglob("*") if p.is_file())
            browser.close()
    print("Taiyi model browser smoke passed (local provider)")


if __name__ == "__main__":
    main()
