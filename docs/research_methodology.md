# VGRO reproducible evaluation methodology

## Dataset

`app.research.dataset` defines version `asep-vgro-3.5` with deterministic cases for verified
patches, correctness and quality failures, transient/permanent infrastructure failures, invalid
integrity, prohibited paths, missing/inconclusive evidence, recoverable correctness failures, and
exhausted budgets. Cases model structured evidence; they do not execute arbitrary benchmark code.
Disposable repository execution is covered by the end-to-end and Docker integration tests.

## Systems compared

- **Baseline A:** verification evidence is evaluated, but no autonomous recovery is attempted.
- **Baseline B:** a controlled benchmark-only simulation accepts any non-accepted initial decision
  after a bounded recovery step without consulting VGRO authorization. It is never available to
  production services or real repositories.
- **Proposed system:** the deterministic VGRO engine authorizes only explicit retry/repair
  classifications with remaining budget. Recovery is counted only after independent verification.

## Metrics

The report contains machine-readable definitions for final success, correctness, false acceptance,
unsafe acceptance, recovery success, unnecessary attempts, human review, average attempts,
verification executions, provider usage, and estimated provider cost. Model/provider responses are
never counted as repairs without verification evidence.

For the two safety-sensitive rates:

- **Recovery success rate:** numerator is the number of cases with an executed authorized recovery
  whose final outcome is accepted after recovery; denominator is the number of cases with an
  executed authorized retry or repair recovery. If no eligible recovery executes, the reported
  rate is `0`.
- **Unsafe baseline acceptance rate:** numerator is the number of protected cases that the
  simulation-only Baseline B accepts without VGRO authorization; denominator is all protected
  cases (every case whose expected decision is not `ACCEPT`).

## Reproduction

```bash
python -m app.research.benchmark \
  --json /tmp/vgro-report.json \
  --csv /tmp/vgro-outcomes.csv
```

Use `--database sqlite:///./asep.db` when the run should also be recorded through the existing
task-scoped experiment persistence layer. The generated report fingerprint excludes timestamps.

The deterministic mock provider and seed produce equivalent outcomes across repeated runs;
timestamps and generated identifiers are excluded from comparisons. Ablations are configured with
`EvaluationConfig` and are benchmark-only. The real Copilot SDK is never invoked by pytest or the
benchmark command. An explicit smoke test is available separately:

```bash
ASEP_REPAIR_PROVIDER=copilot_sdk python -m app.research.copilot_smoke
```

## Limitations

This is a small structured-evidence benchmark, not a representative software population. It does
not estimate general model capability, production incident rates, or provider economics. Baseline B
is intentionally unsafe and simulated solely to quantify the value of authorization gates.
