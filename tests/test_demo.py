from __future__ import annotations

from app.demo import run_demo


def test_demo_reports_real_docker_limitation_without_faking_acceptance() -> None:
    report = run_demo()

    assert set(report) == {"docker_available", "scenario_a", "scenario_b", "persistence"}
    if not report["docker_available"]:
        assert report["scenario_a"]["initial_decision"] == "HUMAN_REVIEW"
        assert report["scenario_b"]["initial_decision"] == "HUMAN_REVIEW"
        assert report["scenario_b"]["recovery_attempts"] == []
        return

    scenario_a = report["scenario_a"]
    assert scenario_a["initial_report"] == "VERIFIED"
    assert scenario_a["initial_decision"] == "ACCEPT"
    assert scenario_a["final_decision"] == "ACCEPT"
    assert scenario_a["verification_reports"] == 1
    assert scenario_a["patches"] == 1

    scenario_b = report["scenario_b"]
    assert scenario_b["initial_report"] == "FAILED"
    assert scenario_b["initial_decision"] == "REPAIR"
    assert scenario_b["final_decision"] == "ACCEPT"
    assert scenario_b["verification_reports"] == 2
    assert scenario_b["patches"] == 2
    assert len(scenario_b["recovery_attempts"]) == 1
    assert scenario_b["recovery_attempts"][0]["provider_id"] == "mock-demo-repair-v1"
    assert scenario_b["recovery_attempts"][0]["result"] == "SUCCEEDED"
