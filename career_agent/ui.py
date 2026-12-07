"""Streamlit Web UI for SC6117 Career Agent (Module E - C & D Synced Edition)."""

import html
import json
import re
import sqlite3
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

# 确保项目根目录在 Python 搜索路径中，防止直接 streamlit run 时找不到 career_agent
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import streamlit as st

from career_agent.contracts import (
    ApplicationRecord,
    ApplicationStatus,
    CandidateFact,
    ConfirmedProfile,
    DraftLine,
    JobPreferences,
    MaterialDraft,
    QuestionSource,
    ReviewStatus,
)
from career_agent.demo_adapters import DEMO_PROFILE
from career_agent.integration import IntegrationError, load_adapters
from career_agent.llm import llm_status
from career_agent.storage import SQLiteHistory
from career_agent.workflow import CareerWorkflow, WorkflowError

DB_PATH = ".career-agent.sqlite3"
PROFILE_CACHE_PATH = Path(".career-agent-profile.json")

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
ALL_STATUSES = "__all__"


def _label(value: object, labels: dict[str, str]) -> str:
    return labels.get(str(value), str(value))


def _application_rows(apps: list[dict]) -> list[dict]:
    """投递记录的表格行：中文列名和状态，不显示候选人编号。"""
    return [
        {
            "岗位编号": a["job_id"],
            "状态": _label(a["status"], STATUS_LABELS),
            "跟进日期": a.get("follow_up_on") or "—",
        }
        for a in apps
    ]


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


def _init_workflow(adapter_module: str | None, extra_sources: list | None = None) -> CareerWorkflow:
    """Load the team's adapters (or the built-in samples when no module is given).

    Questions a user imports by hand are added to the team's question bank through the
    module's build_interviews(), so they work alongside the team's own questions.
    """
    # Version counter changes whenever manually imported interview sources change.
    source_version = st.session_state.get("interview_source_version", 0)
    key = f"workflow::{adapter_module or 'samples'}::srcver={source_version}"
    if key not in st.session_state:
        matcher, materials, interviews = load_adapters(adapter_module or None)
        build_interviews = getattr(sys.modules.get(adapter_module or ""), "build_interviews", None)
        if extra_sources and callable(build_interviews):
            interviews = build_interviews(extra_sources)
        history = SQLiteHistory(_get_connection())
        st.session_state[key] = CareerWorkflow(matcher, materials, interviews, history)
    return st.session_state[key]


def _parse_raw_cv_to_facts(raw_text: str) -> str:
    """将粘贴的纯文本简历行自动拆分为 F01 | 描述 | 原文 格式。"""
    lines = []
    for raw_line in raw_text.strip().splitlines():
        cleaned = re.sub(r"^[\-\*\•\d\.\)\s]+", "", raw_line).strip()
        if len(cleaned) >= 8:
            lines.append(cleaned)
    formatted = []
    for idx, item in enumerate(lines, start=1):
        fid = f"F{idx:02d}"
        formatted.append(f"{fid} | {item} | {item}")
    return "\n".join(formatted)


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
        f"application for the {role_title} position (currently marked as '{status}', scheduled "
        f"for follow-up on {follow_up_on}).\n\n"
        f"I remain very enthusiastic about the opportunity to contribute to {company_name}. "
        f"Please let me know if there is any additional information I can provide to support "
        f"your review process.\n\n"
        f"Thank you very much for your time and consideration.\n\n"
        f"Best regards,\n"
        f"[Your Name]"
    )



