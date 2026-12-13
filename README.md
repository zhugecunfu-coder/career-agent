# SC6117 Career Agent

Track 4 Career Agent：帮新加坡的应届求职者完成「上传简历 → 查找和选择岗位 → 生成带证据的简历与求职信 → 模拟面试 → 记录投递和跟进」。

- **网页界面**（Streamlit，中文 / English 可切换）是主要入口。岗位来自 Careers@Gov 的公开岗位数据，联网失败时依次使用本地缓存和合成样例。
- **OpenAI 是可选的**：配置后用于整理简历经历、润色简历要点和批改面试回答，每一步都有程序检查；不配置时全部改用规则版，流程照样能走完。
- **每条简历内容都能追溯到原文**：每一行都标注来自哪条经历；润色后的句子要通过数字、限定词和夸大检查，否则保留原句。岗位要求在简历里找不到依据的，会列为「需要核实」，不会写进简历。
- **面试题库**：`data/manual_questions.json` 收录 72 道标明出处的题目（其中 Shopee 26 道、TikTok 21 道），出题时还会根据岗位描述生成题目，每道题都标注来源。
- **命令行** 保留一套固定的合成样例（两个虚构岗位），用于离线复现和自动测试。

技术栈：Python 3.12、`uv`、Streamlit、本地 SQLite。

## 快速开始：网页界面

安装 Python 3.12 和 `uv`，在仓库根目录运行：

```powershell
uv sync --locked
uv run --locked --offline --no-cache streamlit run career_agent/ui.py
```

第一次 `uv sync` 需要联网下载依赖。搜索岗位时需要联网读取 Careers@Gov 数据；断网时使用上次的缓存，没有缓存则使用合成样例，并在页面上标明「合成数据」。要启用 OpenAI，见下文「可选：接入 OpenAI」。

## 命令行（合成样例）

以下命令无需联网和凭据，使用固定的合成简历和两个虚构岗位，适合复现和检查。

```powershell
uv sync --locked
uv run --locked --offline --no-cache python -m career_agent demo
```

`demo` 会直接输出一份完整请求的 JSON，包含合成简历、岗位结果、C 和 D 收到的上下文、材料及证据、面试和投递记录。默认使用内存数据库。

要亲自走流程，运行交互模式。

```powershell
uv run --locked --offline --no-cache python -m career_agent
```

1. 输入 `y` 确认档案。输入 `search` 查看岗位，再输入 `select demo-sg-retail-001`。
2. 输入 `materials` 生成草稿，检查 `fact_ids` 是否能在 `evidence` 中找到原文。运行 `review <material-id>` 查看草稿及证据，然后输入 `approve` 标记为通过，或输入 `changes` 标记为待修改并填写可选的审核意见。草稿编号可从 `materials` 或 `history` 查看。审核决定留空会取消本次审核。
3. 输入 `interview` 查看问题，再输入 `answer` 和回答，例如 `answer I would check for duplicate rows.`。提交后会显示反馈和参考答案。若出现 `Follow-up`，继续回答。最后一题答完会显示 `Interview complete.`。面试中再次输入 `interview` 会重显当前题，用 `interview restart` 可以重开一轮。
4. 输入 `track`，选择 `planned` 或 `applied`，填写 `YYYY-MM-DD` 跟进日期或留空。
5. 输入 `select demo-sg-ops-002` 换岗，再次生成材料或开始面试。换岗时如有待答面试题，终端会提示上一轮已结束。用 `history` 查看先前保存的草稿、审核状态、岗位和证据。

也可以单独输入 `select` 或 `answer`，再按提示提供岗位 ID 或回答。

用 `edit <material-id>` 修改保存的草稿。选择 `resume` 或 `cover`，按提示选择行号、更改文字和事实编号。输入提示中的新行号可以添加内容，用 `/delete` 删除选中的行。输入 `save` 后，程序保存一份有新编号的待审核草稿，并记录其来源版本。再用 `review` 审核新版。`history` 会同时列出旧稿、审核意见和新版。

交互模式默认写入 `.career-agent.sqlite3`。重启后再次确认同一份档案，会恢复上次选中的岗位。`history` 可以查看已保存的材料和投递记录。可用 `--db <path>` 指定其他数据库，也可用 `--db :memory:` 进行一次性试跑。

## 网页界面

启动命令见「快速开始」。浏览器会打开 `http://localhost:8501`，右上角可以切换中文和 English；切到 English 后，AI 批改反馈也用英文。第一次打开先走两页引导：选择岗位方向和城市，再上传 PDF 或 Word 简历（也可以直接粘贴文字）。配置了 OpenAI 时由模型从简历中整理经历，每条都要能在原文中找到，概括改变了原意的改用原文；未配置时按行拆分。

