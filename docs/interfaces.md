# 接口与工作流

这份草案供 A、B、C、D、E 联调。`CareerWorkflow` 持有本次会话已确认的档案、最新一次有效搜索结果、当前岗位和待回答的问题。已选岗位、材料及证据快照、面试报告和投递记录写入本地 SQLite。

```mermaid
flowchart LR
    E[交互入口 E] --> A[工作流 A]
    A -->|确认档案和偏好| B[岗位匹配 B]
    B -->|岗位结果、匹配理由和缺口| A
    A -->|确认档案和所选岗位| C[材料生成 C]
    A -->|确认档案、所选岗位和答案| D[面试 D]
    C -->|草稿和事实编号| A
    D -->|问题、来源、反馈和面试报告| A
    A -->|已选岗位、材料快照、面试报告和投递状态| DB[(SQLite)]
```

## 工具规格

| 调用方 | 接口 | 输入 | 输出 | 使用范围与失败处理 |
| --- | --- | --- | --- | --- |
| E → A | `confirm_profile` | `ConfirmedProfile` | 已确认档案 | 校验候选人 ID、岗位和地点偏好，以及具有唯一编号和简历原文的事实。相同档案可恢复上次选岗。档案内容或偏好变更后需重新选岗。 |
| A → B | `JobMatcher.search` | `ConfirmedProfile` | `tuple[JobMatch, ...]` | `Job` 带稳定 ID、公司、职位、地点、完整 JD、原始链接。结果还带匹配理由、缺口与未知字段。空元组表示没有匹配结果。搜索失败时保留上一次有效结果。B 接入前使用内置示例搜索：两条合成岗位，按与档案经历相同的关键词排序，任何档案都能搜索。 |
| E → A | `select_job`、`selected_job` | 选岗时提供当前搜索结果里的 `job_id` | 当前 `Job` | 选岗写入 SQLite，C 和 D 使用该岗位的 JD。换岗会结束上一岗位的待回答问题，界面可按 `pending_interview_question` 的变化提示。`selected_job` 供界面读取当前岗位，未选时为 `None`。 |
| A → C | `MaterialsAdapter.generate` | `TargetContext(profile, job)` | `MaterialDraft` | 输出 `job_id`、简历、求职信和待确认事项。每个 `DraftLine` 的 `fact_ids` 引用已确认的事实。问候语、署名等版式由呈现层添加。岗位不一致、内容为空或证据引用无效时提示重试。 |
| E → A | `saved_material`、`review_material` | `material_id`、审核状态 `ReviewStatus` 和可选的 `note` | 草稿及证据快照、更新后的审核状态 | 界面先展示保存的草稿，再由用户决定 `approved` 或 `changes_requested`。根据当前档案的候选人 ID 查找草稿，支持审核先前岗位的材料。`history` 可查看保存的状态和 `review_note`。 |
| E → A | `revise_material` | 原稿的 `material_id` 和编辑后的 `MaterialDraft` | `SavedMaterial` | 保存前校验岗位 ID 和证据编号。使用原稿的 JD 快照，已有证据编号对应原稿保存的原文，也可引用当前档案中新增的事实编号。新版设为 `pending_review` 并通过 `revision_of` 关联原稿。 |
| E → A | `start_interview`、`pending_interview_question` | 可选的 `restart=True` | 当前题或新一轮首题 | 已有待回答的问题时，默认返回该问题。显式重开会在新题通过校验后替换当前题。 |
| A → D | `InterviewAdapter.question` | `TargetContext` | `InterviewPrompt` | 输出 `job_id`、问题和来源类型。`company_source` 需要原始链接，`general` 的链接为 `null`。可选的 `source_label` 写明来源说明（平台、出处），界面据此显示来源；带 `SYNTHETIC` 的题显示为合成示例题。岗位或来源字段不符时提示重试。 |
| A → D | `InterviewAdapter.assess` | `TargetContext`、当前题、回答 | `InterviewAssessment` | 返回 `feedback`、`reference_answer`、可选的 `follow_up` 和 `report`。界面按此顺序显示。有追问时将其作为下一道通用题，否则结束本轮。结束本轮的那次回答可在 `report` 中返回一个可转为 JSON 的字典，A 将它存入当前工作流的 SQLite；其余回答的 `report` 为 `None`。D 不直接写数据库，所以多个工作流共用同一个面试实例时，报告仍各自归档。保存失败时反馈末尾会注明报告未保存。旧适配器可省略 `reference_answer` 和 `report`。反馈、参考答案或报告无效时，当前题可继续回答。 |
| E → A | `track_application`、`history` | 投递状态、可选跟进日期和可选 `material_id`（投出去的简历版本） | `ApplicationRecord`、历史记录 | 工作流从当前上下文取候选人和岗位 ID。同一候选人的同一岗位更新同一记录。`material_id` 必须是这个岗位的材料，传 `None` 保留之前记录的版本。`history` 返回 `materials`、`applications` 和 `interview_reports`；每条投递带 `material_id` 和 `events`（每次状态变化的 `status` 与日期 `on`），状态不变时不新增事件。材料历史保留生成时的 JD 和事实原文。 |
| E → A | `move_application` | `job_id` 和新状态 | `ApplicationRecord` | 修改已追踪岗位的状态，不需要先选中该岗位，保留原跟进日期。没有该岗位的记录时提示先追踪。投递看板使用。 |
| E → A | `update_follow_up` | `job_id` 和新跟进日期（`None` 取消提醒） | `ApplicationRecord` | 只改跟进日期，状态不变。没有该岗位的记录时提示先追踪。投递卡片使用。 |
| E → A | `progress` | 无 | `tuple[ProgressStep, ...]` | 按「档案 → 岗位 → 材料 → 面试 → 投递」返回每一步的状态：`done`、`started`（等用户处理，如草稿待审核、题目待回答）、`ready`、`locked`（`detail` 写明缺哪一步）。`agent_can_start` 为真的步骤可由 Agent 自动执行：搜索岗位、起草材料、出第一道题；选岗、审核和投递始终由用户决定。岗位之后的步骤只统计当前岗位，换岗后重新开始。 |

