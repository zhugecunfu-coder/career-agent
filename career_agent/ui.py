"""Streamlit Web UI for SC6117 Career Agent (Module E - C & D Synced Edition)."""

import html
import json
import re
import sqlite3
import sys
import uuid
from dataclasses import asdict
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

# 确保项目根目录在 Python 搜索路径中，防止直接 streamlit run 时找不到 career_agent
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import streamlit as st

from career_agent.contracts import (
    ApplicationStatus,
    CandidateFact,
    ConfirmedProfile,
    DraftLine,
    JobPreferences,
    MaterialDraft,
    ReviewStatus,
)
from career_agent.demo_adapters import DEMO_PROFILE
from career_agent.integration import IntegrationError, load_adapters
from career_agent.llm import get_llm
from career_agent.matching_policy import MatchingPolicy, PRESETS
from career_agent.interview.evaluator import FEEDBACK_LANGUAGE
from career_agent.polishing import NOTE_PREFIX
from career_agent.profile_intake import ResumeReadError, extract_facts, read_resume
from career_agent.storage import SQLiteHistory
from career_agent.workflow import CareerWorkflow, ProgressStep, StepState, WorkflowError

DB_PATH = str(ROOT_DIR / ".career-agent.sqlite3")
PROFILE_CACHE_PATH = ROOT_DIR / ".career-agent-profile.json"
LOCAL_CANDIDATE_ID_PATH = ROOT_DIR / ".career-agent-candidate-id"  # add this file to .gitignore
MAX_RESUME_UPLOAD_BYTES = 10 * 1024 * 1024

# 界面显示用的中文名。数据库、命令行和测试仍使用英文原值。
REVIEW_LABELS = {"pending_review": "待审核", "approved": "已通过", "changes_requested": "需修改"}
STATUS_LABELS = {
    "planned": "计划投递", "applied": "已投递", "interviewing": "面试中",
    "offer": "已录用", "rejected": "未通过", "withdrawn": "已放弃",
}
DIMENSION_LABELS = {
    "technical": "技术", "behavioral": "行为", "situational": "情景",
    "motivation": "动机", "general": "通用",
}


# 岗位模块标出的待核实项：有的是招聘信息没写，有的是岗位有要求但档案里没确认。
UNKNOWN_FIELD_LABELS = {
    "monthly_salary_sgd": "月薪", "visa_sponsorship": "签证担保", "location": "工作地点",
    "preferred_area": "具体工作区域", "citizenship_eligibility": "公民身份要求",
    "work_authorization": "工作许可要求",
}


def _chip_row(title: str, items, kind: str) -> str:
    chips = "".join(f'<span class="chip chip-{kind}">{html.escape(str(i))}</span>' for i in items)
    return f'<div class="chip-row"><span class="chip-title">{title}</span>{chips}</div>'


# 岗位卡片：B 的匹配理由形如「标签：内容」。下面这些放在卡片上，其余收进「评分明细」。
# 认不出标签时（例如换了岗位模块或改了措辞）全部逐条显示，内容不会丢。
CARD_REASON_LABELS = ("职位名称匹配", "已确认技能匹配", "地点匹配", "经验/级别匹配")
SCORE_REASON_LABEL = "综合匹配评分"
DESCRIPTION_PREVIEW_CHARS = 220


SKILL_REASON_LABEL = "已确认技能匹配"


def _split_reasons(reasons) -> tuple[str | None, list[str], list[str]]:
    """把匹配理由分成 (综合评分, 「你具备」里列的技能, 收进「评分明细」的各项得分)。

    「你具备」只列你经历里有、岗位也要求的技能；职位、地点、经验这些是打分结果，
    不是你具备的东西，所以都放进评分明细。
    """
    score, card, other, have = None, [], [], []
    for reason in reasons:
        text = str(reason)
        label = text.split("：", 1)[0]
        if label == SCORE_REASON_LABEL:
            found = re.search(r"(\d+)/100", text)
            score = f"{found.group(1)}/100" if found else None
            if score is None:
                other.append(text)
        elif label in CARD_REASON_LABELS:
            card.append(text)
            if label == SKILL_REASON_LABEL:
                found = re.search(r"；匹配：(.+?)）\s*$", text)
                if found and found.group(1).strip() != "无":
                    have = [s.strip() for s in found.group(1).split(",") if s.strip()]
        else:
            other.append(text)
    if not card:  # 认不出任何标签（例如换了岗位模块）：全部显示在卡片上，内容不会丢
        return score, other, []
    return score, have, card + other


# 「需要核实」标签已经列出的字段，岗位模块在缺口里又写了一遍；卡片上只保留标签。
UNKNOWN_FIELD_GAPS = {
    "location": "基础工作地点未知", "preferred_area": "具体工作区域未知",
    "monthly_salary_sgd": "薪资未知", "visa_sponsorship": "签证担保未知",
    "citizenship_eligibility": "公民身份", "work_authorization": "工作许可",
}


def _real_gaps(gaps, unknown_fields) -> list[str]:
    repeated = [UNKNOWN_FIELD_GAPS[f] for f in unknown_fields if f in UNKNOWN_FIELD_GAPS]
    return [g for g in gaps if not any(key in g for key in repeated)]


def _line_list(title: str, items, kind: str) -> str:
    """一条一行的列表，用于「你具备」「你还缺少」。"""
    rows = "".join(f"<li>{html.escape(str(i))}</li>" for i in items)
    return f'<div class="line-list line-{kind}"><div class="line-title">{title}</div><ul>{rows}</ul></div>'


def _preview(text: str, limit: int = DESCRIPTION_PREVIEW_CHARS) -> str:
    """岗位描述的开头几行，在词边界截断。"""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0] if " " in text[:limit] else text[:limit]
    return cut.rstrip(",.;:，。；：") + " …"


# 岗位没写地点时，岗位模块给的占位文字。岗位数据源只有新加坡的岗位，所以显示成新加坡。
UNKNOWN_LOCATIONS = {"", "unknown", "location not specified", "not specified", "n/a", "none", "null", "-"}


def _location_text(location: str) -> str:
    if location.strip().casefold() in UNKNOWN_LOCATIONS:
        return "新加坡（具体地点未写明）"
    return location


def _is_synthetic_job(job) -> bool:
    return job.source_url.startswith("https://example.com/") or "(synthetic)" in job.company.casefold()


# ---------------------------------------------------------------------------
# Display language
# ---------------------------------------------------------------------------
# Internal workflow/page keys stay in Chinese so switching language never changes
# saved state. Only visible UI copy is translated.
_UI_EN = {
    # Navigation / pages
    "岗位发现": "Job Discovery",
    "简历润色": "Resume Tailoring",
    "模拟面试": "Mock Interview",
    "投递追踪": "Application Tracking",
    "确认档案": "Confirm Profile",
    "选择岗位": "Select Job",
    "润色简历": "Tailor Resume",
    "记录投递": "Track Application",
    "WORKSPACE": "WORKSPACE",
    "求职过程中的每一步，都有迹可循。": "Every step of your job search, clearly tracked.",
    "重新上传简历": "Upload New Resume",
    "换一份简历，或修改求职方向和城市": "Upload another resume or update your target role and city",
    "导航": "Navigation",

    # Status / dimensions
    "待审核": "Pending Review",
    "已通过": "Approved",
    "需修改": "Changes Requested",
    "计划投递": "Planned",
    "已投递": "Applied",
    "面试中": "Interviewing",
    "已录用": "Offer",
    "未通过": "Rejected",
    "已放弃": "Withdrawn",
    "有结果": "Result",
    "结果": "Result",
    "技术": "Technical",
    "行为": "Behavioral",
    "情景": "Situational",
    "动机": "Motivation",
    "通用": "General",
    "月薪": "Monthly salary",
    "签证担保": "Visa sponsorship",
    "工作地点": "Location",
    "具体工作区域": "Specific work area",
    "公民身份要求": "Citizenship requirement",
    "工作许可要求": "Work authorization requirement",

    # Workflow / agent
    "请先确认档案": "Confirm your profile first",
    "请先选定一个岗位": "Select a job first",
    "请先完成前面的步骤": "Complete the previous steps first",
    "已完成，可以回去查看或修改": "Completed. You can review or edit this step.",
    "可以让 Agent 搜索匹配岗位": "The Agent can search for matching jobs",
    "可以让 Agent 润色你的简历": "The Agent can tailor your resume",
    "可以让 Agent 准备第一道面试题": "The Agent can prepare the first interview question",
    "搜索匹配岗位": "Search for matching jobs",
    "润色你的简历": "Tailor your resume",
    "准备第一道面试题": "Prepare the first interview question",
    "上传简历，检查经历后确认档案": "Upload your resume, review your experience and confirm your profile",
    "从搜索结果中选一个岗位": "Choose a job from the search results",
    "逐条对照润色结果，选好每一条后确认简历": "Review each tailored item and confirm your resume",
    "点「开始面试」，逐题作答": "Select “Start Interview” and answer each question",
    "投递后记录状态，并设置跟进日期": "Record the application status and set a follow-up date",
    "Agent 正在执行…": "Agent is working…",
    "Agent 已完成，等你决定下一步": "Agent finished. Choose what to do next.",
    "Agent 下一步：": "Agent next: ",
    "这些步骤可以自动完成；做完后会停下来，由你": "These steps can be completed automatically. The Agent will stop and wait for you to ",
    "另外还在等你：": "Also waiting for you: ",
    "轮到你：": "Your turn: ",
    "这一步需要你本人确认，Agent 不会替你做决定。请在下方操作。": "This step needs your confirmation. The Agent will not decide for you. Continue below.",
    "这一步需要你本人确认，Agent 不会替你做决定。": "This step needs your confirmation. The Agent will not decide for you.",
    "可以先在这一页操作，之后再回去完成。": "You can use this page now and finish that step later.",
    "投递前记得回去确认简历：投递记录会关联你确认过的简历版本。":
        "Confirm your resume before you apply: the application record links to the version you confirm.",
    "✨ 润色我的简历": "✨ Tailor My Resume",
    "▶ 让 Agent 执行": "▶ Run Agent",
    "去「": "Go to “",
    "这个岗位的每一步都完成了": "Every step for this job is complete",
    "可以到「选择岗位」换一个岗位，Agent 会从材料开始重新准备。": "Choose another job and the Agent will prepare new materials for it.",
    "换一个岗位": "Choose Another Job",
    "现在需要你：": "Your next action: ",
    "Agent 已完成：": "Agent completed: ",
    "找到 ": "Found ",
    " 个匹配岗位": " matching jobs",
    "润色了 ": "Tailored ",
    " 条简历要点，每条都标了经历依据": " resume bullet points, each linked to supporting evidence",
    "准备好了第一道面试题": "The first interview question is ready",
    "没有完成": " could not be completed",

    # Page headers
    "发现适合你的岗位": "Discover Jobs That Fit You",
    "匹配理由、能力缺口和招聘来源，一目了然。": "See match reasons, skill gaps and job sources at a glance.",
    "按选定的岗位润色你的经历，逐条对照原文，由你决定用哪一版。": "Tailor your experience to the selected job, review each change and choose what to keep.",
    "面试练习室": "Interview Practice",
    "练习真实问题，记录反馈，持续提高。": "Practise real questions, review feedback and keep improving.",
    "申请进度中心": "Application Progress Center",
    "管理投递状态，及时跟进重要机会。": "Manage application statuses and follow up on important opportunities.",
    "当前岗位": "Current Job",
    "当前使用示例档案（演示用）。点左侧「重新上传简历」，换成你自己的简历。": "You are using the sample profile. Select “Upload New Resume” in the sidebar to use your own resume.",

    # Job discovery
    "↻ 重新搜索岗位": "↻ Search Again",
    "暂时没有找到匹配的岗位。可以点「↻ 重新搜索岗位」，或点左侧「重新上传简历」调整求职方向。": "No matching jobs found yet. Search again or upload a new resume to update your preferences.",
    "🧪 目前是示例岗位（合成数据），按你的经历关键词排序。接入真实岗位来源后会自动替换。": "🧪 These are sample jobs (synthetic data), ranked by keywords in your experience. They will be replaced when live job sources are connected.",
    "匹配评分 ": "Match Score ",
    "按规则计算，不代表录用概率": "Rule-based score; not a hiring probability",
    "🧪 合成数据": "🧪 Synthetic Data",
    "查看完整岗位描述": "View Full Job Description",
    "✅ 你具备": "✅ Your Strengths",
    "⚠️ 你还缺少": "⚠️ Skills to Build",
    "❓ 需要核实": "❓ Needs Verification",
    "暂无": "None yet",
    "暂未发现": "None identified",
    "无": "None",
    "评分明细": "Score Details",
    "查看原始招聘链接": "View Original Job Posting",
    "🎯 已选定": "🎯 Selected",
    "选这个岗位 →": "Select This Job →",
    "职位名称匹配": "Role title match",
    "已确认技能匹配": "Confirmed skills match",
    "地点匹配": "Location match",
    "经验/级别匹配": "Experience / level match",
    "综合匹配评分": "Overall match score",
    "新加坡（具体地点未写明）": "Singapore (specific location not listed)",
    "请先在「岗位发现」选择一个目标岗位，再开始简历润色。": "Please select a target job in Job Discovery before tailoring your resume.",
    "请先在「岗位发现」选择一个目标岗位，再开始模拟面试。": "Please select a target job in Job Discovery before starting a mock interview.",
    "前往岗位发现": "Go to Job Discovery",
    "已选定「": "Selected “",
    "」。下一步：润色你的简历，逐条对照原文。": "”. Next: tailor your resume and review each change.",
    "上一岗位的未完成面试已自动结束。": "The unfinished interview for the previous job has been closed.",

    # Onboarding
    "岗位方向": "Job Category",
    "上传简历": "Upload Resume",
    "你的求职助手": "Your Career Assistant",
    "先告诉我，<b>你想找什么样的岗位？</b>": "First, <b>what kind of role are you looking for?</b>",
    "我会按这个方向帮你筛选岗位、定制简历和求职信、准备模拟面试。每一步都可以返回修改。": "I’ll use your preferences to find jobs, tailor your resume and cover letter, and prepare mock interviews. You can go back and make changes at any step.",
    "最后一步，<b>上传你的简历</b>": "One last step: <b>upload your resume</b>",
    "我会从简历里整理出你的经历，然后直接为你找岗位。之后生成的每一句简历和求职信都会注明依据哪一条。": "I’ll extract your experience from the resume and use it to find relevant jobs. Every generated resume and cover-letter statement will be linked to its supporting evidence.",
    "岗位方向 *": "Job Category *",
    "点击选择你想找的岗位方向": "Choose the type of role you are looking for",
    "具体岗位": "Specific Role",
    "列表里没有？直接输入岗位名称": "Not listed? Enter a job title",
    "例如：Supply Chain Analyst": "e.g. Supply Chain Analyst",
    "目标城市 *": "Target City *",
    "列表里没有的城市可以直接输入": "You can enter a city that is not listed",
    "是否需要工作签证担保": "Do you need visa sponsorship?",
    "最低月薪（新币，选填，0 表示不限）": "Minimum monthly salary (SGD, optional; 0 means no minimum)",
    "暂不确定": "Not sure yet",
    "需要": "Yes",
    "不需要": "No",
    "下一步 →": "Next →",
    "请先选择或输入岗位": "Please select or enter a job title",
    "选择一个岗位方向和具体岗位后，就可以进入下一步。": "Choose a job category and a specific role to continue.",
    "← 不改了，回到工作台": "← Keep Current Details and Return",
    "不想填？先用示例档案体验": "Prefer not to fill this in? Try the Sample Profile",
    "已切换到示例档案（演示用）。": "Switched to the sample profile.",
    "支持 <b>PDF</b> 或 <b>Word（.docx）</b>，不超过 10MB。": "Supports <b>PDF</b> or <b>Word (.docx)</b>, up to 10 MB.",
    "支持 PDF 或 Word（.docx），不超过 10MB。": "Supports PDF or Word (.docx), up to 10 MB.",
    "已读取「": "Loaded “",
    "」，可以直接继续，或重新上传一份。": "”. You can continue or upload another file.",
    "没有文件？直接粘贴文字": "No File? Paste Resume Text",
    "简历文字": "Resume Text",
    "保留现有的 ": "Keep the existing ",
    " 条经历，直接进入工作台 →": " experience items and continue →",
    "已更新求职方向，经历保持不变。": "Job preferences updated; existing experience was kept.",
    "开始匹配岗位 →": "Find Matching Jobs →",
    "简历文件超过 10MB，请压缩文件后重新上传。": "The resume file exceeds 10 MB. Please compress it and upload again.",
    "请先上传简历文件，或展开「没有文件？直接粘贴文字」粘贴经历。": "Please upload a resume or expand “No File? Paste Resume Text” to paste your experience.",
    "正在从简历中提取经历…": "Extracting experience from your resume…",
    "正在拆分经历…": "Parsing experience…",
    "没有找到可以用的经历。请检查文件内容，或改用粘贴文字。": "No usable experience was found. Check the file or paste the resume text instead.",
    "已从简历整理出 ": "Extracted ",
    " 条经历并保存。": " experience items and saved them.",
    "未配置 OpenAI，已按行拆分出 ": "OpenAI is not configured. Parsed ",
    " 条经历。里面可能混有姓名、标题这类不是经历的行，建议配置 OpenAI 后重新上传。": " experience items by line. Some may be names or headings rather than experience. Configure OpenAI and upload again for better extraction.",
    "AI 提取这次没有成功，已按行拆分出 ": "AI extraction failed, so the resume was parsed by line into ",
    " 条经历。可以稍后点左侧「重新上传简历」再试一次。": " experience items. You can upload the resume again later.",
    "还没有选择求职方向，请点「← 上一步」先选择。": "No job preference selected. Select Back and choose a role first.",
    "← 上一步": "← Back",

    # Resume tailoring
    "点上方「✨ 润色我的简历」：Agent 会从你的经历里挑出和这个岗位最相关的几条，按岗位要求改写，然后逐条给你对照。": "Select “✨ Tailor My Resume” above. The Agent will choose the most relevant experience for this role, tailor it to the job requirements, and show each change for review.",
    "这一版简历已经确认。可以直接进入模拟面试，也可以继续修改后重新确认。": "This resume version is confirmed. You can start the mock interview or make further edits and confirm again.",
    "每一条都可以选择用润色版、保留原文，或者自己改。": "For each item, use the tailored version, keep the original, or edit it yourself.",
    "ℹ️ 改写功能正在接入，目前润色版与原文相同。": "ℹ️ The rewriting feature is being connected. The tailored version currently matches the original.",
    "📄 你的简历原文": "📄 Original Resume",
    "✨ 润色后": "✨ Tailored Version",
    "依据 ": "Evidence: ",
    "用润色版": "Use Tailored Version",
    "保留原文": "Keep Original",
    "自己改": "Edit Myself",
    "岗位要求了、但你的经历里还没写到的": "Job requirements not yet supported by your experience",
    "Agent 不会替你编这些内容。如果你确实有相关经历，把它写进简历后点左侧「重新上传简历」，再重新润色。": "The Agent will not invent experience. If you do have relevant experience, add it to your resume, upload it again, and tailor it again.",
    "↻ 重新润色": "↻ Tailor Again",
    "确认简历，进入模拟面试 →": "Confirm Resume and Start Mock Interview →",
    "简历已确认。下一步：模拟面试。": "Resume confirmed. Next: Mock Interview.",
    "✉️ 求职信（可选）": "✉️ Cover Letter (Optional)",
    "📑 完整预览与下载": "📑 Full Preview & Download",
    "⬇️ 下载 Markdown (.md)": "⬇️ Download Markdown (.md)",
    "⬇️ 下载纯文本 (.txt)": "⬇️ Download Plain Text (.txt)",
    "选择版本": "Choose Version",
    "历史版本（共 ": "Version History (",

    # Interview
    "🧪 测试题（合成数据）": "🧪 Test Question (Synthetic Data)",
    "📝 根据岗位描述生成": "📝 Generated from Job Description",
    "🏢 真实面经 · ": "🏢 Reported Interview Question · ",
    "💡 通用题": "💡 General Question",
    "追问": "Follow-up",
    "🗣️ **你的回答：**": "🗣️ **Your Answer:**",
    "批改：": "Evaluation: ",
    "✅ **做得好**": "✅ **Strengths**",
    "⚠️ **可以改进**": "⚠️ **To Improve**",
    "📖 参考答案（要点）": "📖 Reference Answer (Key Points)",
    "本轮总分": "Overall Score",
    "🔻 薄弱环节": "🔻 Areas to Improve",
    "💡 怎么改进": "💡 How to Improve",
    "✅ 做得好": "✅ Strengths",
    "逐题回顾（共 ": "Question-by-Question Review (",
    "主要问题：": "Main Gap: ",
    "#### 🎤 准备好了就开始": "#### 🎤 Ready? Let’s Begin",
    "共 **4 道题**，根据「": "There are **4 questions**, tailored to “",
    "」这个岗位和你的经历出题。每答完一题马上批改并给出参考答案；答得不完整时会追问一次，也可以跳过追问。": "” and your experience. Each answer is evaluated immediately with a reference answer. If it is incomplete, you’ll get one follow-up question, which you can skip.",
    "题目用英文作答更接近真实面试，中文也可以。每道题都会标明出处。": "Answering in English is closer to a real interview, but Chinese is also accepted. Every question includes its source.",
    "🎤 开始面试": "🎤 Start Interview",
    "你的回答": "Your Answer",
    "行为题建议按「情境 → 任务 → 行动 → 结果」讲；技术题讲清步骤、工具和怎么验证。": "For behavioral questions, use Situation → Task → Action → Result. For technical questions, explain your steps, tools and how you would verify the result.",
    "提交回答": "Submit Answer",
    "跳过追问，下一题": "Skip Follow-up and Continue",
    "正在批改…": "Evaluating…",
    "REPORT / 本轮面试报告": "REPORT / Interview Report",
    "↻ 再练一轮": "↻ Practice Another Round",
    "投出去了吗？登记后会自动关联你确认的简历版本。": "Have you applied? Your confirmed resume version will be linked automatically.",
    "✅ 我已投递": "✅ I Have Applied",
    "📌 加入计划投递": "📌 Add to Planned Applications",
    "↻ 重新开始面试": "↻ Restart Interview",
    "这个岗位的历史面试报告（共 ": "Previous Interview Reports for This Job (",
    "选择报告": "Choose Report",
    "开发测试：手工导入面经题目": "Developer Tool: Import Interview Questions",
    "每行一个字段：`Q`（题目）、`Type`（类型）、`Company`（公司）、`Source`（来源）、`Citation`（出处说明）或 `URL`（链接）。必须写明来源，以及链接或出处说明之一。": "One field per line: `Q` (question), `Type`, `Company`, `Source`, `Citation` or `URL`. A source and either a URL or citation are required.",
    "面经录入块": "Interview Question Import",
    "导入这组面经到题库": "Import These Questions",
    "已导入到题库。点「↻ 重新开始面试」或「再练一轮」即可抽到。": "Imported into the question bank. Restart the interview or practise another round to use them.",
    "导入失败：": "Import Failed: ",
    "档案里找不到这条经历，请检查编号。": "This experience item cannot be found in the profile. Check the fact ID.",
    "你的简历原文：": "Original Resume:",
    "📎 依据 ": "📎 Evidence ",

    # Application tracking
    "📄 投递的简历": "📄 Submitted Resume",
    "未关联": "Not Linked",
    "🎤 面试练习": "🎤 Interview Practice",
    "最近一次 ": "Most Recent ",
    "薄弱：": "Main Gap: ",
    "还没练习": "Not Practised Yet",
    "⏰ 下次跟进": "⏰ Next Follow-up",
    "未设置": "Not Set",
    "改成其他状态": "Change Status",
    "改跟进日期": "Edit Follow-up Date",
    "跟进日期": "Follow-up Date",
    "保存": "Save",
    "取消提醒": "Clear Reminder",
    "已取消跟进提醒。": "Follow-up reminder cleared.",
    "✉️ 跟进邮件": "✉️ Follow-up Email",
    "邮件草稿": "Email Draft",
    "标记已投递": "Mark as Applied",
    "进入面试": "Move to Interview",
    "拿到录用": "Mark as Offer",
    "请先到「岗位发现」选择一个目标岗位。": "Please select a target job in Job Discovery first.",
    "登记当前岗位：": "Track Current Job: ",
    "优先关联已通过审核的简历版本；若没有，则关联最近一版。标记「已投递」时，默认 ": "The approved resume version is linked first; otherwise, the latest version is used. When marked Applied, a follow-up reminder is set for ",
    " 天后提醒你跟进。": " days later.",
    "⏰ 该跟进了：": "⏰ Follow-up Due: ",
    "。可以在下面的卡片里生成跟进邮件，或者改跟进日期。": ". You can draft a follow-up email or change the follow-up date below.",
    "还没有投递记录。练完面试后点「我已投递」或「加入计划投递」，这里就会出现投递卡片。": "No applications tracked yet. Select I Have Applied or Add to Planned Applications to create an application card.",
    "APPLICATIONS / 我的投递": "APPLICATIONS / My Applications",
    "表格视图与导出": "Table View & Export",
    "岗位": "Job",
    "状态": "Status",
    "投递日期": "Application Date",
    "简历版本": "Resume Version",
    "导出投递记录 CSV": "Export Applications CSV",

    # Job/onboarding group names
    "数据分析与数据科学": "Data Analytics & Data Science",
    "软件开发与 IT": "Software Development & IT",
}