之后进入工作台，左侧边栏按四步导航：岗位发现 → 简历润色 → 模拟面试 → 投递追踪，顶部显示当前岗位。每个岗位卡片可以展开评分明细，并链接到原始招聘页面。岗位发现页的「排序偏好」可以选择排序模式（经典、均衡、薪资优先、地点优先等，或自定义五项权重，合计 100），并填写偏好区域和目标月薪，点「应用排序并搜索」后重新排序。简历润色页逐条对照原文和润色版，由用户选择用哪一版后确认；投递记录会关联确认过的简历版本。侧边栏底部的「重新上传简历」可以更换简历或求职方向。界面和交互模式共用仓库根目录的 `.career-agent.sqlite3`，上传的档案保存在 `.career-agent-profile.json`，两者都不进 Git。

拉取新代码后如果依赖有变化（例如新增的 `pypdf` 和 `python-docx`），先在仓库根目录运行一次 `uv sync --locked`，否则网页可能无法启动。

## 可选：接入 OpenAI

不配置时，系统使用规则版模块，所有流程都能离线走完。要启用模型，把 `.env.example` 复制为 `.env`，填入小组的 `OPENAI_API_KEY` 和 `CAREER_AGENT_OPENAI_MODEL`，启动时加上 `--env-file .env`。

```powershell
uv run --locked --offline --no-cache --env-file .env python -m career_agent --integration team_adapters
uv run --locked --offline --no-cache --env-file .env streamlit run career_agent/ui.py
```

命令行启动时显示 `LLM: on (<模型名>)` 表示已启用，`LLM: off (...)` 表示正在使用规则版。

启用后模型做三件事，每件都有程序把关：

| 功能 | 启用模型时 | 未配置或模型出错时 |
|---|---|---|
| 整理简历经历 | 模型从简历中整理经历，每条都要能在原文中找到；概括改变了原意的（丢掉 helped、basic 这类限定词，或加上 proficient、skilled 这类程度词或新数字）改用简历原文 | 按行拆分 |
| 润色简历要点 | 发送前遮盖姓名、联系方式和证件号。改写必须保留原句的数字和 about、helped、basic 这类限定词，再由模型逐条检查有没有夸大；没通过的句子用更保守的要求再改一次，仍不通过就保留原句。模型原样返回的句子不算作润色 | 保留原句，页面注明没有改写 |
| 批改面试回答 | 发送前遮盖联系方式；模型只判断答到了哪些要点，分数按答到的要点数计算 | 按规则打分 |

各模块通过 `career_agent/llm.py` 的 `get_llm()` 调用模型，超时和出错的处理方式见 `docs/interfaces.md`。每次调用的 token 用量记录在 `.career-agent-llm-usage.jsonl`，用于估算额度。`.env` 和用量记录都不进 Git，不要把密钥写进代码。

## 验证

```powershell
uv sync --locked
uv run --locked --offline --no-cache python -m pytest -q
```

`uv sync --locked` 会装上开发依赖 pytest，只需在第一次或依赖变化后运行。测试覆盖显式选岗、换岗、失败重试、重启恢复、档案变更、从命令行加载独立的 B、C、D 适配器、B 的岗位匹配规则、润色的各项检查（数字、限定词、夸大检查和重试）、面试批改，以及网页英文模式不残留中文。测试使用合成数据和模拟的模型回复，不调用 OpenAI。

## 已知局限

以下问题是测试中实际发现的，尚未解决：

- **不核对求职者本人的工作年限**：经验分只看岗位要求的最低年限，不会把它和简历里的工作时间对比。
- **薪资和签证几乎都未知**：缓存的 2194 个 Careers@Gov 岗位中，只有 2 个写明了月薪，按薪资筛选基本用不上，签证担保同样标为「需要核实」。
- **技能识别靠关键词**：换一种说法的经历（例如 "Built web apps… deployed them on the cloud"）可能一个技能都识别不出来。
- **润色偏保守**：夸大检查有时会把意思相同的改写判为夸大（例如 "Built" 改成 "Developed"），这类句子会保留原句。
- **面试批改**：答非所问的回答会得到低分，但页面不会明确指出「答非所问」。
- **整理出的经历偏少、有的像标题**：为了不改写原意，概括没通过检查的经历直接用简历原文。用一份合成简历测试时，每次整理出 6–9 条（加检查前是 10–16 条），技能栏里的技能有时没被收进来；改用原文的条目可能只是「SQL」或「Bus ridership analysis (coursework project, team of 4)」这样的短语，直接放进简历读起来不像完整的要点。
- **只支持新加坡岗位**；匹配分是排序参考，不代表录用概率。