`JobPreferences.minimum_monthly_salary_sgd` 以新币月薪表示，`needs_visa_sponsorship` 表示求职者是否需要签证担保。`null` 表示未提供偏好。职位的未知字段使用 `JobMatch.unknown_fields`，样例中的薪资和担保均为未知。岗位 ID 由 B 保持稳定，事实 ID 在同一档案内唯一。

适配器通过 `TimeoutError` 报告超时，通过 `AdapterError` 报告无法解析或无法使用的响应。工作流将这两类错误转换为可展示的 `WorkflowError`，并在保存前校验返回结构及关联 ID。真实适配器需要为外部请求设置超时。首版验证证据编号是否有效，逐行核验改写后的事实语义由后续材料审核和课程评估完成。

## 数据来源要求（B、D）

- B 返回的每个 `Job` 必须带原始岗位链接。D 将问题标为 `company_source` 时也必须带原始链接，否则标为 `general`。
- 有官方 API 的来源使用官方 API。条款禁止抓取的网站不写爬虫，由组员手工整理成快照文件，并记录来源和整理日期。
- 公开仓库只放脱敏或合成的数据，例如 `data/manual_questions.json`。真实简历和个人信息放在仓库外，通过 `--profile` 加载。

## 调用 OpenAI（C、D 共用）

模块通过 [`career_agent/llm.py`](../career_agent/llm.py) 调用模型，不要另写 OpenAI 客户端，也不要把密钥写进代码。小组统一使用 `gpt-4o-mini`。配置方法见 README 的「可选：接入 OpenAI」：把 `.env.example` 复制为 `.env`，填入密钥，启动时加 `--env-file .env`。

- `get_llm()` 在 `.env` 中有 `OPENAI_API_KEY` 和 `CAREER_AGENT_OPENAI_MODEL` 时返回客户端，否则返回 `None`。返回 `None` 时模块继续使用规则版，项目在没有密钥的干净检出中也能运行。
- `complete_json(system, user, purpose=...)` 要求模型只返回一个 JSON 对象，并返回 Python 字典。`purpose` 写调用方和用途，例如 `"C: resume rewrite"`，用于按模块统计额度。每次输出默认最多 800 token，可用 `max_tokens` 调整。
- 超时抛出 `TimeoutError`。请求失败、回答被截断、JSON 无效或不是对象时抛出 `AdapterError`。模块可直接抛出，由工作流提示重试；也可以用 `with_fallback(主调用, 规则版调用, on_fallback=...)` 退回规则版，并在 `on_fallback` 中给用户留一句说明。
- 每次调用的时间、用途、模型、输入和输出 token 数及耗时写入 `.career-agent-llm-usage.jsonl`。记录中没有密钥，文件不进 Git。
- 模型改写的每一行简历和求职信仍然要带 `fact_ids`，且只能引用档案中已确认的事实。工作流会拒绝引用不存在事实的草稿。模型返回的内容要先按字段校验，再组装成 `MaterialDraft` 或 `InterviewAssessment`。

