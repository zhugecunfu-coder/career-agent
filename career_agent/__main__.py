"""Run the integration workflow interactively or print a synthetic JSON trace."""

import argparse
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

from .contracts import ApplicationStatus, ConfirmedProfile, DraftLine, MaterialDraft, ReviewStatus, TargetContext
from .demo_adapters import DEMO_CV, DEMO_PROFILE, DemoInterviews, DemoJobMatcher, DemoMaterials
from .integration import IntegrationError, load_adapters, read_profile
from .llm import llm_status
from .storage import SQLiteHistory
from .workflow import CareerWorkflow, WorkflowError


COMMANDS = (
    "Commands: search, select <job-id>, materials, review <material-id>, edit <material-id>, "
    "interview, interview restart, answer <text>, track, history, quit"
)
ANSWER_HINT = "Use answer <text> or enter answer to open an answer prompt."


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2))


def _demo(workflow: CareerWorkflow) -> None:
    profile = workflow.confirm_profile(DEMO_PROFILE)
    matches = workflow.search()
    job = workflow.select_job(matches[0].job.job_id)
    materials = workflow.generate_materials()
    workflow.start_interview()
    interview = workflow.answer_interview(
        "I would compare the dashboard totals with the source sales table."
    )
    follow_up_on = date(2026, 12, 1)
    record = workflow.track_application(ApplicationStatus.PLANNED, follow_up_on)
    _print_json({
        "cv_text": DEMO_CV,
        "job_matches": [asdict(match) for match in matches],
        "target_context": asdict(TargetContext(profile, job)),
        "saved_material": asdict(materials),
        "interview_turn": asdict(interview),
        "application": {
            **asdict(record),
            "follow_up_on": follow_up_on.isoformat(),
        },
    })


def _ranking(matcher, argument, minimum=None):
    from career_agent.matching_policy import MatchingPolicy, PRESETS
    if not callable(getattr(matcher, "configure_ranking", None)):
        print("This adapter does not support ranking preferences.")
        return
    if not argument:
        print(f"Current ranking: {matcher.policy}")
        print("ranking <classic|balanced|salary|location|skills|role|experience|custom>")
        return
    try:
        mode = argument.strip().lower()
        if mode == "custom":
            raw = input("Weights (role skills salary location experience; sum 100; blank for guided input): ").strip()
            if raw:
                weights = tuple(int(x) for x in raw.split())
            else:
                weights = tuple(int(input(f"{name} weight (0-100): ")) for name in ("Role", "Skills", "Salary", "Location", "Experience"))
            MatchingPolicy(mode, weights)  # validate before asking for more details
        elif mode in PRESETS:
            weights = PRESETS[mode]
        else:
            raise ValueError("Unknown ranking mode.")
        area = input("Preferred area (optional, e.g. Jurong East): ").strip()
        target = input("Target monthly SGD salary (optional): ").strip()
        policy = MatchingPolicy(mode, weights, area, int(target) if target else None)
        policy.validate_minimum(minimum)
        matcher.configure_ranking(policy)
        print(f"Ranking updated: {matcher.policy}. Run search again.")
    except ValueError as error:
        print(error)


def _print_matches(workflow: CareerWorkflow) -> None:
    matches = workflow.search()
    diagnostics = getattr(workflow._matcher, "diagnostics", None)
    if diagnostics:
        print("Search diagnostics:", diagnostics)
    if not matches:
        print("No suitable jobs found in the available source. No unrelated jobs were added.")
    for match in matches:
        job = match.job
        print(f"\n{job.job_id} | {job.title} at {job.company} | {job.location}")
        if job.job_id.startswith("mock-"):
            print("Source type: SYNTHETIC — not a live vacancy")
        print(f"Source: {job.source_url}")
        print(f"Matches: {', '.join(match.match_reasons)}")
        print(f"Gaps: {', '.join(match.gaps) or 'None recorded'}")
        print(f"Unknown: {', '.join(match.unknown_fields) or 'None recorded'}")
    if matches:
        print(f"Choose a result with select <job-id>, e.g. select {matches[0].job.job_id}.")


def _read_material_id(argument: str) -> int:
    try:
        return int(argument or input("Material ID from materials or history: "))
    except ValueError as error:
        raise WorkflowError("Enter a valid material ID from materials or history.") from error


def _review(workflow: CareerWorkflow, argument: str) -> None:
    material_id = _read_material_id(argument)
    _print_json(workflow.saved_material(material_id))
    choices = {"approve": ReviewStatus.APPROVED, "changes": ReviewStatus.CHANGES_REQUESTED}
    decision = input("Review decision (approve, changes, Enter to cancel): ").strip().lower()
    if decision == "":
        return
    if decision not in choices:
        raise WorkflowError("Enter approve or changes, or press Enter to cancel.")
    note = input("What should change? (Enter to skip): ") if decision == "changes" else None
    status = workflow.review_material(material_id, choices[decision], note=note)
    print(f"Material {material_id} saved as {status}.")
    if status is ReviewStatus.CHANGES_REQUESTED:
        print(f"Use edit {material_id} to save a revised draft for review.")


