# SC6117 Career Agent

Track 4 Career Agent 的首版集成原型。它用一份合成简历和两个新加坡初级数据分析岗位演示「确认档案 → 查找和选择岗位 → 生成带证据的简历与求职信草稿 → 模拟面试 → 保存投递记录」。第二个岗位用于验证换岗。

当前实现暂用 Python 3.12、命令行和本地 SQLite。内置演示使用占位岗位链接、通用面试题、按回答关键词选择的反馈和预写的参考答案。交互入口也可以读取结构化档案，逐个加载 B、C、D 的适配器。

## 本地运行

安装 Python 3.12 和 `uv`，在仓库根目录运行以下命令。第一次 `uv sync` 需要联网，下载网页界面使用的 Streamlit 等依赖；装好后样例可离线运行，无需配置凭据。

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

```powershell
uv run --locked --offline --no-cache streamlit run career_agent/ui.py
```

浏览器会打开 `http://localhost:8501`。第一次打开先走两页引导：选择岗位方向和城市，再上传 PDF 或 Word 简历（也可以直接粘贴文字）。配置了 OpenAI 时由模型从简历中整理经历，每条都要能在原文中找到；未配置时按行拆分。

之后进入工作台，左侧边栏按四步导航：岗位发现 → 简历润色 → 模拟面试 → 投递追踪，顶部显示当前岗位。侧边栏底部的「重新上传简历」可以更换简历或求职方向。界面和交互模式共用仓库根目录的 `.career-agent.sqlite3`，上传的档案保存在 `.career-agent-profile.json`，两者都不进 Git。

拉取新代码后如果依赖有变化（例如新增的 `pypdf` 和 `python-docx`），先在仓库根目录运行一次 `uv sync --locked`，否则网页可能无法启动。

## 可选：接入 OpenAI

不配置时，系统使用规则版模块，所有流程都能离线走完。要启用模型，把 `.env.example` 复制为 `.env`，填入小组的 `OPENAI_API_KEY` 和 `CAREER_AGENT_OPENAI_MODEL`，启动时加上 `--env-file .env`。

```powershell
uv run --locked --offline --no-cache --env-file .env python -m career_agent --integration team_adapters
uv run --locked --offline --no-cache --env-file .env streamlit run career_agent/ui.py
```

命令行启动时显示 `LLM: on (<模型名>)` 表示已启用，`LLM: off (...)` 表示正在使用规则版。各模块通过 `career_agent/llm.py` 的 `get_llm()` 调用模型；超时或输出无效时，工作流提示重试，模块也可用 `with_fallback` 退回规则版。每次调用的 token 用量记录在 `.career-agent-llm-usage.jsonl`，用于估算额度。`.env` 和用量记录都不进 Git，不要把密钥写进代码。

## 验证

```powershell
uv run --locked --offline --no-cache python -m unittest discover -s tests -v
```

测试覆盖显式选岗、换岗、失败重试、重启恢复、档案变更，以及从命令行加载独立的 B、C、D 适配器。适配器接入测试使用合成数据。

## 模块接入

组员按 [接口与工作流](docs/interfaces.md) 准备 `profile.json` 和可导入的 Python 模块，例如 `team_adapters.py`。在仓库根目录启动交互流程。

```powershell
uv run --locked --offline --no-cache python -m career_agent --integration team_adapters --profile "C:\path\to\profile.json"
```

加载自定义档案时，接入模块需提供 B 的 `matcher`。C 的 `materials` 和 D 的 `interviews` 可陆续加入，启动时会显示当前使用的适配器。E 直接调用 `CareerWorkflow`。数据文件可放在仓库外，通过 `--profile` 或 `--db` 指定绝对路径。

真实岗位、材料和面试适配器由各组员交付。拿到这些实现后，再用真实输入走完整流程并进行独立验收。
