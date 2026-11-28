# SC6117 Career Agent

Track 4 Career Agent 的首版集成原型。它用一份合成简历和两个新加坡初级数据分析岗位演示「确认档案 → 查找和选择岗位 → 生成带证据的简历与求职信草稿 → 模拟面试 → 保存投递记录」。第二个岗位用于验证换岗。

当前实现暂用 Python 3.12、命令行和本地 SQLite。内置演示使用占位岗位链接、通用面试题、预写的反馈和参考答案。交互入口也可以读取结构化档案，逐个加载 B、C、D 的适配器。

## 本地运行

安装 Python 3.12 和 `uv`，在仓库根目录运行以下命令。样例可离线运行，无需配置凭据。

```powershell
uv sync --locked --offline --no-cache
uv run --locked --offline --no-cache python -m career_agent demo
```

`demo` 会直接输出一份完整请求的 JSON，包含合成简历、岗位结果、C 和 D 收到的上下文、材料及证据、面试和投递记录。默认使用内存数据库。

要亲自走流程，运行交互模式。

```powershell
uv run --locked --offline --no-cache python -m career_agent
```

1. 输入 `y` 确认档案。输入 `search` 查看岗位，再用 `select` 选择 `demo-sg-retail-001`。
2. 输入 `materials` 生成草稿，检查 `fact_ids` 是否能在 `evidence` 中找到原文。
3. 输入 `interview` 查看问题，再用 `answer` 回答。每次提交后会先看到反馈和参考答案。若出现 `Follow-up`，继续输入 `answer`。最后一题答完会显示 `Interview complete.`。
4. 输入 `track`，选择 `planned` 或 `applied`，填写 `YYYY-MM-DD` 跟进日期或留空。
5. 用 `select` 换至 `demo-sg-ops-002`，再次生成材料或开始面试。用 `history` 查看首次生成的草稿及其岗位和证据。

交互模式默认写入 `.career-agent.sqlite3`。重启后再次确认同一份档案，会恢复上次选中的岗位。`history` 可以查看已保存的材料和投递记录。可用 `--db <path>` 指定其他数据库，也可用 `--db :memory:` 进行一次性试跑。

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
