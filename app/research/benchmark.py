from __future__ import annotations

import argparse

from app.db.database import DatabaseManager
from app.research.evaluation import EvaluationConfig, run_benchmark
from app.services.task_service import TaskService


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the deterministic ASEP VGRO benchmark.")
    parser.add_argument("--json", default="vgro-report.json")
    parser.add_argument("--csv", default="vgro-outcomes.csv")
    parser.add_argument(
        "--database",
        help="Optional SQLite URL for persisting the benchmark as an experiment record.",
    )
    args = parser.parse_args()
    report = run_benchmark(EvaluationConfig())
    report.write_json(args.json)
    report.write_csv(args.csv)
    if args.database:
        database = DatabaseManager(args.database)
        database.init_db()
        service = TaskService(database)
        task = service.create_task(
            "VGRO benchmark",
            f"Deterministic benchmark dataset {report.dataset_version}.",
            "/tmp/asep-benchmark",
        )
        experiment = service.create_experiment(
            task.task_id,
            f"VGRO {report.dataset_version}",
            report.to_dict(include_timestamps=False),
            report.fingerprint(),
        )
        service.update_experiment(task.task_id, experiment.experiment_id, "RUNNING")
        service.update_experiment(task.task_id, experiment.experiment_id, "COMPLETED")
        print(f"persisted_experiment={experiment.experiment_id}")
        database.close()
    print(report.to_dict()["aggregate_metrics"])


if __name__ == "__main__":
    main()
