"""Load a candidate profile and assemble teammate adapters for local integration."""

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType

from .contracts import (
    CandidateFact,
    ConfirmedProfile,
    InterviewAdapter,
    JobMatcher,
    JobPreferences,
    MaterialsAdapter,
)
from .demo_adapters import DemoInterviews, DemoJobMatcher, DemoMaterials


class IntegrationError(Exception):
    """The input file or adapter configuration could not be loaded."""


def read_profile(path: Path) -> ConfirmedProfile:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise IntegrationError(f"Cannot read profile JSON from {path}: {error}") from error
    try:
        preferences = JobPreferences(**data["preferences"])
        facts = tuple(CandidateFact(**fact) for fact in data["facts"])
        return ConfirmedProfile(data["candidate_id"], facts, preferences)
    except (KeyError, TypeError) as error:
        raise IntegrationError(f"Invalid profile fields in {path}: {error}") from error


def load_adapters(
    module_name: str | None,
    *,
    require_matcher: bool = False,
) -> tuple[JobMatcher, MaterialsAdapter, InterviewAdapter]:
    module = None
    if module_name is not None:
        try:
            module = import_module(module_name)
        except ImportError as error:
            raise IntegrationError(f"Cannot import integration module {module_name}: {error}") from error
    if require_matcher and (module is None or not hasattr(module, "matcher")):
        raise IntegrationError("A custom profile requires an integration module that exports matcher.")
    return (
        _adapter(module, "matcher", DemoJobMatcher(), "search"),
        _adapter(module, "materials", DemoMaterials(), "generate"),
        _adapter(module, "interviews", DemoInterviews(), "question", "assess"),
    )


def _adapter[Adapter](
    module: ModuleType | None, name: str, default: Adapter, *methods: str
) -> Adapter:
    result = getattr(module, name, default)
    if isinstance(result, type) or any(not callable(getattr(result, method, None)) for method in methods):
        required = ", ".join(methods)
        raise IntegrationError(f"Export {name} as an adapter instance with these methods: {required}.")
    return result
