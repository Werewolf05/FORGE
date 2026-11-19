from __future__ import annotations

from app.observability import configure_telemetry, span


def test_telemetry_is_safe_when_disabled() -> None:
    configure_telemetry(False, "asep-test")
    with span("asep.test", task_id="task-test"):
        pass


def test_telemetry_configuration_fails_open_when_optional_package_is_missing() -> None:
    configure_telemetry(True, "asep-test")
