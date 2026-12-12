"""Run against the installed wheel or an editable checkout.

Install Playwright in the test environment and run 'playwright install chromium'
(or set TAIYI_TEST_CHROMIUM to a Chromium executable), then 'python web/tests/smoke.py'.
"""
from __future__ import annotations

import os
import secrets
import tempfile
import threading
from pathlib import Path

import yaml
from playwright.sync_api import Page, expect, sync_playwright

from taiyi.cli import bundled_ui
from taiyi.gateway import AuthPolicy, GatewayApp, build_gateway
from taiyi.gateway.server import make_server


def exercise(page: Page, url: str, token: str, path: Path) -> None:
    errors, external, tasks = [], [], []
    page.on("pageerror", lambda error: errors.append(error))
    page.on("request", lambda req: external.append(req.url) if not req.url.startswith(url) else None)
    page.on("request", lambda req: tasks.append(req.post_data_json) if req.url == url + "v1/tasks" else None)
    page.add_init_script("localStorage.setItem('taiyi_token', 'legacy')")
    page.goto(url)
    field = page.locator("#token")
    expect(field).to_be_visible()
    assert not page.evaluate("localStorage.getItem('taiyi_token')")
    field.fill("invalid")
    field.press("Enter")
    expect(page.get_by_role("alert")).to_contain_text("令牌无效")
    assert not page.evaluate("sessionStorage.getItem('taiyi_token')")
    field.fill(token)
    field.press("Enter")
    expect(page.get_by_role("heading", name="对话 / 任务")).to_be_visible()
    page.reload()
    expect(page.locator(".mode-switch .active")).to_contain_text("效率")
    page.get_by_role("button", name="模拟提交代码").click()
    page.locator("textarea").press("Control+Enter")
    expect(page.get_by_text("SIMULATED", exact=True)).to_be_visible()
    assert len(tasks) == 1 and tasks[0]["expected_executor"] == "mock"
    assert tasks[0]["operating_mode"] == "efficiency"

    page.locator("textarea").fill("生成本周周报")
    page.get_by_role("button", name="发送", exact=True).click()
    expect(page.get_by_text("NEEDS_REVIEW", exact=True).first).to_be_visible()
    page.get_by_role("link", name="人工审批").click()
    expect(page.get_by_role("heading", name="生成本周周报")).to_be_visible()
    expect(page.get_by_text("模拟执行", exact=True)).to_be_visible()
    expect(page.locator(".steps")).to_contain_text("notify:feishu")
    expect(page.locator(".steps")).to_contain_text('["send","ops-team","weekly_report_v1.pdf"]')
    page.get_by_role("button", name="批准模拟").click()
    expect(page.get_by_role("status")).to_contain_text("SIMULATED")
    expect(page.get_by_text("没有待审批任务。")).to_be_visible()

    page.get_by_text("配置", exact=True).click()
    page.locator("#mode").select_option("quality")
    save = page.get_by_role("button", name="保存配置")
    save.click()
    expect(page.get_by_role("status")).to_contain_text("已保存")
    page.reload()
    expect(page.locator("#mode")).to_have_value("quality")
    expect(page.get_by_text("efficiency", exact=True)).to_be_visible()
    page.locator("#provider").select_option("openai_compat")
    page.fill("#url", "https://example.org/v1")
    page.fill("#key", "test-only")
    page.fill("#url", "https://example.com/v1")
    expect(page.locator("#key")).to_have_value("")
    page.fill("#key", "test-only")
    save.click()
    expect(page.get_by_role("status")).to_contain_text("已保存")
    expect(page.locator("#key")).to_have_value("")
    page.locator("#provider").select_option("ollama")
    expect(save).to_be_disabled()
    page.get_by_role("checkbox").check()
    save.click()
    expect(page.get_by_role("status")).to_contain_text("已保存")
    assert not yaml.safe_load(path.read_text(encoding="utf-8")).get("api_key")
    page.set_viewport_size({"width": 375, "height": 750})
    assert page.evaluate("document.documentElement.scrollWidth <= 375")
    page.get_by_role("button", name="退出登录").click()
    expect(field).to_be_visible()
    assert not page.evaluate("sessionStorage.getItem('taiyi_token')")
    assert not errors and not external, (errors, external)


def main() -> None:
    executable = os.getenv("TAIYI_TEST_CHROMIUM")
    for key in list(os.environ):
        if key.startswith("TAIYI_"):
            del os.environ[key]
    token = secrets.token_hex()
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
        path = Path(tmp) / "taiyi.yaml"
        path.write_text("operating_mode: efficiency\n", encoding="utf-8")
        gateway = build_gateway(base_dir=tmp, operating_mode="efficiency")
        app = GatewayApp(gateway, auth=AuthPolicy((token,)))
        app.config_path = str(path)
        with make_server(app, port=0, static_dir=bundled_ui()) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                browser = playwright.chromium.launch(executable_path=executable)
                exercise(browser.new_page(), f"http://127.0.0.1:{server.server_port}/", token, path)
                browser.close()
            finally:
                server.shutdown()
                thread.join()
    print("Taiyi browser smoke passed")


if __name__ == "__main__":
    main()
