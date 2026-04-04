#!/usr/bin/env python3
"""AI Contract Extensions: embedding drift, prompt input schema, Week 2 verdict output schema."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT))
from contracts._common import load_jsonl, utc_now_iso

VERDICT_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": [
        "verdict_id",
        "target_ref",
        "rubric_id",
        "scores",
        "overall_verdict",
        "confidence",
    ],
    "properties": {
        "verdict_id": {"type": "string", "format": "uuid"},
        "target_ref": {"type": "string"},
        "rubric_id": {"type": "string"},
        "scores": {"type": "object"},
        "overall_verdict": {"type": "string", "enum": ["PASS", "FAIL", "WARN"]},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    },
}

try:
    import jsonschema

    def validate(instance: Any, schema: dict) -> None:
        jsonschema.validate(instance=instance, schema=schema)

except ImportError:

    def validate(instance: Any, schema: dict) -> None:
        pass


def embed_sample_texts(texts: list[str], max_features: int = 4096) -> np.ndarray:
    texts = [t[:8000] for t in texts if t and str(t).strip()]
    if not texts:
        return np.zeros((1, 8), dtype=np.float64)
    vec = TfidfVectorizer(max_features=max_features, stop_words="english")
    m = vec.fit_transform(texts)
    return m.toarray().astype(np.float64)


def check_embedding_drift(
    column_values: list[str], baseline_path: Path, threshold: float = 0.15
) -> dict[str, Any]:
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    current = embed_sample_texts(column_values[:200])
    current_centroid = np.mean(current, axis=0)

    if baseline_path.exists():
        data = np.load(baseline_path)
        baseline_centroid = data["centroid"]
    else:
        baseline_centroid = current_centroid
        np.savez(baseline_path, centroid=current_centroid)

    a = baseline_centroid.reshape(1, -1)
    b = current_centroid.reshape(1, -1)
    sim = cosine_similarity(a, b)[0][0]
    drift = float(max(0.0, 1.0 - sim))
    return {
        "drift_score": round(drift, 4),
        "status": "FAIL" if drift > threshold else "PASS",
        "threshold": threshold,
    }


def validate_prompt_inputs(extractions_path: Path, schema_path: Path, quarantine_dir: Path) -> dict[str, Any]:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    rows = load_jsonl(extractions_path)
    bad: list[dict[str, Any]] = []
    for r in rows:
        preview = (r.get("source_path") or "")[:8000]
        candidate = {
            "doc_id": r.get("doc_id"),
            "source_path": r.get("source_path"),
            "content_preview": preview,
        }
        try:
            validate(candidate, schema)
        except Exception as e:
            bad.append({"doc_id": r.get("doc_id"), "error": str(e)})
    if bad:
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        qp = quarantine_dir / f"quarantine_{utc_now_iso().replace(':', '-')}.jsonl"
        qp.write_text("\n".join(json.dumps(x) for x in bad) + "\n", encoding="utf-8")
    return {"quarantined": len(bad), "status": "FAIL" if bad else "PASS", "path": str(quarantine_dir)}


VIOLATION_RATE_WARN_THRESHOLD = 0.02


def _append_violation_log_warn(entry: dict[str, Any]) -> None:
    p = ROOT / "violation_log" / "violations.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def verdict_schema_violations(verdicts_path: Path) -> dict[str, Any]:
    rows = load_jsonl(verdicts_path)
    violations = 0
    for r in rows:
        try:
            validate(r, VERDICT_SCHEMA)
        except Exception:
            violations += 1
    total = len(rows)
    rate = violations / total if total else 0.0
    metrics_path = ROOT / "validation_reports" / "ai_metrics.json"
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    prev: dict[str, Any] = {}
    if metrics_path.exists():
        prev = json.loads(metrics_path.read_text(encoding="utf-8"))
    baseline_rate = float(prev.get("violation_rate", rate))
    trend = "rising" if rate > baseline_rate + 0.001 else "stable"
    payload = {
        "run_date": utc_now_iso()[:10],
        "prompt_hash": "verdict-v1",
        "total_outputs": total,
        "schema_violations": violations,
        "violation_rate": round(rate, 4),
        "trend": trend,
        "baseline_violation_rate": baseline_rate,
    }
    metrics_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    should_warn = rate > VIOLATION_RATE_WARN_THRESHOLD or (
        trend == "rising" and rate > baseline_rate + 0.001
    )
    if should_warn and total > 0:
        _append_violation_log_warn(
            {
                "violation_id": str(__import__("uuid").uuid4()),
                "check_id": "llm_output_schema_verdict_rate",
                "detected_at": utc_now_iso(),
                "type": "llm_output_schema",
                "status": "WARN",
                "message": f"LLM verdict schema violation_rate={rate:.4f} exceeds threshold or rising vs baseline",
                "metrics": payload,
                "source_path": str(
                    verdicts_path.relative_to(ROOT)
                    if str(verdicts_path).startswith(str(ROOT))
                    else verdicts_path
                ),
            }
        )
    return {**payload, "status": "WARN" if should_warn else "PASS"}


def trace_contract_checks(traces_path: Path) -> dict[str, Any]:
    rows = load_jsonl(traces_path)
    allowed = {"llm", "chain", "tool", "retriever", "embedding"}
    fails = 0
    for r in rows:
        st = r.get("start_time")
        et = r.get("end_time")
        if str(r.get("run_type")) not in allowed:
            fails += 1
            continue
        pt = int(r.get("prompt_tokens", 0))
        ct = int(r.get("completion_tokens", 0))
        tt = int(r.get("total_tokens", 0))
        if tt != pt + ct:
            fails += 1
    return {"trace_records": len(rows), "trace_violations": fails, "status": "FAIL" if fails else "PASS"}


def run_all_extensions(
    week3_extractions: Path,
    week2_verdicts: Path,
    traces: Path,
    embedding_baseline: Path,
) -> dict[str, Any]:
    """Single entry: all three AI extensions (embedding, prompt input, LLM output + traces)."""
    ext = load_jsonl(week3_extractions)
    texts: list[str] = []
    for r in ext:
        for f in r.get("extracted_facts") or []:
            t = f.get("text")
            if t:
                texts.append(str(t))
    drift = check_embedding_drift(texts, embedding_baseline)

    prompt_schema = ROOT / "generated_contracts" / "prompt_inputs" / "week3_extraction_prompt_input.json"
    quarantine = ROOT / "outputs" / "quarantine"
    prompt_res = validate_prompt_inputs(week3_extractions, prompt_schema, quarantine)

    verdict_res = verdict_schema_violations(week2_verdicts)
    trace_res = trace_contract_checks(traces)
    return {
        "embedding_drift": drift,
        "prompt_input_validation": prompt_res,
        "verdict_llm_output": verdict_res,
        "langsmith_traces": trace_res,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="AI Contract Extensions (single entry: all extensions)")
    ap.add_argument("--week3-extractions", default="outputs/week3/extractions.jsonl")
    ap.add_argument("--week2-verdicts", default="outputs/week2/verdicts.jsonl")
    ap.add_argument("--traces", default="outputs/traces/runs.jsonl")
    ap.add_argument("--baseline", default="schema_snapshots/embedding_baselines.npz")
    args = ap.parse_args()

    out = run_all_extensions(
        ROOT / args.week3_extractions,
        ROOT / args.week2_verdicts,
        ROOT / args.traces,
        ROOT / args.baseline,
    )
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
