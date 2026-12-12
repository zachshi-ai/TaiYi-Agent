"""Offline workflows integrate with the same pure tools used by model calls."""
from __future__ import annotations

import pytest

from taiyi.workbench.local import run_local
from taiyi.workbench.tools import execute


def run(prompt, files, *, workflow="auto"):
    outputs, calls = {}, []

    def invoke(tool, args):
        calls.append((tool, args))
        if tool != "save_artifact":
            return execute(tool, args, files)
        assert args["name"] not in outputs
        outputs[args["name"]] = args["content"]
        return "ok"

    answer = run_local(prompt, list(files), invoke, workflow=workflow)
    return answer, outputs, calls


def test_meeting_multiple_files_and_uncertain_items():
    files = {"深圳周会.md": "# 产品周会\n- 待办：更新原型，负责人：小何，截止：周五",
             "研发记录.txt": "测试\nTODO: 排查延迟"}
    answer, outputs, calls = run("整理会议并提取行动项，标注负责人、截止时间和来源。", files)
    assert [tool for tool, _ in calls] == ["extract_actions", "outline"] * 2 + ["save_artifact"]
    assert "小何" in answer and "周五" in answer
    report = outputs["会议行动项.md"]
    assert "深圳周会.md" in report and "研发记录.txt" in report
    assert "第 2 行" in report and "未注明" in report and "排查延迟" in report


@pytest.mark.parametrize("prompt", [
    "清洗表格并按部门汇总金额，导出明细和分析报告。",
    "按「部门」分组，并统计“金额”的总和，再清洗表格。",
    "clean CSV, sum 金额 by 部门",
    "clean CSV, group by 部门 and sum 金额",
])
def test_table_groups_after_deduplication(prompt):
    files = {"费用单.xlsx.csv": "部门,金额\n客服,12.5\n 客服,12.5\n研发,2\n客服,7.5\n"}
    answer, outputs, _ = run(prompt, files)
    assert set(outputs) == {"清洗结果-01.csv", "数据分析.md"}
    assert outputs["清洗结果-01.csv"].splitlines() == ["部门,金额", "客服,12.5", "研发,2", "客服,7.5"]
    assert "客服 | 2 | 0 | 20" in answer and "研发 | 1 | 0 | 2" in answer
    assert "去重后" in answer and "费用单.xlsx.csv" in outputs["数据分析.md"]


def test_table_count_preserves_all_records_by_default():
    files = {"甲.tsv": "区域\t数值\n华南\t1\n华南\t1", "乙.csv": "区域,数值\n华东,500", "备注.txt": "不要统计"}
    answer, outputs, _ = run("按区域计数", files)
    assert "华南 | 2" in answer and "华东 | 1" in answer and "跳过 1" in answer
    assert outputs["清洗结果-01.csv"].splitlines() == ["区域,数值", "华南,1"]
    assert "华东" in outputs["清洗结果-02.csv"]


def test_bad_column_does_not_publish_half_the_results():
    files = {"一月.csv": "区域,金额\n华南,1", "二月.csv": "区域,费用\n华东,2"}
    calls = []

    def invoke(tool, args):
        calls.append(tool)
        return execute(tool, args, files)

    with pytest.raises(ValueError, match="金额"):
        run_local("按区域汇总金额", list(files), invoke)
    assert "save_artifact" not in calls


@pytest.mark.parametrize(("prompt", "workflow"), [
    ("搜索“交付 风险”并标注来源", "auto"),
    ("请在文档中查找：交付 风险，标注行号。", "auto"),
    ("search for 交付 风险", "auto"),
    ("交付 风险", "search"),
])
def test_search_with_citations(prompt, workflow):
    files = {"项目.md": "# 阶段评估\n交付 风险", "简报.txt": "交付 风险"}
    answer, outputs, _ = run(prompt, files, workflow=workflow)
    assert "项目.md:2" in answer and "简报.txt:1" in outputs["检索结果.md"]


def test_search_empty_is_reported_honestly():
    answer, _, _ = run("不存在的词", {"快照.txt": "正常"}, workflow="search")
    assert "共匹配 0 行" in answer


def test_compare_keeps_selection_order_and_newline():
    answer, outputs, _ = run("对比这两个版本", {"B.txt": "调研\n", "A.txt": "上线\n"})
    assert "--- B.txt" in answer and "+++ A.txt" in answer
    assert outputs["版本对比.diff"].endswith("-调研\n+上线\n")


def test_outline_preserves_long_result_and_multiple_sources():
    answer, outputs, _ = run("生成文档提纲", {"一.md": "内容第一行\n" * 300, "二.md": "# 部署方案"})
    assert "节选" in answer and len(answer) < 1300
    report = outputs["文档提纲.md"]
    assert "第 300 行" in report and "二.md" in report and "部署方案" in report


@pytest.mark.parametrize(("prompt", "files", "workflow"), [
    ("", {"项目.md": "工作"}, "auto"),
    ("会议记录是什么？", {"项目.md": "工作"}, "auto"),
    ("怎么安装这个工具", {"项目.md": "工作"}, "auto"),
    ("不要整理会议纪要", {"项目.md": "工作"}, "auto"),
    ("清洗表格", {"项目.md": "工作"}, "auto"),
    ("整理会议", {}, "auto"),
    ("搜索", {"项目.md": "工作"}, "auto"),
    ("", {"项目.md": "工作"}, "unknown"),
    ("", {"项目.md": "工作"}, "compare"),
])
def test_unsupported_or_incomplete_tasks_do_not_run_tools(prompt, files, workflow):
    with pytest.raises(ValueError):
        run_local(prompt, list(files), lambda *_: pytest.fail("unexpected tool"), workflow=workflow)


def test_cancellation_propagates_without_saving_output():
    def interrupted(tool, args):
        assert tool == "extract_actions"
        raise InterruptedError

    with pytest.raises(InterruptedError):
        run_local("", ["项目.md"], interrupted, workflow="meeting")


def test_explicit_search_treats_command_words_as_literal_text():
    answer, _, _ = run("搜索服务", {"调研.txt": "服务\n搜索服务"}, workflow="search")
    assert "共匹配 1 行" in answer and "调研.txt:2" in answer
