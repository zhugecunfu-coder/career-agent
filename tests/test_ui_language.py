"""The English display mode: whole sentences are translated and user text is never changed."""
import re
from dataclasses import replace

import pytest

from career_agent import ui
from career_agent.contracts import Job
from career_agent.demo_adapters import DEMO_PROFILE
from career_agent.polishing import NOTE_PREFIX

CJK = re.compile(r"[一-鿿]")


@pytest.fixture
def english(monkeypatch):
    monkeypatch.setattr(ui.st, "session_state", {"ui_language": "English"})


@pytest.fixture
def chinese(monkeypatch):
    monkeypatch.setattr(ui.st, "session_state", {"ui_language": "中文"})


def test_user_text_is_kept_word_for_word(english):
    resume_line = "负责整理销售结果，用技术手段核对数据"  # contains 结果 and 技术, both in the dictionary
    shown = ui._t("**你的简历原文：**" + ui._raw(resume_line))
    assert shown.endswith(resume_line)
    assert not CJK.search(shown[: -len(resume_line)])
    assert ui._RAW not in shown


def test_marks_are_removed_in_chinese_mode(chinese):
    assert ui._t("当前岗位 " + ui._raw("Data Analyst")) == "当前岗位 Data Analyst"


@pytest.mark.parametrize("text", [
    "第 2 / 4 题",
    "**第 1 题**　技术题 · 🏢 真实面经 · Glassdoor (Singapore)",
    "Technical题 · 💡 通用题",
    "**批改：3 / 4 分**",
    "去「选择岗位」",
    "「搜索匹配岗位」没有完成",
    "润色了 2 条简历要点，1 条保留原句，每条都标了经历依据",
    "🕘 这个岗位的历史面试报告（共 3 次）",
    "请先在「选择岗位」选定一个岗位。",
    "经验/级别匹配：0/10（标题是 Senior、Lead 等高级职位，对初级求职者偏高）",
    "经验/级别匹配：7/10（要求 2–5 年经验）",
    "经验/级别匹配：4/10（要求至少 3 年经验）",
    "经验/级别匹配：10/10（初级岗位，不要求经验）",
    "职位名称匹配：30/40（职业类别相关度 100%；高级职位按 75% 计）",
    "（跳过了这次追问）",
    "**🔁 追问**",
    "回答几乎没有实质内容。",
    "按步骤讲一次：用了什么工具、做了哪几步、怎么确认结果是对的。",
    "挑一段真实经历，按情境、任务、行动、结果的顺序讲一次。",
    "Agent 从你的 11 条经历里，挑出了和「Data Analyst」最相关的 4 条。每一条都可以选择用润色版、保留原文，或者自己改。",
])
def test_sentences_with_numbers_are_fully_translated(english, text):
    assert not CJK.search(ui._t(text)), ui._t(text)


def test_one_character_entries_only_match_whole_strings(english):
    assert ui._t("无") == "None"
    assert "无法" in ui._t("无法判断")


@pytest.mark.parametrize("description, needs_visa", [
    ("Requirements: 5 years of experience with SQL and Tableau. Must be a Singapore citizen. "
     "Python is preferred. Monthly salary SGD 3000 - SGD 4000.", None),
    ("Entry level. Build dashboards in Power BI. Must have work authorization.", True),
])
def test_job_match_reasons_and_gaps_are_translated(english, description, needs_visa):
    import team_job_search

    job = Job("syn-1", "Example Co (synthetic)", "Data Analyst", "Unknown", description, "https://example.com/syn-1")
    prefs = replace(DEMO_PROFILE.preferences, role="Data Analyst", minimum_monthly_salary_sgd=2500,
                    needs_visa_sponsorship=needs_visa)
    match = team_job_search.SingaporeJobMatcher(source=object())._match(replace(DEMO_PROFILE, preferences=prefs), job)
    assert match is not None
    for text in (*match.match_reasons, *match.gaps):
        assert not CJK.search(ui._t(text)), text


@pytest.mark.parametrize("note", [
    "未配置 OpenAI，保留原句，没有改写。",
    "第 2 条的改写没有通过核实（可能改了数字或加了原文没有的内容），已保留原句。",
    "第 3 条原句已经清楚，没有改动。",
    "你的经历和这个岗位没有对得上的关键词，先放了第一条经历，请确认它是否相关。",
])
def test_tailoring_notes_are_translated(english, note):
    assert not CJK.search(ui._t("ℹ️ " + note)), note
    assert NOTE_PREFIX  # the page strips this prefix before showing a note


def test_question_labels_read_naturally(english):
    assert ui._t("**第 1 题**　Technical题 · 💡 通用题") == "**Question 1**　Technical question · 💡 General question"


def test_tracking_message_keeps_the_date(english):
    shown = ui._t("已登记「Data Analyst」：Applied。2026-12-16 会提醒你跟进。")
    assert shown == "Tracked “Data Analyst”: Applied. You will be reminded to follow up on 2026-12-16."


def test_own_resume_replaces_the_sample_id(monkeypatch):
    from career_agent.contracts import CandidateFact

    monkeypatch.setattr(ui, "_local_candidate_id", lambda: "local-test")
    own_facts = (CandidateFact("F01", "Synthetic line", "Synthetic line"),)
    assert ui._candidate_id_for(DEMO_PROFILE, own_facts) == "local-test"
    assert ui._candidate_id_for(DEMO_PROFILE, DEMO_PROFILE.facts) == DEMO_PROFILE.candidate_id
    mine = replace(DEMO_PROFILE, candidate_id="local-mine")
    assert ui._candidate_id_for(mine, own_facts) == "local-mine"
    assert ui._candidate_id_for(None, own_facts) == "local-test"


def test_later_pages_only_remind_about_an_unconfirmed_resume(english):
    from career_agent.workflow import ProgressStep, StepState

    steps = (
        ProgressStep("profile", StepState.DONE, False), ProgressStep("job", StepState.DONE, False),
        ProgressStep("materials", StepState.STARTED, False, "review"),
        ProgressStep("interview", StepState.READY, True), ProgressStep("application", StepState.READY, False),
    )
    materials = steps[2]
    assert ui._can_act_after(steps, materials, "模拟面试")
    assert ui._can_act_after(steps, materials, "投递追踪")
    assert not ui._can_act_after(steps, materials, "岗位发现")  # earlier page keeps the main button
    for text in (f"ℹ️ 「{ui.STEP_NAMES['materials']}」还没完成，不影响这一页的操作", ui.LATER_PAGE_REMINDERS["materials"]):
        assert not CJK.search(ui._t(text)), text