```python
from career_agent.llm import get_llm, with_fallback

llm = get_llm()


def score_answer(question: str, answer: str) -> dict:
    rules = lambda: {"score": 2, "feedback": "Scored by keyword rules."}  # 现有的规则版评分
    if llm is None:
        return rules()
    model = lambda: llm.complete_json(
        "You assess interview answers. Reply with JSON: {\"score\": 0-4, \"feedback\": \"...\"}.",
        f"Question: {question}\nAnswer: {answer}",
        purpose="D: answer evaluation",
    )
    return with_fallback(model, rules)
```

命令行启动时显示 `LLM: on (gpt-4o-mini)` 表示已启用，网页侧边栏的「适配器设置」中也会显示同样的状态。

## 共用输入输出样例

在仓库根目录运行 `uv run --locked --offline --no-cache python -m career_agent demo`。输出由实际工作流产生，主要字段如下。

| JSON 字段 | 交接样例 |
| --- | --- |
| `cv_text`、`target_context.profile` | 合成简历原文、候选人 `demo-candidate` 的已确认档案、事实 `F01` 和 `F02` 及偏好。 |
| `job_matches[0]` | B 返回 `demo-sg-retail-001` 的完整 JD、链接、匹配理由、缺口与未知字段。`job_matches[1]` 是用于换岗的第二条岗位。 |
| `target_context` | A 传给 C 和 D 的同一份 `ConfirmedProfile` 与 `Job`。 |
| `saved_material` | C 的输出经 A 验证后保存，`draft.resume[0].fact_ids` 引用 `F01`，`evidence` 保存该事实的原文，`review_status` 为 `pending_review`。 |
| `interview_turn` | D 的问题带相同的岗位 ID，`source_kind` 为 `general`，输出含用户回答、反馈、参考答案和追问。 |
| `application` | E 请求保存的状态与跟进日期，A 将它关联 `demo-sg-retail-001`。日期在 JSON 中使用 `YYYY-MM-DD`。 |

## 接入组员实现

全组共用仓库根目录的 [`team_adapters.py`](../team_adapters.py)。它目前导出 C 的 `materials`，以及读取 `data/manual_questions.json` 的 D 的 `interviews`。B 交付后在同一文件中导出 `matcher`，模块名和实现由 B 确认，例如：

```python
from team_job_search import matcher
```

命令行用 `--integration team_adapters` 加载它，网页侧边栏「适配器设置」中的「全组集成模块名」填 `team_adapters` 效果相同。

`matcher`、`materials` 和 `interviews` 分别是满足 B、C、D 接口的实例。可以逐个导出，未导出的模块使用内置样例。使用自定义档案时必须导出 `matcher`。

模块加载失败时，命令行和网页只显示一行原因，可直接截图发给对应组员：

| 提示开头 | 含义和处理 |
| --- | --- |
| `Cannot find integration module ...` | 模块名拼错，或没有在仓库根目录启动。 |
| `Integration module ... needs package '...'` | 组员代码用了未安装的库。确认需要后运行提示中的 `uv add` 命令，并提交更新后的 `pyproject.toml` 和 `uv.lock`。 |
| `Integration module ... failed while loading: ...` | 组员代码在导入时出错。提示包含错误类型、原因以及出错的文件和行号。 |B 的 `search` 会收到用户确认后的完整偏好，匹配规则和数据源由 B 的实现决定。若 C 或 D 尚未接入，材料样例会引用一条已确认事实，面试样例会生成标为 `general` 的固定问法，便于试走流程。

用 `--profile` 加载符合 `ConfirmedProfile` 字段的 JSON。样例如下，真实档案可放在仓库外。命令行会展示这些事实、简历原文和求职偏好，等待用户确认。

```json
{
  "candidate_id": "integration-example",
  "facts": [
    {
      "fact_id": "F01",
      "text": "Prepared weekly SQL reports.",
      "source_excerpt": "Prepared weekly SQL reports for a class project."
    }
  ],
  "preferences": {
    "role": "Data Analyst",
    "location": "Singapore",
    "minimum_monthly_salary_sgd": 3500,
    "needs_visa_sponsorship": null
  }
}
```

```powershell
uv run --locked --offline --no-cache python -m career_agent --integration team_adapters --profile "C:\path\to\profile.json"
```

选岗后，工作流保存当前岗位的快照。同一份档案可在重启后恢复岗位，后续材料、面试和投递都使用这个岗位。需要采用重新搜索得到的最新 JD 时，明确选择该岗位。

E 调用 `CareerWorkflow` 表示确认、换岗、提交回答与保存投递等用户动作。F 可以用样例字段准备评估输入与结果表，然后用独立的留出数据运行正式评估。

- [共享契约与数据类型](../career_agent/contracts.py)
- [样例适配器](../career_agent/demo_adapters.py)
- [交互入口](../career_agent/__main__.py)