_UI_EN.update({'上传简历': 'Upload Resume', '岗位搜索': 'Job Search', '材料生成': 'Material Generation', '出题': 'Question Preparation', '面试反馈': 'Interview Feedback', '保留原文': 'Keep Original', '自己改': 'Edit Myself', '暂不确定': 'Not Sure Yet', '暂无': 'None Yet', '不知道': 'Unknown', '不需要': 'Not Required', '岗位方向': 'Career Direction', '目标城市': 'Target City', '具体岗位': 'Specific Role', '是否需要工作签证担保': 'Require Visa Sponsorship', '最低月薪（新币，选填，0 表示不限）': 'Minimum Monthly Salary (SGD, optional; 0 = no minimum)', '下一步 →': 'Next →', '← 上一步': '← Back', '← 不改了，回到工作台': '← Cancel and Return to Workspace', '不想填？先用示例档案体验': 'Try Sample Profile Instead', '开始匹配岗位 →': 'Find Matching Jobs →', '选择一个岗位方向和具体岗位后，就可以进入下一步。': 'Select a career direction and specific role to continue.', '点击选择你想找的岗位方向': 'Select your preferred career direction', '列表里没有？直接输入岗位名称': 'Not Listed? Enter a Role', '请先选择或输入岗位': 'Please select or enter a role', '岗位数据来自新加坡的招聘平台，目前只支持新加坡': 'Job data comes from Singapore job boards; only Singapore is currently supported', '先告诉我，<b>你想找什么样的岗位？</b>': 'First, <b>what kind of job are you looking for?</b>', '最后一步，<b>上传你的简历</b>': 'Final Step: <b>Upload Your Resume</b>', '你的求职助手': 'Your Career Assistant', '没有文件？直接粘贴文字': 'No File? Paste Your Resume Text', '简历文字': 'Resume Text', '选择版本': 'Select Version', '选择报告': 'Select Report', '查看完整岗位描述': 'View Full Job Description', '评分明细': 'Score Details', '选岗位': 'Choose Job', '选这个岗位 →': 'Select This Job →', '🎯 已选定': '🎯 Selected', '❓ 需要核实': '❓ Needs Verification', '✅ 你具备': '✅ Your Strengths', '⚠️ 你还缺少': '⚠️ Missing Skills', '查看原始招聘链接': 'View Original Job Posting', '匹配评分': 'Match Score', '按规则计算，不代表录用概率': 'Rule-based score, not a hiring probability', '合成数据': 'Synthetic Data', '审核材料': 'Review Materials', '回答面试题': 'Answer Interview Questions', '换一个岗位': 'Choose Another Job', '简历已确认。下一步：模拟面试。': 'Resume confirmed. Next: Mock Interview.', '↻ 重新润色': '↻ Tailor Again', '确认简历，进入模拟面试 →': 'Confirm Resume and Continue to Interview →', '**📄 你的简历原文**': '**📄 Original Resume**', '**✨ 润色后**': '**✨ Tailored Version**', '用润色版': 'Use Tailored Version', '这一版简历已经确认。可以直接进入模拟面试，也可以继续修改后重新确认。': 'This resume version is approved. Continue to the interview or revise and approve again.', 'ℹ️ 改写功能正在接入，目前润色版与原文相同。': 'ℹ️ Tailoring is being integrated; the tailored version currently matches the original.', '✉️ 求职信（可选）': '✉️ Cover Letter (Optional)', '📑 完整预览与下载': '📑 Full Preview & Downloads', '⬇️ 下载 Markdown (.md)': '⬇️ Download Markdown (.md)', '⬇️ 下载纯文本 (.txt)': '⬇️ Download Plain Text (.txt)', '🧪 测试题（合成数据）': '🧪 Test Question (Synthetic)', '📝 根据岗位描述生成': '📝 Generated from Job Description', '💡 通用题': '💡 General Question', '🏢 真实面经 · ': '🏢 Reported Interview Question · ', '#### 🎤 准备好了就开始': '#### 🎤 Ready to Begin?', '🎤 开始面试': '🎤 Start Interview', '↻ 重新开始面试': '↻ Restart Interview', '↻ 再练一轮': '↻ Practice Again', '你的回答': 'Your Answer', '提交回答': 'Submit Answer', '跳过追问，下一题': 'Skip Follow-up and Continue', '📖 参考答案（要点）': '📖 Reference Answer (Key Points)', '逐题回顾': 'Question-by-Question Review', '本轮总分': 'Overall Score', '🔻 薄弱环节': '🔻 Areas to Improve', '💡 怎么改进': '💡 How to Improve', '✅ 做得好': '✅ Strengths', '⚠️ 可以改进': '⚠️ Areas to Improve', '面试练习': 'Interview Practice', '开发测试：手工导入面经题目': 'Developer Testing: Import Interview Questions', '面经录入块': 'Interview Question Import', '导入这组面经到题库': 'Import Questions to Bank', '投出去了吗？登记后会自动关联你确认的简历版本。': 'Applied yet? Your approved resume version will be linked automatically.', '标记已投递': 'Mark as Applied', '进入面试': 'Move to Interview', '拿到录用': 'Received Offer', '跟进日期': 'Follow-up Date', '改跟进日期': 'Change Follow-up Date', '改成其他状态': 'Change Status', '取消提醒': 'Cancel Reminder', '📄 投递的简历': '📄 Submitted Resume', '🎤 面试练习': '🎤 Interview Practice', '⏰ 下次跟进': '⏰ Next Follow-up', '✉️ 跟进邮件': '✉️ Follow-up Email', '邮件草稿': 'Email Draft', '未关联': 'Not Linked', '还没练习': 'Not Practised Yet', '未设置': 'Not Set', '未关联（这个岗位有': 'Not linked (this job has', '最近一次': 'Latest', '主要问题': 'Main Issue', '薄弱': 'Weakness', '依据': 'Evidence', '你的简历原文：': 'Original Resume:', '选择语言': 'Choose Language', '正在批改…': 'Evaluating…', '导入失败：': 'Import Failed: ', '正在从简历中提取经历…': 'Extracting Experience from Resume…', '正在拆分经历…': 'Parsing Resume Experience…', '暂未发现': 'None Found', '投递日期': 'Application Date', '简历版本': 'Resume Version', '表格视图与导出': 'Table View & Export', '导出投递记录 CSV': 'Export Applications CSV', '请先确认档案。': 'Please confirm your profile first.', '请先输入你的回答。': 'Please enter your answer first.', '请先开始这个岗位的模拟面试。': 'Please start the mock interview for this job first.', '请先到「岗位发现」选择一个目标岗位。': 'Please select a target job in Job Discovery first.', '请先在「岗位发现」选择一个目标岗位，再开始模拟面试。': 'Please select a target job in Job Discovery before starting an interview.', '请先在「岗位发现」选择一个目标岗位，再开始简历润色。': 'Please select a target job in Job Discovery before tailoring your resume.', '请填写档案名称、目标岗位和目标城市。': 'Please provide a profile name, target role and city.', '请从最新的搜索结果里选择岗位。': 'Please select a job from the latest search results.', '请至少确认一条经历，并写上编号和简历原文。': 'Please confirm at least one experience item with its ID and original text.', '经历编号不能重复，请检查 F01、F02 等编号。': 'Experience IDs must be unique; check F01, F02, etc.', '找不到这份材料，请从列表里重新选择。': 'Material not found; please select it again.', '每一行都要引用档案里已有的经历编号，请检查编号后再试。': 'Every line must reference an existing experience ID; please check and retry.', '简历和求职信都至少要保留一行。': 'Keep at least one line in both the resume and cover letter.', '最低月薪要填正整数（新币）。': 'Minimum salary must be a positive integer in SGD.', '修改后的材料必须对应原来的岗位。': 'Revised materials must match the original job.', '面试模块返回的题目不完整，请重试。如果刚改过代码，请重启网页服务。': 'The interview module returned an incomplete question. Retry, or restart the app if code was changed.', '面试模块的反馈不完整，请再提交一次回答。': 'Interview feedback is incomplete. Please submit your answer again.', '简历文件超过 10MB，请压缩文件后重新上传。': 'Resume exceeds 10MB; compress it and upload again.', '没有找到可以用的经历。请检查文件内容，或改用粘贴文字。': 'No usable experience found. Check the file or paste your resume text.', '还没有选择求职方向，请点「← 上一步」先选择。': 'No career direction selected. Go back and choose one.', '请先上传简历文件，或展开「没有文件？直接粘贴文字」粘贴经历。': 'Upload a resume or expand the paste-text option.', '加载全组模块失败：': 'Failed to load team modules: ', '超时了，请重试。': 'Request timed out. Please try again.', '返回的结果不能用，请重试。': 'Invalid results returned. Please retry.', '档案里找不到这条经历，请检查编号。': 'Experience item not found in your profile. Check its ID.', '已取消跟进提醒。': 'Follow-up reminder cancelled.', '已切换到示例档案（演示用）。': 'Switched to sample profile (demo).', '暂时没有找到匹配的岗位。可以点「↻ 重新搜索岗位」，或点左侧「重新上传简历」调整求职方向。': 'No matching jobs found. Search again or upload a new resume to adjust your career direction.', '多数公开岗位没有写薪资和签证信息。这两项只在岗位写明时用来筛选，没写的会标为「需要核实」。': 'Many public job posts omit salary and visa information. These fields are filtered only when available; otherwise they are marked Needs Verification.', '题目用英文作答更接近真实面试，中文也可以。每道题都会标明出处。': 'Answering in English is closer to a real interview, but Chinese is also accepted. Each question shows its source.', '行为题建议按「情境 → 任务 → 行动 → 结果」讲；技术题讲清步骤、工具和怎么验证。': 'For behavioral questions, use Situation → Task → Action → Result. For technical questions, explain steps, tools and verification.', 'Agent 不会替你编这些内容。如果你确实有相关经历，把它写进简历后点左侧「重新上传简历」，再重新润色。': 'The Agent will not invent missing experience. If you have relevant experience, add it to your resume, upload it again and tailor it.', '生成完整版 Resume 与 Cover Letter 文本预览及导出内容。': 'Generate full resume and cover letter previews and export content.', '基于已保存的岗位信息生成礼貌 Follow-up 邮件草稿（严格零编造）。': 'Generate a polite follow-up email draft from saved job details without fabricating information.'})


_UI_EN.update({
    "我会按这个方向帮你筛选新加坡的初级岗位、润色简历、准备模拟面试。目前支持数据和软件两类方向。":
        "I’ll help you find entry-level jobs in Singapore, tailor your resume, and prepare for interviews. Currently supporting data and software roles.",
    "先告诉我，<b>你想找什么样的岗位？</b>":
        "First, tell me <b>what kind of job you want.</b>",
    "数据分析与数据科学": "Data Analytics & Data Science",
    "软件开发与 IT": "Software Development & IT",
    "岗位方向 *": "Career Direction *",
    "最低月薪（新币，选填，0 表示不限）": "Minimum Monthly Salary (SGD, optional; 0 = no minimum)",
    "不想填？先用示例档案体验": "Try a Sample Profile Instead",
    "选择一个岗位方向和具体岗位后，就可以进入下一步。":
        "Choose a career direction and a specific role to continue.",
    "你的求职助手": "Your Career Assistant",
    "上传简历": "Upload Resume",
    "岗位方向": "Career Direction",
})


_UI_EN.update({
    "整理了 ": "Prepared ",
    " 条简历要点（未改写，保留原句），每条都标了经历依据": " resume bullet points (original wording kept), each linked to supporting evidence",
    " 条简历要点（改写都没通过核实，保留原句），每条都标了经历依据": " resume bullet points (all rewrites failed verification, so original wording was kept), each linked to supporting evidence",
    " 条简历要点，": " resume bullet points, ",
    " 条保留原句，每条都标了经历依据": " kept in the original wording, each linked to supporting evidence",
    "🤖 由 OpenAI 判断答到了哪些要点并写反馈，分数按答到的要点数计算，仅供参考。":
        "🤖 OpenAI checks which key points your answer covers and writes feedback. The score is based on covered points and is for reference only.",
    "支持 PDF 或 Word（.docx），不超过 10MB。": "Supports PDF or Word (.docx), up to 10 MB.",
})


