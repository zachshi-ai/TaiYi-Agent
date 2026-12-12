"""Scoped workbench tools operate on actual file content, with no host access."""
import csv
import io

import pytest

from taiyi.workbench.tools import TOOLS, execute


def _run(tool, content, filename="测试.csv", **opts):
    return execute(tool, {"name": filename, **opts}, {filename: content})


def test_contract_and_file_scope():
    assert set(TOOLS) == {
        "list_files", "read_file", "search", "outline", "compare_files",
        "extract_actions", "csv_clean", "csv_profile",
    }
    for spec in TOOLS.values():
        assert set(spec) == {"name", "description", "parameters"}
        parameters = spec["parameters"]
        assert parameters["type"] == "object"
        assert not parameters["additionalProperties"]
        assert set(parameters["required"]) <= parameters["properties"].keys()
        assert all(p["type"] in {"string", "integer"} for p in parameters["properties"].values())
    files = {"纪要/运营 排期.md": "下周一\n\n周三", "memo.txt": "Friday"}
    listing = execute("list_files", {}, files)
    assert "纪要/运营 排期.md" in listing and "3 行" in listing
    assert execute("read_file", {"name": "纪要/运营 排期.md", "start": 2, "limit": 2}, files) == "2: \n3: 周三"
    with pytest.raises(ValueError, match="未选中"):
        execute("read_file", {"name": "README.md"}, files)


@pytest.mark.parametrize("tool,args", [
    ("shell:echo", {}), ("list_files", {"url": "any"}), ("search", {}),
    ("read_file", {"name": "a", "start": True}), ("read_file", {"name": "a", "limit": 501}),
    ("read_file", {"name": "a", "start": 3}), ("search", {"query": " "}),
    ("csv_profile", {"name": "a", "deduplicate": "invalid"}),
])
def test_invalid_calls_fail_explicitly(tool, args):
    with pytest.raises(ValueError):
        execute(tool, args, {"a": "one\ntwo"})


@pytest.mark.parametrize("name", ["../test", "/absolute", r"C:\test", "a/../b", r"..\test", "line\nbreak"])
def test_reject_unsafe_file_names(name):
    with pytest.raises(ValueError):
        execute("read_file", {"name": name}, {name: "text"})


def test_search_is_literal_case_insensitive_and_limited_to_selected_names():
    files = {"方案 01": "AbC\nA.C\n", "方案 02": "a.c"}
    result = execute("search", {"query": "a.c", "name": "方案 01"}, files)
    assert "匹配 1 行" in result and "方案 01:2  A.C" in result
    assert "方案 02" not in result
    assert "匹配 0 行" in execute("search", {"query": "未找到"}, files)
    assert "匹配 2 行" in execute("search", {"query": "a.c"}, files)
    assert len(execute("search", {"query": "A"}, {"n": "A\n" * 200}).splitlines()) == 101


def test_clean_returns_complete_data_and_preserves_quoted_fields_and_negative_values():
    text = ('\ufeff 项目 , 金额 , 标注 \r\n'
            ' 甲 , 0.10 , "含,逗号"\r\n甲,0.10,"含,逗号"\r\n, ,\n'
            ' 乙, -42, "多行\n备注"\r\n')
    clean = _run("csv_clean", text)
    assert list(csv.reader(io.StringIO(clean))) == [
        ["项目", "金额", "标注"], ["甲", "0.10", "含,逗号"], ["乙", "-42", "多行\n备注"],
    ]
    raw = "编号\t内容\n" + "".join(f"{i}\t项目名称{i}\n" for i in range(6500))
    clean = _run("csv_clean", raw, "明细.tsv")
    assert len(list(csv.reader(io.StringIO(clean)))) == 6501
    assert clean.endswith("6499,项目名称6499\r\n")


def test_clean_keeps_formula_like_text_inert_including_headers():
    clean = _run("csv_clean", ' =1,备注\n  +2+3, -SUM(A1)\n @cmd,＝2\n')
    assert list(csv.reader(io.StringIO(clean))) == [
        ["'=1", "备注"], ["'+2+3", "'-SUM(A1)"], ["'@cmd", "'＝2"],
    ]


def test_grouping_with_exact_decimal_sums_blanks_and_deduplication():
    text = "部门,金额\n研发,0.1\n研发,0.2\n研发,0.2\n运营,\n销售,\"1,000.50\"\n\n"
    report = _run("csv_profile", text)
    assert "数据行 5，列数 2，空白行 1，重复行 1" in report
    assert "1001.00" in report
    groups = _run("csv_profile", text, group_by="部门", value="金额")
    assert "| 研发 | 3 | 0 | 0.5 |" in groups
    assert "| 运营 | 1 | 1 | — |" in groups
    assert "| 销售 | 1 | 0 | 1000.50 |" in groups
    unique = _run("csv_profile", text, group_by="部门", value="金额", deduplicate="yes")
    assert "去重后统计 4 行" in unique and "| 研发 | 2 | 0 | 0.3 |" in unique
    assert "| 研发 | 3 |" in _run("csv_profile", text, group_by="部门")
    assert "| 全部 | 5 | 1 | 1001.00 |" in _run("csv_profile", text, value="金额")


