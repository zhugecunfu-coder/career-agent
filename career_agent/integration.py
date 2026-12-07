"""Load a candidate profile and assemble teammate adapters for local integration."""

import json
import traceback
from importlib import import_module
from importlib.util import find_spec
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
        except Exception as error:  # a teammate's module can fail in any way while it loads
            raise IntegrationError(_import_failure(module_name, error)) from error
    if require_matcher and (module is None or not hasattr(module, "matcher")):
        raise IntegrationError("A custom profile requires an integration module that exports matcher.")
    return (
        _adapter(module, "matcher", DemoJobMatcher(), "search"),
        _adapter(module, "materials", DemoMaterials(), "generate"),
        _adapter(module, "interviews", DemoInterviews(), "question", "assess"),
    )


def _import_failure(module_name: str, error: Exception) -> str:
    """One line that says which module failed, why, and where, instead of a traceback."""
    if isinstance(error, ModuleNotFoundError) and error.name:
        if module_name == error.name or module_name.startswith(error.name + "."):
            return (
                f"Cannot find integration module {module_name}. "
                "Check the name and run from the repository root."
            )
        package = error.name.split(".")[0]
        if find_spec(package) is None:
            return (
                f"Integration module {module_name} needs package '{package}', which is not installed. "
                f"Add it with: uv add {package}"
            )
    if isinstance(error, SyntaxError):
        detail, location = error.msg, _location(error.filename, error.lineno)
    else:
        detail = str(error)
        frames = [
            frame for frame in traceback.extract_tb(error.__traceback__)
            if not frame.filename.startswith("<") and "site-packages" not in frame.filename
        ]
        location = _location(frames[-1].filename, frames[-1].lineno) if frames else ""
    return f"Integration module {module_name} failed while loading: {type(error).__name__}: {detail}{location}"


def _location(filename: str | None, line: int | None) -> str:
    return f" ({Path(filename).name}, line {line})" if filename and line else ""


def _adapter[Adapter](
    module: ModuleType | None, name: str, default: Adapter, *methods: str
) -> Adapter:
    result = getattr(module, name, default)
    if isinstance(result, type) or any(not callable(getattr(result, method, None)) for method in methods):
        required = ", ".join(methods)
        raise IntegrationError(f"Export {name} as an adapter instance with these methods: {required}.")
    return result
