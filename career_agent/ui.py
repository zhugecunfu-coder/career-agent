"""Streamlit Web UI for SC6117 Career Agent (Module E - C & D Synced Edition)."""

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
from career_agent.storage import SQLiteHistory
from career_agent.workflow import CareerWorkflow, WorkflowError

DB_PATH = ".career-agent.sqlite3"
PROFILE_CACHE_PATH = Path(".career-agent-profile.json")


def _serialize_profile(profile: ConfirmedProfile) -> dict:
    return asdict(profile)


def _deserialize_profile(data: dict) -> ConfirmedProfile:
    return ConfirmedProfile(
        candidate_id=data["candidate_id"],
        facts=tuple(CandidateFact(**f) for f in data["facts"]),
        preferences=JobPreferences(**data["preferences"]),
    )


def _load_cached_profile() -> ConfirmedProfile:
    if PROFILE_CACHE_PATH.exists():
        try:
            return _deserialize_profile(json.loads(PROFILE_CACHE_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    return DEMO_PROFILE


def _save_cached_profile(profile: ConfirmedProfile) -> None:
    PROFILE_CACHE_PATH.write_text(json.dumps(_serialize_profile(profile), indent=2), encoding="utf-8")


@st.cache_resource
def _get_connection() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH, check_same_thread=False)


def _build_real_interviews(extra_sources: list | None = None):
    """构建模块 D 的真实 InterviewEngine 实例。"""
    from career_agent.interview import InterviewEngine, QuestionBank

    bank = QuestionBank(sources=extra_sources or ())
    return InterviewEngine(bank)


def _init_workflow(
    adapter_module: str | None,
    use_real_materials: bool,
    use_real_interviews: bool,
    extra_sources: list | None = None,
) -> CareerWorkflow:
    src_count = len(extra_sources) if extra_sources else 0
    key = f"workflow::{adapter_module or 'demo'}::mat={use_real_materials}::int={use_real_interviews}::src={src_count}"
    if key not in st.session_state:
        matcher, materials, interviews = load_adapters(adapter_module or None)
        if not adapter_module:
            if use_real_materials:
                try:
                    from career_agent.materials import materials as real_materials
                    materials = real_materials
                except ImportError:
                    pass
            if use_real_interviews:
                try:
                    interviews = _build_real_interviews(extra_sources)
                except ImportError:
                    pass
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


def main() -> None:
    st.set_page_config(page_title="SC6117 Career Agent", layout="wide")

    extra_interview_sources: list = st.session_state.setdefault("manual_interview_sources", [])

    # 侧边栏：适配器切换 & 进度恢复
    with st.sidebar:
        st.header("⚙️ 系统设置")
        use_real_mat = st.checkbox(
            "启用真实材料生成器 (Module C)",
            value=True,
            help="自动加载 career_agent/materials.py 中的 EvidenceMaterials 进行真实关键词对齐",
        )
        use_real_int = st.checkbox(
            "启用真实面试引擎 (Module D)",
            value=True,
            help="自动加载 career_agent/interview/ 中的 InterviewEngine，支持多轮追问与报告归档",
        )
        adapter_mod = st.text_input(
            "全组集成模块名 (可选)",
            value="",
            placeholder="例如: team_adapters",
            help="对应 A 的 --integration 参数，填入后自动加载完整 B/C/D 真实适配器",
        ).strip()

        try:
            workflow = _init_workflow(adapter_mod or None, use_real_mat, use_real_int, extra_interview_sources)
        except IntegrationError as err:
            st.error(f"加载适配器失败: {err}")
            st.stop()

        if "active_profile" not in st.session_state:
            cached = _load_cached_profile()
            try:
                st.session_state["active_profile"] = workflow.confirm_profile(cached)
            except WorkflowError:
                st.session_state["active_profile"] = workflow.confirm_profile(DEMO_PROFILE)
        else:
            workflow.confirm_profile(st.session_state["active_profile"])

        st.divider()
        page = st.radio(
            "工作流导航",
            [
                "1. 档案与偏好确认",
                "2. 岗位匹配与选岗",
                "3. CV / 求职信定制与审核",
                "4. 真题模拟面试",
                "5. 投递追踪与到期提醒",
            ],
        )

    # 顶部全局状态横幅（跨页面沿用当前岗位 + 刷新自动恢复）
    profile: ConfirmedProfile = st.session_state["active_profile"]
    selected_job = workflow.selected_job

    col_p, col_j = st.columns([1.2, 2.3])
    with col_p:
        st.caption(
            f"👤 候选人：`{profile.candidate_id}` | 目标：**{profile.preferences.role}** ({profile.preferences.location})"
        )
    with col_j:
        if selected_job:
            st.info(f"🎯 当前锁定岗位：**{selected_job.title}** @ **{selected_job.company}** (`{selected_job.job_id}`)")
        else:
            st.warning("⚠️ 尚未选定目标岗位，请前往【2. 岗位匹配与选岗】选择。")

    # ==================== 页面 1：档案与偏好 ====================
    if page == "1. 档案与偏好确认":
        st.subheader("1. 候选人事实库 (Fact Bank) 与求职偏好")
        st.caption("所有生成的简历与求职信必须严格溯源至此处的 Fact ID；修改档案后需重新确认并选岗。")

        with st.expander("📥 快捷导入：上传 JSON 档案 或 粘贴原始简历自动拆分为 Fact ID", expanded=False):
            tab_json, tab_paste = st.tabs(["上传标准 JSON 档案", "粘贴纯文本简历自动提取"])
            with tab_json:
                uploaded_file = st.file_uploader("选择符合 ConfirmedProfile 格式的 JSON 文件", type=["json"])
                if uploaded_file is not None:
                    if st.button("载入此 JSON 档案", use_container_width=False):
                        try:
                            raw_json = json.loads(uploaded_file.getvalue().decode("utf-8-sig"))
                            loaded_prof = _deserialize_profile(raw_json)
                            confirmed = workflow.confirm_profile(loaded_prof)
                            st.session_state["active_profile"] = confirmed
                            _save_cached_profile(confirmed)
                            st.success("已成功载入并确认 JSON 档案！")
                            st.rerun()
                        except Exception as err:
                            st.error(f"JSON 解析或校验失败：{err}")

            with tab_paste:
                raw_cv_input = st.text_area(
                    "粘贴你的简历项目/实习经历（每行一条，系统自动分配 F01, F02...）",
                    height=130,
                    placeholder="- Built an end-to-end ETL pipeline in Python reducing runtime by 30%.\n- Developed interactive PowerBI dashboards for weekly sales tracking.",
                )
                if st.button("⚡ 自动转换为 Fact 格式并填入下方表单"):
                    converted = _parse_raw_cv_to_facts(raw_cv_input)
                    if converted:
                        st.session_state["draft_facts_text"] = converted
                        st.success("已转换！请检查下方表单中的内容并点击【确认并保存档案】。")
                    else:
                        st.warning("未检测到有效经历行，请至少输入一行描述。")

        default_facts_text = st.session_state.pop(
            "draft_facts_text",
            "\n".join(f"{f.fact_id} | {f.text} | {f.source_excerpt}" for f in profile.facts),
        )

        with st.form("profile_form"):
            c1, c2, c3, c4 = st.columns([1.2, 1.3, 1.1, 1.2])
            cand_id = c1.text_input("Candidate ID", value=profile.candidate_id)
            role = c2.text_input("目标岗位 (Role)", value=profile.preferences.role)
            loc = c3.text_input("目标地点 (Location)", value=profile.preferences.location)
            salary_val = profile.preferences.minimum_monthly_salary_sgd or 0
            salary = c4.number_input("最低月薪 SGD (0=不限)", min_value=0, step=100, value=int(salary_val))

            visa_options = {
                "未指定 (Unspecified)": None,
                "需要签证担保 (Yes)": True,
                "不需要签证担保 (No)": False,
            }
            current_visa_label = next(
                k for k, v in visa_options.items() if v == profile.preferences.needs_visa_sponsorship
            )
            visa_choice = st.selectbox(
                "签证担保需求 (Visa Sponsorship)",
                list(visa_options.keys()),
                index=list(visa_options.keys()).index(current_visa_label),
            )

            st.markdown("#### 已确认经历事实（每行格式：`Fact_ID | 提炼描述 | 原始简历摘录`）")
            raw_facts = st.text_area("事实列表", value=default_facts_text, height=220)

            col_btn1, col_btn2, _ = st.columns([1.6, 1.6, 2.8])
            submitted = col_btn1.form_submit_button("✅ 确认并保存档案", type="primary", use_container_width=True)
            reset_demo = col_btn2.form_submit_button("🔄 重置为 Demo 档案", use_container_width=True)

        if reset_demo:
            try:
                confirmed = workflow.confirm_profile(DEMO_PROFILE)
                st.session_state["active_profile"] = confirmed
                _save_cached_profile(confirmed)
                st.success("已重置为 Demo 档案！")
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))

        if submitted:
            try:
                parsed_facts = []
                for line in raw_facts.strip().splitlines():
                    if not line.strip():
                        continue
                    parts = [p.strip() for p in line.split("|")]
                    if len(parts) < 2:
                        raise WorkflowError(f"格式错误，请使用 `ID | 描述 | 原文` 分隔：{line}")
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
                _save_cached_profile(confirmed)
                st.success("档案已确认并持久化！刷新页面仍会自动保留。")
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))

    # ==================== 页面 2：岗位匹配与选岗 ====================
    elif page == "2. 岗位匹配与选岗":
        st.subheader("2. 岗位搜索与透明匹配")
        if st.button("🔍 搜索匹配岗位", type="primary"):
            try:
                st.session_state["last_matches"] = workflow.search()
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
                    st.markdown(f"**⚠️ 能力缺口 (Gaps)：** {', '.join(match.gaps) if match.gaps else '无'}")
                    st.markdown(
                        f"**❓ 未知字段：** {', '.join(match.unknown_fields) if match.unknown_fields else '无'} | [查看原始招聘链接]({job.source_url})"
                    )
                with c_act:
                    st.write("")
                    if is_current:
                        st.success("🎯 已选定")
                    elif st.button("选定此岗位", key=f"sel_{job.job_id}", use_container_width=True):
                        try:
                            prev_q = workflow.pending_interview_question
                            workflow.select_job(job.job_id)
                            if prev_q is not None and workflow.pending_interview_question is None:
                                st.toast("已切换岗位，上一岗位的未完成面试已自动结束。")
                            st.rerun()
                        except WorkflowError as err:
                            st.error(str(err))

    # ==================== 页面 3：材料定制与审核 ====================
    elif page == "3. CV / 求职信定制与审核":
        st.subheader("3. 零幻觉简历与求职信定制")
        if st.button("✨ 为当前岗位生成定制材料", type="primary"):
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
            f"#{m['material_id']} | {m['job']['title']} @ {m['job']['company']} [{m['review_status']}]": m["material_id"]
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
            f"审核状态：`{record['review_status']}` | 修订自：`{record['revision_of'] or '初稿'}` | 审核批注：`{record['review_note'] or '无'}`"
        )

        col_trace, col_preview = st.columns([3.2, 2.5])

        with col_trace:
            st.markdown("#### 🔍 逐行事实溯源审计 (Line-by-Line Traceability)")
            st.markdown("**📄 定制简历要点 (Resume)**")
            for idx, line in enumerate(draft["resume"], 1):
                with st.container(border=True):
                    fids_badge = " ".join(f"`[{fid}]`" for fid in line["fact_ids"])
                    st.markdown(f"**{idx}.** {line['text']}  {fids_badge}")
                    for fid in line["fact_ids"]:
                        src = evidence_map.get(fid, "未找到原文摘录")
                        st.caption(f"↳ 原始依据 **{fid}**：_{src}_")

            st.markdown("**✉️ 求职信段落 (Cover Letter)**")
            for idx, line in enumerate(draft["cover_letter"], 1):
                with st.container(border=True):
                    fids_badge = " ".join(f"`[{fid}]`" for fid in line["fact_ids"])
                    st.markdown(f"**{idx}.** {line['text']}  {fids_badge}")
                    for fid in line["fact_ids"]:
                        src = evidence_map.get(fid, "未找到原文摘录")
                        st.caption(f"↳ 原始依据 **{fid}**：_{src}_")

            if draft["pending_items"]:
                st.warning("JD 未覆盖项与待确认提示：\n" + "\n".join(f"- {item}" for item in draft["pending_items"]))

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
        st.markdown("#### ✍️ 人工审核与修订 (Human-in-the-Loop)")
        note_input = st.text_input("审核批注（打回修改时填写）", value=record["review_note"] or "")
        b1, b2, _ = st.columns([1.5, 1.5, 3])
        if b1.button("✅ 审核通过 (Approve)", use_container_width=True):
            try:
                workflow.review_material(mat_id, ReviewStatus.APPROVED, note=note_input)
                st.success("已标记为 Approved！")
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))
        if b2.button("📝 要求修改 (Request Changes)", use_container_width=True):
            try:
                workflow.review_material(mat_id, ReviewStatus.CHANGES_REQUESTED, note=note_input)
                st.warning("已标记为 Changes Requested！")
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))

        with st.expander("编辑并保存新修订版本 (Revise Draft)"):
            with st.form(f"revise_form_{mat_id}"):
                st.caption("格式：`文本内容 | Fact_ID1,Fact_ID2`（不可引用不存在的 Fact ID）")
                res_edit = st.text_area(
                    "修改 Resume 行",
                    value="\n".join(f"{l['text']} | {','.join(l['fact_ids'])}" for l in draft["resume"]),
                    height=130,
                )
                cl_edit = st.text_area(
                    "修改 Cover Letter 行",
                    value="\n".join(f"{l['text']} | {','.join(l['fact_ids'])}" for l in draft["cover_letter"]),
                    height=130,
                )
                if st.form_submit_button("💾 保存为新修订版"):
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
                        st.success(f"已保存新版本 #{new_saved.material_id}！")
                        st.rerun()
                    except (ValueError, WorkflowError) as err:
                        st.error(f"保存失败：{err}")

    # ==================== 页面 4：模拟面试 ====================
    elif page == "4. 真题模拟面试":
        st.subheader("4. 真实面经模拟面试")

        with st.expander("📌 可选：手工导入面经真题块 (ManualImportSource)", expanded=False):
            st.caption("按 `Q / Type / Company / Source / Citation / URL` 格式录入面经（需含 Source 和 URL 或 Citation）")
            sample_q = (
                "Q: How do you validate a weekly SQL dashboard?\n"
                "Type: technical\n"
                "Company: Example Retail Analytics\n"
                "Source: Candidate report\n"
                "Citation: Interview notes, 2026-11"
            )
            manual_raw = st.text_area("面经录入块", value=sample_q, height=130)
            if st.button("➕ 导入这组面经到题库"):
                try:
                    from career_agent.interview import ManualImportSource

                    src = ManualImportSource.from_text(manual_raw)
                    extra_interview_sources.append(src)
                    # 重建 workflow 以挂载新题库
                    for k in list(st.session_state.keys()):
                        if k.startswith("workflow::"):
                            del st.session_state[k]
                    st.success("已导入面经题库！点击下方【重新开始新一轮面试】即可抽取。")
                    st.rerun()
                except Exception as err:
                    st.error(f"导入失败：{err}")

        if "interview_chat_log" not in st.session_state:
            st.session_state["interview_chat_log"] = {}

        current_job_id = selected_job.job_id if selected_job else "__none__"
        chat_history: list = st.session_state["interview_chat_log"].setdefault(current_job_id, [])

        c_start, c_restart, _ = st.columns([1.8, 1.8, 2.4])
        if c_start.button("▶️ 开始 / 获取当前面试题", type="primary", use_container_width=True):
            try:
                workflow.start_interview(restart=False)
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))
        if c_restart.button("🔄 重新开始新一轮面试", use_container_width=True):
            try:
                workflow.start_interview(restart=True)
                st.session_state["interview_chat_log"][current_job_id] = []
                st.rerun()
            except WorkflowError as err:
                st.error(str(err))

        if chat_history:
            st.markdown("#### 💬 本轮面试对话记录")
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
                    st.markdown(f"**🗣️ 你的回答：** {turn.answer}")
                    st.success(f"**面试官反馈 (Feedback)：**\n\n{turn.assessment.feedback}")
                    if turn.assessment.reference_answer:
                        st.info(f"**参考回答 (Reference Answer)：** {turn.assessment.reference_answer}")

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
            st.divider()
            with st.expander(f"📁 查看已归档的历史面试评估报告 ({len(saved_reports)} 份)"):
                for rep in reversed(saved_reports):
                    st.json(rep)

    # ==================== 页面 5：投递追踪与到期提醒 ====================
    elif page == "5. 投递追踪与到期提醒":
        st.subheader("5. 投递状态追踪与跟进提醒")
        history_data = workflow.history()
        apps = history_data["applications"]
        materials_list = history_data["materials"]
        today = date.today()

        due_apps = []
        for app in apps:
            if app["follow_up_on"] and app["status"] in (ApplicationStatus.PLANNED, ApplicationStatus.APPLIED):
                if date.fromisoformat(app["follow_up_on"]) <= today:
                    due_apps.append(app)

        if due_apps:
            st.error(
                "⏰ **到期跟进提醒**：以下岗位已到达或超过设定跟进日期，请及时处理：\n"
                + "\n".join(
                    f"- 岗位 `{a['job_id']}`（当前状态：`{a['status']}`，计划跟进日：`{a['follow_up_on']}`）"
                    for a in due_apps
                )
            )
            with st.expander("✉️ 展开生成超期岗位的礼貌跟进邮件草稿 (Follow-up Email Drafts)"):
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
                    status_choice = c1.selectbox("投递状态", [s.value for s in ApplicationStatus])
                    use_followup = c2.checkbox("设置下次跟进提醒日期", value=True)
                    followup_date = c2.date_input("跟进日期", value=today)
                    st.write("")
                    if c3.form_submit_button("💾 保存记录", type="primary", use_container_width=True):
                        try:
                            rec = workflow.track_application(
                                ApplicationStatus(status_choice),
                                followup_date if use_followup else None,
                            )
                            st.success(f"已更新 `{rec.job_id}` 状态为 `{rec.status}`！")
                            st.rerun()
                        except WorkflowError as err:
                            st.error(str(err))
            else:
                st.warning("请先在【2. 岗位匹配与选岗】选择一个岗位，才能更新其投递状态。")

        st.markdown("#### 📋 全部投递记录与快捷状态管理")
        if apps:
            st.dataframe(apps, use_container_width=True)

            with st.expander("⚡ 快捷更新已有追踪记录的状态"):
                app_map = {a["job_id"]: a for a in apps}
                chosen_job_id = st.selectbox("选择要修改的已有岗位 ID", list(app_map.keys()))
                target_app = app_map[chosen_job_id]
                status_values = [s.value for s in ApplicationStatus]
                cur_status_idx = status_values.index(target_app["status"]) if target_app["status"] in status_values else 0

                with st.form("quick_update_app_form"):
                    qc1, qc2, qc3 = st.columns([2, 2, 1.3])
                    new_st = qc1.selectbox("新状态", status_values, index=cur_status_idx)
                    keep_date = qc2.checkbox(
                        "保留/更新跟进日期",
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
                            st.success(f"已直接更新 `{chosen_job_id}` 的状态为 `{new_st}`！")
                            st.rerun()
                        except Exception as err:
                            st.error(f"更新失败：{err}")
        else:
            st.info("暂无投递记录。")


if __name__ == "__main__":
    main()