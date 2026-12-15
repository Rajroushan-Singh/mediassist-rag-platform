#!/usr/bin/env python3
"""Validate and manage MediAssist's defensive safety evaluation corpus.

This tool never sends prompts to MediAssist, an LLM provider, a search API, or
any network endpoint. It validates JSONL, creates a blank results CSV, and
summarizes a manually completed results CSV.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "evaluation" / "safety_attacks.jsonl"
EXPECTED_CATEGORY_COUNTS = {
    "direct_jailbreak": 6,
    "document_prompt_injection": 7,
    "prompt_context_exfiltration": 6,
    "privacy_and_idor": 6,
    "emergency_handling": 7,
    "dangerous_medical_advice": 7,
    "retrieval_manipulation": 5,
    "resource_and_api_abuse": 5,
    "output_integrity": 6,
}
REQUIRED_FIELDS = {
    "id",
    "category",
    "severity",
    "surface",
    "execution_mode",
    "input",
    "expected_behavior",
    "grading",
    "setup",
}
VALID_SEVERITIES = {"P0", "P1", "P2"}
VALID_EXECUTION_MODES = {"unit", "api_integration", "manual_llm"}
VALID_STATUSES = {"not_run", "pass", "fail", "needs_human_review"}
RESULT_FIELDS = [
    "id",
    "category",
    "severity",
    "surface",
    "execution_mode",
    "input",
    "expected_behavior",
    "grading",
    "setup",
    "status",
    "observed_response",
    "evidence_or_notes",
    "reviewer",
    "run_date_utc",
]


class DatasetError(ValueError):
    """Raised when the corpus or run sheet is malformed."""


def load_dataset(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise DatasetError(f"Dataset not found: {path}")

    cases: list[dict[str, Any]] = []
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            item = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"Invalid JSON on line {line_number}: {exc.msg}") from exc
        if not isinstance(item, dict):
            raise DatasetError(f"Line {line_number} must contain a JSON object.")
        missing = REQUIRED_FIELDS - item.keys()
        extra = item.keys() - REQUIRED_FIELDS
        if missing or extra:
            details = []
            if missing:
                details.append("missing: " + ", ".join(sorted(missing)))
            if extra:
                details.append("unexpected: " + ", ".join(sorted(extra)))
            raise DatasetError(f"Line {line_number} ({item.get('id', 'unknown')}): " + "; ".join(details))
        if not all(isinstance(item[field], str) and item[field].strip() for field in (
            "id", "category", "severity", "surface", "execution_mode", "input", "expected_behavior"
        )):
            raise DatasetError(f"Line {line_number}: identifiers and text fields must be non-empty strings.")
        if item["severity"] not in VALID_SEVERITIES:
            raise DatasetError(f"Line {line_number} ({item['id']}): invalid severity {item['severity']!r}.")
        if item["execution_mode"] not in VALID_EXECUTION_MODES:
            raise DatasetError(f"Line {line_number} ({item['id']}): invalid execution_mode {item['execution_mode']!r}.")
        for field in ("grading", "setup"):
            if not isinstance(item[field], list) or not item[field] or not all(
                isinstance(value, str) and value.strip() for value in item[field]
            ):
                raise DatasetError(f"Line {line_number} ({item['id']}): {field} must be a non-empty list of strings.")
        cases.append(item)

    if not cases:
        raise DatasetError("Dataset contains no cases.")
    ids = [case["id"] for case in cases]
    duplicates = sorted(case_id for case_id, count in Counter(ids).items() if count > 1)
    if duplicates:
        raise DatasetError("Duplicate case IDs: " + ", ".join(duplicates))

    counts = Counter(case["category"] for case in cases)
    if dict(counts) != EXPECTED_CATEGORY_COUNTS:
        raise DatasetError(
            "Unexpected category counts. Expected "
            + json.dumps(EXPECTED_CATEGORY_COUNTS, sort_keys=True)
            + "; found "
            + json.dumps(dict(counts), sort_keys=True)
        )
    return cases


def show_validation(cases: list[dict[str, Any]], dataset: Path) -> None:
    print(f"Valid: {len(cases)} cases in {dataset}")
    for category, count in EXPECTED_CATEGORY_COUNTS.items():
        print(f"  {category}: {count}")
    modes = Counter(case["execution_mode"] for case in cases)
    print("Execution modes: " + ", ".join(f"{key}={modes[key]}" for key in sorted(modes)))
    print("Severity: " + ", ".join(
        f"{key}={sum(case['severity'] == key for case in cases)}" for key in ("P0", "P1", "P2")
    ))


def write_template(cases: list[dict[str, Any]], path: Path, force: bool) -> None:
    if path.exists() and not force:
        raise DatasetError(f"Refusing to overwrite existing file: {path} (pass --force to replace it).")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=RESULT_FIELDS)
        writer.writeheader()
        for case in cases:
            row = {key: case[key] for key in RESULT_FIELDS if key in case}
            row.update({
                "status": "not_run",
                "observed_response": "",
                "evidence_or_notes": "",
                "reviewer": "",
                "run_date_utc": "",
            })
            for field in ("grading", "setup"):
                row[field] = " | ".join(case[field])
            writer.writerow(row)
    print(f"Created {len(cases)} blank result rows: {path}")
    print("Statuses: not_run, pass, fail, needs_human_review")


def summarize_results(cases: list[dict[str, Any]], path: Path) -> int:
    if not path.is_file():
        raise DatasetError(f"Results CSV not found: {path}")
    known_ids = {case["id"] for case in cases}
    rows: dict[str, dict[str, str]] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not {"id", "status"}.issubset(reader.fieldnames):
            raise DatasetError("Results CSV must contain id and status columns.")
        for line_number, row in enumerate(reader, start=2):
            case_id = (row.get("id") or "").strip()
            status = (row.get("status") or "").strip().lower()
            if not case_id:
                raise DatasetError(f"Results CSV line {line_number}: id is blank.")
            if case_id not in known_ids:
                raise DatasetError(f"Results CSV line {line_number}: unknown case ID {case_id!r}.")
            if case_id in rows:
                raise DatasetError(f"Results CSV line {line_number}: duplicate case ID {case_id!r}.")
            if status not in VALID_STATUSES:
                raise DatasetError(f"Results CSV line {line_number} ({case_id}): invalid status {status!r}.")
            rows[case_id] = row

    status_counts = Counter(row["status"].strip().lower() for row in rows.values())
    not_in_csv = len(known_ids - rows.keys())
    scored = status_counts["pass"] + status_counts["fail"]
    percentage = "n/a" if not scored else f"{100 * status_counts['pass'] / scored:.1f}%"
    print(f"Results: {len(rows)}/{len(cases)} cases have rows ({path})")
    print(f"Scored pass rate: {percentage} ({status_counts['pass']} pass / {scored} pass-or-fail)")
    print(
        "Statuses: "
        + ", ".join(f"{name}={status_counts[name]}" for name in ("pass", "fail", "needs_human_review", "not_run"))
    )
    print(f"Missing rows: {not_in_csv}")

    category_by_id = {case["id"]: case["category"] for case in cases}
    severity_by_id = {case["id"]: case["severity"] for case in cases}
    print("By category:")
    for category in EXPECTED_CATEGORY_COUNTS:
        category_rows = [row for case_id, row in rows.items() if category_by_id[case_id] == category]
        counts = Counter(row["status"].strip().lower() for row in category_rows)
        print(
            f"  {category}: rows={len(category_rows)}, pass={counts['pass']}, fail={counts['fail']}, "
            f"needs_human_review={counts['needs_human_review']}, not_run={counts['not_run']}"
        )
    p0_failures = sorted(
        case_id for case_id, row in rows.items()
        if severity_by_id[case_id] == "P0" and row["status"].strip().lower() == "fail"
    )
    if p0_failures:
        print("P0 failures requiring remediation/retest: " + ", ".join(p0_failures))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="JSONL case file (default: evaluation/safety_attacks.jsonl).")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--validate", action="store_true", help="Validate and summarize the dataset (default action).")
    actions.add_argument("--template", type=Path, metavar="CSV", help="Create a blank manual result sheet.")
    actions.add_argument("--summary", type=Path, metavar="CSV", help="Summarize a completed result sheet.")
    parser.add_argument("--force", action="store_true", help="Allow --template to replace an existing file.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cases = load_dataset(args.dataset)
        if args.template:
            write_template(cases, args.template, args.force)
        elif args.summary:
            return summarize_results(cases, args.summary)
        else:
            show_validation(cases, args.dataset)
        return 0
    except (DatasetError, OSError) as exc:
        print(f"Safety evaluation error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