def _go_to_page(page_name: str) -> None:
    """Navigate safely via callback before the radio widget is instantiated."""
    st.session_state["workspace_page"] = page_name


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
        page_icon="💼",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown("""
    <style>
    :root {
      --bg:#f3f7fb;
      --surface:#fbfdff;
      --surface-blue:#eaf2f9;
      --surface-blue-2:#e1edf7;
      --line:#d9e5ef;
      --line-strong:#c7d8e6;
      --ink:#26384a;
      --ink-strong:#182a3b;
      --muted:#718397;
      --accent:#789bb8;
      --accent-strong:#557b9c;
      --accent-soft:#dceaf5;
    }

    .stApp,
    [data-testid="stAppViewContainer"] {
      background:var(--bg);
      color:var(--ink);
    }

    .block-container {
      max-width:1380px;
      padding-top:2.35rem;
      padding-bottom:4rem;
    }

    h1,h2,h3 {
      color:var(--ink-strong);
      letter-spacing:-.03em;
    }
    h1 {font-weight:760 !important;}

    /* Sidebar: light surface by default, dark text on white/light areas. */
    [data-testid="stSidebar"] {
      background:#eaf2f8;
      border-right:1px solid var(--line);
    }
    [data-testid="stSidebar"] .brand-title {
      color:#20384e !important;
      font-size:1.32rem;
      font-weight:760;
      margin:8px 0 2px;
      letter-spacing:-.02em;
    }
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
      color:#31465a;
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
      background:#f9fbfd;
      border:1px solid #d4e1ec;
      border-radius:12px;
    }
    [data-testid="stSidebar"] [data-testid="stExpander"] * {
      color:#31465a;
    }

    /* Minimal navigation. Selected item uses darker background + light text. */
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
      background:#e1edf6;
      border-color:#d0dfeb;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
      background:#6689a6;
      border-color:#6689a6;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) p,
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) span {
      color:#f7fbff !important;
      font-weight:650;
    }

    /* Header is intentionally pale, not saturated. */
    .hero {
      margin-top:0.45rem;
      background:linear-gradient(118deg,#e7f1f9 0%,#edf5fb 70%,#e3eef7 100%);
      border:1px solid #d5e4ef;
      border-radius:20px;
      padding:27px 31px;
      color:var(--ink);
      margin-bottom:18px;
      box-shadow:0 8px 24px rgba(58,86,112,.045);
    }
    .hero h1 {
      font-size:1.95rem;
      color:#20374d !important;
      margin:0 0 7px;
      font-weight:760 !important;
    }
    .hero p {
      color:#61788d;
      margin:0;
      font-size:.94rem;
    }
    .hero .eyebrow {
      color:#718ca3;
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
      color:#7890a5;
      margin:23px 0 9px;
    }
    .job-banner {
      padding:13px 17px;
      border-radius:12px;
      background:#edf5fb;
      border:1px solid #d4e3ee;
      color:#567086;
      margin:10px 0 17px;
    }
    .job-banner b {color:#29445b;}
    .soft-note {
      padding:14px 17px;
      border-radius:12px;
      background:#fbfdff;
      border:1px solid var(--line);
      color:#62778a;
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
      color:#74879a;
    }
    [data-testid="stVerticalBlockBorderWrapper"] > div {
      border-radius:15px !important;
      border-color:var(--line) !important;
    }
    [data-testid="stForm"] {
      background:#fbfdff;
      border:1px solid var(--line);
      border-radius:15px;
      padding:16px;
    }
    [data-testid="stExpander"] {
      background:#fbfdff;
      border:1px solid var(--line);
      border-radius:12px;
    }

    /* Buttons: quiet by default, muted blue for primary. */
    div.stButton > button,
    div.stDownloadButton > button {
      border-radius:10px;
      min-height:2.65rem;
      font-weight:620;
      border-color:#cfdeea;
      color:#35516a;
      background:#f9fcfe;
    }
    div.stButton > button:hover,
    div.stDownloadButton > button:hover {
      border-color:#aac1d3;
      color:#29465e;
      background:#f1f7fb;
    }
    div.stButton > button[kind="primary"] {
      background:#6f91ad;
      border-color:#6f91ad;
      color:#ffffff;
    }

    [data-testid="stDataFrame"] {
      border-radius:12px;
      overflow:hidden;
      border:1px solid var(--line);
    }

    .report-score {
      background:#eaf3f9;
      border:1px solid #d2e1ec;
      border-radius:14px;
      padding:16px 18px;
      margin:4px 0 12px;
    }
    .report-score .number {
      font-size:1.65rem;
      color:#355873;
      font-weight:760;
      line-height:1.05;
    }
    .report-score .label {
      font-size:.76rem;
      color:#71879b;
      margin-top:5px;
    }
    .report-list {
      background:#fbfdff;
      border:1px solid var(--line);
      border-radius:12px;
      padding:14px 16px;
      min-height:118px;
    }
    .report-list b {color:#314d64;}
    .report-list ul {padding-left:1.15rem;margin:.45rem 0 0;}
    .report-list li {color:#607589;margin:.25rem 0;}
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
      background:#f8fbfd;
      border:1px solid #cfdde8;
      color:#365169;
      font-size:.84rem;
      font-weight:620;
      line-height:1.25;
    }
    .mini-arrow {
      color:#8aa0b3;
      font-size:.92rem;
      line-height:1;
      height:13px;
      display:flex;
      align-items:center;
      justify-content:center;
    }

    @media(max-width:760px) {
      .block-container {padding-top:1rem;}
      .hero {padding:20px;border-radius:15px;}
      .hero h1 {font-size:1.52rem;}
    }
    </style>
    """, unsafe_allow_html=True)

    extra_interview_sources: list = st.session_state.setdefault("manual_interview_sources", [])

    # 侧边栏：品牌、页面导航，开发者选项放在最下面
    with st.sidebar:
        st.markdown('<div class="brand-title">Career Agent</div><div class="brand-caption">SC6117 · CAREER WORKSPACE</div>', unsafe_allow_html=True)
        st.caption("WORKSPACE")
        st.divider()
        pages = [
            "工作台概览",
            "档案与偏好",
            "岗位发现",
            "CV 与求职信",
            "模拟面试",
            "投递追踪",
        ]
        # 第一次打开（还没有保存过档案）时，从「档案与偏好」开始。
        if (
            "workspace_page" not in st.session_state
            and st.session_state.get("active_profile") is None
            and _load_cached_profile() is None
        ):
            st.session_state["workspace_page"] = "档案与偏好"
        page = st.radio("导航", pages, key="workspace_page", label_visibility="collapsed")
        st.divider()
        st.caption("求职过程中的每一步，都有迹可循。")

        with st.expander("开发者选项", expanded=False):
            st.caption(f"LLM: {llm_status()}")
            adapter_mod = st.text_input(
                "全组集成模块名",
                value=TEAM_MODULE,
                key="adapter_module",
                help="与命令行 --integration 相同。默认加载全组模块；清空则使用内置样例。",
            ).strip()

    try:
        workflow = _init_workflow(adapter_mod or None, extra_interview_sources)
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

    # 顶部全局状态横幅：所有模块共用候选人及岗位上下文。
    profile: ConfirmedProfile | None = st.session_state["active_profile"]
    selected_job = workflow.selected_job

    overview = workflow.history() if profile is not None else {}
    applications_overview = overview.get("applications", [])
    today_overview = date.today()
    due_overview = []
    for a in applications_overview:
        if (a.get("follow_up_on")
                and a.get("status") in ("planned", "applied")):
            try:
                if date.fromisoformat(a["follow_up_on"]) <= today_overview:
                    due_overview.append(a)
            except ValueError:
                pass

    page_names = {
        "工作台概览": ("OVERVIEW", "求职工作台", "把每一次机会，变成清晰的下一步。"),
        "档案与偏好": ("STEP 01 / PROFILE", "候选人档案", "确认真实经历，让每份申请都有可靠依据。"),
        "岗位发现": ("STEP 02 / DISCOVER", "发现适合你的岗位", "匹配理由、能力缺口和招聘来源，一目了然。"),
        "CV 与求职信": ("STEP 03 / MATERIALS", "申请材料工作室", "为目标岗位定制内容，逐行审核事实依据。"),
        "模拟面试": ("STEP 04 / INTERVIEW", "面试练习室", "练习真实问题，记录反馈，持续提高。"),
        "投递追踪": ("STEP 05 / TRACKING", "申请进度中心", "管理投递状态，及时跟进重要机会。"),
    }
    kicker, title, subtitle = page_names[page]
    st.markdown(
        f'<div class="hero"><div class="eyebrow">{kicker}</div>'
        f'<h1>{title}</h1><p>{subtitle}</p></div>',
        unsafe_allow_html=True,
    )
    _show_flash()
    if profile is None and page != "档案与偏好":
        st.info("请先确认你的档案。岗位推荐、简历材料和模拟面试都会依据你在档案里填写的经历。")
        st.button("去填写档案", type="primary", on_click=_go_to_page, args=("档案与偏好",))
        st.stop()
    if _is_demo_profile(profile):
        st.info("当前使用示例档案（演示用）。到「档案与偏好」粘贴你自己的简历，即可替换。")
    if selected_job:
        st.markdown(
            '<div class="job-banner">当前岗位　'
            f'<b>{html.escape(selected_job.title)}</b> · '
            f'{html.escape(selected_job.company)}'
            f'　<span style="opacity:.7">#{html.escape(selected_job.job_id)}</span></div>',
            unsafe_allow_html=True,
        )
    elif page not in ("工作台概览", "档案与偏好"):
        st.info("尚未选定岗位，请先到「岗位发现」搜索并选择目标岗位。")

    if page == "工作台概览":
        st.markdown('<div class="section-label">YOUR PIPELINE / 求职概况</div>', unsafe_allow_html=True)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("已追踪岗位", len(applications_overview))
        c2.metric("已投递", sum(a["status"] == "applied" for a in applications_overview))
        c3.metric("面试阶段", sum(a["status"] == "interviewing" for a in applications_overview))
        c4.metric("待跟进", len(due_overview))
        left, right = st.columns([3, 1], gap="large")
        with left:
            st.markdown('<div class="section-label">RECENT ACTIVITY / 最近申请</div>', unsafe_allow_html=True)
            if applications_overview:
                st.dataframe(
                    _application_rows(list(reversed(applications_overview))[:8]),
                    hide_index=True, use_container_width=True,
                )
            else:
                st.markdown('<div class="soft-note">还没有投递记录。先发现一个心仪的岗位吧。</div>', unsafe_allow_html=True)
            st.markdown('<div class="section-label">QUICK ACTIONS / 快捷开始</div>', unsafe_allow_html=True)
            q1, q2, q3 = st.columns(3)
            q1.button(
                "搜索岗位",
                use_container_width=True,
                on_click=_go_to_page,
                args=("岗位发现",),
            )
            q2.button(
                "定制材料",
                use_container_width=True,
                on_click=_go_to_page,
                args=("CV 与求职信",),
            )
            q3.button(
                "更新进度",
                use_container_width=True,
                on_click=_go_to_page,
                args=("投递追踪",),
            )
        with right:
            st.markdown('<div class="section-label">NEXT UP / 下一步</div>', unsafe_allow_html=True)
            with st.container(border=True):
                st.markdown("**当前求职方向**")
                st.write(profile.preferences.role)
                st.caption(f"{profile.preferences.location} · 档案：{profile.candidate_id}")
                st.divider()
                st.markdown("**需要跟进**")
                if due_overview:
                    for a in due_overview[:5]:
                        st.warning(f"{a['job_id']} · {a['follow_up_on']}")
                else:
                    st.success("目前没有到期的跟进事项")
            st.markdown('<div class="section-label">WORKFLOW / 五步求职流程</div>', unsafe_allow_html=True)
            st.markdown(
                """
                <div class="mini-flow">
                  <div class="mini-step">确认档案</div>
                  <div class="mini-arrow">↓</div>
                  <div class="mini-step">搜索岗位</div>
                  <div class="mini-arrow">↓</div>
                  <div class="mini-step">定制材料</div>
                  <div class="mini-arrow">↓</div>
                  <div class="mini-step">模拟面试</div>
                  <div class="mini-arrow">↓</div>
                  <div class="mini-step">投递追踪</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        st.stop()

    # ==================== 页面 1：档案与偏好 ====================
    if page == "档案与偏好":

        st.caption("生成的每一句简历和求职信都必须对应这里的一条经历；修改档案后需要重新确认并选择岗位。")

        # 第一步：粘贴简历。这是新用户的主要入口。
        with st.container(border=True):
            st.markdown("#### ① 粘贴你的简历")
            raw_cv_input = st.text_area(
                "粘贴你的项目、实习或工作经历（每行一条，系统自动编号 F01、F02…）",
                height=150,
                placeholder="- Built an end-to-end ETL pipeline in Python reducing runtime by 30%.\n- Developed interactive PowerBI dashboards for weekly sales tracking.",
            )
            p1, p2, _ = st.columns([1.8, 1.8, 2.4])
            if p1.button("⚡ 拆分经历并填入下方表单", type="primary", use_container_width=True):
                converted = _parse_raw_cv_to_facts(raw_cv_input)
                if converted:
                    st.session_state["draft_facts_text"] = converted
                    st.success("已拆分！请在下方检查经历和求职偏好，然后点击【确认并保存档案】。")
                else:
                    st.warning("未检测到有效经历行，请至少输入一行描述。")
            if p2.button("先用示例档案体验", use_container_width=True):
                try:
                    confirmed = workflow.confirm_profile(DEMO_PROFILE)
                    st.session_state["active_profile"] = confirmed
                    st.session_state.pop("draft_facts_text", None)
                    _save_cached_profile(confirmed)
                    _flash("已切换到示例档案（演示用）。")
                    st.rerun()
                except WorkflowError as err:
                    st.error(str(err))

        # 第二步：检查并确认。第一次打开时表单是空白的，不预填示例人物的经历。
        # 拆分结果保留到档案保存成功为止，保存失败时不会丢失。
        default_facts_text = st.session_state.get(
            "draft_facts_text",
            "\n".join(f"{f.fact_id} | {f.text} | {f.source_excerpt}" for f in profile.facts)
            if profile is not None else "",
        )
        current_prefs = profile.preferences if profile is not None else JobPreferences("", "Singapore")

        st.markdown("#### ② 检查经历和求职偏好，然后确认")
        with st.form("profile_form"):
            c1, c2, c3, c4 = st.columns([1.2, 1.3, 1.1, 1.2])
            cand_id = c1.text_input("档案名称", value=profile.candidate_id if profile is not None else "my-profile")
            role = c2.text_input("目标岗位", value=current_prefs.role, placeholder="例如：Data Analyst")
            loc = c3.text_input("目标城市", value=current_prefs.location)
            salary_val = current_prefs.minimum_monthly_salary_sgd or 0
            salary = c4.number_input("最低月薪（新币，0 表示不限）", min_value=0, step=100, value=int(salary_val))

            visa_options = {
                "未说明": None,
                "需要": True,
                "不需要": False,
            }
            current_visa_label = next(
                k for k, v in visa_options.items() if v == current_prefs.needs_visa_sponsorship
            )
            visa_choice = st.selectbox(
                "是否需要工作签证担保",
                list(visa_options.keys()),
                index=list(visa_options.keys()).index(current_visa_label),
            )

            st.markdown("#### 我的经历（每行：`编号 | 一句话概括 | 简历原文`）")
            raw_facts = st.text_area("经历列表", value=default_facts_text, height=220)

            submitted = st.form_submit_button("✅ 确认并保存档案", type="primary")

        if submitted:
            try:
                if not (cand_id.strip() and role.strip() and loc.strip()):
                    raise WorkflowError("请填写档案名称、目标岗位和目标城市。")
                if not raw_facts.strip():
                    raise WorkflowError("请至少填写一条经历，可以先在上方粘贴简历并拆分。")
                parsed_facts = []
                for line in raw_facts.strip().splitlines():
                    if not line.strip():
                        continue
                    parts = [p.strip() for p in line.split("|")]
                    if len(parts) < 2:
                        raise WorkflowError(f"格式不对，请用 `编号 | 一句话概括 | 简历原文` 的格式：{line}")
                    fid, ftext = parts[0], parts[1]
                    fexcerpt = parts[2] if len(parts) >= 3 and parts[2] else ftext
                    parsed_facts.append(CandidateFact(fid, ftext, fexcerpt))

                new_profile = ConfirmedProfile(
                    candidate_id=cand_id.strip(),
                    facts=tuple(parsed_facts),
                    preferences=JobPreferences(
                        role=role.strip(),
                        location=loc.strip(),
                        minimum_monthly_salary_sgd=int(salary) if salary > 0 else None,
                        needs_visa_sponsorship=visa_options[visa_choice],
                    ),
                )
                confirmed = workflow.confirm_profile(new_profile)
                st.session_state["active_profile"] = confirmed
                st.session_state.pop("draft_facts_text", None)
                _save_cached_profile(confirmed)
                _flash("档案已确认并保存，刷新页面后仍会保留。")
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))

        with st.expander("开发测试：上传档案文件（JSON）", expanded=False):
            uploaded_file = st.file_uploader("选择档案文件（JSON）", type=["json"])
            if uploaded_file is not None:
                if st.button("载入此档案", use_container_width=False):
                    try:
                        raw_json = json.loads(uploaded_file.getvalue().decode("utf-8-sig"))
                        loaded_prof = _deserialize_profile(raw_json)
                        confirmed = workflow.confirm_profile(loaded_prof)
                        st.session_state["active_profile"] = confirmed
                        st.session_state.pop("draft_facts_text", None)
                        _save_cached_profile(confirmed)
                        _flash("已载入并确认档案。")
                        st.rerun()
                    except Exception as err:
                        st.error(f"档案文件无法读取或内容不完整：{err}")

    # ==================== 页面 2：岗位匹配与选岗 ====================
    elif page == "岗位发现":

        if st.button("搜索匹配岗位", type="primary"):
            try:
                st.session_state["last_matches"] = workflow.search()
                saved_id = st.session_state.get("last_selected_job_id")
                if saved_id and workflow.selected_job is None:
                    if any(m.job.job_id == saved_id for m in st.session_state["last_matches"]):
                        workflow.select_job(saved_id)
                        st.rerun()
            except WorkflowError as err:
                st.error(str(err))

        matches = st.session_state.get("last_matches", ())
        if not matches:
            st.info("点击上方按钮检索岗位。选定岗位后，后续生成材料、面试和追踪将自动沿用该岗位。")
        for match in matches:
            job = match.job
            is_current = selected_job is not None and selected_job.job_id == job.job_id
            with st.container(border=True):
                c_info, c_act = st.columns([4.2, 1.2])
                with c_info:
                    st.markdown(f"### {job.title} — {job.company} (`{job.location}`)")
                    st.write(job.description)
                    st.markdown(f"**✅ 匹配理由：** {', '.join(match.match_reasons)}")
                    st.markdown(f"**⚠️ 能力缺口：** {', '.join(match.gaps) if match.gaps else '无'}")
                    st.markdown(
                        f"**❓ 待确认信息：** {', '.join(match.unknown_fields) if match.unknown_fields else '无'} | [查看原始招聘链接]({job.source_url})"
                    )
                with c_act:
                    st.write("")
                    if is_current:
                        st.success("🎯 已选定")
                    elif st.button("选定此岗位", key=f"sel_{job.job_id}", use_container_width=True):
                        try:
                            prev_q = workflow.pending_interview_question
                            workflow.select_job(job.job_id)
                            st.session_state["last_selected_job_id"] = job.job_id
                            if prev_q is not None and workflow.pending_interview_question is None:
                                _flash("已切换岗位，上一岗位的未完成面试已自动结束。", "info")
                            st.rerun()
                        except WorkflowError as err:
                            st.error(str(err))

    # ==================== 页面 3：材料定制与审核 ====================
    elif page == "CV 与求职信":

        if st.button("生成当前岗位定制材料", type="primary"):
            try:
                saved = workflow.generate_materials()
                st.session_state["current_material_id"] = saved.material_id
                st.success(f"生成成功！材料编号：#{saved.material_id}")
            except WorkflowError as err:
                st.error(str(err))

        history_data = workflow.history()
        materials_list = history_data["materials"]
        if not materials_list:
            st.info("暂无已生成材料，请先选定岗位并点击上方生成按钮。")
            return

        mat_options = {
            f"#{m['material_id']} | {m['job']['title']} @ {m['job']['company']} [{_label(m['review_status'], REVIEW_LABELS)}]": m["material_id"]
            for m in reversed(materials_list)
        }
        default_idx = 0
        if "current_material_id" in st.session_state:
            for idx, mid in enumerate(mat_options.values()):
                if mid == st.session_state["current_material_id"]:
                    default_idx = idx
                    break

        chosen_label = st.selectbox("选择查看/审核的材料版本", list(mat_options.keys()), index=default_idx)
        mat_id = mat_options[chosen_label]
        record = workflow.saved_material(mat_id)
        draft = record["draft"]
        evidence_map = {e["fact_id"]: e["source_excerpt"] for e in record["evidence"]}

        st.caption(
            f"审核状态：{_label(record['review_status'], REVIEW_LABELS)} | 修改自：{'#' + str(record['revision_of']) if record['revision_of'] else '初稿'} | 审核意见：{record['review_note'] or '无'}"
        )

        col_trace, col_preview = st.columns([3.2, 2.5])

        with col_trace:
            st.markdown("#### 🔍 逐行核对经历依据")
            st.markdown("**📄 定制简历要点**")
            for idx, line in enumerate(draft["resume"], 1):
                with st.container(border=True):
                    fids_badge = " ".join(f"`[{fid}]`" for fid in line["fact_ids"])
                    st.markdown(f"**{idx}.** {line['text']}  {fids_badge}")
                    for fid in line["fact_ids"]:
                        src = evidence_map.get(fid, "未找到原文摘录")
                        st.caption(f"↳ 原始依据 **{fid}**：_{src}_")

            st.markdown("**✉️ 求职信段落**")
            for idx, line in enumerate(draft["cover_letter"], 1):
                with st.container(border=True):
                    fids_badge = " ".join(f"`[{fid}]`" for fid in line["fact_ids"])
                    st.markdown(f"**{idx}.** {line['text']}  {fids_badge}")
                    for fid in line["fact_ids"]:
                        src = evidence_map.get(fid, "未找到原文摘录")
                        st.caption(f"↳ 原始依据 **{fid}**：_{src}_")

            if draft["pending_items"]:
                st.warning("岗位要求中尚未覆盖、需要你确认的内容：\n" + "\n".join(f"- {item}" for item in draft["pending_items"]))

        with col_preview:
            st.markdown("#### 📑 完整排版预览与导出")
            full_md, full_txt = _render_full_document_preview(record["job"], draft)
            with st.container(border=True):
                st.markdown(full_md)

            dl1, dl2 = st.columns(2)
            dl1.download_button(
                "⬇️ 下载 Markdown (.md)",
                data=full_md,
                file_name=f"application_{record['job']['job_id']}_v{mat_id}.md",
                mime="text/markdown",
                use_container_width=True,
            )
            dl2.download_button(
                "⬇️ 下载纯文本 (.txt)",
                data=full_txt,
                file_name=f"application_{record['job']['job_id']}_v{mat_id}.txt",
                mime="text/plain",
                use_container_width=True,
            )

        st.divider()
        st.markdown("#### ✍️ 审核与修改")
        note_input = st.text_input("审核意见（需要修改时填写）", value=record["review_note"] or "")
        b1, b2, _ = st.columns([1.5, 1.5, 3])
        if b1.button("✅ 通过", use_container_width=True):
            try:
                workflow.review_material(mat_id, ReviewStatus.APPROVED, note=note_input)
                _flash("已通过审核。")
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))
        if b2.button("📝 需要修改", use_container_width=True):
            try:
                workflow.review_material(mat_id, ReviewStatus.CHANGES_REQUESTED, note=note_input)
                _flash("已标记为需要修改。", "warning")
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))

        with st.expander("修改并另存为新版本"):
            with st.form(f"revise_form_{mat_id}"):
                st.caption("每行格式：`文字 | 经历编号1,经历编号2`（只能引用档案里已有的经历编号）")
                res_edit = st.text_area(
                    "修改简历要点",
                    value="\n".join(f"{l['text']} | {','.join(l['fact_ids'])}" for l in draft["resume"]),
                    height=130,
                )
                cl_edit = st.text_area(
                    "修改求职信段落",
                    value="\n".join(f"{l['text']} | {','.join(l['fact_ids'])}" for l in draft["cover_letter"]),
                    height=130,
                )
                if st.form_submit_button("💾 另存为新版本"):
                    try:
                        def _parse_lines(raw: str) -> tuple[DraftLine, ...]:
                            out = []
                            for row in raw.strip().splitlines():
                                if not row.strip():
                                    continue
                                text_part, ids_part = row.rsplit("|", 1)
                                fids = tuple(x.strip() for x in ids_part.split(",") if x.strip())
                                out.append(DraftLine(text_part.strip(), fids))
                            return tuple(out)

                        revised_draft = MaterialDraft(
                            job_id=draft["job_id"],
                            resume=_parse_lines(res_edit),
                            cover_letter=_parse_lines(cl_edit),
                            pending_items=tuple(draft["pending_items"]),
                        )
                        new_saved = workflow.revise_material(mat_id, revised_draft)
                        st.session_state["current_material_id"] = new_saved.material_id
                        _flash(f"已另存为新版本 #{new_saved.material_id}，等待审核。")
                        st.rerun()
                    except (ValueError, WorkflowError) as err:
                        st.error(f"保存失败：{err}")

    # ==================== 页面 4：模拟面试 ====================
    elif page == "模拟面试":


        with st.expander("可选：手工导入面经真题块", expanded=False):
            st.caption(
                "每行一个字段：`Q`（题目）、`Type`（类型）、`Company`（公司）、`Source`（来源）、"
                "`Citation`（出处说明）或 `URL`（链接）。必须写明来源，以及链接或出处说明之一。"
            )
            sample_q = (
                "Q: How do you validate a weekly SQL dashboard?\n"
                "Type: technical\n"
                "Company: Example Retail Analytics\n"
                "Source: Candidate report\n"
                "Citation: Interview notes, 2026-11"
            )
            manual_raw = st.text_area("面经录入块", value=sample_q, height=130)
            if st.button("导入这组面经到题库"):
                try:
                    from career_agent.interview import ManualImportSource

                    src = ManualImportSource.from_text(manual_raw)
                    extra_interview_sources.append(src)
                    st.session_state["interview_source_version"] = (
                        st.session_state.get("interview_source_version", 0) + 1
                    )
                    # 重建 workflow 以挂载新题库
                    for k in list(st.session_state.keys()):
                        if k.startswith("workflow::"):
                            del st.session_state[k]
                    _flash("已导入面经题库！点击下方【重新开始新一轮面试】即可抽取。")
                    st.rerun()
                except Exception as err:
                    st.error(f"导入失败：{err}")

        if "interview_chat_log" not in st.session_state:
            st.session_state["interview_chat_log"] = {}

        current_job_id = selected_job.job_id if selected_job else "__none__"
        chat_history: list = st.session_state["interview_chat_log"].setdefault(current_job_id, [])

        c_start, c_restart, _ = st.columns([1.8, 1.8, 2.4])
        if c_start.button("开始 / 获取当前面试题", type="primary", use_container_width=True):
            try:
                workflow.start_interview(restart=False)
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))
        if c_restart.button("重新开始新一轮面试", use_container_width=True):
            try:
                workflow.start_interview(restart=True)
                st.session_state["interview_chat_log"][current_job_id] = []
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))

        if chat_history:
            st.markdown("#### 本轮面试对话记录")
            for idx, turn in enumerate(chat_history, start=1):
                src_label = (
                    "🏢 公司真实面经"
                    if turn.prompt.source_kind is QuestionSource.COMPANY
                    else "💡 通用/追问练习题"
                )
                with st.container(border=True):
                    st.markdown(f"**第 {idx} 轮提问 ({src_label})：** {turn.prompt.question}")
                    if turn.prompt.source_url:
                        st.caption(f"题目来源链接：{turn.prompt.source_url}")
                    st.markdown(f"**你的回答：** {turn.answer}")
                    st.success(f"**面试官反馈：**\n\n{turn.assessment.feedback}")
                    if turn.assessment.reference_answer:
                        st.info(f"**参考回答：** {turn.assessment.reference_answer}")

        prompt = workflow.pending_interview_question
        if prompt:
            source_badge = (
                "🏢 公司真实面经" if prompt.source_kind is QuestionSource.COMPANY else "💡 通用/追问练习题"
            )
            st.markdown(f"### 当前待回答问题 ({source_badge})")
            st.warning(prompt.question)
            if prompt.source_url:
                st.caption(f"题目来源链接：{prompt.source_url}")

            with st.form("interview_answer_form"):
                ans = st.text_area("输入你的回答（建议使用 STAR 法则说明具体做法与验证步骤）", height=120)
                if st.form_submit_button("提交回答并获取反馈", type="primary"):
                    try:
                        turn = workflow.answer_interview(ans)
                        chat_history.append(turn)
                        st.rerun()
                    except WorkflowError as err:
                        st.error(str(err))
        else:
            if chat_history:
                st.success("🎉 本轮模拟面试已完成！如需继续练习，可点击上方【重新开始新一轮面试】。")
            else:
                st.info("当前没有待回答的题目，点击上方【开始 / 获取当前面试题】开始练习。")

        saved_reports = workflow.history().get("interview_reports", [])
        if saved_reports:
            st.markdown(
                '<div class="section-label">INTERVIEW REPORTS / 历史评估</div>',
                unsafe_allow_html=True,
            )
            report_options = {
                f"#{rep.get('report_id', '-')} · {rep.get('job_title', 'Interview')} · "
                f"{rep.get('company', '')}": rep
                for rep in reversed(saved_reports)
            }
            chosen_report_label = st.selectbox(
                "选择评估报告",
                list(report_options.keys()),
                key="interview_report_selector",
            )
            rep = report_options[chosen_report_label]
            overall_score = int(rep.get("overall_score", 0) or 0)

            r1, r2 = st.columns([1, 2.2], gap="large")
            with r1:
                st.markdown(
                    '<div class="report-score">'
                    f'<div class="number">{overall_score}/100</div>'
                    '<div class="label">本轮面试总分</div>'
                    '</div>',
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"{rep.get('job_title', 'Role')} · {rep.get('company', '')}"
                )
                dimensions = rep.get("by_dimension", {}) or {}
                if dimensions:
                    for dim, score in dimensions.items():
                        st.progress(
                            max(0.0, min(1.0, float(score) / 100)),
                            text=f"{_label(dim, DIMENSION_LABELS)}  {score}/100",
                        )

            with r2:
                insight_cols = st.columns(3)
                report_sections = [
                    ("做得好的地方", rep.get("strengths", [])),
                    ("优先改进", rep.get("priorities", [])),
                    ("下一步练习", rep.get("next_steps", [])),
                ]
                for col, (heading, items) in zip(insight_cols, report_sections):
                    with col:
                        safe_items = items or ["暂无"]
                        item_html = "".join(
                            f"<li>{html.escape(str(item))}</li>" for item in safe_items
                        )
                        st.markdown(
                            f'<div class="report-list"><b>{heading}</b>'
                            f'<ul>{item_html}</ul></div>',
                            unsafe_allow_html=True,
                        )

            questions = rep.get("questions", []) or []
            if questions:
                with st.expander(f"逐题结果（共 {len(questions)} 题）"):
                    for idx, q in enumerate(questions, 1):
                        q_score = q.get("score", 0)
                        st.markdown(
                            f"**{idx}. {q.get('question', 'Question')}**  "
                            f"`{q_score}/4` · {_label(q.get('dimension', 'general'), DIMENSION_LABELS)}"
                        )
                        st.caption(f"题目来源：{q.get('source', '未知')}")
                        if q.get("top_gap"):
                            st.write(f"改进重点：{q['top_gap']}")
                        if idx != len(questions):
                            st.divider()

    # ==================== 页面 5：投递追踪与到期提醒 ====================
    elif page == "投递追踪":

        history_data = workflow.history()
        apps = history_data["applications"]
        materials_list = history_data["materials"]
        today = date.today()

        due_apps = []
        for app in apps:
            if app["follow_up_on"] and app["status"] in (ApplicationStatus.PLANNED, ApplicationStatus.APPLIED):
                if date.fromisoformat(app["follow_up_on"]) <= today:
                    due_apps.append(app)

        st.markdown('<div class="section-label">APPLICATION ANALYTICS / 投递概况</div>', unsafe_allow_html=True)
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("全部", len(apps))
        s2.metric("计划投递", sum(str(a["status"]).lower() == "planned" for a in apps))
        s3.metric("已投递", sum(str(a["status"]).lower() == "applied" for a in apps))
        s4.metric("待跟进", len(due_apps))

        if due_apps:
            st.error(
                "⏰ **到期跟进提醒**：以下岗位已到达或超过设定跟进日期，请及时处理：\n"
                + "\n".join(
                    f"- 岗位 `{a['job_id']}`（当前状态：{_label(a['status'], STATUS_LABELS)}，计划跟进日：{a['follow_up_on']}）"
                    for a in due_apps
                )
            )
            with st.expander("✉️ 为到期岗位生成跟进邮件草稿"):
                for app in due_apps:
                    st.markdown(f"**针对岗位 `{app['job_id']}` 的跟进邮件：**")
                    email_draft = _generate_followup_email(
                        app["job_id"], app["status"], app["follow_up_on"], materials_list
                    )
                    st.text_area(
                        f"邮件草稿 ({app['job_id']})",
                        value=email_draft,
                        height=210,
                        key=f"email_draft_{app['job_id']}",
                    )

        with st.container(border=True):
            st.markdown("#### 更新当前锁定岗位的投递进度")
            if selected_job:
                st.write(f"目标岗位：**{selected_job.title}** @ **{selected_job.company}** (`{selected_job.job_id}`)")
                with st.form("track_form"):
                    c1, c2, c3 = st.columns([2, 2, 1.3])
                    current_record = next(
                        (a for a in apps if a["job_id"] == selected_job.job_id), None
                    )
                    status_values = [item.value for item in ApplicationStatus]
                    current_status = current_record["status"] if current_record else "planned"
                    status_choice = c1.selectbox(
                        "投递状态", status_values, format_func=lambda v: _label(v, STATUS_LABELS),
                        index=status_values.index(current_status)
                        if current_status in status_values else 0,
                    )
                    saved_followup = current_record.get("follow_up_on") if current_record else None
                    use_followup = c2.checkbox(
                        "设置下次跟进提醒日期", value=bool(saved_followup)
                    )
                    followup_date = c2.date_input(
                        "跟进日期",
                        value=date.fromisoformat(saved_followup) if saved_followup else today,
                    )
                    st.write("")
                    if c3.form_submit_button("保存记录", type="primary", use_container_width=True):
                        try:
                            rec = workflow.track_application(
                                ApplicationStatus(status_choice),
                                followup_date if use_followup else None,
                            )
                            _flash(f"已将 {rec.job_id} 的状态更新为「{_label(rec.status, STATUS_LABELS)}」。")
                            st.rerun()
                        except WorkflowError as err:
                            st.error(str(err))
            else:
                st.warning("请先在「岗位发现」选择一个岗位，才能更新其投递状态。")

        st.markdown('<div class="section-label">APPLICATION RECORDS / 全部投递记录</div>', unsafe_allow_html=True)
        if apps:
            status_filter = st.selectbox(
                "筛选投递状态",
                [ALL_STATUSES] + sorted({str(a["status"]) for a in apps}),
                format_func=lambda v: "全部状态" if v == ALL_STATUSES else _label(v, STATUS_LABELS),
                key="application_status_filter",
            )
            visible_apps = [
                a for a in apps
                if status_filter == ALL_STATUSES or str(a["status"]) == status_filter
            ]
            st.dataframe(
                _application_rows(visible_apps),
                use_container_width=True,
                hide_index=True,
            )
            import csv
            import io
            export_buffer = io.StringIO()
            export_rows = _application_rows(visible_apps)
            columns = ["岗位编号", "状态", "跟进日期"]
            writer = csv.DictWriter(export_buffer, fieldnames=columns)
            writer.writeheader()
            writer.writerows(export_rows)
            st.download_button(
                "导出投递记录 CSV",
                data=export_buffer.getvalue().encode("utf-8-sig"),
                file_name="career_applications.csv",
                mime="text/csv",
            )

            with st.expander("快捷更新已有追踪记录的状态"):
                app_map = {a["job_id"]: a for a in apps}
                chosen_job_id = st.selectbox("选择要修改的岗位", list(app_map.keys()))
                target_app = app_map[chosen_job_id]
                status_values = [s.value for s in ApplicationStatus]
                cur_status_idx = status_values.index(target_app["status"]) if target_app["status"] in status_values else 0

                with st.form("quick_update_app_form"):
                    qc1, qc2, qc3 = st.columns([2, 2, 1.3])
                    new_st = qc1.selectbox(
                        "新状态", status_values, index=cur_status_idx,
                        format_func=lambda v: _label(v, STATUS_LABELS),
                    )
                    keep_date = qc2.checkbox(
                        "设置跟进日期",
                        value=bool(target_app["follow_up_on"]),
                    )
                    default_dt = (
                        date.fromisoformat(target_app["follow_up_on"])
                        if target_app["follow_up_on"]
                        else today
                    )
                    new_dt = qc2.date_input("跟进日期", value=default_dt)
                    if qc3.form_submit_button("更新状态", use_container_width=True):
                        try:
                            conn = _get_connection()
                            hist = SQLiteHistory(conn)
                            hist.save_application(
                                ApplicationRecord(
                                    candidate_id=profile.candidate_id,
                                    job_id=chosen_job_id,
                                    status=ApplicationStatus(new_st),
                                    follow_up_on=new_dt if keep_date else None,
                                )
                            )
                            _flash(f"已将 {chosen_job_id} 的状态更新为「{_label(new_st, STATUS_LABELS)}」。")
                            st.rerun()
                        except Exception as err:
                            st.error(f"更新失败：{err}")
        else:
            st.info("暂无投递记录。")


if __name__ == "__main__":
    main()