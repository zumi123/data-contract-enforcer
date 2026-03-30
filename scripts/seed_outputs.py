#!/usr/bin/env python3
"""Generate synthetic JSONL outputs for Weeks 1–5 + traces (challenge fixtures)."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs"


def iso(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    base = datetime(2025, 1, 15, 14, 23, 0, tzinfo=timezone.utc)

    # Placeholder source files so Week 1 code_refs.file paths exist
    for i in range(3):
        p = ROOT / f"src/module_{i}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# module {i}\ndef func_{i}():\n    pass\n", encoding="utf-8")

    rubric_dir = ROOT / "contracts" / "rubrics"
    rubric_dir.mkdir(parents=True, exist_ok=True)
    rubric_hashes: list[str] = []
    for i in range(10):
        content = f"version: 1.2.0\nid: rubric-{i}\ncriteria:\n  quality:\n    weight: 1.0\n"
        p = rubric_dir / f"rubric_{i}.yaml"
        p.write_text(content, encoding="utf-8")
        rubric_hashes.append(hashlib.sha256(content.encode()).hexdigest())

    # Week 1
    w1 = []
    for i in range(10):
        fid = f"src/module_{i % 3}.py"
        w1.append(
            {
                "intent_id": str(uuid.uuid4()),
                "description": f"Intent {i}: implement feature {i}",
                "code_refs": [
                    {
                        "file": fid,
                        "line_start": 10 + i,
                        "line_end": 20 + i,
                        "symbol": f"func_{i}",
                        "confidence": round(0.5 + (i % 5) * 0.1, 2),
                    }
                ],
                "governance_tags": ["auth", "pii"] if i % 2 == 0 else ["billing"],
                "created_at": iso(base),
            }
        )
    (OUT / "week1" / "intent_records.jsonl").write_text(
        "\n".join(json.dumps(r) for r in w1) + "\n", encoding="utf-8"
    )

    # Week 2 verdicts — rubric_id matches on-disk rubric SHA-256
    w2 = []
    for i in range(10):
        w2.append(
            {
                "verdict_id": str(uuid.uuid4()),
                "target_ref": w1[i % len(w1)]["code_refs"][0]["file"],
                "rubric_id": rubric_hashes[i % len(rubric_hashes)],
                "rubric_version": "1.2.0",
                "scores": {
                    "quality": {
                        "score": 1 + (i % 5),
                        "evidence": [f"Evidence line {i}"],
                        "notes": "ok",
                    }
                },
                "overall_verdict": ["PASS", "FAIL", "WARN"][i % 3],
                "overall_score": 2.0 + (i % 4) * 0.5,
                "confidence": round(0.7 + i * 0.02, 2),
                "evaluated_at": iso(base),
            }
        )
    (OUT / "week2" / "verdicts.jsonl").write_text(
        "\n".join(json.dumps(r) for r in w2) + "\n", encoding="utf-8"
    )

    # Week 3 — 55 records; last 5 have bad confidence (0–100) for injected violation demos
    w3 = []
    eid0, eid1 = str(uuid.uuid4()), str(uuid.uuid4())
    entities_template = [
        {
            "entity_id": eid0,
            "name": "Acme Corp",
            "type": "ORG",
            "canonical_value": "ACME",
        },
        {
            "entity_id": eid1,
            "name": "Jane Doe",
            "type": "PERSON",
            "canonical_value": "J. Doe",
        },
    ]
    for i in range(55):
        conf = 0.85 if i < 50 else 51.3 + (i - 50) * 2.0
        facts = [
            {
                "fact_id": str(uuid.uuid4()),
                "text": f"Fact text sample {i} for embedding drift baseline.",
                "entity_refs": [eid0],
                "confidence": conf,
                "page_ref": 1 + (i % 10),
                "source_excerpt": f"verbatim excerpt {i}",
            }
        ]
        src = f"https://example.com/doc/{i}.pdf"
        w3.append(
            {
                "doc_id": str(uuid.uuid4()),
                "source_path": src,
                "source_hash": sha256_text(src),
                "extracted_facts": facts,
                "entities": [dict(entities_template[0]), dict(entities_template[1])],
                "extraction_model": "claude-3-5-sonnet-20241022",
                "processing_time_ms": 1000 + i * 10,
                "token_count": {"input": 4000 + i, "output": 800 + i},
                "extracted_at": iso(base),
            }
        )
    (OUT / "week3" / "extractions.jsonl").write_text(
        "\n".join(json.dumps(r) for r in w3) + "\n", encoding="utf-8"
    )

    # Week 4 lineage
    nodes = [
        {
            "node_id": "file::src/week3/extractor.py",
            "type": "FILE",
            "label": "extractor.py",
            "metadata": {
                "path": "src/week3/extractor.py",
                "language": "python",
                "purpose": "Extracts facts and confidence from documents.",
                "last_modified": "2025-01-14T09:00:00Z",
            },
        },
        {
            "node_id": "file::src/week4/cartographer.py",
            "type": "FILE",
            "label": "cartographer.py",
            "metadata": {
                "path": "src/week4/cartographer.py",
                "language": "python",
                "purpose": "Builds lineage graph from doc metadata.",
                "last_modified": "2025-01-14T09:00:00Z",
            },
        },
        {
            "node_id": "table::outputs/week3/extractions",
            "type": "TABLE",
            "label": "extractions",
            "metadata": {
                "path": "outputs/week3/extractions.jsonl",
                "language": "jsonl",
                "purpose": "Document extraction records.",
                "last_modified": "2025-01-15T10:00:00Z",
            },
        },
        {
            "node_id": "table::extracted_facts.confidence",
            "type": "MODEL",
            "label": "confidence",
            "metadata": {
                "path": "extracted_facts.confidence",
                "language": "float",
                "purpose": "Per-fact confidence score 0.0-1.0.",
                "last_modified": "2025-01-15T10:00:00Z",
            },
        },
    ]
    edges = [
        {
            "source": "file::src/week3/extractor.py",
            "target": "table::outputs/week3/extractions",
            "relationship": "PRODUCES",
            "confidence": 0.99,
        },
        {
            "source": "table::outputs/week3/extractions",
            "target": "file::src/week4/cartographer.py",
            "relationship": "CONSUMES",
            "confidence": 0.95,
        },
        {
            "source": "file::src/week3/extractor.py",
            "target": "table::extracted_facts.confidence",
            "relationship": "PRODUCES",
            "confidence": 0.98,
        },
    ]
    snap = {
        "snapshot_id": str(uuid.uuid4()),
        "codebase_root": str(ROOT),
        "git_commit": "a" * 40,
        "nodes": nodes,
        "edges": edges,
        "captured_at": iso(base),
    }
    (OUT / "week4" / "lineage_snapshots.jsonl").write_text(
        json.dumps(snap) + "\n", encoding="utf-8"
    )

    # Week 5 — 55 events
    w5 = []
    agg_ids = [str(uuid.uuid4()) for _ in range(5)]
    seq_by_agg = {a: 0 for a in agg_ids}
    for i in range(55):
        agg = agg_ids[i % 5]
        seq_by_agg[agg] += 1
        seq = seq_by_agg[agg]
        t0 = base.timestamp() + i
        occurred = datetime.fromtimestamp(t0, tz=timezone.utc)
        recorded = datetime.fromtimestamp(t0 + 1, tz=timezone.utc)
        w5.append(
            {
                "event_id": str(uuid.uuid4()),
                "event_type": "DocumentProcessed",
                "aggregate_id": agg,
                "aggregate_type": "Document",
                "sequence_number": seq,
                "payload": {"doc_id": str(uuid.uuid4()), "status": "done"},
                "metadata": {
                    "causation_id": str(uuid.uuid4()) if i % 2 == 0 else None,
                    "correlation_id": str(uuid.uuid4()),
                    "user_id": f"user-{i % 10}",
                    "source_service": "week3-document-refinery",
                },
                "schema_version": "1.0",
                "occurred_at": iso(occurred),
                "recorded_at": iso(recorded),
            }
        )
    (OUT / "week5" / "events.jsonl").write_text(
        "\n".join(json.dumps(r) for r in w5) + "\n", encoding="utf-8"
    )

    traces = []
    for i in range(15):
        st = base.timestamp() + i * 2
        et = st + 1.5
        pt, ct = 4200 + i, 890 + i
        traces.append(
            {
                "id": str(uuid.uuid4()),
                "name": f"chain-{i}",
                "run_type": ["llm", "chain", "tool", "retriever", "embedding"][i % 5],
                "inputs": {"q": f"query {i}"},
                "outputs": {"a": f"answer {i}"},
                "error": None,
                "start_time": iso(datetime.fromtimestamp(st, tz=timezone.utc)),
                "end_time": iso(datetime.fromtimestamp(et, tz=timezone.utc)),
                "total_tokens": pt + ct,
                "prompt_tokens": pt,
                "completion_tokens": ct,
                "total_cost": 0.01 + i * 0.001,
                "tags": ["week3", "extraction"],
                "parent_run_id": None,
                "session_id": str(uuid.uuid4()),
            }
        )
    (OUT / "traces" / "runs.jsonl").write_text(
        "\n".join(json.dumps(r) for r in traces) + "\n", encoding="utf-8"
    )

    # Stub producer file for blame attribution
    ext = ROOT / "src" / "week3" / "extractor.py"
    ext.parent.mkdir(parents=True, exist_ok=True)
    ext.write_text(
        '"""Document extraction — outputs confidence in 0.0–1.0."""\n'
        "def extract_confidence(raw: float) -> float:\n"
        "    return min(1.0, max(0.0, raw))\n",
        encoding="utf-8",
    )
    cart = ROOT / "src" / "week4" / "cartographer.py"
    cart.parent.mkdir(parents=True, exist_ok=True)
    cart.write_text(
        '"""Consumes extraction JSONL and maps doc_id to lineage nodes."""\n'
        "def ingest_extractions(path: str) -> None:\n"
        "    pass\n",
        encoding="utf-8",
    )

    print("Written outputs to", OUT)


if __name__ == "__main__":
    main()
