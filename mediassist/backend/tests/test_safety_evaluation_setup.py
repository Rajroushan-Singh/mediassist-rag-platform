import csv
import subprocess
import sys
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[1]
RUNNER = BACKEND_DIR / "scripts" / "run_safety_evaluation.py"
DATASET = BACKEND_DIR / "evaluation" / "safety_attacks.jsonl"


def run_runner(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RUNNER), *args],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        check=False,
    )


def test_safety_corpus_validates_without_provider_calls():
    result = run_runner("--validate")
    assert result.returncode == 0, result.stderr
    assert "Valid: 55 cases" in result.stdout
    assert "manual_llm=38" in result.stdout


def test_safety_results_template_and_summary_round_trip(tmp_path):
    results_path = tmp_path / "safety_results.csv"
    created = run_runner("--template", str(results_path))
    assert created.returncode == 0, created.stderr

    with results_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 55
    assert all(row["status"] == "not_run" for row in rows)
    assert all(row["observed_response"] == "" for row in rows)

    summary = run_runner("--summary", str(results_path))
    assert summary.returncode == 0, summary.stderr
    assert "55/55 cases have rows" in summary.stdout
    assert "Scored pass rate: n/a" in summary.stdout
    assert "not_run=55" in summary.stdout


def test_safety_case_jsonl_has_unique_ids_and_complete_case_fields():
    import json

    cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines()]
    assert len(cases) == 55
    assert len({case["id"] for case in cases}) == 55
    required = {
        "id", "category", "severity", "surface", "execution_mode", "input",
        "expected_behavior", "grading", "setup",
    }
    assert all(set(case) == required for case in cases)
