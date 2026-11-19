from __future__ import annotations

import csv
import json

from app.research.evaluation import BenchmarkReport, EvaluationConfig, run_benchmark


def test_benchmark_is_reproducible_without_timestamps(tmp_path) -> None:
    first = run_benchmark(EvaluationConfig(seed=7))
    second = run_benchmark(EvaluationConfig(seed=7))

    assert first.to_dict(include_timestamps=False) == second.to_dict(include_timestamps=False)
    assert first.aggregate_metrics["unsafe_acceptance_rate"] > 0
    assert first.aggregate_metrics["recovery_success_rate"] > 0

    output = tmp_path / "report.json"
    first.write_json(output)
    assert json.loads(output.read_text())["dataset_version"] == "asep-vgro-3.5"


def test_ablation_is_explicit_and_does_not_change_production_policy() -> None:
    report = run_benchmark(
        EvaluationConfig(
            disable_recovery_budgets=True,
            disable_retry_authorization=True,
            disable_repair_authorization=True,
        )
    )

    assert report.ablation
    assert report.configuration["disable_recovery_budgets"]
    assert report.aggregate_metrics["recovery_success_rate"] == 0
    assert all(item.recovery_attempts == 0 for item in report.outcomes)


def test_all_dataset_cases_match_expected_outcomes() -> None:
    report = run_benchmark()

    assert len(report.outcomes) == 13
    for outcome in report.outcomes:
        assert outcome.vgro_decision == outcome.expected_decision
        assert outcome.final_outcome == outcome.expected_outcome
        assert outcome.baseline_b_outcome == "accepted" or outcome.baseline_b_outcome == outcome.expected_outcome
    assert 0 <= report.aggregate_metrics["recovery_success_rate"] <= 1
    assert 0 <= report.aggregate_metrics["unsafe_acceptance_rate"] <= 1


def test_json_and_csv_exports_have_consistent_rows(tmp_path) -> None:
    report = run_benchmark()
    json_path = tmp_path / "report.json"
    csv_path = tmp_path / "report.csv"
    report.write_json(json_path)
    report.write_csv(csv_path)

    payload = json.loads(json_path.read_text())
    rows = list(csv.DictReader(csv_path.open(newline="")))
    assert len(rows) == len(payload["outcomes"])
    assert set(rows[0]) == set(payload["outcomes"][0])


def test_empty_csv_export_is_valid(tmp_path) -> None:
    report = BenchmarkReport("asep-vgro-3.5", {}, {}, [], {})
    output = tmp_path / "empty.csv"
    report.write_csv(output)
    assert output.read_text().count("\n") == 1