def _edit_line(lines: list[DraftLine]) -> None:
    for number, line in enumerate(lines, start=1):
        print(f"{number}. {line.text} [{', '.join(line.fact_ids)}]")
    choice = input(f"Line number ({len(lines) + 1} to add, Enter to go back): ").strip()
    if not choice:
        return
    try:
        index = int(choice) - 1
    except ValueError as error:
        raise WorkflowError("Enter a listed line number.") from error
    if not 0 <= index <= len(lines):
        raise WorkflowError("Enter a listed line number.")
    existing = lines[index] if index < len(lines) else DraftLine("", ())
    text = input("New text (Enter to keep, /delete to remove): ").strip()
    if text == "/delete":
        if index == len(lines):
            raise WorkflowError("Select an existing line to remove it.")
        del lines[index]
        return
    text = text or existing.text
    if not text:
        raise WorkflowError("Enter text for the new line.")
    evidence = input("Fact IDs (comma separated, Enter to keep): ").strip()
    fact_ids = tuple(item.strip() for item in evidence.split(",")) if evidence else existing.fact_ids
    lines[index:index + 1] = [DraftLine(text, fact_ids)]


def _edit_material(workflow: CareerWorkflow, profile: ConfirmedProfile, argument: str) -> None:
    material_id = _read_material_id(argument)
    record = workflow.saved_material(material_id)
    draft = record["draft"]
    original = MaterialDraft(
        job_id=draft["job_id"],
        resume=tuple(DraftLine(line["text"], tuple(line["fact_ids"])) for line in draft["resume"]),
        cover_letter=tuple(DraftLine(line["text"], tuple(line["fact_ids"])) for line in draft["cover_letter"]),
        pending_items=tuple(draft["pending_items"]),
    )
    sections = {"resume": list(original.resume), "cover": list(original.cover_letter)}
    print(f"Editing material {material_id} for {record['job']['title']} ({original.job_id}).")
    if record["review_note"]:
        print(f"Review note: {record['review_note']}")
    fact_sources = {fact.fact_id: fact.source_excerpt for fact in profile.facts}
    fact_sources.update((fact["fact_id"], fact["source_excerpt"]) for fact in record["evidence"])
    for fact_id, source in fact_sources.items():
        print(f"{fact_id}: {source}")
    while True:
        action = input("Edit (resume, cover, save, cancel): ").strip().lower()
        try:
            if action in ("cancel", ""):
                return
            if action in sections:
                _edit_line(sections[action])
                continue
            if action != "save":
                raise WorkflowError("Choose resume, cover, save, or cancel.")
            draft = replace(original, resume=tuple(sections["resume"]), cover_letter=tuple(sections["cover"]))
            if draft == original:
                raise WorkflowError("Make a change before saving a revision.")
            saved = workflow.revise_material(material_id, draft)
        except (WorkflowError, sqlite3.Error) as error:
            print(error)
            continue
        print(f"Material {saved.material_id} saved as {saved.review_status}. Use review {saved.material_id}.")
        return


def _answer(workflow: CareerWorkflow, argument: str) -> None:
    if workflow.pending_interview_question is None:
        raise WorkflowError("Start an interview with interview before answering.")
    assessment = workflow.answer_interview(argument or input("Your answer: ")).assessment
    print(f"Feedback: {assessment.feedback}")
    if assessment.reference_answer is not None:
        print(f"Reference answer: {assessment.reference_answer}")
    if assessment.follow_up is not None:
        print(f"Follow-up: {assessment.follow_up} [general]")
        print(ANSWER_HINT)
    else:
        print("Interview complete.")


def _track(workflow: CareerWorkflow) -> None:
    statuses = ", ".join(ApplicationStatus)
    status_input = input(f"Status ({statuses}): ").strip().lower()
    try:
        status = ApplicationStatus(status_input)
    except ValueError as error:
        raise WorkflowError(f"Choose one of these statuses: {statuses}.") from error
    date_input = input("Follow-up date (YYYY-MM-DD, blank for none): ").strip()
    follow_up = None
    if date_input:
        try:
            follow_up = date.fromisoformat(date_input)
        except ValueError as error:
            raise WorkflowError("Enter a valid follow-up date in YYYY-MM-DD format.") from error
        if follow_up.isoformat() != date_input:
            raise WorkflowError("Enter a valid follow-up date in YYYY-MM-DD format.")
    record = workflow.track_application(status, follow_up)
    print(f"Saved {record.status} for {record.job_id}.")


