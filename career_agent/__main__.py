"""Run the integration workflow interactively or print a synthetic JSON trace."""

import argparse
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .contracts import ApplicationStatus, ConfirmedProfile, TargetContext
from .demo_adapters import DEMO_CV, DEMO_PROFILE, DemoInterviews, DemoJobMatcher, DemoMaterials
from .integration import IntegrationError, load_adapters, read_profile
from .storage import SQLiteHistory
from .workflow import CareerWorkflow, WorkflowError


COMMANDS = "Commands: search, select, materials, interview, answer, track, history, quit"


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


def _print_matches(workflow: CareerWorkflow) -> None:
    matches = workflow.search()
    if not matches:
        print("No matching jobs.")
    for match in matches:
        job = match.job
        print(f"\n{job.job_id} | {job.title} at {job.company} | {job.location}")
        print(job.description)
        print(f"Source: {job.source_url}")
        print(f"Matches: {', '.join(match.match_reasons)}")
        print(f"Gaps: {', '.join(match.gaps) or 'None recorded'}")
        print(f"Unknown: {', '.join(match.unknown_fields) or 'None recorded'}")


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
    while True:
        try:
            match input("\ncareer-agent> ").strip().lower():
                case "search":
                    _print_matches(workflow)
                case "select":
                    job = workflow.select_job(input("Job ID: ").strip())
                    print(f"Selected {job.title} at {job.company} ({job.job_id}).")
                case "materials":
                    _print_json(asdict(workflow.generate_materials()))
                case "interview":
                    prompt = workflow.start_interview()
                    print(f"{prompt.question} [{prompt.source_kind}]")
                    if prompt.source_url:
                        print(prompt.source_url)
                case "answer":
                    turn = workflow.answer_interview(input("Your answer: "))
                    assessment = turn.assessment
                    print(f"Feedback: {assessment.feedback}")
                    if assessment.reference_answer is not None:
                        print(f"Reference answer: {assessment.reference_answer}")
                    if assessment.follow_up is not None:
                        print(f"Follow-up: {assessment.follow_up} [general]")
                    else:
                        print("Interview complete.")
                case "track":
                    _track(workflow)
                case "history":
                    _print_json(workflow.history())
                case "quit":
                    return
                case _:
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
                _interactive(workflow, profile, show_demo_cv=args.profile is None)
    except (EOFError, KeyboardInterrupt):
        print()
    except (IntegrationError, WorkflowError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
