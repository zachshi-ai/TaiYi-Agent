"""Run against the installed wheel or an editable checkout.

Install Playwright in the test environment and run 'playwright install chromium'
(or set TAIYI_TEST_CHROMIUM to a Chromium executable), then 'python web/tests/smoke.py'.
"""
from __future__ import annotations

import os
import zipfile
import secrets
import tempfile
import threading
from pathlib import Path

import yaml
from playwright.sync_api import Page, expect, sync_playwright

from taiyi.cli import bundled_ui
from taiyi.gateway import AuthPolicy, GatewayApp, build_gateway
from taiyi.gateway.server import make_server


def workbench(page: Page) -> None:
    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    def navigate(name):
        page.get_by_role("link", name=name, exact=True).click()

    def download(name):
        with page.expect_download(timeout=8000) as pending:
            click(name)
        assert pending.value.failure() is None
        return pending.value.path()

    expect(page.get_by_role("heading", name="工作台", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="配置模型 Agent")).to_be_visible()
    if os.getenv("DESK_CAPTURE"):
        page.screenshot(path="/tmp/desk-home.png")
    click("费用示例")
    click("开始执行")
    expect(page.get_by_role("status")).to_contain_text("已完成")
    expect(page.locator(".dk-task td").filter(has_text="1600")).to_be_visible()
    data = download("下载 清洗结果-01.csv").read_text(encoding="utf-8-sig")
    assert data.count("市场,设计,900") == 1 and "研发,测试,350" in data
    with zipfile.ZipFile(download("导出 Excel 清洗结果-01.csv")) as workbook:
        assert "物料" in workbook.read("xl/worksheets/sheet1.xml").decode()
    with zipfile.ZipFile(download("导出 Word 数据分析.md")) as document:
        assert "1600" in document.read("word/document.xml").decode()
    if os.getenv("DESK_CAPTURE"):
        page.screenshot(path="/tmp/desk-table.png", full_page=True)
    page.reload()
    click("继续处理")
    page.get_by_label("选择工具").select_option("search")
    page.get_by_label("任务描述").fill("云服务")
    click("开始执行")
    expect(page.locator(".dk-task .dk-prose")).to_contain_text("研发,云服务,1250")
    click("删除记录")
    click("确认删除")
    expect(page.get_by_role("button", name="会议示例")).to_be_visible()

    navigate("插件")
    expect(page.get_by_role("heading", name="插件管理")).to_be_visible()
    click("填入示例")
    click("预览步骤")
    click("确认安装")
    switch = page.get_by_role("switch", name="会议核查")
    expect(switch).to_be_checked()
    switch.click()
    expect(switch).not_to_be_checked()
    page.reload()
    expect(switch).not_to_be_checked()
    switch.click()
    expect(switch).to_be_checked()
    click("预览技能示例")
    click("确认安装技能")
    skill = page.get_by_role("switch", name="技能 meeting-review")
    expect(skill).to_be_checked()
    page.reload()
    expect(skill).to_be_checked()
    if os.getenv("DESK_CAPTURE"):
        page.screenshot(path="/tmp/desk-plugins.png")
    page.set_viewport_size({"width": 375, "height": 750})
    assert page.evaluate("document.documentElement.scrollWidth <= 375")
    navigate("工作台")
    page.get_by_label("选择文件").set_input_files({
        "name": "本周发布.md", "mimeType": "text/markdown",
        "buffer": "# 发布\n张三负责周五前提交清单。".encode(),
    })
    page.get_by_label("选择工具").select_option("meeting-kit")
    click("开始执行")
    expect(page.get_by_role("status")).to_contain_text("已完成")
    result = download("下载 meeting-kit.md").read_text(encoding="utf-8")
    assert "张三" in result and "周五" in result and "本周发布.md" in result
    assert page.evaluate("document.documentElement.scrollWidth <= 375")
    if os.getenv("DESK_CAPTURE"):
        page.screenshot(path="/tmp/desk-mobile.png", full_page=True)
    page.set_viewport_size({"width": 1280, "height": 780})
    navigate("对话")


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
    workbench(page)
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
    page.get_by_role("button", name="填入 DeepSeek 配置").click()
    expect(page.locator("#url")).to_have_value("https://api.deepseek.com")
    expect(page.locator("#model")).to_have_value("deepseek-flash")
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
