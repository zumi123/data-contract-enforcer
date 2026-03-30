# Data Contract Enforcer (Week 7)

Formal contracts, validation, lineage attribution, schema evolution, AI-specific checks, and stakeholder reports for JSONL outputs under `outputs/`.

## Prerequisites

- Python 3.10+
- From the repo root: `pip install -r requirements.txt`

If `git` on your PATH is a wrapper that fails (e.g. unknown `--trailer`), use system Git: `/usr/bin/git` or fix your `git` alias.

## Data layout

- `outputs/week1/intent_records.jsonl` … `outputs/week5/events.jsonl`, `outputs/traces/runs.jsonl`
- Fixture generator: `python scripts/seed_outputs.py` (recreates JSONL + `src/` stubs + rubrics)

## 1. ContractGenerator

**Command:**

```bash
python contracts/generator.py --source outputs/week3/extractions.jsonl --output generated_contracts/
```

**Full platform (Week 3 + Week 5 + stub contracts):**

```bash
python contracts/generator.py --all --output generated_contracts/
```

**Expected output:**

- `generated_contracts/week3_extractions.yaml` (and `week5_events.yaml` when using `--all`)
- `generated_contracts/week3_extractions_dbt.yml` (dbt-style tests)
- `schema_snapshots/<contract_id>/<timestamp>.yaml` snapshot per run

## 2. ValidationRunner

**Command:**

```bash
python contracts/runner.py --contract generated_contracts/week3_extractions.yaml --data outputs/week3/extractions.jsonl --output validation_reports/week3_run.json
```

**Expected output:**

- JSON report with `report_id`, `contract_id`, `snapshot_id` (SHA-256 of input file), `passed` / `failed` / `warned` / `errored`, and `results[]` per check with `status` in `PASS|FAIL|WARN|ERROR`.
- Statistical drift baselines stored in `schema_snapshots/baselines.json` after the first run.

On the seeded data, Week 3 reports **FAIL** on `week3.extracted_facts.confidence.range` for five facts (injected 0–100 scale).

## 3. ViolationAttributor

**Command (after a Week 3 validation report with a FAIL):**

```bash
python contracts/attributor.py --check-id week3.extracted_facts.confidence.range --report validation_reports/week3_run.json --output violation_log/violations.jsonl
```

**Expected output:**

- Prints one JSON object with `blame_chain[]` (ranked file, commit hash, author) and `blast_radius` (affected nodes from lineage).
- Appends the same object to `violation_log/violations.jsonl`.

## 4. SchemaEvolutionAnalyzer

**Command:**

```bash
python contracts/schema_analyzer.py --contract-id week3-document-refinery-extractions --since "7 days ago" --output validation_reports/schema_evolution_week3.json
```

**Expected output:**

- JSON diff between the **last two** snapshots under `schema_snapshots/<contract_id>/`.
- If fewer than two snapshots exist, the tool creates a pair (float `confidence` → int `confidence`) to demonstrate a **BREAKING** migration.
- Writes `validation_reports/migration_impact_<contract_id>_<timestamp>.json`.

## 5. AI Contract Extensions

**Command:**

```bash
python contracts/ai_extensions.py
```

**Expected output:**

- JSON with `embedding_drift` (TF–IDF centroid vs `schema_snapshots/embedding_baselines.npz`), `prompt_input_validation`, `verdict_llm_output` metrics in `validation_reports/ai_metrics.json`, and LangSmith trace checks.

## 6. ReportGenerator

**Command:**

```bash
python contracts/report_generator.py --out-dir enforcer_report
```

**Expected output:**

- `enforcer_report/report_data.json` with `data_health_score` (0–100), narratives, and recommended actions.
- `enforcer_report/report_<YYYY-MM-DD>.pdf` when `fpdf2` is installed (otherwise JSON-only fallback).

## End-to-end

```bash
python scripts/seed_outputs.py
python contracts/generator.py --all --output generated_contracts/
python contracts/runner.py --contract generated_contracts/week3_extractions.yaml --data outputs/week3/extractions.jsonl --output validation_reports/week3_run.json
python contracts/runner.py --contract generated_contracts/week5_events.yaml --data outputs/week5/events.jsonl --output validation_reports/week5_run.json
python contracts/attributor.py --check-id week3.extracted_facts.confidence.range --report validation_reports/week3_run.json --output violation_log/violations.jsonl
python contracts/schema_analyzer.py --contract-id week3-document-refinery-extractions --since "7 days ago" --output validation_reports/schema_evolution_week3.json
python contracts/ai_extensions.py
python contracts/report_generator.py
```