## 模块接入

组员按 [接口与工作流](docs/interfaces.md) 准备 `profile.json` 和可导入的 Python 模块，例如 `team_adapters.py`。在仓库根目录启动交互流程。

```powershell
uv run --locked --offline --no-cache python -m career_agent --integration team_adapters --profile "C:\path\to\profile.json"
```

`team_adapters.py` 汇集了全组的实现：B 的 `matcher`（`team_job_search.py`）、C 的 `materials`（`career_agent/materials.py` 和 `polishing.py`）、D 的 `interviews`（`career_agent/interview/`）。网页界面直接加载这些模块。加载自定义档案时，接入模块至少需提供 B 的 `matcher`，启动时会显示当前使用的适配器。数据文件可放在仓库外，通过 `--profile` 或 `--db` 指定绝对路径。

## B module: Singapore job search and matching

B is implemented in the root-level `team_job_search.py` and exports the adapter
instance `matcher`, matching `career_agent.contracts.JobMatcher.search(profile)`.
It reads Careers@Gov vacancies by default (see "Switching data sources" below).
A deterministic **synthetic Singapore fixture** is the fallback; its sample
companies, roles and `example.com` links are not real vacancies.

```powershell
uv run --locked --offline --no-cache python -m career_agent --integration team_job_search --profile path/to/profile.json
```

The matcher returns the shared `tuple[JobMatch, ...]` contract. Its explainable
heuristic score (role-title match 40%, confirmed skill evidence 35%, location
15%, experience/seniority 10%) is included in `match_reasons` because the shared
`JobMatch` type has no numeric score field. Unrelated title families are excluded;
senior roles are excluded when the target is junior/graduate. Close titles get part
of the role points (for example DevOps Engineer earns 75% for a Cloud Engineer
target). Senior, Lead, Principal and similar titles earn 75% of the role points and
no experience points. Experience points follow the minimum years the job asks for: both the feed's own field (for example `Experience: 02-05 year(s)`) and phrases such as "3 to 5 years" or "3+ years" in the text are read, and the higher minimum is used, because the two sometimes disagree; 0–1 years or entry level earns 10, 2 years 7, 3 years 4, 4 or more 2, and no stated years a neutral 5. The score breakdown shows the range. Skill evidence is divided by at least 6, so a job that lists
only one recognised skill cannot earn full skill points. It is a ranking aid, not a probability of being hired.
Unknown salary and visa sponsorship remain in `unknown_fields`; if a minimum
salary or sponsorship need cannot be verified, that uncertainty is also stated
in `gaps`. Only explicitly stated monthly SGD salary or explicit sponsorship
statements are used as known values.

### Switching data sources

- Default: `CAREER_JOB_SOURCE=careersgov`. Careers@Gov GitHub JSON is tried first;
  the bundled synthetic fixture is used only if the live feed fails or returns no
  usable jobs.
- `CAREER_JOB_SOURCE=mock`: use only the bundled synthetic fixture.
- `CAREER_JOB_SOURCE=json` plus `CAREER_JOB_JSON=path/to/jobs.json`: use a local
  normalized JSON export.
- `CAREER_JOB_SOURCE=greenhouse` plus `GREENHOUSE_BOARD_TOKENS=...`: use configured
  Greenhouse public job-board endpoints.
- `CAREER_JOB_SOURCE=lever` plus `LEVER_SITE_NAMES=...`: use configured Lever
  public postings endpoints.

The Careers@Gov adapter reads the processed JSON export maintained at
`opengovsg/careersgovsg-jobs-data` (`data/job-listings.json`). The export schema
is mapped into the shared `Job` contract; source-specific metadata such as agency,
employment type, experience, field and closing date is retained in the description.
Salary and visa sponsorship are not inferred when the feed does not publish them.
Blank locations are explicitly labelled as unspecified.

A local cache is refreshed when older than 6 hours by default. Set
`CAREERSGOV_CACHE_TTL_SECONDS` to change the refresh interval. If refresh fails,
a valid stale cache is tried before falling back to the synthetic fixture. The
source order is: fresh/live Careers@Gov data -> stale cached Careers@Gov data ->
synthetic backup. The cache is stored under `career_agent/data/cache/` and is
ignored by Git.

**Data-use notice:** the GitHub repository describes its export as unofficial,
not endorsed by PSD, potentially stale, and governed by the Careers@Gov Terms of
Use. Treat `https://jobs.careers.gov.sg/` as the source of truth. This adapter
reads the repository's published processed export; it does not scrape the portal
or call its confidential source endpoints. Review the portal Terms of Use and
repository licence before redistribution or production use. Results retain a
Careers@Gov application URL where its platform-specific URL can be constructed.

