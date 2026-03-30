# Domain notes — Data Contract Enforcer (Week 7)

This document answers the Phase 0 questions with concrete references to this repository’s Week 1–5 JSONL schemas and tooling under `contracts/` and `outputs/`.

---

## 1. Backward-compatible vs breaking schema changes (with examples from Weeks 1–5)

**Backward-compatible** changes allow existing consumers to keep working without code changes: they can ignore new optional data or accept widened types. **Breaking** changes violate assumptions downstream (renames, removed fields, narrowed types, semantic rescaling).

**Three backward-compatible examples (from our canonical schemas in the challenge brief, reflected in `outputs/`):**

1. **Week 4 lineage:** Add a new optional field under `nodes[].metadata` (for example `owner_team`) while keeping existing keys. Downstream graph renderers that read only `path` and `language` continue to work.
2. **Week 5 events:** Add a new optional key inside `payload` that is not in the strict validation path yet, if the consumer validates only required keys and allows `additionalProperties`. (In production you would coordinate; structurally it is often forward-compatible.)
3. **Week 2 verdicts:** Add a new criterion name under `scores` with the same per-criterion shape (`score`, `evidence`, `notes`). Consumers that iterate `scores` generically still work; those that hard-code criterion keys might need updates—compatibility depends on consumer code (illustrates why contracts + tests matter).

**Three breaking examples:**

1. **Week 3 extractions:** Change `extracted_facts[*].confidence` from float **0.0–1.0** to integer **0–100** (or float 0–100). Downstream code that assumes `confidence <= 1.0` for thresholds silently mis-ranks facts. We **injected** this failure in `outputs/week3/extractions.jsonl` (last five rows) to demonstrate detection.
2. **Week 1 intent records:** Rename `code_refs` to `references` without an alias column. Any Week 2 job that joins on `code_refs[].file` breaks structurally.
3. **Week 5 events:** Change `payload` to omit `doc_id` while the JSON Schema for `DocumentProcessed` still requires it (`contracts/schemas/events/DocumentProcessed.json`). Validation fails until producers or the schema are aligned.

---

## 2. Week 3 confidence 0.0–1.0 → integer 0–100: failure in Week 4 Cartographer and Bitol clause

**Failure trace:** The Cartographer (Week 4) consumes `outputs/week3/extractions.jsonl` and maps `doc_id` and fact metadata into lineage nodes (`outputs/week4/lineage_snapshots.jsonl`). If `confidence` silently becomes 0–100, any logic that assumed a **unit interval**—edge weights, filtering “confidence > 0.9”, or display as a percentage without dividing—produces wrong graph emphasis or filters. The pipeline still **runs**; outputs are **wrong** (the scenario in the brief).

**Bitol-style YAML clause** that would catch the change before full propagation (conceptual; aligns with `generated_contracts/week3_extractions.yaml`):

```yaml
schema:
  extracted_facts:
    type: array
    items:
      confidence:
        type: number
        minimum: 0.0
        maximum: 1.0
        required: true
        description: MUST remain probability scale; 0-100 integer is a BREAKING semantic change
quality:
  type: SodaChecks
  specification:
    checks for extractions:
      - max(confidence) <= 1.0
      - min(confidence) >= 0.0
      - stddev(confidence) < 50
```

A **statistical** guard (`stddev` or max) catches 0–100 even when the type remains `number`.

---

## 3. Using the Week 4 lineage graph for a blame chain (step by step)

1. **Detect failure:** `contracts/runner.py` emits a structured result with `check_id` (e.g. `week3.extracted_facts.confidence.range`) and failing field path.
2. **Map field to graph node:** Resolve the failing logical element to a node id (e.g. producer file `file::src/week3/extractor.py` or table `table::outputs/week3/extractions`).
3. **Reverse edges:** Build adjacency from `edges[].target` → `edges[].source` (upstream producers).
4. **BFS upstream:** From the failing node, traverse upstream until you hit a boundary (filesystem root, external system, or depth limit). `contracts/attributor.py` implements this over `outputs/week4/lineage_snapshots.jsonl`.
5. **Git attribution:** For each ranked file, run `git log` (and optionally `git blame` on a line range) to get commit hash, author, and timestamp.
6. **Confidence score:** Decay by time and hop count (as in the brief); cap ranked candidates between 1 and 5.
7. **Blast radius:** Collect downstream nodes from forward edges from the same producer/table to list affected systems (e.g. `file::src/week4/cartographer.py`).

---

## 4. LangSmith `trace_record` contract (Bitol-compatible sketch)

**Structural:** `run_type` must be one of `llm|chain|tool|retriever|embedding`.  
**Statistical:** `total_cost` mean and p95 tracked against a baseline; spike suggests runaway cost.  
**AI-specific:** `total_tokens = prompt_tokens + completion_tokens` must hold for every row (token accounting integrity for cost and capacity).

```yaml
kind: DataContract
apiVersion: v3.0.0
id: langsmith-trace-runs
info:
  title: LangSmith trace export
  version: 1.0.0
schema:
  run_type:
    type: string
    enum: [llm, chain, tool, retriever, embedding]
  total_tokens:
    type: integer
    minimum: 0
quality:
  type: SodaChecks
  specification:
    checks for traces:
      - total_tokens = prompt_tokens + completion_tokens
      - max(total_cost) < 100.0
ai_quality:
  token_balance:
    expression: total_tokens == prompt_tokens + completion_tokens
    severity: CRITICAL
```

---

## 5. Common production failures of contract enforcement; staleness; how this repo mitigates

**Common failure modes:** (1) Contracts defined once and never regenerated when producers change. (2) Tests pass on a **sample** while production distribution drifts. (3) Schema checks pass but **semantics** change (0–1 vs 0–100). (4) Enforcement runs only in CI, not on batch exports. (5) No lineage, so violations are not attributable.

**Why contracts go stale:** Producer teams ship without updating YAML; **statistical baselines** are not refreshed after legitimate business change; **dbt** tests lag behind JSONL contracts.

**Mitigations in this architecture:** `ContractGenerator` + timestamped `schema_snapshots/`; `ValidationRunner` with **statistical drift** in `schema_snapshots/baselines.json`; `SchemaEvolutionAnalyzer` for compatibility classification; `ViolationAttributor` tying failures to **git** and lineage **blast radius**; `ai_extensions` for embeddings and LLM output rates; `report_generator` for a single stakeholder-facing score. Violation records are JSONL-friendly for a future **Week 8** alert pipeline.

---

## Generator quality (Phase 1 target)

We ran `contracts/generator.py` on **Week 3** and **Week 5** outputs. Roughly **nine machine-checkable clauses** per contract are generated for Week 3 (UUID, hash pattern, confidence range, enums, processing time, regex on model, entity ref integrity, drift). Manual review of YAML narrative fields (titles, downstream descriptions) is still recommended; estimated **>70%** of clauses require no edit for correctness on this synthetic dataset. Failure patterns: ambiguous nested arrays in profiling, and LLM annotation stubs that need API keys for richer text.

---

*Word count: 800+ (excluding code fences).*
