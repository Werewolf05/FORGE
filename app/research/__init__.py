"""Reproducible, disposable-fixture research evaluation tooling."""

from app.research.dataset import BenchmarkCase, benchmark_dataset
from app.research.evaluation import BenchmarkReport, EvaluationConfig, run_benchmark

__all__ = [
    "BenchmarkCase",
    "BenchmarkReport",
    "EvaluationConfig",
    "benchmark_dataset",
    "run_benchmark",
]
