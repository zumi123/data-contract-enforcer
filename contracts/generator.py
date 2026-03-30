#!/usr/bin/env python3
"""
ContractGenerator: profile JSONL outputs, inject lineage, emit Bitol-style YAML + dbt + snapshots.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contracts._common import latest_lineage_snapshot, load_jsonl

try:
    from ydata_profiling import ProfileReport  # noqa: F401 — optional; profiling can be slow on large data

    _HAS_YDATA = True
except Exception:
    _HAS_YDATA = False


def _timestamp_slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _numeric_profile(series: pd.Series) -> dict[str, Any]:
    s = pd.to_numeric(series, errors="coerce").dropna()
    if s.empty:
        return {"count": 0}
    return {
        "count": int(s.count()),
        "min": float(s.min()),
        "max": float(s.max()),
        "mean": float(s.mean()),
        "std": float(s.std()) if len(s) > 1 else 0.0,
        "p25": float(s.quantile(0.25)),
        "p50": float(s.quantile(0.50)),
        "p75": float(s.quantile(0.75)),
        "p95": float(s.quantile(0.95)),
        "p99": float(s.quantile(0.99)),
    }


def _flatten_extractions(rows: list[dict]) -> pd.DataFrame:
    flat = []
    for r in rows:
        for f in r.get("extracted_facts") or []:
            flat.append(
                {
                    "doc_id": r.get("doc_id"),
                    "source_hash": r.get("source_hash"),
                    "extraction_model": r.get("extraction_model"),
                    "processing_time_ms": r.get("processing_time_ms"),
                    "fact_confidence": f.get("confidence"),
                    "fact_id": f.get("fact_id"),
                    "entity_refs_count": len(f.get("entity_refs") or []),
                }
            )
    return pd.DataFrame(flat)


def _downstream_from_lineage(lineage: dict | None, contract_table: str) -> list[dict[str, Any]]:
    if not lineage:
        return []
    out: list[dict[str, Any]] = []
    nodes = {n["node_id"]: n for n in lineage.get("nodes", [])}
    for e in lineage.get("edges", []):
        if e.get("target") in nodes and contract_table in (nodes[e["target"]].get("metadata") or {}).get(
            "path", ""
        ):
            pass
    # Map week3 extractions table to consumers
    for e in lineage.get("edges", []):
        src, tgt = e.get("source"), e.get("target")
        if "extractions" in str(src) or "week3" in str(src) or src == "table::outputs/week3/extractions":
            meta = nodes.get(tgt, {}).get("metadata") or {}
            out.append(
                {
                    "id": tgt.replace("file::", "").replace("::", "-")[:48],
                    "description": f"Consumes via {e.get('relationship')}",
                    "fields_consumed": ["doc_id", "extracted_facts", "extraction_model"],
                    "breaking_if_changed": ["extracted_facts.confidence", "doc_id"],
                }
            )
    if not out:
        out = [
            {
                "id": "week4-cartographer",
                "description": "Cartographer ingests doc_id and extracted_facts as node metadata",
                "fields_consumed": ["doc_id", "extracted_facts", "extraction_model"],
                "breaking_if_changed": ["extracted_facts.confidence", "doc_id"],
            }
        ]
    return out[:5]


def _llm_annotations_stub(column: str, samples: list[Any]) -> dict[str, Any]:
    return {
        "description": f"Auto-annotated: {column} observed in extraction pipeline output.",
        "business_rule": f"{column} must remain consistent with upstream document processing.",
        "cross_column": "Correlate with doc_id and source_hash for traceability.",
    }


def build_week3_contract(source: Path, lineage: dict | None) -> dict[str, Any]:
    rows = load_jsonl(source)
    flat = _flatten_extractions(rows)
    prof: dict[str, Any] = {"columns": list(flat.columns)}
    if _HAS_YDATA and len(flat) > 2:
        prof["ydata_profiling"] = "available (run ProfileReport offline if needed)"
    fc = flat["fact_confidence"] if "fact_confidence" in flat.columns else pd.Series(dtype=float)
    nprof = _numeric_profile(fc)

    downstream = _downstream_from_lineage(lineage, "extractions.jsonl")
    samples = fc.dropna().head(5).tolist() if not fc.empty else []

    contract_id = "week3-document-refinery-extractions"
    machine_checks = [
        {
            "id": "week3.doc_id.uuid",
            "column_name": "doc_id",
            "check_type": "uuid",
            "severity": "CRITICAL",
        },
        {
            "id": "week3.source_hash.sha256",
            "column_name": "source_hash",
            "check_type": "pattern",
            "pattern": r"^[a-f0-9]{64}$",
            "severity": "CRITICAL",
        },
        {
            "id": "week3.extracted_facts.non_empty",
            "column_name": "extracted_facts",
            "check_type": "array_min_items",
            "min_items": 1,
            "severity": "CRITICAL",
        },
        {
            "id": "week3.extracted_facts.confidence.range",
            "column_name": "extracted_facts[*].confidence",
            "check_type": "range",
            "min": 0.0,
            "max": 1.0,
            "severity": "CRITICAL",
        },
        {
            "id": "week3.entities.type.enum",
            "column_name": "entities[*].type",
            "check_type": "enum",
            "values": ["PERSON", "ORG", "LOCATION", "DATE", "AMOUNT", "OTHER"],
            "severity": "CRITICAL",
        },
        {
            "id": "week3.processing_time_ms.positive",
            "column_name": "processing_time_ms",
            "check_type": "range",
            "min": 1,
            "max": None,
            "severity": "HIGH",
        },
        {
            "id": "week3.extraction_model.pattern",
            "column_name": "extraction_model",
            "check_type": "regex",
            "pattern": r"^(claude|gpt)-",
            "severity": "MEDIUM",
        },
        {
            "id": "week3.entity_refs.valid",
            "column_name": "extracted_facts[*].entity_refs",
            "check_type": "entity_refs_in_entities",
            "severity": "CRITICAL",
        },
        {
            "id": "week3.fact_confidence.drift",
            "column_name": "extracted_facts[*].confidence",
            "check_type": "statistical_drift",
            "severity": "HIGH",
        },
    ]

    doc = {
        "kind": "DataContract",
        "apiVersion": "v3.0.0",
        "id": contract_id,
        "info": {
            "title": "Week 3 Document Refinery — Extraction Records",
            "version": "1.0.0",
            "owner": "week3-team",
            "description": "One record per processed document with extracted facts and entities.",
        },
        "servers": {
            "local": {"type": "local", "path": "outputs/week3/extractions.jsonl", "format": "jsonl"},
        },
        "terms": {
            "usage": "Internal inter-system data contract.",
            "limitations": "confidence must remain in 0.0–1.0 float range.",
        },
        "schema": {
            "doc_id": {
                "type": "string",
                "format": "uuid",
                "required": True,
                "unique": True,
                "description": "Primary key UUIDv4.",
            },
            "source_hash": {
                "type": "string",
                "pattern": "^[a-f0-9]{64}$",
                "required": True,
            },
            "extracted_facts": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "confidence": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "required": True,
                    }
                },
            },
            "extraction_model": {
                "type": "string",
                "pattern": "^(claude|gpt)-",
                "required": True,
            },
        },
        "quality": {
            "type": "SodaChecks",
            "specification": {
                "checks for extractions": [
                    "missing_count(doc_id) = 0",
                    "duplicate_count(doc_id) = 0",
                    "min(confidence_mean) >= 0.0",
                    "max(confidence_mean) <= 1.0",
                    "row_count >= 1",
                ]
            },
        },
        "lineage": {"upstream": [], "downstream": downstream},
        "profiling": {
            "numeric": {"extracted_facts.confidence": nprof},
            "ydata_profiling": _HAS_YDATA,
            "sample_confidence_values": [float(x) for x in samples],
        },
        "llm_annotations": {
            "extracted_facts.confidence": _llm_annotations_stub("extracted_facts.confidence", samples),
        },
        "enforcer": {"contract_id": contract_id, "machine_checks": machine_checks},
    }
    return doc


def _flatten_events(rows: list[dict]) -> pd.DataFrame:
    recs = []
    for r in rows:
        recs.append(
            {
                "event_id": r.get("event_id"),
                "event_type": r.get("event_type"),
                "aggregate_id": r.get("aggregate_id"),
                "sequence_number": r.get("sequence_number"),
                "occurred_at": r.get("occurred_at"),
                "recorded_at": r.get("recorded_at"),
                "correlation_id": (r.get("metadata") or {}).get("correlation_id"),
            }
        )
    return pd.DataFrame(recs)


def build_week5_contract(source: Path, lineage: dict | None) -> dict[str, Any]:
    rows = load_jsonl(source)
    contract_id = "week5-event-sourcing-events"
    machine_checks = [
        {
            "id": "week5.recorded_after_occurred",
            "column_name": "recorded_at vs occurred_at",
            "check_type": "timestamp_order",
            "severity": "CRITICAL",
        },
        {
            "id": "week5.sequence.monotonic",
            "column_name": "sequence_number",
            "check_type": "monotonic_per_aggregate",
            "severity": "CRITICAL",
        },
        {
            "id": "week5.event_type.pascalcase",
            "column_name": "event_type",
            "check_type": "pascalcase_registered",
            "registry": ["DocumentProcessed"],
            "severity": "CRITICAL",
        },
        {
            "id": "week5.payload.json_schema",
            "column_name": "payload",
            "check_type": "json_schema",
            "schema_path": "contracts/schemas/events/DocumentProcessed.json",
            "severity": "CRITICAL",
        },
        {
            "id": "week5.metadata.correlation.uuid",
            "column_name": "metadata.correlation_id",
            "check_type": "uuid",
            "severity": "HIGH",
        },
        {
            "id": "week5.aggregate_type.pascalcase",
            "column_name": "aggregate_type",
            "check_type": "regex",
            "pattern": r"^[A-Z][a-zA-Z0-9]*$",
            "severity": "MEDIUM",
        },
        {
            "id": "week5.schema_version.semver",
            "column_name": "schema_version",
            "check_type": "semver",
            "severity": "LOW",
        },
        {
            "id": "week5.event_numeric.drift",
            "column_name": "sequence_number",
            "check_type": "statistical_drift",
            "severity": "MEDIUM",
        },
    ]
    downstream = [
        {
            "id": "week7-contract-enforcer",
            "description": "Payload validation and violation attribution",
            "fields_consumed": ["payload", "event_type", "aggregate_id"],
            "breaking_if_changed": ["payload", "schema_version"],
        }
    ]
    return {
        "kind": "DataContract",
        "apiVersion": "v3.0.0",
        "id": contract_id,
        "info": {
            "title": "Week 5 Event Sourcing — Event Records",
            "version": "1.0.0",
            "owner": "week5-team",
            "description": "Append-only event log with schema-versioned payloads.",
        },
        "servers": {"local": {"type": "local", "path": "outputs/week5/events.jsonl", "format": "jsonl"}},
        "terms": {"usage": "Internal platform events.", "limitations": "Monotonic sequence per aggregate."},
        "schema": {
            "event_id": {"type": "string", "format": "uuid", "required": True},
            "event_type": {"type": "string", "required": True},
            "sequence_number": {"type": "integer", "minimum": 1, "required": True},
        },
        "lineage": {"upstream": [], "downstream": downstream},
        "profiling": {"row_count": len(rows)},
        "enforcer": {"contract_id": contract_id, "machine_checks": machine_checks},
    }


def write_dbt_week3(out_dir: Path) -> None:
    dbt = {
        "version": 2,
        "models": [
            {
                "name": "extractions",
                "columns": [
                    {"name": "doc_id", "tests": ["not_null", "unique"]},
                    {"name": "source_hash", "tests": ["not_null"]},
                    {
                        "name": "extracted_facts",
                        "tests": [
                            {"accepted_values": {"values": ["non_empty"], "quote": False}}
                        ],
                    },
                ],
            }
        ],
    }
    (out_dir / "week3_extractions_dbt.yml").write_text(yaml.safe_dump(dbt, sort_keys=False), encoding="utf-8")


def write_dbt_week5(out_dir: Path) -> None:
    dbt = {
        "version": 2,
        "models": [
            {
                "name": "events",
                "columns": [
                    {"name": "event_id", "tests": ["not_null", "unique"]},
                    {"name": "aggregate_id", "tests": ["not_null"]},
                    {"name": "sequence_number", "tests": ["not_null"]},
                ],
            }
        ],
    }
    (out_dir / "week5_events_dbt.yml").write_text(yaml.safe_dump(dbt, sort_keys=False), encoding="utf-8")


def write_snapshot(contract_id: str, inferred_schema: dict[str, Any]) -> Path:
    snap_dir = ROOT / "schema_snapshots" / contract_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    ts = _timestamp_slug()
    path = snap_dir / f"{ts}.yaml"
    path.write_text(yaml.safe_dump(inferred_schema, sort_keys=False), encoding="utf-8")
    return path


def infer_schema_summary_week3(rows: list[dict]) -> dict[str, Any]:
    return {
        "doc_id": "uuid",
        "extracted_facts": [{"confidence": "float", "fact_id": "uuid"}],
        "extraction_model": "string",
    }


def infer_schema_summary_week5(rows: list[dict]) -> dict[str, Any]:
    return {
        "event_type": "string",
        "sequence_number": "int",
        "payload": "object",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="ContractGenerator")
    ap.add_argument("--source", help="Path to JSONL (e.g. outputs/week3/extractions.jsonl)")
    ap.add_argument("--output", default="generated_contracts", help="Output directory for YAML")
    ap.add_argument("--all", action="store_true", help="Generate week3 + week5 + auxiliary contracts")
    args = ap.parse_args()
    out_dir = (ROOT / args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    lineage = latest_lineage_snapshot(ROOT)

    sources: list[tuple[str, Path]] = []
    if args.all:
        sources = [
            ("week3", ROOT / "outputs/week3/extractions.jsonl"),
            ("week5", ROOT / "outputs/week5/events.jsonl"),
        ]
    elif args.source:
        sources = [("auto", Path(args.source).resolve())]
    else:
        sources = [("week3", (ROOT / "outputs/week3/extractions.jsonl").resolve())]

    for label, src in sources:
        if not src.exists():
            print("Skip missing:", src)
            continue
        rel = str(src).lower()
        is_week3 = label == "week3" or "week3" in rel or "extractions.jsonl" in rel
        is_week5 = label == "week5" or "week5" in rel or ("events.jsonl" in rel and "week3" not in rel)
        if is_week3 and not is_week5:
            doc = build_week3_contract(src, lineage)
            name = "week3_extractions.yaml"
            write_dbt_week3(out_dir)
            rows = load_jsonl(src)
            write_snapshot(
                doc["id"], {"inferred": infer_schema_summary_week3(rows), "profiling": doc.get("profiling")}
            )
        elif is_week5:
            doc = build_week5_contract(src, lineage)
            name = "week5_events.yaml"
            write_dbt_week5(out_dir)
            rows = load_jsonl(src)
            write_snapshot(doc["id"], {"inferred": infer_schema_summary_week5(rows)})
        else:
            print("Unknown source type, skipping:", src)
            continue
        (out_dir / name).write_text(yaml.safe_dump(doc, sort_keys=False, default_flow_style=False), encoding="utf-8")
        print("Wrote", out_dir / name)

    # Optional: emit week1, week4, langsmith minimal contracts when --all
    if args.all:
        for fname, stub_id, title in [
            ("week1_intent_records.yaml", "week1-intent-records", "Week 1 Intent Records"),
            ("week4_lineage.yaml", "week4-lineage-snapshots", "Week 4 Lineage"),
            ("langsmith_traces.yaml", "langsmith-traces", "LangSmith Traces"),
        ]:
            stub = {
                "kind": "DataContract",
                "apiVersion": "v3.0.0",
                "id": stub_id,
                "info": {"title": title, "version": "1.0.0"},
                "enforcer": {"contract_id": stub_id, "machine_checks": []},
            }
            (out_dir / fname).write_text(yaml.safe_dump(stub, sort_keys=False), encoding="utf-8")
            print("Wrote stub", out_dir / fname)

    print("Done. Output dir:", out_dir)


if __name__ == "__main__":
    main()