Run the tests as described in 「验证」 above.

## B 模块第二轮匹配优化

本版本已完成前三项优化：

1. **薪资资格分类**：明确标记“符合 / 未知”；已知低于用户最低月薪的岗位会被排除，未知薪资保留并要求人工确认。薪资资格不混入岗位适配分数。
2. **技能同义词归一化**：将 CV 与 JD 的常见表达映射到标准技能（例如 `cleaned survey data` -> `data cleaning`），但只有用户已确认的事实才会计入匹配。
3. **可解释评分**：分数拆分为职位 40 分、技能 35 分、地点 15 分、经验/级别 10 分；排除标题明显不相关的岗位，并在目标为初级时排除高级岗位。展示 JD 技能覆盖数、匹配技能、事实 ID 证据、技能差距及薪资/签证未知状态。

运行测试：见上文「验证」。

### Matching fix round 2
Data Analyst targets use explicit title-family rules; unrelated roles are not used to fill results. Junior/graduate/entry targets exclude recognized minimum experience above two years (a target-level policy, not a verified candidate experience calculation). Other roles use conservative full core-token matching. Required/optional skills use clause-level heuristics and 2:1 weighting. Citizenship/work authorization requirements are flagged for manual confirmation because the shared profile does not contain those fields. Search displays summaries; select displays the full description. Careers@Gov HTML is normalized to plain text. Synthetic fallback remains source-failure/empty-feed only and is explicitly labelled; a successful feed with no suitable matches returns no results. No shared contract changes. Rules are heuristic and not a comprehensive occupation taxonomy or eligibility parser. Existing cache and deduplication behavior is retained.

## Round 3: personalized ranking

No new recruitment sources. The default `classic` policy preserves Round 2 scores.
In the interactive CLI, enter `ranking` to inspect settings, or `ranking salary`,
`ranking location`, `ranking balanced`, `ranking skills`, `ranking role`,
`ranking experience`, `ranking classic`, or `ranking custom`. Custom weights are
five nonnegative integers summing to 100 in role, skills, salary, location,
experience order. Enter an optional preferred area and target monthly SGD salary.
Settings apply to subsequent searches in the current process only.
The minimum salary, base location, role family, junior experience and explicit
visa incompatibility gates remain unchanged. Salary uses the explicit monthly
SGD lower bound; unknown salary earns no salary points and remains flagged unknown.
Default salary target is 1.5 times the profile minimum; if neither is provided,
salary points are zero. Preferred area is a literal location-field match; other
eligible locations receive half location points. No geocoding or commute estimates.
Search diagnostics report source and mutually exclusive first rejection counts,
normalized fetched count, eligible count and returned count. Counts are after
source normalization, not raw remote JSON counts. Synthetic fallback is retained.
Restoring a synthetic selection in Careers@Gov mode is suppressed without deleting
history. Shared contracts remain unchanged; the CLI and workflow use optional
adapter capabilities. Live endpoint availability has not been revalidated.

### Round 3.1: uncertainty-aware ranking

No new job sources or shared contract changes. Existing raw component scores remain for compatibility. The additional known-information fit is confirmed points divided by known weights; coverage is known weights out of 100 (not a statistical confidence probability). Personalized sorting uses confirmed points plus half the unknown weight as an explicitly neutral estimate; classic sorting is unchanged. Missing highest-weight factors are flagged. A generic Singapore location does not establish a preferred district. Unknown salary remains unknown. `ranking custom` accepts five integers or a blank line for guided input; invalid weights are rejected before further prompts. Settings remain session-local. Work arrangement, contract type and persistent preferences are not implemented in this release.

### Round 3.2
Missing base locations are retained for verification, not fabricated as Singapore. Explicit nonmatching location text is still excluded; diagnostics include up to ten distinct rejected location samples, unknown locations retained before other filters, and unknown locations among eligible results. Location uncertainty is excluded from confirmed coverage. Target salary must be at least the profile minimum; invalid CLI changes preserve the previous policy. Existing source and shared contracts are unchanged. Unrecognized nonempty location strings still require review; no geographic lookup is performed.

### Web ranking preferences

In Job Discovery, expand **Ranking Preferences**, select a preset or Custom,
optionally enter a preferred area and target monthly salary, then click **Apply
Ranking and Search**. Custom weights must sum to 100. A nonzero target salary
must not be below the profile minimum. Settings apply to the current Streamlit
session; the selected job and saved application history are not cleared by
re-ranking. The existing B-module matching algorithm is unchanged.