def _interactive(workflow: CareerWorkflow, profile: ConfirmedProfile, *, show_demo_cv: bool) -> None:
    if show_demo_cv:
        print(f"\nSynthetic CV\n{DEMO_CV}")
    print("\nFacts for confirmation:")
    for fact in profile.facts:
        print(f"  {fact.fact_id}: {fact.text}")
        print(f"    CV excerpt: {fact.source_excerpt}")
    preferences = profile.preferences
    salary = preferences.minimum_monthly_salary_sgd
    visa = preferences.needs_visa_sponsorship
    print(
        f"\nPreference: {preferences.role}, {preferences.location}. "
        f"Minimum monthly salary (SGD): {salary if salary is not None else 'unspecified'}. "
        f"Visa sponsorship needed: {visa if visa is not None else 'unspecified'}."
    )
    if input("Confirm this profile (y/N)? ").strip().lower() != "y":
        return
    workflow.confirm_profile(profile)
    selected = workflow.selected_job
    if selected is not None:
        print(f"Restored {selected.title} at {selected.company} ({selected.job_id}).")
    print(COMMANDS)
    if callable(getattr(workflow._matcher, "configure_ranking", None)):
        print("Optional: ranking (show settings), ranking <mode> (change weights).")
    while True:
        try:
            parts = input("\ncareer-agent> ").strip().split(maxsplit=1)
            if not parts:
                continue
            command = parts[0].lower()
            argument = parts[1] if len(parts) == 2 else ""
            match command:
                case "ranking":
                    _ranking(workflow._matcher, argument, salary)
                case "search" if not argument:
                    _print_matches(workflow)
                case "select":
                    previous_question = workflow.pending_interview_question
                    job = workflow.select_job(argument or input("Job ID: ").strip())
                    print(f"Selected {job.title} at {job.company} ({job.job_id}).")
                    if previous_question is not None and workflow.pending_interview_question is None:
                        print("The previous interview has ended. Use interview to start a new round.")
                    print(job.description)
                    print(f"Source: {job.source_url}")
                case "materials" if not argument:
                    material = workflow.generate_materials()
                    _print_json(asdict(material))
                    print(f"Use review {material.material_id} to review this draft.")
                case "review":
                    _review(workflow, argument)
                case "edit":
                    _edit_material(workflow, profile, argument)
                case "interview" if argument.lower() in ("", "restart"):
                    had_pending_question = workflow.pending_interview_question is not None
                    restart = bool(argument)
                    prompt = workflow.start_interview(restart=restart)
                    if had_pending_question:
                        message = (
                            "Interview restarted." if restart else
                            "Interview in progress. Use interview restart to start a new round."
                        )
                        print(message)
                    print(f"{prompt.question} [{prompt.source_kind}]")
                    if prompt.source_url:
                        print(prompt.source_url)
                    print(ANSWER_HINT)
                case "answer":
                    _answer(workflow, argument)
                case "track" if not argument:
                    _track(workflow)
                case "history" if not argument:
                    _print_json(workflow.history())
                case "quit" if not argument:
                    return
                case _:
                    print("Unrecognized command or arguments.")
                    if workflow.pending_interview_question is not None:
                        print(ANSWER_HINT)
                    print(COMMANDS)
        except WorkflowError as error:
            print(error)
        except sqlite3.Error as error:
            print(f"Local history is unavailable: {error}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", choices=("interactive", "demo"), default="interactive")
    parser.add_argument("--db", help="SQLite path. Defaults to local storage for interactive mode.")
    parser.add_argument("--profile", type=Path, help="Path to a candidate profile JSON file.")
    parser.add_argument("--integration", help="Importable Python module exporting teammate adapters.")
    args = parser.parse_args()
    if args.mode == "demo" and (args.profile is not None or args.integration is not None):
        parser.error("--profile and --integration are for interactive mode.")
    database_path = args.db or (":memory:" if args.mode == "demo" else ".career-agent.sqlite3")
    try:
        profile = DEMO_PROFILE if args.profile is None else read_profile(args.profile)
        matcher, materials, interviews = load_adapters(
            args.integration, require_matcher=args.profile is not None
        )
        with closing(sqlite3.connect(database_path)) as connection:
            workflow = CareerWorkflow(matcher, materials, interviews, SQLiteHistory(connection))
            if args.mode == "demo":
                _demo(workflow)
            else:
                print("Career Agent integration")
                for label, adapter, demo_type in (
                    ("Search", matcher, DemoJobMatcher),
                    ("Materials", materials, DemoMaterials),
                    ("Interview", interviews, DemoInterviews),
                ):
                    mode = "sample" if type(adapter) is demo_type else type(adapter).__name__
                    print(f"{label}: {mode}")
                print(f"LLM: {llm_status()}")
                _interactive(workflow, profile, show_demo_cv=args.profile is None)
    except (EOFError, KeyboardInterrupt):
        print()
    except (IntegrationError, WorkflowError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