_UI_EN.update({
    # Copy that was missing or only partly translated
    "暂未匹配到岗位要求的技能": "No required skills matched yet",
    "按规则计算，不代表录用概率": "Rule-based score; not a hiring probability",
    "已选定": "Selected",
    "当前岗位　": "Current Job　",
    "Agent 已完成，等你决定下一步": "Agent finished. Choose what to do next.",
    "未配置 OpenAI，保留原句，没有改写。": "OpenAI is not configured, so the original wording was kept.",
    "未安装 OpenAI SDK，保留原句。": "The OpenAI SDK is not installed, so the original wording was kept.",
    "模型暂时不可用，保留原句。可以稍后点「重新润色」再试。":
        "The model is unavailable right now, so the original wording was kept. Try “Tailor Again” later.",
    "你的经历和这个岗位没有对得上的关键词，先放了第一条经历，请确认它是否相关。":
        "None of your experience shares keywords with this job, so the first item was used. Please check it is relevant.",
    # B: gaps shown on the job card
    "职位级别或经验要求需要人工确认": "Check the seniority or experience requirement yourself",
    "基础工作地点未知，资格待核实": "Work location not stated; check eligibility",
    "具体工作区域未知，需核实": "Work area not stated; please check",
    "岗位明确要求新加坡公民身份；当前档案未确认，须人工核实":
        "The job requires Singapore citizenship, which your profile does not confirm. Please check.",
    "岗位要求工作许可；当前档案未确认": "The job requires work authorisation, which your profile does not confirm",
    "签证担保未知：需要向雇主确认": "Visa sponsorship not stated: ask the employer",
    "数据来源：模拟职位（非真实招聘）": "Source: simulated job (not a real vacancy)",
    "签证资格：未知（招聘信息未明确说明是否提供签证担保）": "Visa: unknown (the posting does not say whether it sponsors visas)",
    "签证资格：符合（招聘信息明确提供签证担保）": "Visa: eligible (the posting offers visa sponsorship)",
    "签证信息：岗位明确不提供签证担保": "Visa: the posting says it does not sponsor visas",
    "签证信息：岗位明确提供签证担保": "Visa: the posting offers visa sponsorship",
    "请先在「选择岗位」选定一个岗位。": "Please select a job in “Select Job” first.",
    "（跳过了这次追问）": "(follow-up skipped)",
    "**🔁 追问**": "**🔁 Follow-up**",
    # Interview feedback for a near-empty answer, from interview/evaluator.py
    "回答几乎没有实质内容。": "The answer has almost no content.",
    "按步骤讲一次：用了什么工具、做了哪几步、怎么确认结果是对的。":
        "Walk through it step by step: which tools you used, what you did, and how you checked the result.",
    "挑一段真实经历，按情境、任务、行动、结果的顺序讲一次。":
        "Pick a real experience and tell it in order: Situation, Task, Action, Result.",
    # Resume upload errors from profile_intake.py
    "文件超过 10MB，请压缩后再上传。": "The file is over 10 MB. Please compress it and upload again.",
    "暂不支持旧版 .doc 文件，请在 Word 里另存为 .docx 或 PDF 后再上传。":
        "Old .doc files are not supported. Save it as .docx or PDF in Word, then upload again.",
    "只支持 PDF 和 Word（.docx）文件。": "Only PDF and Word (.docx) files are supported.",
    "没有读到文字。如果是扫描版或图片 PDF，请改用下方「直接粘贴文字」。":
        "No text was found. For a scanned or image PDF, paste the text below instead.",
    "这个 PDF 设置了密码，请去掉密码后再上传。": "This PDF is password-protected. Remove the password and upload again.",
    "PDF 文件无法打开，可能已损坏。": "The PDF cannot be opened; it may be damaged.",
    "Word 文件无法打开，可能已损坏，或不是 .docx 格式。": "The Word file cannot be opened; it may be damaged or not a .docx file.",
})

_DIMENSIONS_EN = {"技术": "Technical", "行为": "Behavioral", "情景": "Situational", "动机": "Motivation", "通用": "General"}
_EXPERIENCE_NOTES_EN = {
    "初级岗位，不要求经验": "entry-level role, no experience required",
    "初级或应届岗位信号": "entry-level or graduate role",
    "未找到明确经验年限，按中性分处理": "no years stated, so a neutral score",
    "标题是 Senior、Lead 等高级职位，对初级求职者偏高": "a Senior, Lead or similar title, above entry level",
}
_LOCATION_NOTES_EN = {
    "基础地点未知，需核实": "location not stated; please check",
    "符合偏好": "matches your preference",
    "仅符合基础地点，具体区域未匹配或未知": "city matches; area not matched or not stated",
}


def _join_numbers(text: str) -> str:
    return text.replace("、", ", ")


# Whole sentences with numbers or names in them, applied before the phrase list above.
_UI_EN_PATTERNS = tuple((re.compile(p), r) for p, r in (
    # Agent and workflow
    (r"「([^」]+)」没有完成", r"“\1” could not be completed"),
    (r"(\S+?)超时了，请重试。", r"\1 timed out. Please try again."),
    (r"(\S+?)返回的结果不能用，请重试。", r"\1 returned an unusable result. Please try again."),
    (r"找到 (\d+) 个匹配岗位", r"Found \1 matching jobs"),
    (r"润色了 (\d+) 条简历要点，(\d+) 条保留原句，每条都标了经历依据",
     r"Tailored \1 resume bullet points and kept \2 in the original wording, each linked to its evidence"),
    (r"润色了 (\d+) 条简历要点，每条都标了经历依据", r"Tailored \1 resume bullet points, each linked to its evidence"),
    (r"整理了 (\d+) 条简历要点（未改写，保留原句），每条都标了经历依据",
     r"Prepared \1 resume bullet points in the original wording (not rewritten), each linked to its evidence"),
    (r"整理了 (\d+) 条简历要点（改写都没通过核实，保留原句），每条都标了经历依据",
     r"Prepared \1 resume bullet points in the original wording (no rewrite passed the checks), each linked to its evidence"),
    (r"去「([^」]+)」", r"Go to “\1”"),
    (r"「([^」]+)」还没完成，不影响这一页的操作", r"“\1” is not finished yet, but you can still use this page"),
    # Resume tailoring
    (r"Agent 从你的 (\d+) 条经历里，挑出了和「(.+?)」最相关的 (\d+) 条。",
     r"From your \1 experience items, the Agent picked the \3 most relevant to “\2”. "),
    (r"已重新润色，生成了第 (\d+) 版。", r"Tailored again as version \1."),
    (r"🕘 历史版本（共 (\d+) 版）", r"🕘 Version History (\1 versions)"),
    (r"未关联（这个岗位有 (\d+) 版）", r"Not linked (this job has \1 versions)"),
    (r"第 (\d+) 条的改写没有通过核实（可能改了数字或加了原文没有的内容），已保留原句。",
     r"The rewrite of item \1 failed the checks (it may have changed a number or added something new), so the original was kept."),
    (r"第 (\d+) 条原句已经清楚，没有改动。", r"Item \1 already read clearly, so it was left unchanged."),
    (r"第 (\d+) 版", r"Version \1"),
    # Interview
    (r"第 (\d+) / (\d+) 题", r"Question \1 of \2"),
    (r"（第 ([\d、]+) 题）", lambda m: f"(Question {_join_numbers(m[1])})"),
    (r"第 (\d+) 题", r"Question \1"),
    (r"(技术|行为|情景|动机|通用)题", lambda m: f"{_DIMENSIONS_EN[m[1]]} question"),
    (r"(Technical|Behavioral|Situational|Motivation|General)题", lambda m: m[1] + " question"),
    (r"批改：(\d+) / 4 分", r"Score: \1 / 4"),
    (r"逐题回顾（共 (\d+) 题）", r"Question-by-Question Review (\1 questions)"),
    (r"🕘 这个岗位的历史面试报告（共 (\d+) 次）", r"🕘 Previous Interview Reports for This Job (\1)"),
    (r"第 (\d+) 次 · ", r"Round \1 · "),
    (r"最近一次 \*\*(\d+)/100\*\*（共 (\d+) 次）", r"Most recent **\1/100** (\2 rounds)"),
    # Application tracking
    (r"已更新为「([^」]+)」。", r"Updated to “\1”."),
    (r"已设好 (\S+) 跟进提醒，可以在卡片上修改。", r"Follow-up reminder set for \1. You can change it on the card."),
    (r"(\d{4}-\d{2}-\d{2}) 会提醒你跟进。", r" You will be reminded to follow up on \1."),
    (r"已登记「(.+?)」：(.+?)。", r"Tracked “\1”: \2."),
    (r"（已过 (\d+) 天）", r"(\1 days overdue)"),
    (r"今天（(.+?)）", r"Today (\1)"),
    (r"（还有 (\d+) 天）", r"(in \1 days)"),
    (r"跟进日期改为 (\S+)。", r"Follow-up date changed to \1."),
    # B: match reasons and gaps
    (r"综合匹配评分：(\d+)/100（模式 (\w+)；职位 (\d+) \+ 技能 (\d+) \+ 薪酬 (\d+) \+ 地点 (\d+) \+ 经验 (\d+)；不代表录用概率）",
     r"Overall match score: \1/100 (mode \2; role \3 + skills \4 + salary \5 + location \6 + experience \7; not a hiring probability)"),
    (r"职位名称匹配：(\d+)/(\d+)（职业类别相关度 (\d+%)）", r"Role title match: \1/\2 (role family relevance \3)"),
    (r"职位名称匹配：(\d+)/(\d+)（职业类别相关度 (\d+%)；高级职位按 75% 计）",
     r"Role title match: \1/\2 (role family relevance \3; senior title counted at 75%)"),
    (r"已确认技能匹配：(\d+)/(\d+)（(\d+)/(\d+) 项；匹配：(.*)）",
     lambda m: f"Confirmed skills match: {m[1]}/{m[2]} ({m[3]} of {m[4]} skills; matched: {'none' if m[5] == '无' else m[5]})"),
    (r"地点匹配：(\d+)/(\d+)（(.+?)）", lambda m: f"Location match: {m[1]}/{m[2]} ({_LOCATION_NOTES_EN.get(m[3], m[3])})"),
    (r"经验/级别匹配：(\d+)/(\d+)（要求至少 (\d+) 年经验）",
     r"Experience / level match: \1/\2 (asks for at least \3 years)"),
    (r"经验/级别匹配：(\d+)/(\d+)（要求 (\d+)–(\d+) 年经验）",
     r"Experience / level match: \1/\2 (asks for \3–\4 years)"),
    (r"经验/级别匹配：(\d+)/(\d+)（(.+?)）",
     lambda m: f"Experience / level match: {m[1]}/{m[2]} ({_EXPERIENCE_NOTES_EN.get(m[3], m[3])})"),
    (r"薪酬匹配：(\d+)/(\d+)（目标 SGD (\S+?)；未知，不给薪酬分）",
     lambda m: f"Salary match: {m[1]}/{m[2]} (target SGD {'not set' if m[3] == '未设置' else m[3]}; salary not stated, so no points)"),
    (r"薪酬匹配：(\d+)/(\d+)（目标 SGD (\S+?)；按明确月薪计算）",
     lambda m: f"Salary match: {m[1]}/{m[2]} (target SGD {'not set' if m[3] == '未设置' else m[3]}; from the stated monthly salary)"),
    (r"已知信息匹配度：([\d.]+%)（已确认 (\d+)/(\d+)）；信息覆盖率：(\d+%)",
     r"Match on known information: \1 (confirmed \2/\3); information coverage: \4"),
    (r"排序参考分：([\d.]+)/100（未知权重按中性估计；经典模式保留原排序）",
     r"Ranking score: \1/100 (unknown factors count as neutral; classic mode keeps the original order)"),
    (r"优先因素待核实：(.+)", lambda m: "Top-weighted factors to check: " + ", ".join(
        {"职位": "role", "技能": "skills", "薪酬": "salary", "地点": "location", "经验": "experience"}.get(x.strip(), x)
        for x in m[1].split(","))),
    (r"证据追溯：匹配技能来自已确认事实 (.+)", r"Evidence: matched skills come from confirmed facts \1"),
    (r"岗位要求但个人资料尚未确认的技能：(.+)", r"Required skills your profile does not show yet: \1"),
    (r"加分技能尚未确认：(.+)", r"Nice-to-have skills not shown yet: \1"),
    (r"薪资资格：未知（岗位未提供可核实的月薪；用户最低要求 SGD ([\d,]+)/月，需向雇主确认）",
     r"Salary: unknown (no monthly salary stated; your minimum is SGD \1/month, ask the employer)"),
    (r"薪资资格：符合（岗位明确月薪 SGD ([\d,]+)，达到最低要求 SGD ([\d,]+)/月）",
     r"Salary: meets your minimum (stated SGD \1/month; minimum SGD \2/month)"),
    (r"薪资信息：已知月薪 SGD ([\d,]+)（用户未设置最低薪资门槛）", r"Salary: SGD \1/month stated (no minimum set)"),
    (r"薪资未知：无法判断是否达到最低要求 SGD ([\d,]+)/月", r"Salary not stated: cannot tell whether it meets SGD \1/month"),
))

# Phrases replaced inside longer copy, longest first. Short entries only match a whole string.
_UI_EN_PHRASES = tuple(sorted(
    ((zh, en) for zh, en in _UI_EN.items() if len(zh) >= 3),
    key=lambda item: len(item[0]), reverse=True,
))


# Text the user or a job ad wrote (resume lines, job titles and descriptions, questions,
# answers) is wrapped in this invisible mark so the translation never changes it.
_RAW = "⁣"
# Chinese punctuation left between translated parts, e.g. 「…」 around a job title.
_FULL_WIDTH_PUNCTUATION = str.maketrans({
    "。": ". ", "；": "; ", "：": ": ", "，": ", ", "、": ", ", "（": " (", "）": ")", "「": "“", "」": "”",
})


def _raw(text) -> str:
    return f"{_RAW}{text}{_RAW}"


def _translate(text: str) -> str:
    if text in _UI_EN:
        return _UI_EN[text]
    for pattern, repl in _UI_EN_PATTERNS:  # whole sentences with numbers or names in them
        text = pattern.sub(repl, text)
    # Then known phrases, longest first so short ones do not break longer ones.
    # One-character entries such as 无 only match a whole string, never part of a word.
    for zh, en in _UI_EN_PHRASES:
        text = text.replace(zh, en)
    return text.translate(_FULL_WIDTH_PUNCTUATION).replace(". ”", ".”")


def _t(value):
    """Translate display copy only; internal stored values and marked user text stay unchanged."""
    if not isinstance(value, str):
        return value
    english = st.session_state.get("ui_language", "中文") == "English"
    if not english and _RAW not in value:
        return value
    parts = value.split(_RAW)
    if english:
        parts[::2] = [_translate(p) if p else p for p in parts[::2]]
    return "".join(parts)


def _install_language_hooks() -> None:
    """Translate common Streamlit display methods without changing app state values."""
    from streamlit.delta_generator import DeltaGenerator

    method_names = (
        # st.write is left out: it draws text through markdown, which is already translated.
        "markdown", "title", "header", "subheader", "caption",
        "info", "success", "warning", "error", "button", "radio",
        "selectbox", "multiselect", "pills", "text_input", "text_area",
        "number_input", "date_input", "file_uploader", "download_button",
        "expander", "popover", "spinner", "status", "metric", "toast",
        "form_submit_button", "progress", "checkbox", "toggle", "tabs", "segmented_control",
    )
    for name in method_names:
        original = getattr(DeltaGenerator, name, None)
        if not callable(original) or getattr(original, "_career_agent_i18n", False):
            continue

        @wraps(original)
        def translated(self, *args, __original=original, **kwargs):
            translate = st._career_agent_translate  # the current run's table, also after a code reload
            args = list(args)
            if args and isinstance(args[0], str):
                args[0] = translate(args[0])
            for key in ("label", "text", "help", "placeholder", "caption"):
                if isinstance(kwargs.get(key), str):
                    kwargs[key] = translate(kwargs[key])
            return __original(self, *args, **kwargs)

        translated._career_agent_i18n = True
        setattr(DeltaGenerator, name, translated)


def _install_streamlit_language_hooks() -> None:
    """Translate Streamlit module-level widget copy (not stored values/options)."""
    names = (
        "markdown",
        "title", "header", "subheader", "caption", "info", "success", "warning",
        "error", "button", "radio", "selectbox", "multiselect", "pills",
        "text_input", "text_area", "number_input", "date_input", "file_uploader",
        "download_button", "expander", "popover", "spinner", "status", "metric",
        "toast", "form_submit_button", "progress", "checkbox", "toggle",
        "segmented_control", "tabs",
    )
    for name in names:
        original = getattr(st, name, None)
        if not callable(original) or getattr(original, "_career_agent_i18n", False):
            continue

        @wraps(original)
        def translated(*args, __original=original, **kwargs):
            translate = st._career_agent_translate
            args = list(args)
            if args and isinstance(args[0], str):
                args[0] = translate(args[0])
            for key in ("label", "text", "help", "placeholder", "caption"):
                if isinstance(kwargs.get(key), str):
                    kwargs[key] = translate(kwargs[key])
            return __original(*args, **kwargs)

        translated._career_agent_i18n = True
        setattr(st, name, translated)


def _render_language_switcher() -> None:
    """Top-right language selector; only this control changes UI display language."""
    st.session_state.setdefault("ui_language", "中文")
    # Fixed-choice segmented control: unlike selectbox, it has no editable/search input.
    st.segmented_control(
        "Language",
        options=["中文", "English"],
        key="ui_language",
        selection_mode="single",
        label_visibility="collapsed",
    )
    # Streamlit runs this file afresh on each rerun; the hooks are installed once, so they
    # look up the translator here instead of keeping the first run's.
    st._career_agent_translate = _t
    # AI interview feedback is written in the language the page is shown in.
    FEEDBACK_LANGUAGE.set("English" if st.session_state.get("ui_language") == "English" else "Simplified Chinese")
    _install_language_hooks()
    _install_streamlit_language_hooks()

def _keep_choice(key: str) -> bool:
    """Set a choice widget's value again so its selection is redrawn in the current language.

    Streamlit matches a radio or select box selection by the text it shows, so after a language
    switch the old selection no longer matches the translated options. Returns True when the
    widget already has a value, so callers pass no starting index.
    """
    if key in st.session_state:
        st.session_state[key] = st.session_state[key]
        return True
    return False


def _label(value: object, labels: dict[str, str]) -> str:
    return _t(labels.get(str(value), str(value)))


def _local_candidate_id() -> str:
    """Stable ID for this local demo installation, not multi-user authentication."""
    try:
        candidate_id = LOCAL_CANDIDATE_ID_PATH.read_text(encoding="utf-8").strip()
        if candidate_id.startswith("local-") and len(candidate_id) > 12:
            return candidate_id
    except OSError:
        pass

    candidate_id = f"local-{uuid.uuid4().hex}"
    LOCAL_CANDIDATE_ID_PATH.write_text(candidate_id, encoding="utf-8")
    return candidate_id



def _serialize_profile(profile: ConfirmedProfile) -> dict:
    return asdict(profile)


def _deserialize_profile(data: dict) -> ConfirmedProfile:
    return ConfirmedProfile(
        candidate_id=data["candidate_id"],
        facts=tuple(CandidateFact(**f) for f in data["facts"]),
        preferences=JobPreferences(**data["preferences"]),
    )


