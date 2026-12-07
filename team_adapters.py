from pathlib import Path

from career_agent.interview import (
    InterviewEngine,
    ManualImportSource,
    PublicApiSource,
    QuestionBank,
)

# 通道①：允许公开访问或官方 API 的数据源（放在前面，优先采集）
_api = PublicApiSource(
    endpoint="https://example.com/api/interview-questions",  # 替换为真实的合法接口地址
    source_name="Official Career Feed",
    terms_reviewed=True,  # 必须显式确认条款合规，否则合规闸门会拦截
)

# 通道②：针对禁止爬虫网站（如 Glassdoor）的人工收集题库
_manual = ManualImportSource.from_json(Path("data/manual_questions.json"))

# 两个通道同时传入 QuestionBank，合并去重后抽题
interviews = InterviewEngine(
    QuestionBank([_api, _manual]),
    question_count=4,
    max_follow_ups=2,
)