@pytest.mark.parametrize("text", ["", "A,A\n1,2", "A,\n1,2", "A,B\n1", 'A,B\n"unclosed', "A,B\n1,2,3"])
def test_invalid_table_is_never_silently_truncated(text):
    with pytest.raises(ValueError):
        _run("csv_clean", text)


def test_no_silent_coercion_of_bad_numeric_values_or_invented_column_names():
    with pytest.raises(ValueError, match="找不到列"):
        _run("csv_profile", "部门,数量\n运营,2", group_by="项目")
    for value in ("NaN", "1e999999999", "20%", "未结算"):
        with pytest.raises(ValueError, match="未计算合计"):
            _run("csv_profile", f"部门,金额\n运营,{value}", value="金额")


def test_action_candidates_retain_source_lines_and_only_explicit_metadata():
    text = ("# 会议\n2026年10月2日讨论项目\n"
            "TODO: 王琳负责整理测试报告，截止 2026-12-16。\n"
            "- [ ] @Alex check docs by Friday\n"
            "- [x] TODO: 本条已完成\n"
            "## 行动项\n- 补齐清单 | 数据待核实\n## 会议背景\n说明文字")
    result = _run("extract_actions", text, "周会.md")
    assert "周会.md" in result and "| 王琳 | 2026-12-16 | 第 3 行 |" in result
    assert "| Alex | Friday | 第 4 行 |" in result
    assert "补齐清单 \\| 数据待核实 | 未注明 | 未注明 | 第 7 行 |" in result
    assert "本条已完成" not in result and "说明文字" not in result
    assert "未找到" in _run("extract_actions", "会议记录，今日无待处理事项。")


def test_outline_skips_code_and_cites_actual_lines():
    text = "# 方案\n初稿\n~~~\n# 不是标题\n~~~\n## 时间\n明天\n"
    result = _run("outline", text, "内容.md")
    assert "第 1 行" in result and "第 6 行" in result
    assert "初稿" in result and "不是标题" not in result


def test_diff_preserves_the_requested_direction_and_final_newline():
    args = {"left": "旧", "right": "新"}
    report = execute("compare_files", args, {"旧": "v1\n", "新": "v2\n"})
    assert report.startswith("--- 旧\n+++ 新\n@@") and "-v1\n+v2" in report
    assert "No newline" in execute("compare_files", args, {"旧": "a", "新": "a\n"})
    assert "完全相同" in execute("compare_files", args, {"旧": "a", "新": "a"})


def test_refuse_excessive_comparison_cost_and_oversized_input():
    with pytest.raises(ValueError):
        execute("compare_files", {"left": "a", "right": "b"}, {"a": "x\n" * 2100, "b": "y\n" * 2100})
    with pytest.raises(ValueError):
        execute("read_file", {"name": "a"}, {"a": "a" * 4_000_001})


def test_meeting_skips_examples_and_discussion_of_an_empty_list():
    text = ("没有待办事项。\n暂无行动项\n~~~md\nTODO: 示例\n~~~\n"
            "## 行动项\n- 跟进风险\n预算讨论暂未得出结论\n")
    result = _run("extract_actions", text)
    assert "第 7 行" in result and "跟进风险" in result
    assert not any(phrase in result for phrase in ["示例", "没有待办", "暂无", "预算讨论"])


def test_search_preserves_real_snippet_and_read_marks_long_lines():
    files = {"memo.txt": "ß" * 9000 + "Task"}
    assert "Task" in execute("search", {"query": "task"}, files)
    assert "已截断" in execute("read_file", {"name": "memo.txt"}, files)


@pytest.mark.parametrize(("item", "owner", "when"), [
    ("张三负责周五前提交清单。", "张三", "周五"),
    ("请王琳在周五前完成联调", "王琳", "周五"),
    ("陈哲负责下周一提交报价单", "陈哲", "下周一"),
    ("由王琳负责整理测试报告，截止 2026-12-16。", "王琳", "2026-12-16"),
    ("麻烦 @Alex 在明天上午10点前发送邀请", "Alex", "明天上午10点"),
    ("李明负责跟进审批。", "李明", "未注明"),
])
def test_spoken_assignment_without_explicit_todo(item, owner, when):
    report = _run("extract_actions", "产品周会\n- " + item, "会议.md")
    assert item in report
    assert f"| {owner} | {when} | 第 2 行 |" in report


@pytest.mark.parametrize("item", [
    "张三不负责周五前提交清单。", "陈哲负责下周一提交报价单吗？", "请问张三在周五前完成联调了吗？",
    "王琳负责提交了报告。", "陈哲负责采购业务。", "周五前提交清单。", "由谁负责完成联调？",
    "如果王琳负责周五前完成联调，其他人就不用参与了。",
])
def test_questions_negations_and_general_roles_are_not_assignments(item):
    assert "未找到" in _run("extract_actions", item, "会议.md")
