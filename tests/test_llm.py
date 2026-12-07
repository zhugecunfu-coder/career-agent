import importlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import openai

from career_agent.contracts import AdapterError
from career_agent.llm import LLMClient, LLMSettings, get_llm, llm_status, with_fallback

ENV = {"OPENAI_API_KEY": "test-key", "CAREER_AGENT_OPENAI_MODEL": "test-model"}


def _request():
    for name in ("httpx2", "httpx"):
        try:
            return importlib.import_module(name).Request("POST", "https://example.com")
        except ImportError:
            continue
    raise unittest.SkipTest("No HTTP request class available to build an OpenAI error.")


def _response(content, finish_reason="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish_reason, message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=5),
    )


class FakeCompletions:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class LLMTest(unittest.TestCase):
    def setUp(self) -> None:
        self.log = Path(self.enterContext(tempfile.TemporaryDirectory())) / "usage.jsonl"

    def client(self, result) -> tuple[LLMClient, FakeCompletions]:
        completions = FakeCompletions(result)
        fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        settings = LLMSettings("test-key", "test-model", usage_log=self.log)
        return LLMClient(settings, client=fake), completions

    def test_off_without_key_or_model(self) -> None:
        self.assertIsNone(get_llm({}))
        self.assertIsNone(get_llm({"OPENAI_API_KEY": "test-key"}))
        self.assertIsNone(get_llm({"CAREER_AGENT_OPENAI_MODEL": "test-model"}))
        self.assertTrue(llm_status({}).startswith("off (no OPENAI_API_KEY"))
        self.assertTrue(llm_status({"OPENAI_API_KEY": "k"}).startswith("off (no CAREER_AGENT_OPENAI_MODEL"))

    def test_on_with_key_and_model_without_showing_the_key(self) -> None:
        llm = get_llm(ENV)
        self.assertIsNotNone(llm)
        self.assertEqual(llm.model, "test-model")
        self.assertEqual(llm_status(ENV), "on (test-model)")
        self.assertNotIn("test-key", llm_status(ENV))

    def test_returns_json_object_caps_output_and_logs_usage(self) -> None:
        llm, completions = self.client(_response('{"score": 3}'))
        self.assertEqual(llm.complete_json("system", "user", purpose="D: test"), {"score": 3})
        request = completions.requests[0]
        self.assertEqual(request["response_format"], {"type": "json_object"})
        self.assertEqual(request["max_completion_tokens"], 800)
        self.assertNotIn("temperature", request)
        entry = json.loads(self.log.read_text(encoding="utf-8").strip())
        self.assertEqual(
            (entry["purpose"], entry["model"], entry["prompt_tokens"], entry["completion_tokens"]),
            ("D: test", "test-model", 12, 5),
        )
        self.assertNotIn("test-key", self.log.read_text(encoding="utf-8"))

    def test_timeouts_map_to_timeout_error(self) -> None:
        for error in (openai.APITimeoutError(request=_request()), TimeoutError()):
            llm, _ = self.client(error)
            with self.assertRaisesRegex(TimeoutError, "timed out"):
                llm.complete_json("s", "u", purpose="C: test")

    def test_api_errors_and_unusable_answers_map_to_adapter_error(self) -> None:
        cases = (
            openai.APIConnectionError(request=_request()),
            _response("not json"),
            _response("[1, 2]"),
            _response('{"score": 3', finish_reason="length"),
            SimpleNamespace(choices=[], usage=None),
        )
        for result in cases:
            llm, _ = self.client(result)
            with self.assertRaises(AdapterError):
                llm.complete_json("s", "u", purpose="C: test")

    def test_with_fallback_uses_rules_only_when_the_model_fails(self) -> None:
        notes = []
        self.assertEqual(with_fallback(lambda: "model", lambda: "rules", on_fallback=notes.append), "model")
        self.assertEqual(notes, [])

        def broken():
            raise AdapterError("bad answer")

        self.assertEqual(with_fallback(broken, lambda: "rules", on_fallback=notes.append), "rules")
        self.assertEqual(len(notes), 1)


if __name__ == "__main__":
    unittest.main()