def _load_cached_profile() -> ConfirmedProfile | None:
    """The profile this browser saved last time, or None for a first visit."""
    if PROFILE_CACHE_PATH.exists():
        try:
            return _deserialize_profile(json.loads(PROFILE_CACHE_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    return None


def _is_demo_profile(profile: ConfirmedProfile | None) -> bool:
    return profile is not None and profile.candidate_id == DEMO_PROFILE.candidate_id


def _candidate_id_for(profile: ConfirmedProfile | None, facts) -> str:
    """Keep the user's ID, but leave the sample ID once the experience is no longer the sample's.

    Otherwise a resume uploaded after trying the sample profile is still labelled as the sample.
    """
    if profile is None or (_is_demo_profile(profile) and tuple(facts) != DEMO_PROFILE.facts):
        return _local_candidate_id()
    return profile.candidate_id


def _save_cached_profile(profile: ConfirmedProfile) -> None:
    PROFILE_CACHE_PATH.write_text(json.dumps(_serialize_profile(profile), indent=2), encoding="utf-8")


def _get_connection() -> sqlite3.Connection:
    """One SQLite connection per Streamlit session, not shared across users."""
    if "_career_db_connection" not in st.session_state:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15)
        conn.execute("PRAGMA busy_timeout = 15000")
        st.session_state["_career_db_connection"] = conn
    return st.session_state["_career_db_connection"]


TEAM_MODULE = "team_adapters"  # the same module as `python -m career_agent --integration team_adapters`


def _forget_team_modules() -> None:
    """Drop the team's modules in the repository root, such as team_adapters and team_job_search.

    When code in career_agent/ changes, Streamlit reloads that package but keeps modules
    outside it. team_job_search would then still return the old result classes, and the
    workflow would reject its matches ("岗位搜索返回的结果不能用"). Importing them again
    makes them use the current classes.
    """
    for name, module in list(sys.modules.items()):
        path = getattr(module, "__file__", None)
        if path and Path(path).resolve().parent == ROOT_DIR:
            sys.modules.pop(name, None)


def _init_workflow(adapter_module: str | None) -> CareerWorkflow:
    """Load the team's adapters (or the built-in samples when no module is given)."""
    # id(CareerWorkflow) changes when Streamlit reloads edited code, so a new workflow is built
    # instead of mixing old and new classes (which shows as "invalid question" errors).
    key = f"workflow::{adapter_module or 'samples'}::{id(CareerWorkflow)}"
    if key not in st.session_state:
        if adapter_module:
            _forget_team_modules()  # re-import them against the current code
        matcher, materials, interviews = load_adapters(adapter_module or None)
        history = SQLiteHistory(_get_connection())
        st.session_state[key] = CareerWorkflow(matcher, materials, interviews, history)
    return st.session_state[key]


def _render_full_document_preview(job_dict: dict, draft: dict) -> tuple[str, str]:
    """生成完整版 Resume 与 Cover Letter 文本预览及导出内容。"""
    resume_lines = "\n".join(f"- {line['text']}" for line in draft["resume"])
    cl_paragraphs = "\n\n".join(line["text"] for line in draft["cover_letter"])

    full_markdown = (
        f"# Tailored Application Materials\n"
        f"**Target Role:** {job_dict['title']} at {job_dict['company']} ({job_dict['location']})\n\n"
        f"---\n\n"
        f"## Tailored Resume Highlights\n"
        f"{resume_lines}\n\n"
        f"---\n\n"
        f"## Tailored Cover Letter\n"
        f"Dear Hiring Manager at {job_dict['company']},\n\n"
        f"{cl_paragraphs}\n\n"
        f"Sincerely,\nCandidate\n"
    )
    full_plain = (
        f"TARGET ROLE: {job_dict['title']} at {job_dict['company']} ({job_dict['location']})\n"
        f"{'=' * 60}\n\n"
        f"TAILORED RESUME HIGHLIGHTS:\n{resume_lines}\n\n"
        f"{'=' * 60}\n\n"
        f"COVER LETTER:\n"
        f"Dear Hiring Manager at {job_dict['company']},\n\n"
        f"{cl_paragraphs}\n\n"
        f"Sincerely,\nCandidate\n"
    )
    return full_markdown, full_plain


def _generate_followup_email(job_id: str, status: str, follow_up_on: str, materials: list[dict]) -> str:
    """基于已保存的岗位信息生成礼貌 Follow-up 邮件草稿（严格零编造）。"""
    matched_mat = next((m for m in reversed(materials) if m["job"]["job_id"] == job_id), None)
    if matched_mat:
        role_title = matched_mat["job"]["title"]
        company_name = matched_mat["job"]["company"]
    else:
        role_title = f"Role ({job_id})"
        company_name = "your team"

    return (
        f"Subject: Following up on my application for {role_title} ({job_id})\n\n"
        f"Dear Hiring Team at {company_name},\n\n"
        f"I hope you are having a productive week. I am writing to kindly follow up on my "
        f"application for the {role_title} position.\n\n"
        f"I remain very enthusiastic about the opportunity to contribute to {company_name}. "
        f"Please let me know if there is any additional information I can provide to support "
        f"your review process.\n\n"
        f"Thank you very much for your time and consideration.\n\n"
        f"Best regards,\n"
        f"[Your Name]"
    )



# 后端报错是英文（命令行和测试共用），界面显示时换成中文；没收录的保留原文。
ERROR_TEXT = {
    "Candidate ID, role preference and location preference are required.": "请填写档案名称、目标岗位和目标城市。",
    "Choose a job ID from the latest search results.": "请从最新的搜索结果里选择岗位。",
    "Confirm at least one CV fact with a fact ID and source excerpt.": "请至少确认一条经历，并写上编号和简历原文。",
    "Confirm the candidate profile first.": "请先确认档案。",
    "Confirmed fact IDs must be unique within the profile.": "经历编号不能重复，请检查 F01、F02 等编号。",
    "Draft not found. Use history to see your material IDs.": "找不到这份材料，请从列表里重新选择。",
    "Each draft line needs confirmed evidence. Check the fact IDs and try again.": "每一行都要引用档案里已有的经历编号，请检查编号后再试。",
    "Enter an answer to the current question.": "请先输入你的回答。",
    "Keep at least one line in both the resume and the cover letter.": "简历和求职信都至少要保留一行。",
    "Minimum monthly salary must be a positive whole amount in SGD.": "最低月薪要填正整数（新币）。",
    "Select a job before continuing.": "请先在「选择岗位」选定一个岗位。",
    "Start an interview for the selected job first.": "请先开始这个岗位的模拟面试。",
    "The revised draft must use the original job ID.": "修改后的材料必须对应原来的岗位。",
    "Interview returned an invalid question or source. Try again.": "面试模块返回的题目不完整，请重试。如果刚改过代码，请重启网页服务。",
    "Interview returned invalid feedback. Try your answer again.": "面试模块的反馈不完整，请再提交一次回答。",
}
ERROR_ACTIONS = {
    "Job search": "岗位搜索", "Materials generation": "材料生成",
    "Interview question": "出题", "Interview feedback": "面试反馈",
}


def _friendly_error(err: Exception) -> str:
    text = str(err)
    if st.session_state.get("ui_language", "中文") == "English":
        return text
    if text in ERROR_TEXT:
        return ERROR_TEXT[text]
    for action, name in ERROR_ACTIONS.items():
        if text.startswith(action + " timed out"):
            return f"{name}超时了，请重试。"
        if text.startswith(action + " returned"):
            return f"{name}返回的结果不能用，请重试。"
    return text


# 五个步骤与页面的对应关系，状态由 workflow.progress() 计算。
STEP_PAGES = {
    "profile": "岗位发现", "job": "岗位发现", "materials": "简历润色",  # 档案在引导里确认，没有单独的页面
    "interview": "模拟面试", "application": "投递追踪",
}
STEP_NAMES = {
    "profile": "确认档案", "job": "选择岗位", "materials": "润色简历",
    "interview": "模拟面试", "application": "记录投递",
}
STEP_ICONS = {StepState.DONE: "✓", StepState.STARTED: "◐", StepState.READY: "○", StepState.LOCKED: "🔒"}
LOCK_REASONS = {"profile": "请先确认档案", "job": "请先选定一个岗位"}
# Agent 可以自己做的事，以及每一步需要用户本人做的决定。
AGENT_ACTIONS = {"job": "搜索匹配岗位", "materials": "润色你的简历", "interview": "准备第一道面试题"}
HUMAN_ACTIONS = {
    "profile": "上传简历，检查经历后确认档案",
    "job": "从搜索结果中选一个岗位",
    "materials": "逐条对照润色结果，选好每一条后确认简历",
    "interview": "点「开始面试」，逐题作答",
    "application": "投递后记录状态，并设置跟进日期",
}


def _step_help(step: ProgressStep) -> str:
    if step.state is StepState.LOCKED:
        return LOCK_REASONS.get(step.detail, "请先完成前面的步骤")
    if step.state is StepState.DONE:
        return "已完成，可以回去查看或修改"
    if step.agent_can_start:
        return f"可以让 Agent {AGENT_ACTIONS[step.key]}"
    return HUMAN_ACTIONS[step.key]


def _render_stepper(steps: tuple[ProgressStep, ...], page: str) -> None:
    """顶部步骤条：已完成打勾，没满足前提的步骤锁住并说明原因。"""
    steps = tuple(s for s in steps if s.key != "profile")  # 档案在引导里已经确认，工作台从选岗位开始
    cols = st.columns(len(steps))
    for idx, (col, step) in enumerate(zip(cols, steps), start=1):
        target = STEP_PAGES[step.key]
        col.button(
            f"{STEP_ICONS[step.state]} {idx}. {STEP_NAMES[step.key]}",
            key=f"stepper_{step.key}",
            disabled=step.state is StepState.LOCKED,
            type="primary" if target == page else "secondary",
            help=_step_help(step),
            on_click=_go_to_page, args=(target,),
            use_container_width=True,
        )


def _search_jobs(workflow: CareerWorkflow, profile: ConfirmedProfile) -> bool:
    """按当前档案搜索岗位；上次选过的岗位还在结果里时，自动恢复选择。"""
    try:
        matches = workflow.search()
    except WorkflowError as err:
        st.error(_friendly_error(err))
        return False
    st.session_state["last_matches"] = matches
    st.session_state["matches_profile"] = profile
    saved_id = st.session_state.get("last_selected_job_id")
    if saved_id and workflow.selected_job is None and any(m.job.job_id == saved_id for m in matches):
        try:
            workflow.select_job(saved_id)
        except WorkflowError:
            pass
    return True


_RANKING_MODES = {
    "classic": "经典排序", "balanced": "均衡排序", "salary": "薪资优先",
    "location": "地点优先", "skills": "技能优先", "role": "职业优先",
    "experience": "经验优先", "custom": "自定义权重",
}
_RANKING_DIMENSIONS = ("职业相关性", "技能匹配", "薪资", "地点", "经验")
_UI_EN.update({
    "排序偏好": "Ranking Preferences", "排序模式": "Ranking Mode",
    "经典排序": "Classic", "均衡排序": "Balanced", "薪资优先": "Salary Priority",
    "地点优先": "Location Priority", "技能优先": "Skills Priority",
    "职业优先": "Role Priority", "经验优先": "Experience Priority",
    "自定义权重": "Custom", "职业相关性": "Role Relevance", "技能匹配": "Skill Matching",
    "薪资": "Salary", "地点": "Location", "经验": "Experience",
    "偏好工作区域（选填）": "Preferred Area (Optional)",
    "目标月薪（新币，0 表示不设置）": "Target Monthly Salary (SGD, 0 = unset)",
    "应用排序并搜索": "Apply Ranking and Search",
    "当前生效配置": "Active Ranking Policy", "权重合计必须为100。": "Weights must sum to 100.",
    "目标月薪不能低于最低接受月薪。": "Target salary must not be below your minimum salary.",
    "排序设置已应用。": "Ranking preferences applied.",
    "排序设置未应用，保留原搜索结果。": "Ranking was not applied; previous results retained.",
    "新档案的最低薪资高于旧目标薪资，已清除目标薪资。": "The previous target salary was cleared because the new profile has a higher minimum salary.",
})


def _render_ranking_preferences(workflow: CareerWorkflow, profile: ConfirmedProfile) -> None:
    matcher = workflow._matcher  # same optional adapter capability as the CLI
    configure = getattr(matcher, "configure_ranking", None)
    active = getattr(matcher, "policy", None)
    if not callable(configure) or not isinstance(active, MatchingPolicy):
        return
    # A profile-specific widget namespace avoids carrying invalid salary settings
    # from an earlier candidate. Applied policy remains on the session's matcher.
    namespace = f"ranking_{id(workflow)}_{hash(profile)}"
    with st.expander("排序偏好", expanded=True):
        st.caption(_t("当前生效配置") + ": " + _t(_RANKING_MODES[active.mode])
                   + " | " + " · ".join(f"{_t(label)} {weight}%" for label, weight in zip(_RANKING_DIMENSIONS, active.weights)))
        mode = st.selectbox("排序模式", list(_RANKING_MODES),
                            index=list(_RANKING_MODES).index(active.mode),
                            format_func=lambda m: _t(_RANKING_MODES[m]), key=namespace + "_mode")
        if mode == "custom":
            cols = st.columns(5)
            weights = tuple(int(col.number_input(label, min_value=0, max_value=100,
                                value=active.weights[i], step=1, key=namespace + f"_w{i}"))
                            for i, (col, label) in enumerate(zip(cols, _RANKING_DIMENSIONS)))
        else:
            weights = PRESETS[mode]
            st.caption(" · ".join(f"{_t(label)} {weight}%" for label, weight in zip(_RANKING_DIMENSIONS, weights)))
        area = st.text_input("偏好工作区域（选填）", value=active.preferred_area,
                             key=namespace + "_area")
        target = int(st.number_input("目标月薪（新币，0 表示不设置）", min_value=0,
                                     value=active.target_salary or 0, step=100, key=namespace + "_target"))
        minimum = profile.preferences.minimum_monthly_salary_sgd
        valid = sum(weights) == 100 and (not target or minimum is None or target >= minimum)
        if sum(weights) != 100:
            st.warning("权重合计必须为100。")
        if target and minimum is not None and target < minimum:
            st.warning("目标月薪不能低于最低接受月薪。")
        if st.button("应用排序并搜索", key=namespace + "_apply", disabled=not valid, type="primary"):
            policy = MatchingPolicy(mode, weights, area.strip(), target or None)
            policy.validate_minimum(minimum)
            configure(policy)
            if _search_jobs(workflow, profile):
                _flash("排序设置已应用。")
                st.rerun()
            else:
                configure(active)
                st.warning("排序设置未应用，保留原搜索结果。")


def _agent_plan(steps: tuple[ProgressStep, ...]) -> list[ProgressStep]:
    return [s for s in steps if s.agent_can_start and s.state is not StepState.LOCKED]


def _first_open_step(steps: tuple[ProgressStep, ...]) -> ProgressStep | None:
    return next((s for s in steps if s.state is not StepState.DONE), None)


# Shown on a later page while an earlier step is still open.
LATER_PAGE_REMINDERS = {
    "materials": "投递前记得回去确认简历：投递记录会关联你确认过的简历版本。",
}


def _can_act_after(steps: tuple[ProgressStep, ...], open_step: ProgressStep, page: str) -> bool:
    """True on a page that comes after the open step and can already be used."""
    keys = [s.key for s in steps]
    here = [s for s in steps if STEP_PAGES[s.key] == page]
    return any(
        s.state is not StepState.LOCKED and keys.index(s.key) > keys.index(open_step.key) for s in here
    )


# Notes from career_agent/polishing.py. The first group means nothing was rewritten;
# "第 N 条…" means that one line kept its original wording (rejected, or returned unchanged).
POLISH_SKIPPED_NOTES = ("未安装 OpenAI SDK", "未配置 OpenAI", "模型暂时不可用")
POLISH_KEPT_LINE_NOTE = "第 "


def _materials_summary(draft) -> str:
    """Say how many resume lines were actually rewritten, from the notes polishing leaves."""
    total = len(draft.resume)
    notes = [i[len(NOTE_PREFIX):] for i in draft.pending_items if i.startswith(NOTE_PREFIX)]
    if any(note.startswith(POLISH_SKIPPED_NOTES) for note in notes):
        return f"整理了 {total} 条简历要点（未改写，保留原句），每条都标了经历依据"
    kept_notes = [note for note in notes if note.startswith(POLISH_KEPT_LINE_NOTE)]
    kept = len(kept_notes)
    if kept >= total and all("没有通过核实" in note for note in kept_notes):
        return f"整理了 {total} 条简历要点（改写都没通过核实，保留原句），每条都标了经历依据"
    if kept >= total:
        return f"整理了 {total} 条简历要点（未改写，保留原句），每条都标了经历依据"
    if kept:
        return f"润色了 {total - kept} 条简历要点，{kept} 条保留原句，每条都标了经历依据"
    return f"润色了 {total} 条简历要点，每条都标了经历依据"


def _run_agent(workflow: CareerWorkflow, plan: list[ProgressStep]) -> None:
    """依次执行低风险步骤，实时显示进度；遇到需要用户决定的步骤就停下。"""
    done: list[str] = []
    with st.status("Agent 正在执行…", expanded=True) as status:
        for step in plan:
            st.write(f"⏳ {AGENT_ACTIONS[step.key]}…")
            try:
                if step.key == "job":
                    matches = workflow.search()
                    st.session_state["last_matches"] = matches
                    st.session_state["matches_profile"] = st.session_state.get("active_profile")
                    done.append(f"找到 {len(matches)} 个匹配岗位")
                elif step.key == "materials":
                    saved = workflow.generate_materials()
                    st.session_state["current_material_id"] = saved.material_id
                    done.append(_materials_summary(saved.draft))
                elif step.key == "interview":
                    workflow.start_interview()
                    done.append("准备好了第一道面试题")
            except WorkflowError as err:
                status.update(label=_t(f"「{AGENT_ACTIONS[step.key]}」没有完成"), state="error")
                st.error(_friendly_error(err))
                return
            st.write(f"✅ {done[-1]}")
        status.update(label=_t("Agent 已完成，等你决定下一步"), state="complete")
    after = _first_open_step(workflow.progress())
    waiting = f"现在需要你：{HUMAN_ACTIONS[after.key]}。" if after else ""
    _flash("Agent 已完成：" + "；".join(done) + "。" + waiting)
    if after is not None:
        st.session_state["_goto_page"] = STEP_PAGES[after.key]  # applied before the nav is drawn
    st.rerun()


def _render_agent_card(
    workflow: CareerWorkflow, steps: tuple[ProgressStep, ...], page: str, *, searched: bool = False,
) -> None:
    """Agent 卡片：先说明要做什么、做完停在哪里，再由用户点击执行。

    Agent 只做当前页面这一步，做完停下来等用户审核，不会顺手跳到后面的步骤。
    searched：岗位已经搜索过并列在页面上，就不再提议搜索，直接请用户选岗位。
    """
    plan = [
        s for s in _agent_plan(steps)
        if STEP_PAGES[s.key] == page and not (searched and s.key == "job")
        and s.key != "interview"  # 面试页自己有「开始面试」按钮
    ]
    open_step = _first_open_step(steps)
    with st.container(border=True):
        left, right = st.columns([3.2, 1.3], vertical_alignment="center")
        if plan:
            todo = "、".join(AGENT_ACTIONS[s.key] for s in plan)
            keys = [s.key for s in plan]
            stop = "选岗位" if "job" in keys else "审核材料" if "materials" in keys else "回答面试题"
            left.markdown(f"**🤖 Agent 下一步：{todo}**")
            left.caption(f"这些步骤可以自动完成；做完后会停下来，由你{stop}。")
            waiting = [s for s in steps if s.state is StepState.STARTED and s.key not in keys]
            if waiting:
                left.caption("另外还在等你：" + "；".join(HUMAN_ACTIONS[s.key] for s in waiting))
            label = "✨ 润色我的简历" if keys == ["materials"] else "▶ 让 Agent 执行"
            if right.button(label, type="primary", use_container_width=True, key="agent_run"):
                _run_agent(workflow, plan)
        elif open_step is not None and _can_act_after(steps, open_step, page):
            # An earlier step is still open, but this page works without it: remind, don't block.
            left.markdown(f"ℹ️ 「{STEP_NAMES[open_step.key]}」还没完成，不影响这一页的操作")
            left.caption(LATER_PAGE_REMINDERS.get(open_step.key, "可以先在这一页操作，之后再回去完成。"))
            right.button(
                f"去「{STEP_NAMES[open_step.key]}」", use_container_width=True,
                key="agent_goto", on_click=_go_to_page, args=(STEP_PAGES[open_step.key],),
            )
        elif open_step is not None:
            left.markdown(f"**🙋 轮到你：{HUMAN_ACTIONS[open_step.key]}**")
            if STEP_PAGES[open_step.key] == page:
                left.caption("这一步需要你本人确认，Agent 不会替你做决定。请在下方操作。")
                return
            left.caption("这一步需要你本人确认，Agent 不会替你做决定。")
            right.button(
                f"去「{STEP_NAMES[open_step.key]}」", type="primary", use_container_width=True,
                key="agent_goto", on_click=_go_to_page, args=(STEP_PAGES[open_step.key],),
            )
        else:
            left.markdown("**🎉 这个岗位的每一步都完成了**")
            left.caption("可以到「选择岗位」换一个岗位，Agent 会从材料开始重新准备。")
            right.button(
                "换一个岗位", use_container_width=True, key="agent_next_job",
                on_click=_go_to_page, args=("岗位发现",),
            )


RESUME_CHOICES = ("用润色版", "保留原文", "自己改")


def _render_resume_review(workflow: CareerWorkflow, profile: ConfirmedProfile, job) -> None:
    """简历润色：逐条对照原文和润色后的写法，每条由用户决定用哪个，确认后进入模拟面试。"""
    history_data = workflow.history()
    versions = [m for m in history_data["materials"] if m["job"]["job_id"] == job.job_id]
    if not versions:
        st.markdown(
            '<div class="soft-note">点上方「✨ 润色我的简历」：Agent 会从你的经历里挑出和这个岗位最相关的几条，'
            "按岗位要求改写，然后逐条给你对照。</div>",
            unsafe_allow_html=True,
        )
        return
    ids = [m["material_id"] for m in versions]
    mat_id = st.session_state.get("current_material_id")
    if mat_id not in ids:
        mat_id = ids[-1]
    record = workflow.saved_material(mat_id)
    draft = record["draft"]
    evidence = {e["fact_id"]: e for e in record["evidence"]}
    lines = draft["resume"]

    def _original(line: dict) -> str:
        return " ".join(evidence[f]["source_excerpt"] for f in line["fact_ids"] if f in evidence)

    approved = record["review_status"] == ReviewStatus.APPROVED.value
    if approved:
        st.success("这一版简历已经确认。可以直接进入模拟面试，也可以继续修改后重新确认。")
    st.caption(
        f"Agent 从你的 {len(profile.facts)} 条经历里，挑出了和「{job.title}」最相关的 {len(lines)} 条。"
        "每一条都可以选择用润色版、保留原文，或者自己改。"
    )
    # 润色模块把「为什么保留原句」这类说明和岗位要求放在同一个列表里，用前缀区分。
    notes = [i[len(NOTE_PREFIX):] for i in draft["pending_items"] if i.startswith(NOTE_PREFIX)]
    requirements = [i for i in draft["pending_items"] if not i.startswith(NOTE_PREFIX)]
    for note in notes:
        st.caption("ℹ️ " + note)

    head_l, head_r = st.columns(2)
    head_l.markdown("**📄 你的简历原文**")
    head_r.markdown("**✨ 润色后**")
    final_lines: list[DraftLine] = []
    for idx, line in enumerate(lines, 1):
        original = _original(line)
        with st.container(border=True):
            left, right = st.columns(2)
            left.markdown(f"**{idx}.** {_raw(html.escape(original))}")
            left.caption("依据 " + "、".join(line["fact_ids"]))
            right.markdown(_raw(html.escape(line["text"])))
            _keep_choice(f"resume_choice_{mat_id}_{idx}")
            choice = st.radio(
                f"第 {idx} 条用哪个", RESUME_CHOICES, horizontal=True, format_func=_t,
                key=f"resume_choice_{mat_id}_{idx}", label_visibility="collapsed",
            )
            if choice == "自己改":
                text = st.text_area(
                    f"修改第 {idx} 条", value=line["text"], key=f"resume_edit_{mat_id}_{idx}",
                    height=80, label_visibility="collapsed",
                ).strip()
            elif choice == "保留原文":
                text = original
            else:
                text = line["text"]
            final_lines.append(DraftLine(text or line["text"], tuple(line["fact_ids"])))

    if requirements:
        with st.container(border=True):
            st.markdown("**❓ 岗位要求了、但你的经历里还没写到的**")
            st.caption("Agent 不会替你编这些内容。如果你确实有相关经历，把它写进简历后点左侧「重新上传简历」，再重新润色。")
            for item in requirements:
                st.markdown(f"- {_raw(html.escape(item))}")

    st.write("")
    redo_col, _, go_col = st.columns([1.2, 0.6, 2])
    if redo_col.button("↻ 重新润色", use_container_width=True):
        try:
            saved = workflow.generate_materials()
            st.session_state["current_material_id"] = saved.material_id
            _flash(f"已重新润色，生成了第 {len(ids) + 1} 版。")
            st.rerun()
        except WorkflowError as err:
            st.error(_friendly_error(err))
    if go_col.button("确认简历，进入模拟面试 →", type="primary", use_container_width=True):
        try:
            current = tuple(DraftLine(l["text"], tuple(l["fact_ids"])) for l in lines)
            confirm_id = mat_id
            if tuple(final_lines) != current:
                revised = MaterialDraft(
                    job_id=draft["job_id"],
                    resume=tuple(final_lines),
                    cover_letter=tuple(DraftLine(l["text"], tuple(l["fact_ids"])) for l in draft["cover_letter"]),
                    pending_items=tuple(draft["pending_items"]),
                )
                confirm_id = workflow.revise_material(mat_id, revised).material_id
            workflow.review_material(confirm_id, ReviewStatus.APPROVED)
            st.session_state["current_material_id"] = confirm_id
            st.session_state["_goto_page"] = "模拟面试"
            _flash("简历已确认。下一步：模拟面试。")
            st.rerun()
        except WorkflowError as err:
            st.error(_friendly_error(err))

    with st.expander("✉️ 求职信（可选）"):
        for idx, line in enumerate(draft["cover_letter"], 1):
            _evidence_line(idx, line, evidence)
    with st.expander("📑 完整预览与下载"):
        full_md, full_txt = _render_full_document_preview(record["job"], draft)
        st.markdown(full_md)
        dl1, dl2 = st.columns(2)
        dl1.download_button(
            "⬇️ 下载 Markdown (.md)", data=full_md, use_container_width=True,
            file_name=f"application_{record['job']['job_id']}_v{mat_id}.md", mime="text/markdown",
        )
        dl2.download_button(
            "⬇️ 下载纯文本 (.txt)", data=full_txt, use_container_width=True,
            file_name=f"application_{record['job']['job_id']}_v{mat_id}.txt", mime="text/plain",
        )
    if len(versions) > 1:
        with st.expander(f"🕘 历史版本（共 {len(versions)} 版）"):
            labels = {
                m["material_id"]: f"第 {n} 版 · {_label(m['review_status'], REVIEW_LABELS)}"
                for n, m in enumerate(versions, 1)
            }
            pick_key = f"version_pick_{mat_id}"
            picked = st.radio("选择版本", list(labels), index=0 if _keep_choice(pick_key) else ids.index(mat_id),
                              label_visibility="collapsed", format_func=lambda mid: _t(labels[mid]), key=pick_key)
            if picked != mat_id:
                st.session_state["current_material_id"] = picked
                st.rerun()


# 面试模块的反馈是固定的英文句子，这里翻成中文显示；题目本身保持英文，因为面试用英文。
FEEDBACK_ZH = {
    "Sets the scene.": "交代了背景。",
    "The situation or context is unclear.": "没有讲清楚当时的情境或背景。",
    "Open with one sentence on the project, course or team.": "开头用一句话交代项目、课程或团队。",
    "States your responsibility.": "说明了你负责的部分。",
    "Your own responsibility or goal is unclear.": "没说清你自己负责什么、目标是什么。",
    "Say what you were asked or decided to achieve.": "说明你被要求或决定要达成什么。",
    "Describes concrete actions.": "讲了具体做法。",
    "The steps you personally took are missing.": "缺少你本人具体做了哪些步骤。",
    "Walk through your steps in order, using 'I'.": "用「我……」按顺序讲你的步骤。",
    "Gives an outcome.": "给出了结果。",
    "There is no outcome or lesson.": "没有讲结果或收获。",
    "End with the result, ideally with a number, and what you learned.": "最后讲结果，最好有数字，再说你学到了什么。",
    "Lays out an approach.": "说明了解决思路。",
    "No clear approach is described.": "没有清楚的解决思路。",
    "Say what you would do first, then next.": "先说第一步做什么，再说下一步。",
    "Includes a way to verify.": "讲了如何验证结果。",
    "No concrete check is described.": "没有讲怎么检查结果是否正确。",
    "Name one check, such as comparing totals with the source.": "举一个具体的检查方法，比如和源数据核对总数。",
    "Names concrete tools or techniques.": "提到了具体的工具或方法。",
    "The answer stays generic.": "回答比较笼统。",
    "Name the exact tool, function or query you would use.": "说出你会用的具体工具、函数或查询。",
    "Gives enough detail.": "细节充分。",
    "The answer is very short.": "回答太短。",
    "Aim for a few sentences with one concrete example.": "多写几句，并举一个具体例子。",
    "No answer content yet.": "还没有有效的回答内容。",
    "Read the reference answer, then try again in your own words.": "先看参考答案，再用自己的话试一次。",
}
_FEEDBACK_PATTERNS = (
    (r"^Connects to your confirmed experience \((\S+)\)\.$", r"结合了你确认过的经历（\1）。"),
    (r"^Anchor the story in a confirmed experience such as (\S+)\.$", r"可以用你确认过的经历来讲，比如 \1。"),
    (r"^A strong answer would cover: (.*)\.$", r"好的回答应该包含：\1。"),
    (r"^Describe your approach step by step, name the exact tool or query, and state one check that would "
     r"prove the result is right\. You could draw on (\S+): (.*)$",
     r"按步骤讲你的思路，说出具体用的工具或查询，再举一个能证明结果正确的检查方法。可以结合你的经历 \1：\2"),
    (r"^Pick a confirmed experience, for example (\S+): (.*?) Then cover Situation, Task, Action and Result "
     r"in that order\. Only include details that are true for you\.$",
     r"选一段你确认过的经历，比如 \1：\2 然后按情境、任务、行动、结果的顺序讲。只讲你真实做过的事。"),
)
_QUESTION_RE = re.compile(r"^Question (\d+)/(\d+) \[(\w+)\] (.*?)(?: \(Source: (.*)\))?$", re.S)
SKIP_ANSWER = "不知道"  # 面试模块把它当作放弃作答：不再追问，按之前的回答评分


def _zh(text: str) -> str:
    text = text.strip()
    if st.session_state.get("ui_language", "中文") == "English":
        return text
    if text in FEEDBACK_ZH:
        return FEEDBACK_ZH[text]
    for pattern, repl in _FEEDBACK_PATTERNS:
        if re.match(pattern, text, re.S):
            return re.sub(pattern, repl, text, flags=re.S)
    return text


def _parse_question(text: str) -> dict:
    """「Question 2/4 [technical] ... (Source: ...)」拆成题号、题型、题目和出处；追问没有这些。"""
    m = _QUESTION_RE.match(text.strip())
    if not m:
        return {"follow_up": True, "text": text.strip()}
    return {
        "follow_up": False, "index": int(m[1]), "total": int(m[2]), "dimension": m[3],
        "text": m[4].strip(), "source": (m[5] or "").strip(),
    }


def _question_badge(source: str) -> str:
    if "SYNTHETIC" in source.upper():
        return "🧪 测试题（合成数据）"
    if "generated from the job description" in source:
        return "📝 根据岗位描述生成"
    return f"🏢 真实面经 · {source}" if source else "💡 通用题"


def _parse_feedback(feedback: str) -> dict:
    """面试模块的反馈文本拆成分数和三类条目。"""
    out = {"score": None, "ai": False, "Strengths": [], "To improve": [], "Try this": []}
    section = None
    for raw in feedback.splitlines():
        line = raw.strip()
        if not line:
            break  # 空行之后是整轮报告的文字，报告另外显示
        m = re.match(r"Score so far: (\d)/4", line)
        if m:
            out["score"] = int(m[1])
        elif line == "Graded by: AI":
            out["ai"] = True
        elif line.rstrip(":") in ("Strengths", "To improve", "Try this"):
            section = line.rstrip(":")
        elif line.startswith("- ") and section:
            out[section].append(_zh(line[2:]))
    return out


def _render_turn(turn, number: int) -> None:
    """一次作答：题目、你的回答、批改结果和参考答案。"""
    q = _parse_question(turn.prompt.question)
    fb = _parse_feedback(turn.assessment.feedback)
    with st.container(border=True):
        title = "追问" if q["follow_up"] else f"第 {q['index']} 题"
        st.markdown(f"**{title}**　{_raw(html.escape(q['text']))}")
        answer = "（跳过了这次追问）" if turn.answer.strip() == SKIP_ANSWER else turn.answer
        st.markdown(f"🗣️ **你的回答：** {_raw(html.escape(answer))}")
        if fb["score"] is not None:
            st.markdown(f"**批改：{fb['score']} / 4 分**")
            if fb["ai"]:
                st.caption("🤖 由 OpenAI 判断答到了哪些要点并写反馈，分数按答到的要点数计算，仅供参考。")
        cols = st.columns(2)
        if fb["Strengths"]:
            cols[0].markdown("✅ **做得好**\n" + "\n".join(f"- {html.escape(x)}" for x in fb["Strengths"]))
        tips = fb["To improve"] + fb["Try this"]
        if tips:
            cols[1].markdown("⚠️ **可以改进**\n" + "\n".join(f"- {html.escape(x)}" for x in tips))
        if turn.assessment.reference_answer:
            with st.expander("📖 参考答案（要点）"):
                st.write(_raw(_zh(turn.assessment.reference_answer)))


def _render_interview_report(rep: dict) -> None:
    """一轮面试结束后的报告：总分、各类题得分、薄弱环节和逐题回顾。"""
    questions = rep.get("questions", []) or []
    left, right = st.columns([1, 2.2], gap="large")
    with left:
        st.markdown(
            f'<div class="report-score"><div class="number">{int(rep.get("overall_score", 0) or 0)}/100</div>'
            '<div class="label">本轮总分</div></div>',
            unsafe_allow_html=True,
        )
        for dim, score in (rep.get("by_dimension") or {}).items():
            st.progress(max(0.0, min(1.0, float(score) / 100)), text=f"{_label(dim, DIMENSION_LABELS)}题　{score}/100")
    with right:
        weak = []
        for gap in rep.get("priorities", []) or []:
            where = [str(i) for i, q in enumerate(questions, 1) if q.get("top_gap") == gap]
            weak.append(_zh(gap) + (f"（第 {'、'.join(where)} 题）" if where else ""))
        sections = [
            ("🔻 薄弱环节", weak),
            ("💡 怎么改进", [_zh(x) for x in rep.get("next_steps", []) or []]),
            ("✅ 做得好", [_zh(x) for x in rep.get("strengths", []) or []]),
        ]
        for col, (heading, items) in zip(st.columns(3), sections):
            item_html = "".join(f"<li>{html.escape(x)}</li>" for x in (items or [_t("暂无")]))
            col.markdown(f'<div class="report-list"><b>{heading}</b><ul>{item_html}</ul></div>', unsafe_allow_html=True)
    if questions:
        with st.expander(f"逐题回顾（共 {len(questions)} 题）"):
            for idx, q in enumerate(questions, 1):
                st.markdown(
                    f"**{idx}. {_raw(html.escape(q.get('question', '')))}**　`{q.get('score', 0)}/4` · "
                    f"{_label(q.get('dimension', 'general'), DIMENSION_LABELS)}题 · {_question_badge(q.get('source', ''))}"
                )
                if q.get("top_gap"):
                    st.caption("主要问题：" + _zh(q["top_gap"]))


def _render_interview(workflow: CareerWorkflow, job) -> None:
    """模拟面试：开始 → 逐题作答并批改 → 整轮报告。"""
    log: list = st.session_state.setdefault("interview_chat_log", {}).setdefault(job.job_id, [])
    prompt = workflow.pending_interview_question
    finished = bool(log) and log[-1].assessment.report is not None and prompt is None

    if prompt is None and not log:
        with st.container(border=True):
            st.markdown("#### 🎤 准备好了就开始")
            st.markdown(
                f"共 **4 道题**，根据「{_raw(html.escape(job.title))}」这个岗位和你的经历出题。"
                "每答完一题马上批改并给出参考答案；答得不完整时会追问一次，也可以跳过追问。"
            )
            st.caption("题目用英文作答更接近真实面试，中文也可以。每道题都会标明出处。")
            if st.button("🎤 开始面试", type="primary"):
                try:
                    workflow.start_interview(restart=True)
                    st.rerun()
                except WorkflowError as err:
                    st.error(_friendly_error(err))

    for number, turn in enumerate(log, 1):
        _render_turn(turn, number)

    if prompt is not None:
        q = _parse_question(prompt.question)
        if not q["follow_up"]:
            st.session_state["interview_position"] = (q["index"], q["total"])
        index, total = st.session_state.get("interview_position", (1, 4))
        st.progress(min(1.0, (index - 1) / max(total, 1)), text=f"第 {index} / {total} 题")
        with st.container(border=True):
            if q["follow_up"]:
                st.markdown("**🔁 追问**")
            else:
                st.markdown(
                    f"**第 {index} 题**　{_label(q['dimension'], DIMENSION_LABELS)}题 · "
                    f"{_question_badge(q['source'] or (prompt.source_label or ''))}"
                )
            st.markdown(f"### {_raw(html.escape(q['text']))}")
            with st.form(f"interview_answer_{len(log)}"):
                ans = st.text_area(
                    "你的回答", height=140, label_visibility="collapsed", key=f"interview_answer_text_{len(log)}",
                    placeholder="行为题建议按「情境 → 任务 → 行动 → 结果」讲；技术题讲清步骤、工具和怎么验证。",
                )
                send_col, skip_col = st.columns([1.4, 1])
                sent = send_col.form_submit_button("提交回答", type="primary", use_container_width=True)
                skipped = q["follow_up"] and skip_col.form_submit_button("跳过追问，下一题", use_container_width=True)
            if sent or skipped:
                try:
                    with st.spinner("正在批改…"):
                        log.append(workflow.answer_interview(SKIP_ANSWER if skipped else ans))
                    st.rerun()
                except WorkflowError as err:
                    st.error(_friendly_error(err))

    if finished:
        st.markdown('<div class="section-label">REPORT / 本轮面试报告</div>', unsafe_allow_html=True)
        _render_interview_report(log[-1].assessment.report)
        again, _, nxt = st.columns([1.2, 0.6, 2])
        if again.button("↻ 再练一轮", use_container_width=True):
            st.session_state["interview_chat_log"][job.job_id] = []
            try:
                workflow.start_interview(restart=True)
            except WorkflowError as err:
                st.error(_friendly_error(err))
            st.rerun()
        with nxt:
            st.caption("投出去了吗？登记后会自动关联你确认的简历版本。")
            y1, y2 = st.columns(2)
            if y1.button("✅ 我已投递", type="primary", use_container_width=True, key="iv_applied"):
                _record_application(workflow, ApplicationStatus.APPLIED)
            if y2.button("📌 加入计划投递", use_container_width=True, key="iv_planned"):
                _record_application(workflow, ApplicationStatus.PLANNED)
    elif prompt is None and log:
        # 上一轮没答完就离开了（例如切换过岗位），可以重新开始。
        if st.button("↻ 重新开始面试", type="primary"):
            st.session_state["interview_chat_log"][job.job_id] = []
            try:
                workflow.start_interview(restart=True)
            except WorkflowError as err:
                st.error(_friendly_error(err))
            st.rerun()

    reports = [r for r in workflow.history().get("interview_reports", []) if r.get("job_id") == job.job_id]
    if len(reports) > (1 if finished else 0):
        with st.expander(f"🕘 这个岗位的历史面试报告（共 {len(reports)} 次）"):
            labels = {f"第 {n} 次 · {r.get('overall_score', 0)}/100": r for n, r in enumerate(reports, 1)}
            _keep_choice("interview_report_pick")
            picked = st.radio("选择报告", list(reversed(labels)), label_visibility="collapsed",
                              key="interview_report_pick", format_func=_t)
            _render_interview_report(labels[picked])



def _evidence_line(idx: int, line: dict, evidence: dict[str, dict]) -> None:
    """一行材料：左边是生成的句子，右边是依据标签，点开可以看到简历原文。"""
    with st.container(border=True):
        text_col, chip_col = st.columns([4, 1.7], vertical_alignment="center")
        text_col.markdown(f"**{idx}.** {_raw(line['text'])}")
        for fid in line["fact_ids"]:
            fact = evidence.get(fid)
            with chip_col.popover((f"📎 Evidence {fid}" if st.session_state.get("ui_language") == "English" else f"📎 依据 {fid}"), use_container_width=True):
                if fact is None:
                    st.warning("档案里找不到这条经历，请检查编号。")
                else:
                    st.markdown(f"**{fid}：{fact['text']}**")
                    st.caption("你的简历原文：")
                    st.markdown(f"> {_raw(fact['source_excerpt'])}")


KANBAN_COLUMNS = (
    ("计划投递", ("planned",)),
    ("已投递", ("applied",)),
    ("面试中", ("interviewing",)),
    ("有结果", ("offer", "rejected", "withdrawn")),
)
# 每个状态最常见的下一步，放在卡片上当主按钮。
NEXT_STATUS = {"planned": "applied", "applied": "interviewing", "interviewing": "offer"}
NEXT_LABELS = {"applied": "标记已投递", "interviewing": "进入面试", "offer": "拿到录用"}
FOLLOW_UP_DAYS = 7  # 投递后默认一周后跟进
# 卡片排序：最需要处理的在前。
STATUS_ORDER = {"interviewing": 0, "applied": 1, "planned": 2, "offer": 3, "rejected": 4, "withdrawn": 5}


def _job_titles(history: dict, matches) -> dict[str, str]:
    titles = {m["job"]["job_id"]: f"{m['job']['title']} · {m['job']['company']}" for m in history["materials"]}
    titles.update((m.job.job_id, f"{m.job.title} · {m.job.company}") for m in matches)
    return titles


def _move_card(workflow: CareerWorkflow, job_id: str, status: str, follow_up: str | None = None) -> None:
    try:
        workflow.move_application(job_id, ApplicationStatus(status))
        message = f"已更新为「{_label(status, STATUS_LABELS)}」。"
        if status == "applied" and not follow_up:
            due = date.today() + timedelta(days=FOLLOW_UP_DAYS)
            workflow.update_follow_up(job_id, due)
            message += f"已设好 {due.isoformat()} 跟进提醒，可以在卡片上修改。"
        _flash(message)
    except WorkflowError as err:
        _flash(_friendly_error(err), "warning")


def _record_application(workflow: CareerWorkflow, status: ApplicationStatus) -> None:
    """登记当前岗位的投递：优先关联已审核通过的简历版本，否则关联最近一版。"""
    job = workflow.selected_job
    if job is None:
        st.error("请先到「岗位发现」选择一个目标岗位。")
        return
    materials = [m for m in workflow.history()["materials"] if m["job"]["job_id"] == job.job_id]
    approved = [m for m in materials if m["review_status"] == ReviewStatus.APPROVED.value]
    chosen = (approved or materials or [None])[-1]
    due = date.today() + timedelta(days=FOLLOW_UP_DAYS) if status is ApplicationStatus.APPLIED else None
    try:
        workflow.track_application(status, due, chosen["material_id"] if chosen else None)
    except WorkflowError as err:
        st.error(_friendly_error(err))
        return
    message = f"已登记「{job.title}」：{_label(status.value, STATUS_LABELS)}。"
    if due:
        message += f"{due.isoformat()} 会提醒你跟进。"
    _flash(message)
    st.session_state["_goto_page"] = "投递追踪"
    st.rerun()


def _timeline_html(app: dict) -> str:
    """计划投递 → 已投递 → 面试中 → 结果，每一步写上日期，没到的步骤是灰的。"""
    dates = {}
    for event in app.get("events", []):
        dates[event["status"]] = event["on"]  # 同一状态多次时取最近一次
    status = str(app["status"])
    final = status if status in ("offer", "rejected", "withdrawn") else None
    steps = [("planned", "计划投递"), ("applied", "已投递"), ("interviewing", "面试中"),
             (final or "result", _label(final, STATUS_LABELS) if final else "结果")]
    reached = 3 if final else {"planned": 0, "applied": 1, "interviewing": 2}.get(status, 0)
    parts = []
    for i, (key, label) in enumerate(steps):
        on = dates.get(key)
        done = i <= reached
        day = on[5:].replace("-", "/") if on else ("—" if not done else "")
        cls = "tl-step done" if done else "tl-step"
        parts.append(f'<span class="{cls}"><b>{html.escape(_t(label))}</b><i>{day}</i></span>')
    return '<div class="timeline">' + '<span class="tl-arrow">→</span>'.join(parts) + "</div>"



def _render_application_card(
    workflow: CareerWorkflow, app: dict, title: str, materials: list[dict], reports: list[dict], today: date,
) -> None:
    job_id, status = app["job_id"], str(app["status"])
    due = app.get("follow_up_on")
    with st.container(border=True):
        head, badge = st.columns([4, 1.2], vertical_alignment="center")
        head.markdown(f"#### {_raw(html.escape(title))}")
        badge.markdown(f'<span class="status-pill s-{status}">{_label(status, STATUS_LABELS)}</span>',
                       unsafe_allow_html=True)
        st.markdown(_timeline_html(app), unsafe_allow_html=True)

        c1, c2, c3 = st.columns(3)
        versions = [m for m in materials if m["job"]["job_id"] == job_id]
        sent = next((m for m in versions if m["material_id"] == app.get("material_id")), None)
        with c1:
            st.caption("📄 投递的简历")
            if sent is None:
                st.markdown("未关联" if not versions else f"未关联（这个岗位有 {len(versions)} 版）")
            else:
                n = versions.index(sent) + 1
                with st.popover((f"Version {n} · {_label(sent['review_status'], REVIEW_LABELS)}" if st.session_state.get("ui_language") == "English" else f"第 {n} 版 · {_label(sent['review_status'], REVIEW_LABELS)}"), use_container_width=True):
                    for line in sent["draft"]["resume"]:
                        st.markdown(f"- {_raw(html.escape(line['text']))}")
        with c2:
            st.caption("🎤 面试练习")
            job_reports = [r for r in reports if r.get("job_id") == job_id]
            if job_reports:
                last = job_reports[-1]
                st.markdown(f"最近一次 **{last.get('overall_score', 0)}/100**（共 {len(job_reports)} 次）")
                if last.get("priorities"):
                    st.caption("薄弱：" + _zh(last["priorities"][0]))
            else:
                st.markdown("还没练习")
        with c3:
            st.caption("⏰ 下次跟进")
            if due:
                days = (date.fromisoformat(due) - today).days
                waiting = status in ("planned", "applied")
                if waiting and days < 0:
                    st.markdown(f":red[**{due}（已过 {-days} 天）**]")
                elif waiting and days == 0:
                    st.markdown(f":red[**今天（{due}）**]")
                else:
                    st.markdown(f"{due}" + (f"（还有 {days} 天）" if days > 0 else ""))
            else:
                st.markdown("未设置")

        b1, b2, b3, b4 = st.columns(4)
        nxt = NEXT_STATUS.get(status)
        if nxt:
            b1.button(NEXT_LABELS[nxt], key=f"kb_next_{job_id}", type="primary", use_container_width=True,
                      on_click=_move_card, args=(workflow, job_id, nxt, due))
        with b2.popover("改成其他状态", use_container_width=True):
            for other in STATUS_LABELS:
                if other != status:
                    st.button(STATUS_LABELS[other], key=f"kb_{job_id}_{other}", use_container_width=True,
                              on_click=_move_card, args=(workflow, job_id, other, due))
        with b3.popover("改跟进日期", use_container_width=True):
            picked = st.date_input("跟进日期", value=date.fromisoformat(due) if due else today,
                                   key=f"due_{job_id}")
            x, y = st.columns(2)
            if x.button("保存", key=f"due_save_{job_id}", type="primary", use_container_width=True):
                workflow.update_follow_up(job_id, picked)
                _flash(f"跟进日期改为 {picked.isoformat()}。")
                st.rerun()
            if due and y.button("取消提醒", key=f"due_clear_{job_id}", use_container_width=True):
                workflow.update_follow_up(job_id, None)
                _flash("已取消跟进提醒。")
                st.rerun()
        if status in ("applied", "interviewing"):
            with b4.popover("✉️ 跟进邮件", use_container_width=True):
                st.text_area("邮件草稿", value=_generate_followup_email(job_id, status, due or "", materials),
                             height=230, key=f"email_{job_id}")


# 新手引导第 1 页的岗位方向。产品定位是「在新加坡找初级科技与数据类岗位的学生」，
# 只列岗位数据源里有足够初级岗位的两个方向；每个选项都要在当前数据里搜得到岗位。
# 大类用中文，具体岗位用英文，因为岗位描述和搜索都是英文。Junior 放在最前，按学生的级别筛选。
ROLE_GROUPS = {
    "数据分析与数据科学": ("Junior Data Analyst", "Data Analyst", "Data Scientist", "Data Engineer"),
    "软件开发与 IT": ("Junior Software Engineer", "Software Engineer", "Cloud Engineer", "AI Engineer"),
}
TARGET_CITY = "Singapore"  # 岗位数据源只有新加坡的岗位
VISA_CHOICES = {"暂不确定": None, "需要": True, "不需要": False}

ONBOARDING_CSS = """
<style>
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
[data-testid="stExpandSidebarButton"] {display:none !important;}
/* Two halves of the screen: a fixed gradient panel on the left, the form on white on the right. */
.stApp, [data-testid="stAppViewContainer"] {background:#ffffff !important;}
.block-container {max-width:none !important; padding:0 !important;}
.onb-left {
  position:fixed; left:0; top:0; width:38.2vw; height:100vh; z-index:0;
  padding:0 6vw; box-sizing:border-box;
  background:
    radial-gradient(circle at 8% 90%, rgba(184,211,233,.82), transparent 45%),
    radial-gradient(circle at 95% 8%, rgba(224,237,248,.92), transparent 45%),
    radial-gradient(circle at 92% 95%, rgba(218,233,245,.86), transparent 40%),
    linear-gradient(135deg,#dceaf5 0%,#e7f0f7 45%,#eff5fa 75%,#e9f2f8 100%);
  display:flex; flex-direction:column; justify-content:center;
}
.onb-agent {display:flex; align-items:center; gap:12px; margin-bottom:22px;}
.onb-avatar {width:50px; height:50px; flex:none;}
.onb-avatar .logo {width:50px; height:50px; display:block;}
.onb-name {font-weight:720; color:#29465e; font-size:1.12rem;}
.onb-name .dot {display:inline-block; width:8px; height:8px; border-radius:50%;
  background:#8fb1ca; margin-left:6px; vertical-align:middle;}
.onb-role {color:#29465e; font-size:.84rem;}
.onb-left .onb-question {font-size:2.1rem; line-height:1.35; color:#29465e; margin:0 0 14px; font-weight:400;}
.onb-question b {font-weight:760;}
.onb-left .onb-sub {color:#3b5064; font-size:1rem; line-height:1.6; margin-bottom:26px;}
.onb-steps {display:flex; gap:8px; flex-wrap:wrap;}
.onb-steps span {padding:5px 12px; border-radius:999px; font-size:.8rem;
  background:rgba(255,255,255,.6); color:#52697e; border:1px solid rgba(17,17,17,.08);}
.onb-steps span.on {background:#29465e; color:#ffffff;}
.st-key-onb_form {
  /* 100% rather than 100vw: vw includes the scrollbar, which made the page 10px too wide. */
  margin-left:38.2vw; width:calc(100% - 38.2vw); min-height:100vh; box-sizing:border-box;
  padding:32px 7.5vw 48px; justify-content:flex-start; background:#ffffff;
  padding-top:28px;
  transform:translateY(-40px);
}
@media (max-width:760px) {
  .onb-left {position:static; width:auto; height:auto; padding:48px 28px;}
  .st-key-onb_form {margin-left:0; width:auto; min-height:0; padding:28px 22px; transform:none;}
}
.st-key-onb_form label p {font-weight:680; color:#20374d;}

/* Unified onboarding input surfaces: 50% transparent version of the left-panel blue. */
.st-key-onb_form [data-testid="stTextInput"] > div > div,
.st-key-onb_form [data-testid="stNumberInput"] > div > div,
.st-key-onb_form [data-testid="stSelectbox"] > div > div,
.st-key-onb_form [data-testid="stMultiSelect"] > div > div,
.st-key-onb_form [data-testid="stTextArea"] > div > div,
.st-key-onb_form [data-baseweb="input"],
.st-key-onb_form [data-baseweb="base-input"],
.st-key-onb_form [data-baseweb="select"] > div,
.st-key-onb_form textarea {
  background:rgba(220,234,245,.25) !important;
}

/* Keep the whole rounded rectangle visually continuous. */
.st-key-onb_form [data-testid="stTextInput"] input,
.st-key-onb_form [data-testid="stNumberInput"] input,
.st-key-onb_form [data-testid="stSelectbox"] input,
.st-key-onb_form [data-testid="stMultiSelect"] input,
.st-key-onb_form [data-testid="stTextArea"] textarea,
.st-key-onb_form [data-baseweb="input"] input,
.st-key-onb_form [data-baseweb="base-input"] input {
  background:transparent !important;
}

/* Right-side controls inherit the same shell color, without gray endcaps. */
.st-key-onb_form [data-testid="stSelectbox"] [role="button"],
.st-key-onb_form [data-testid="stMultiSelect"] [role="button"],
.st-key-onb_form [data-testid="stNumberInput"] button,
.st-key-onb_form [aria-label*="clear" i],
.st-key-onb_form [role="button"][aria-label*="Clear"] {
  background:transparent !important;
}

/* File uploader drop-zone uses the same pale blue family. */
.st-key-onb_form [data-testid="stFileUploaderDropzone"] {
  background:rgba(220,234,245,.25) !important;
}
/* Mint green accents on this page, matching the gradient on the left. */
.st-key-onb_form button[data-variant="pills"][data-selected="true"] {
  background:#eaf2f8 !important; border-color:#789bb8 !important; color:#29465e !important;
}
.st-key-onb_form button[data-variant="pills"][data-selected="true"] * {color:#29465e !important;}
.st-key-onb_form label[data-testid="stRadioOption"][data-selected="true"] > div > div:first-child {
  background:#789bb8 !important; border-color:#789bb8 !important;
}
.st-key-onb_form [data-baseweb="input"]:focus-within,
.st-key-onb_form [data-baseweb="select"] > div:focus-within {border-color:#789bb8 !important;}
.st-key-onb_next button {background:#29465e !important; border-color:#29465e !important;
  color:#ffffff !important; border-radius:999px !important; min-height:3rem !important; font-weight:700 !important;}
.st-key-onb_next button * {color:#ffffff !important;}
.st-key-onb_next button:hover {background:#36546d !important; border-color:#36546d !important;}
.st-key-onb_next button:disabled {background:#b5b5b5 !important; border-color:#b5b5b5 !important;}
</style>
"""


ONBOARDING_STEPS = ("岗位方向", "上传简历")


def _onboarding_left(step: int, question: str, subtitle: str) -> None:
    """引导页左半边：Agent 头像、这一页的问题和 ①② 步骤。问题文字由调用方写好。"""
    st.markdown(ONBOARDING_CSS, unsafe_allow_html=True)
    chips = "".join(
        f'<span class="{"on" if i == step else ""}">{"✓" if i < step else "①②"[i - 1]} {name}</span>'
        for i, name in enumerate(ONBOARDING_STEPS, start=1)
    )
    st.markdown(
        '<div class="onb-left">'
        '<div class="onb-agent"><div class="onb-avatar">' + LOGO_SVG + '</div><div>'
        '<div class="onb-name">Career Agent<span class="dot"></span></div>'
        '<div class="onb-role">你的求职助手</div></div></div>'
        f'<div class="onb-question">{question}</div>'
        f'<div class="onb-sub">{subtitle}</div>'
        f'<div class="onb-steps">{chips}</div>'
        '</div>',
        unsafe_allow_html=True,
    )


def _onboarding_nav(next_label: str) -> tuple[bool, bool]:
    """引导页底部的「← 上一步」和黑色主按钮，返回 (上一步, 下一步) 是否被点击。"""
    st.write("")
    back_col, _, next_col = st.columns([1, 0.4, 1.6])
    back = back_col.button("← 上一步", key="onb_back", use_container_width=True)
    go = next_col.button(next_label, key="onb_next", type="primary", use_container_width=True)
    return back, go


UPLOAD_CSS = """
<style>
.onb-upload-icon {
  width:132px; height:132px; border-radius:50%; background:#eef3f7; margin:0 auto 22px;
  display:flex; align-items:center; justify-content:center; font-size:3.4rem;
}
.st-key-onb_form [data-testid="stFileUploaderDropzone"] {
  background:#f7fbfe; border:1.5px dashed #789bb8; border-radius:16px;
}
.st-key-onb_form .onb-hint {text-align:center; color:#333; font-size:.88rem; margin:4px 0 10px;}
</style>
"""


def _render_onboarding_experience(workflow: CareerWorkflow, profile: ConfirmedProfile | None) -> None:
    """新手引导第 2 页：上传简历（PDF 或 Word），没有文件也可以粘贴文字。"""
    _onboarding_left(
        2, "最后一步，<b>上传你的简历</b>",
        "我会从简历里整理出你的经历，然后直接为你找岗位。"
        "之后生成的每一句简历和求职信都会注明依据哪一条。",
    )
    st.markdown(UPLOAD_CSS, unsafe_allow_html=True)
    with st.container(key="onb_form"):
        st.markdown('<div class="onb-upload-icon">📄</div>', unsafe_allow_html=True)
        uploaded = st.file_uploader(
            "上传简历", type=["pdf", "docx"], label_visibility="collapsed", key="onboarding_upload",
        )
        st.markdown(
            _t('<div class="onb-hint">支持 <b>PDF</b> 或 <b>Word（.docx）</b>，不超过 10MB。</div>'),
            unsafe_allow_html=True,
        )
        earlier = st.session_state.get("onboarding_file_name")
        if earlier and uploaded is None:
            st.caption(f"已读取「{earlier}」，可以直接继续，或重新上传一份。")
        with st.expander("没有文件？直接粘贴文字"):
            pasted = st.text_area(
                "简历文字", value=st.session_state.get("onboarding_raw", ""), height=200,
                label_visibility="collapsed", key="onboarding_paste",
                placeholder="- Built an end-to-end ETL pipeline in Python, cutting runtime by 30%.\n"
                            "- Developed Power BI dashboards for weekly sales tracking.",
            )
        if profile is not None:
            if st.button(
                f"保留现有的 {len(profile.facts)} 条经历，直接进入工作台 →", key="onb_keep", type="tertiary",
            ):
                _finish_onboarding(workflow, profile, profile.facts, "已更新求职方向，经历保持不变。")
        back, go = _onboarding_nav("开始匹配岗位 →")
        if back:
            st.session_state["onboarding_raw"] = pasted
            st.session_state["onboarding_step"] = 1
            st.rerun()
        if not go:
            return
        try:
            if uploaded is not None:
                if uploaded.size > MAX_RESUME_UPLOAD_BYTES:
                    st.error("简历文件超过 10MB，请压缩文件后重新上传。")
                    return
                text = read_resume(uploaded.name, uploaded.getvalue())
                st.session_state["onboarding_file_name"] = uploaded.name
                st.session_state["onboarding_resume_text"] = text
            elif pasted.strip():
                text = pasted
                st.session_state.pop("onboarding_file_name", None)
            elif st.session_state.get("onboarding_resume_text"):
                text = st.session_state["onboarding_resume_text"]
            else:
                st.warning("请先上传简历文件，或展开「没有文件？直接粘贴文字」粘贴经历。")
                return
        except ResumeReadError as err:
            st.error(str(err))
            return
        llm = get_llm()
        with st.spinner("正在从简历中提取经历…" if llm else "正在拆分经历…"):
            extraction = extract_facts(text, llm)
        if not extraction.facts:
            st.warning("没有找到可以用的经历。请检查文件内容，或改用粘贴文字。")
            return
        if extraction.used_model:
            message = f"已从简历整理出 {len(extraction.facts)} 条经历并保存。"
        elif llm is None:
            message = (f"未配置 OpenAI，已按行拆分出 {len(extraction.facts)} 条经历。"
                       "里面可能混有姓名、标题这类不是经历的行，建议配置 OpenAI 后重新上传。")
        else:
            message = (f"AI 提取这次没有成功，已按行拆分出 {len(extraction.facts)} 条经历。"
                       "可以稍后点左侧「重新上传简历」再试一次。")
        _finish_onboarding(workflow, profile, extraction.facts, message, kind="success" if extraction.used_model else "info")


def _finish_onboarding(
    workflow: CareerWorkflow,
    profile: ConfirmedProfile | None,
    facts: tuple[CandidateFact, ...],
    message: str,
    kind: str = "success",
) -> None:
    """保存引导里得到的方向和经历，进入工作台的岗位发现页。"""
    prefs = st.session_state.get("onboarding_prefs") or (profile.preferences if profile else None)
    if prefs is None:
        st.error("还没有选择求职方向，请点「← 上一步」先选择。")
        return
    try:
        confirmed = workflow.confirm_profile(ConfirmedProfile(
            candidate_id=_candidate_id_for(profile, facts),
            facts=tuple(facts), preferences=prefs,
        ))
    except WorkflowError as err:
        st.error(_friendly_error(err))
        return
    st.session_state["active_profile"] = confirmed
    _save_cached_profile(confirmed)
    for key in ("onboarding_raw", "onboarding_prefs", "onboarding_reopen", "onboarding_step",
                "draft_facts_text", "onboarding_file_name", "onboarding_resume_text"):
        st.session_state.pop(key, None)
    st.session_state["workspace_page"] = "岗位发现"
    _flash(message, kind)
    st.rerun()


def _render_onboarding_role(workflow: CareerWorkflow, profile: ConfirmedProfile | None) -> None:
    """新手引导第 1 页：先问用户想找什么岗位，一屏只做这一件事。

    已有档案的用户点「重新上传简历」也会回到这里，表单预填当前的选择。
    """
    saved = st.session_state.get("onboarding_prefs") or (profile.preferences if profile else None)
    _onboarding_left(
        1, "先告诉我，<b>你想找什么样的岗位？</b>",
        "我会按这个方向帮你筛选新加坡的初级岗位、润色简历、准备模拟面试。目前支持数据和软件两类方向。",
    )
    with st.container(key="onb_form"):
        groups = list(ROLE_GROUPS)
        saved_group = next(
            (g for g, roles in ROLE_GROUPS.items() if saved and saved.role in roles), None
        )
        group = st.selectbox(
            "岗位方向 *", groups,
            index=0 if _keep_choice("onboarding_group") else (groups.index(saved_group) if saved_group else None),
            placeholder="点击选择你想找的岗位方向", format_func=_t, key="onboarding_group",
        )
        role = None
        if group:
            role = st.pills(
                "具体岗位", ROLE_GROUPS[group], selection_mode="single",
                default=saved.role if saved_group == group else None, key=f"onboarding_role_{group}",
            )
        typed = st.text_input(
            "列表里没有？直接输入岗位名称",
            value=saved.role if saved and not saved_group else "",
            placeholder="例如：Supply Chain Analyst", key="onboarding_typed_role",
        ).strip()
        role = typed or role

        st.text_input("目标城市", value=TARGET_CITY, disabled=True, key="onboarding_city",
                      help="岗位数据来自新加坡的招聘平台，目前只支持新加坡")
        visa_labels = list(VISA_CHOICES)
        saved_visa = next(
            (k for k, v in VISA_CHOICES.items() if saved and v == saved.needs_visa_sponsorship), "暂不确定"
        )
        visa = st.radio(
            "是否需要工作签证担保", visa_labels, horizontal=True,
            index=0 if _keep_choice("onboarding_visa") else visa_labels.index(saved_visa),
            format_func=_t, key="onboarding_visa",
        )
        salary = st.number_input(
            "最低月薪（新币，选填，0 表示不限）", min_value=0, step=100,
            value=(saved.minimum_monthly_salary_sgd or 0) if saved else 0, key="onboarding_salary",
        )
        st.caption("多数公开岗位没有写薪资和签证信息。这两项只在岗位写明时用来筛选，没写的会标为「需要核实」。")
        st.write("")
        _, mid, _ = st.columns([1, 1.4, 1])
        go = mid.button(
            "下一步 →", key="onb_next", type="primary", use_container_width=True,
            disabled=not role, help=None if role else "请先选择或输入岗位",
        )
        if not role:
            st.caption("选择一个岗位方向和具体岗位后，就可以进入下一步。")
        if go and role:
            st.session_state["onboarding_prefs"] = JobPreferences(
                role, TARGET_CITY, int(salary) if salary else None, VISA_CHOICES[visa],
            )
            st.session_state["onboarding_step"] = 2
            st.rerun()
        if profile is not None:
            st.button("← 不改了，回到工作台", key="onb_cancel", type="tertiary", on_click=_close_onboarding)
            return
        st.divider()
        if st.button("不想填？先用示例档案体验", key="onb_demo", type="tertiary"):
            try:
                confirmed = workflow.confirm_profile(DEMO_PROFILE)
                st.session_state["active_profile"] = confirmed
                st.session_state.pop("onboarding_prefs", None)
                _save_cached_profile(confirmed)
                _flash("已切换到示例档案（演示用）。")
                st.rerun()
            except WorkflowError as err:
                st.error(_friendly_error(err))


def _reopen_onboarding() -> None:
    """侧边栏「重新上传简历」：回到引导第 1 页，表单预填当前的方向。"""
    st.session_state["onboarding_step"] = 1
    st.session_state["onboarding_reopen"] = True


def _close_onboarding() -> None:
    """已有档案的用户不改了，直接回到工作台。"""
    for key in ("onboarding_prefs", "onboarding_reopen", "onboarding_step"):
        st.session_state.pop(key, None)


# 品牌图标：黑色圆角方块里一颗薄荷绿星芒，引导页和侧边栏共用。用 SVG 画，不依赖表情符号字体。
LOGO_SVG = (
    '<svg class="logo" viewBox="0 0 48 48" aria-hidden="true">'
    '<rect width="48" height="48" rx="14" fill="#111"/>'
    '<path d="M24 10C25.3 19.5 28.5 22.7 38 24C28.5 25.3 25.3 28.5 24 38C22.7 28.5 19.5 25.3 10 24'
    'C19.5 22.7 22.7 19.5 24 10Z" fill="#789bb8"/>'
    '<path d="M36 8.5C36.4 11.3 36.9 11.6 39.5 12C36.9 12.4 36.4 12.7 36 15.5C35.6 12.7 35.1 12.4 32.5 12'
    'C35.1 11.6 35.6 11.3 36 8.5Z" fill="#fff"/></svg>'
)


def _go_to_page(page_name: str) -> None:
    """Navigate safely via callback before the radio widget is instantiated."""
    st.session_state["workspace_page"] = page_name


NAV_KEY = "nav_radio"


def _on_nav_change() -> None:
    """The user clicked the sidebar nav: record the new page before the script runs."""
    st.session_state["workspace_page"] = st.session_state[NAV_KEY]


def _flash(message: str, kind: str = "success") -> None:
    """Keep a message for the next run, because st.rerun() clears anything shown before it."""
    st.session_state["_flash"] = (kind, message)


def _show_flash() -> None:
    """Show the kept message once, until the user's next action: under the page title,
    and as a toast in the corner, which stays in view when the button was further down."""
    flash = st.session_state.pop("_flash", None)
    if flash:
        kind, message = flash
        getattr(st, kind)(message)
        st.toast(message, icon={"success": "✅", "warning": "⚠️"}.get(kind, "ℹ️"))


def main() -> None:
    st.set_page_config(
        page_title="Career Agent | Workspace",
        page_icon=LOGO_SVG,  # 标签页图标与引导页、侧边栏的星芒一致
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown("""
    <style>
    :root {
      --bg:#f5f8fb;
      --surface:#ffffff;
      --surface-blue:#edf4f9;
      --surface-blue-2:#eaf2f8;
      --line:#dce6ee;
      --line-strong:#cbd9e5;
      --ink:#24384b;
      --ink-strong:#29465e;
      --muted:#71879a;
      --accent:#789bb8;
      --accent-strong:#557b9c;
      --accent-soft:#eaf2f8;
    }

    .stApp,
    [data-testid="stAppViewContainer"] {
      background:var(--bg);
      color:var(--ink);
    }
    /* Streamlit's top bar: transparent so the page background shows through. It stays,
       because it holds the menu and the button that reopens a collapsed sidebar. */
    [data-testid="stHeader"] {
      background:transparent;
    }

    .block-container {
      max-width:1380px;
      padding-top:2.35rem;
      padding-bottom:4rem;
    }

    /* Keep the Streamlit header from intercepting the fixed language selector. */
    [data-testid="stHeader"] { pointer-events:none !important; }
    [data-testid="stHeader"] button,
    [data-testid="stHeader"] a,
    [data-testid="stHeader"] [role="button"] { pointer-events:auto !important; }
    /* Fixed two-choice language switcher: no text-entry or search field. */
    .st-key-ui_language {
      position:fixed;
      top:10px;
      right:94px;
      z-index:2147483000;
      width:148px;
      padding:0;
      background:transparent;
      pointer-events:auto !important;
    }
    .st-key-ui_language [data-testid="stSegmentedControl"] {
      margin:0 !important;
    }
    .st-key-ui_language label { display:none !important; }
    .st-key-ui_language [data-testid="stSegmentedControl"] > div {
      display:flex !important;
      flex-wrap:nowrap !important;
      gap:0 !important;
      border:1px solid #d6e1ea !important;
      border-radius:12px !important;
      background:#fff !important;
      box-shadow:0 4px 14px rgba(41,70,94,.08);
      overflow:hidden;
    }
    .st-key-ui_language [data-testid="stSegmentedControl"] button {
      flex:1 1 0 !important;
      min-width:0 !important;
      min-height:38px !important;
      padding:0 6px !important;
      border:0 !important;
      border-radius:0 !important;
      font-size:12px !important;
      white-space:nowrap !important;
      color:#29465e !important;
      background:transparent !important;
      cursor:pointer !important;
    }
    .st-key-ui_language [data-testid="stSegmentedControl"] button[aria-checked="true"],
    .st-key-ui_language [data-testid="stSegmentedControl"] button[aria-pressed="true"] {
      background:#dceaf5 !important;
      color:#23445f !important;
      font-weight:650 !important;
    }
    .st-key-ui_language [data-testid="stElementToolbar"] { display:none !important; }

    h1,h2,h3 {
      color:var(--ink-strong);
      letter-spacing:-.03em;
    }
    h1 {font-weight:760 !important;}

    /* Sidebar: light surface by default, dark text on white/light areas. */
    [data-testid="stSidebar"] {
      background:#edf4f9;
      border-right:1px solid var(--line);
    }
    [data-testid="stSidebar"] .brand-title {
      display:flex; align-items:center; gap:10px;
      color:#29465e !important;
      font-size:1.32rem;
      font-weight:760;
      margin:8px 0 2px;
      letter-spacing:-.02em;
    }
    [data-testid="stSidebar"] .brand-title .logo {width:32px; height:32px; flex:none;}
    [data-testid="stSidebar"] .brand-caption {
      color:#71879a !important;
      font-size:.72rem;
      letter-spacing:.10em;
      margin-bottom:18px;
    }
    [data-testid="stSidebar"] p,
    [data-testid="stSidebar"] label,
    [data-testid="stSidebar"] span,
    [data-testid="stSidebar"] small {
      color:#30475b;
    }

    /* White controls: force dark text for readability. */
    [data-testid="stSidebar"] input,
    [data-testid="stSidebar"] textarea {
      color:#24384b !important;
      background:#ffffff !important;
      -webkit-text-fill-color:#24384b !important;
    }
    [data-testid="stSidebar"] [data-baseweb="input"],
    [data-testid="stSidebar"] [data-baseweb="base-input"],
    [data-testid="stSidebar"] [data-baseweb="select"] > div {
      background:#ffffff !important;
      color:#24384b !important;
    }
    [data-testid="stSidebar"] [data-testid="stExpander"] {
      background:#ffffff;
      border:1px solid #dce6ee;
      border-radius:12px;
    }
    [data-testid="stSidebar"] [data-testid="stExpander"] * {
      color:#30475b;
    }

    /* Minimal navigation. Selected item is black with white text, like the onboarding steps. */
    [data-testid="stSidebar"] [role="radiogroup"] {
      gap:3px;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label {
      padding:9px 12px;
      border-radius:10px;
      margin:1px 0;
      border:1px solid transparent;
      transition:background .12s ease, border-color .12s ease;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label:hover {
      background:#eaf2f8;
      border-color:#d5e3ee;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
      background:#6688a4;
      border-color:#6688a4;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) p,
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) span {
      color:#ffffff !important;
      font-weight:650;
    }

    /* Header uses the same low-saturation light-blue palette as onboarding. */
    .hero {
      margin-top:0.45rem;
      background:
        radial-gradient(circle at 6% 100%, rgba(184,211,233,.70), transparent 45%),
        linear-gradient(118deg,#e7f0f7 0%,#eff5fa 60%,#e9f2f8 100%);
      border:1px solid #d7e5ef;
      border-radius:20px;
      padding:27px 31px;
      color:var(--ink);
      margin-bottom:18px;
      box-shadow:0 8px 24px rgba(52,82,110,.045);
    }
    .hero h1 {
      font-size:1.95rem;
      color:#29465e !important;
      margin:0 0 7px;
      font-weight:760 !important;
    }
    .hero p {
      color:#3b5064;
      margin:0;
      font-size:.94rem;
    }
    .hero .eyebrow {
      color:#6688a4;
      font-size:.72rem;
      font-weight:700;
      letter-spacing:.14em;
      text-transform:uppercase;
      margin-bottom:9px;
    }

    .section-label {
      font-size:.73rem;
      font-weight:700;
      letter-spacing:.105em;
      text-transform:uppercase;
      color:#6c8194;
      margin:23px 0 9px;
    }
    .job-banner {
      padding:13px 17px;
      border-radius:12px;
      background:#f2f7fb;
      border:1px solid #d7e5ef;
      color:#3b5064;
      margin:10px 0 17px;
    }
    .job-banner b {color:#29465e;}
    .soft-note {
      padding:14px 17px;
      border-radius:12px;
      background:#ffffff;
      border:1px solid var(--line);
      color:#6c8194;
      margin:9px 0;
    }

    /* Cards / forms */
    [data-testid="stMetric"] {
      background:var(--surface);
      border:1px solid var(--line);
      border-radius:15px;
      padding:17px 18px;
      box-shadow:0 4px 15px rgba(52,82,110,.025);
    }
    [data-testid="stMetricValue"] {
      font-weight:740;
      color:#29465e;
    }
    [data-testid="stMetricLabel"] {
      color:#6c8194;
    }
    [data-testid="stVerticalBlockBorderWrapper"] > div {
      border-radius:15px !important;
      border-color:var(--line) !important;
    }
    [data-testid="stForm"] {
      background:#ffffff;
      border:1px solid var(--line);
      border-radius:15px;
      padding:16px;
    }
    [data-testid="stExpander"] {
      background:#ffffff;
      border:1px solid var(--line);
      border-radius:12px;
    }

    /* Buttons: white by default, black for primary, as on the onboarding pages. */
    div.stButton button,
    div.stDownloadButton button {
      border-radius:999px;
      min-height:2.65rem;
      font-weight:620;
      border-color:#d5e2ec;
      color:#24384b;
      background:#ffffff;
    }
    div.stButton button:hover,
    div.stDownloadButton button:hover {
      border-color:#29465e;
      color:#29465e;
      background:#ffffff;
    }
    div.stButton button[kind="primary"] {
      background:#29465e;
      border-color:#29465e;
      color:#ffffff;
    }
    div.stButton button[kind="primary"]:hover {
      background:#36546d;
      border-color:#36546d;
      color:#ffffff;
    }
    div.stButton button[kind="primary"] * {color:#ffffff;}
    .timeline {display:flex; flex-wrap:wrap; align-items:center; gap:6px; margin:2px 0 12px;}
    .tl-step {display:inline-flex; flex-direction:column; padding:6px 12px; border-radius:12px;
      background:#f1f5f9; color:#8fa2b3; border:1px solid #dce6ee; min-width:84px;}
    .tl-step b {font-size:.84rem; font-weight:650;}
    .tl-step i {font-style:normal; font-size:.74rem;}
    .tl-step.done {background:#eaf2f8; color:#29465e; border-color:#d5e3ee;}
    .tl-arrow {color:#8fa2b3;}
    .status-pill {display:inline-block; padding:4px 12px; border-radius:999px; font-size:.82rem;
      font-weight:650; background:#f1f5f9; color:#3b5064; float:right;}
    .status-pill.s-applied, .status-pill.s-interviewing {background:#29465e; color:#ffffff;}
    .status-pill.s-offer {background:#789bb8; color:#ffffff;}
    .status-pill.s-rejected, .status-pill.s-withdrawn {background:#f1f5f9; color:#8fa2b3;}
    div.stFormSubmitButton button {border-radius:999px; min-height:2.65rem; font-weight:620;}
    div.stFormSubmitButton button[kind="primaryFormSubmit"] {
      background:#29465e; border-color:#29465e; color:#ffffff;
    }
    div.stFormSubmitButton button[kind="primaryFormSubmit"]:hover {background:#36546d; border-color:#36546d;}
    div.stFormSubmitButton button[kind="primaryFormSubmit"] * {color:#ffffff;}

    [data-testid="stDataFrame"] {
      border-radius:12px;
      overflow:hidden;
      border:1px solid var(--line);
    }

    .report-score {
      background:#eaf2f8;
      border:1px solid #d5e3ee;
      border-radius:14px;
      padding:16px 18px;
      margin:4px 0 12px;
    }
    .report-score .number {
      font-size:1.65rem;
      color:#29465e;
      font-weight:760;
      line-height:1.05;
    }
    .report-score .label {
      font-size:.76rem;
      color:#6c8194;
      margin-top:5px;
    }
    .report-list {
      background:#ffffff;
      border:1px solid var(--line);
      border-radius:12px;
      padding:14px 16px;
      min-height:118px;
    }
    .report-list b {color:#29465e;}
    .report-list ul {padding-left:1.15rem;margin:.45rem 0 0;}
    .report-list li {color:#3b5064;margin:.25rem 0;}
    .mini-flow {
      display:flex;
      flex-direction:column;
      align-items:center;
      gap:5px;
      padding:3px 0 2px;
    }
    .mini-step {
      width:100%;
      max-width:190px;
      text-align:center;
      padding:8px 12px;
      border-radius:10px;
      background:#ffffff;
      border:1px solid #d5e2ec;
      color:#24384b;
      font-size:.84rem;
      font-weight:620;
      line-height:1.25;
    }
    .mini-arrow {
      color:#8fa2b3;
      font-size:.92rem;
      line-height:1;
      height:13px;
      display:flex;
      align-items:center;
      justify-content:center;
    }

    .chip {
      display:inline-block;
      padding:3px 10px;
      margin:2px 4px 2px 0;
      border-radius:999px;
      font-size:.82rem;
      line-height:1.5;
      border:1px solid;
    }
    .chip-have {background:#e7f0f7;border-color:#d0e0eb;color:#476a85;}
    .chip-gap {background:#f1f5f9;border-color:#d8e4ed;color:#6d8295;}
    .chip-unknown {background:#f1f5f9;border-color:#dce6ee;color:#6c8194;}
    .chip-row {margin:4px 0 8px;}
    .chip-row .chip-title {font-size:.8rem;color:#6c8194;margin-right:6px;font-weight:650;}
    .score-row {display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:-4px 0 10px;}
    .score-pill {background:var(--ink-strong); color:#fff; border-radius:999px; padding:3px 12px;
      font-size:.86rem; font-weight:650;}
    .score-note {font-size:.78rem; color:var(--muted);}
    .line-list {margin:6px 0 8px;}
    .line-list .line-title {font-size:.8rem; color:#6c8194; font-weight:650; margin-bottom:2px;}
    .line-list ul {margin:0; padding-left:1.1rem;}
    .line-list li {font-size:.86rem; line-height:1.55; margin:1px 0;}
    .line-have li::marker {color:var(--accent);}
    .line-have li {color:#36546d;}
    .line-gap li::marker {color:#a7b9c9;}
    .line-gap li {color:#5a7084;}

    @media(max-width:760px) {
      .block-container {padding-top:1rem;}
      .hero {padding:20px;border-radius:15px;}
      .hero h1 {font-size:1.52rem;}
    }
    </style>
    """, unsafe_allow_html=True)

    _render_language_switcher()

    # 侧边栏：品牌、页面导航，最下面是重新上传简历
    with st.sidebar:
        st.markdown(f'<div class="brand-title">{LOGO_SVG}Career Agent</div><div class="brand-caption">SC6117 · CAREER WORKSPACE</div>', unsafe_allow_html=True)
        st.caption("WORKSPACE")
        st.divider()
        # 工作台按求职顺序排：先看岗位，选定后润色简历，再练面试，最后追踪投递。
        pages = ["岗位发现", "简历润色", "模拟面试", "投递追踪"]
        if "_goto_page" in st.session_state:
            st.session_state["workspace_page"] = st.session_state.pop("_goto_page")
        nav_slot = st.container()  # 导航要等到知道每一步的状态后再画
        st.divider()
        reupload_slot = st.container()  # 有档案时才显示「重新上传简历」
        st.caption("求职过程中的每一步，都有迹可循。")

    try:
        workflow = _init_workflow(TEAM_MODULE)
    except IntegrationError as err:
        st.error(f"加载全组模块失败：{err}")
        st.stop()

    # 恢复上次保存的档案；第一次打开时没有档案，也不会自动套用示例档案。
    if "active_profile" not in st.session_state:
        cached = _load_cached_profile()
        try:
            st.session_state["active_profile"] = workflow.confirm_profile(cached) if cached else None
        except WorkflowError:
            st.session_state["active_profile"] = None
    elif st.session_state["active_profile"] is not None:
        workflow.confirm_profile(st.session_state["active_profile"])

    # 第一次打开（或点了「重新上传简历」）：走两页新手引导，确认档案后才进入工作台。
    if st.session_state.get("onboarding_reopen") or st.session_state["active_profile"] is None:
        active = st.session_state["active_profile"]
        onboarding_step = st.session_state.get("onboarding_step", 1)
        if onboarding_step == 2:
            _render_onboarding_experience(workflow, active)
        else:
            _render_onboarding_role(workflow, active)
        st.stop()

    with reupload_slot:
        st.button("重新上传简历", key="reupload_resume", on_click=_reopen_onboarding,
                  use_container_width=True, help="换一份简历，或修改求职方向和城市")

    # 顶部全局状态横幅：所有模块共用候选人及岗位上下文。
    profile: ConfirmedProfile = st.session_state["active_profile"]
    selected_job = workflow.selected_job
    steps = workflow.progress()
    page_states = {STEP_PAGES[s.key]: s.state for s in steps}
    # 当前页面记在 workspace_page 里。导航用固定的 key，不传 index：index 一变，
    # Streamlit 就当它是新控件，用户点的那一下会被丢掉，要点两次才能切页。
    # 用户点导航时由 _on_nav_change 先改 workspace_page；程序跳页时在这里同步导航的选中项。
    current_page = st.session_state.get("workspace_page", pages[0])
    if current_page not in pages:  # 例如旧版本留下的「工作台概览」
        current_page = pages[0]
    # 每次都写一遍：从引导页回来时导航是重新画的，Streamlit 留着旧值却不会推给页面，
    # 不写的话导航会停在第一项，和实际页面对不上。
    st.session_state[NAV_KEY] = current_page
    with nav_slot:
        page = st.radio("导航", pages, key=NAV_KEY, label_visibility="collapsed",
                        on_change=_on_nav_change, format_func=_t)
    st.session_state["workspace_page"] = page

    # 进入岗位发现页时，按引导里填的方向和经历自动列出岗位；档案改了会重新搜索。
    if page == "岗位发现" and st.session_state.get("matches_profile") != profile:
        policy = getattr(workflow._matcher, "policy", None)
        if isinstance(policy, MatchingPolicy):
            try:
                policy.validate_minimum(profile.preferences.minimum_monthly_salary_sgd)
            except ValueError:
                workflow._matcher.configure_ranking(MatchingPolicy(policy.mode, policy.weights, policy.preferred_area))
                st.warning("新档案的最低薪资高于旧目标薪资，已清除目标薪资。")
        _search_jobs(workflow, profile)

    page_names = {
        "岗位发现": ("STEP 01 / DISCOVER", "发现适合你的岗位", "匹配理由、能力缺口和招聘来源，一目了然。"),
        "简历润色": ("STEP 02 / RESUME", "简历润色", "按选定的岗位润色你的经历，逐条对照原文，由你决定用哪一版。"),
        "模拟面试": ("STEP 03 / INTERVIEW", "面试练习室", "练习真实问题，记录反馈，持续提高。"),
        "投递追踪": ("STEP 04 / TRACKING", "申请进度中心", "管理投递状态，及时跟进重要机会。"),
    }
    kicker, title, subtitle = page_names[page]
    st.markdown(
        f'<div class="hero"><div class="eyebrow">{kicker}</div>'
        f'<h1>{title}</h1><p>{subtitle}</p></div>',
        unsafe_allow_html=True,
    )
    _show_flash()
    _render_stepper(steps, page)
    _render_agent_card(workflow, steps, page, searched=bool(st.session_state.get("last_matches")))
    if _is_demo_profile(profile):
        st.info("当前使用示例档案（演示用）。点左侧「重新上传简历」，换成你自己的简历。")
    if selected_job:
        st.markdown(
            '<div class="job-banner">当前岗位　'
            f'<b>{_raw(html.escape(selected_job.title))}</b> · '
            f'{_raw(html.escape(selected_job.company))}'
            f'　<span style="opacity:.7">#{html.escape(selected_job.job_id)}</span></div>',
            unsafe_allow_html=True,
        )

    # ==================== 页面 1：岗位匹配与选岗 ====================
    if page == "岗位发现":
        _render_ranking_preferences(workflow, profile)

        if st.button("↻ 重新搜索岗位"):
            _search_jobs(workflow, profile)
            st.rerun()

        matches = st.session_state.get("last_matches", ())
        if not matches:
            st.info("暂时没有找到匹配的岗位。可以点「↻ 重新搜索岗位」，或点左侧「重新上传简历」调整求职方向。")
        elif all(m.job.source_url.startswith("https://example.com/") for m in matches):
            st.caption("🧪 目前是示例岗位（合成数据），按你的经历关键词排序。接入真实岗位来源后会自动替换。")
        for match in matches:
            job = match.job
            is_current = selected_job is not None and selected_job.job_id == job.job_id
            with st.container(border=True):
                c_info, c_act = st.columns([4.2, 1.2])
                with c_info:
                    st.markdown(f"### {_raw(job.title + ' — ' + job.company)} · {_location_text(job.location)}")
                    score, have_skills, detail_reasons = _split_reasons(match.match_reasons)
                    tags = ""
                    if score:
                        tags += (f'<span class="score-pill">匹配评分 {score}</span>'
                                 '<span class="score-note">按规则计算，不代表录用概率</span>')
                    if _is_synthetic_job(job):
                        tags += '<span class="chip chip-unknown">🧪 合成数据</span>'
                    if tags:
                        st.markdown(f'<div class="score-row">{tags}</div>', unsafe_allow_html=True)
                    st.write(_raw(_preview(job.description)))
                    if len(" ".join(job.description.split())) > DESCRIPTION_PREVIEW_CHARS:
                        with st.expander("查看完整岗位描述"):
                            st.write(_raw(job.description))
                    st.markdown(
                        _line_list("✅ 你具备", have_skills or ("暂未匹配到岗位要求的技能",), "have")
                        + _line_list("⚠️ 你还缺少", _real_gaps(match.gaps, match.unknown_fields) or ("暂未发现",), "gap")
                        + _chip_row(
                            "❓ 需要核实",
                            [_label(f, UNKNOWN_FIELD_LABELS) for f in match.unknown_fields] or [_t("无")],
                            "unknown",
                        ),
                        unsafe_allow_html=True,
                    )
                    if detail_reasons:
                        with st.expander("评分明细"):
                            st.markdown("\n".join(f"- {r}" for r in detail_reasons))
                    st.markdown(f"[查看原始招聘链接]({job.source_url})")
                with c_act:
                    st.write("")
                    if is_current:
                        st.success("🎯 已选定")
                    elif st.button(
                        "选这个岗位 →", key=f"sel_{job.job_id}", type="primary", use_container_width=True,
                    ):
                        try:
                            prev_q = workflow.pending_interview_question
                            workflow.select_job(job.job_id)
                            st.session_state["last_selected_job_id"] = job.job_id
                            message = f"已选定「{job.title}」。下一步：润色你的简历，逐条对照原文。"
                            if prev_q is not None and workflow.pending_interview_question is None:
                                message += "上一岗位的未完成面试已自动结束。"
                            _flash(message)
                            st.session_state["_goto_page"] = "简历润色"
                            st.rerun()
                        except WorkflowError as err:
                            st.error(_friendly_error(err))

    # ==================== 简历润色 ====================
    elif page == "简历润色":
        if selected_job is None:
            st.info("请先在「岗位发现」选择一个目标岗位，再开始简历润色。")
            st.button(
                "前往岗位发现",
                type="primary",
                on_click=_go_to_page,
                args=("岗位发现",),
            )
        else:
            _render_resume_review(workflow, profile, selected_job)

    # ==================== 模拟面试 ====================
    elif page == "模拟面试":
        if selected_job is None:
            st.info("请先在「岗位发现」选择一个目标岗位，再开始模拟面试。")
            st.button(
                "前往岗位发现",
                type="primary",
                on_click=_go_to_page,
                args=("岗位发现",),
            )
        else:
            _render_interview(workflow, selected_job)

    # ==================== 投递追踪 ====================
    elif page == "投递追踪":
        history_data = workflow.history()
        apps = history_data["applications"]
        materials_list = history_data["materials"]
        reports = history_data.get("interview_reports", [])
        today = date.today()
        titles = _job_titles(history_data, st.session_state.get("last_matches", ()))
        if selected_job:
            titles[selected_job.job_id] = f"{selected_job.title} · {selected_job.company}"

        counts = st.columns(len(KANBAN_COLUMNS))
        for col, (heading, statuses) in zip(counts, KANBAN_COLUMNS):
            col.metric(heading, sum(str(a["status"]) in statuses for a in apps))

        if selected_job and not any(a["job_id"] == selected_job.job_id for a in apps):
            with st.container(border=True):
                st.markdown(f"**登记当前岗位：{_raw(html.escape(selected_job.title) + ' · ' + html.escape(selected_job.company))}**")
                st.caption(f"优先关联已通过审核的简历版本；若没有，则关联最近一版。标记「已投递」时，默认 {FOLLOW_UP_DAYS} 天后提醒你跟进。")
                r1, r2, _ = st.columns([1.3, 1.3, 2])
                if r1.button("✅ 我已投递", type="primary", use_container_width=True, key="track_applied"):
                    _record_application(workflow, ApplicationStatus.APPLIED)
                if r2.button("📌 加入计划投递", use_container_width=True, key="track_planned"):
                    _record_application(workflow, ApplicationStatus.PLANNED)

        def _is_due(a: dict) -> bool:
            return bool(a.get("follow_up_on")) and str(a["status"]) in ("planned", "applied") \
                and date.fromisoformat(a["follow_up_on"]) <= today

        due_apps = [a for a in apps if _is_due(a)]
        if due_apps:
            st.warning("⏰ 该跟进了：" + "、".join(titles.get(a["job_id"], a["job_id"]) for a in due_apps)
                       + "。可以在下面的卡片里生成跟进邮件，或者改跟进日期。")

        if not apps:
            st.info("还没有投递记录。练完面试后点「我已投递」或「加入计划投递」，这里就会出现投递卡片。")
        else:
            st.markdown('<div class="section-label">APPLICATIONS / 我的投递</div>', unsafe_allow_html=True)
            ordered = sorted(apps, key=lambda a: (not _is_due(a), STATUS_ORDER.get(str(a["status"]), 9)))
            for app in ordered:
                _render_application_card(
                    workflow, app, titles.get(app["job_id"], app["job_id"]), materials_list, reports, today,
                )
            with st.expander("表格视图与导出"):
                rows = []
                for a in apps:
                    applied_on = next((e["on"] for e in a.get("events", []) if e["status"] == "applied"), "")
                    versions = [m["material_id"] for m in materials_list if m["job"]["job_id"] == a["job_id"]]
                    version = f"第 {versions.index(a['material_id']) + 1} 版" if a.get("material_id") in versions else "—"
                    rows.append({
                        "岗位": titles.get(a["job_id"], a["job_id"]), "状态": _label(a["status"], STATUS_LABELS),
                        "投递日期": applied_on or "—", "简历版本": version, "跟进日期": a.get("follow_up_on") or "—",
                    })
                st.dataframe(rows, use_container_width=True, hide_index=True)
                import csv
                import io
                buffer = io.StringIO()
                writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
                st.download_button("导出投递记录 CSV", data=buffer.getvalue().encode("utf-8-sig"),
                                   file_name="career_applications.csv", mime="text/csv")


if __name__ == "__main__":
    main()