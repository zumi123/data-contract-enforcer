#!/usr/bin/env python3
"""
ValidationRunner: execute `enforcer.machine_checks` from contract YAML against JSONL.

Each result's `check_id` maps 1:1 to a contract clause (same id in generated YAML). Checks include
structural rules (uuid, regex, json_schema), cross-field rules (entity_refs, timestamp order,
monotonic sequences), and statistical drift vs `schema_snapshots/baselines.json`. Missing columns
or unknown check types yield ERROR with a message, not a crash.
"""
from __future__ import annotations

import argparse
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT))
from contracts._common import load_jsonl, sha256_file

try:
    import jsonschema
except ImportError:
    jsonschema = None


BASELINES_PATH = ROOT / "schema_snapshots" / "baselines.json"


def _uuid_ok(s: str) -> bool:
    try:
        uuid.UUID(str(s))
        return True
    except Exception:
        return False


def _parse_iso(s: str) -> datetime | None:
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def load_baselines() -> dict[str, Any]:
    if not BASELINES_PATH.exists():
        return {}
    return json.loads(BASELINES_PATH.read_text(encoding="utf-8"))


def save_baselines(data: dict[str, Any]) -> None:
    BASELINES_PATH.parent.mkdir(parents=True, exist_ok=True)
    BASELINES_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def run_checks(
    contract: dict[str, Any], rows: list[dict[str, Any]], data_path: Path, mode: str = "AUDIT"
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    enforcer = contract.get("enforcer") or {}
    checks = enforcer.get("machine_checks") or []
    contract_id = enforcer.get("contract_id") or contract.get("id", "unknown")
    results: list[dict[str, Any]] = []
    baselines = load_baselines()

    for chk in checks:
        cid = chk.get("id", "unknown")
        ctype = chk.get("check_type")
        col = chk.get("column_name", "")
        sev = chk.get("severity", "MEDIUM")

        try:
            if ctype == "uuid":
                r = _check_uuid(rows, chk, col)
            elif ctype == "pattern":
                r = _check_pattern(rows, chk, col)
            elif ctype == "range":
                r = _check_range(rows, chk, col)
            elif ctype == "array_min_items":
                r = _check_array_min(rows, chk)
            elif ctype == "enum":
                r = _check_enum_entities(rows, chk)
            elif ctype == "regex":
                r = _check_regex_field(rows, chk)
            elif ctype == "entity_refs_in_entities":
                r = _check_entity_refs(rows)
            elif ctype == "statistical_drift":
                r = _check_statistical_drift(rows, chk, contract_id, baselines)
            elif ctype == "timestamp_order":
                r = _check_ts_order(rows)
            elif ctype == "monotonic_per_aggregate":
                r = _check_monotonic(rows)
            elif ctype == "json_schema":
                r = _check_json_schema(rows, chk)
            elif ctype == "pascalcase_registered":
                r = _check_pascal_registered(rows, chk)
            elif ctype == "semver":
                r = _check_semver(rows)
            elif ctype == "token_count_valid":
                r = _check_token_count(rows, chk)
            else:
                r = {
                    "check_id": cid,
                    "column_name": col,
                    "check_type": str(ctype),
                    "status": "ERROR",
                    "actual_value": None,
                    "expected": "known check_type",
                    "severity": "LOW",
                    "records_failing": 0,
                    "sample_failing": [],
                    "message": f"Unknown check_type: {ctype}",
                }
        except Exception as ex:
            r = {
                "check_id": cid,
                "column_name": col,
                "check_type": str(ctype),
                "status": "ERROR",
                "actual_value": None,
                "expected": "successful execution",
                "severity": "LOW",
                "records_failing": 0,
                "sample_failing": [],
                "message": str(ex),
            }
        if isinstance(r, dict) and "contract_clause_ref" not in r:
            r["contract_clause_ref"] = cid
        results.append(r)

    save_baselines(baselines)

    for r in results:
        if mode == "AUDIT" and r.get("status") == "FAIL":
            r["mode_note"] = "AUDIT: failure logged; pipeline not blocked by runner exit policy"

    return results, baselines


def exit_code_for_mode(mode: str, results: list[dict[str, Any]]) -> int:
    """AUDIT: always 0. WARN: non-zero if any CRITICAL FAIL. ENFORCE: non-zero if CRITICAL or HIGH FAIL."""
    fails = [r for r in results if r.get("status") == "FAIL"]
    if mode == "AUDIT":
        return 0
    if mode == "WARN":
        return 2 if any(r.get("severity") == "CRITICAL" for r in fails) else 0
    if mode == "ENFORCE":
        return 3 if any(r.get("severity") in ("CRITICAL", "HIGH") for r in fails) else 0
    return 0


def _check_uuid(rows: list[dict], chk: dict, col: str) -> dict[str, Any]:
    fail_ids: list[str] = []
    chk_id = chk.get("id", "")
    if "fact_id" in col or "fact_id" in chk_id:
        for r in rows:
            for f in r.get("extracted_facts") or []:
                v = f.get("fact_id")
                if not _uuid_ok(str(v)):
                    fail_ids.append(str(f.get("fact_id") or "fact"))
        return _result_from_failures(chk, col, "uuid", fail_ids, "valid UUID v4")
    for r in rows:
        if col == "metadata.correlation_id":
            v = (r.get("metadata") or {}).get("correlation_id")
        elif "doc_id" in col and "fact" not in col:
            v = r.get("doc_id")
        else:
            v = r.get("doc_id") or r.get("event_id")
        if not _uuid_ok(str(v)):
            rid = str(r.get("event_id") or r.get("doc_id") or "row")
            fail_ids.append(rid)
    return _result_from_failures(chk, col, "uuid", fail_ids, "valid UUID v4")


def _check_token_count(rows: list[dict], chk: dict) -> dict[str, Any]:
    """token_count.input and token_count.output must be present and positive (pipeline cost integrity)."""
    fail_ids: list[str] = []
    for r in rows:
        tc = r.get("token_count") or {}
        try:
            inp = int(tc.get("input", 0))
            out = int(tc.get("output", 0))
        except (TypeError, ValueError):
            inp, out = 0, 0
        if inp < 1 or out < 1:
            fail_ids.append(str(r.get("doc_id", "")))
    return _result_from_failures(
        chk,
        "token_count.input|output",
        "token_count_valid",
        fail_ids,
        "input>=1 and output>=1",
    )


def _check_pattern(rows: list[dict], chk: dict, col: str) -> dict[str, Any]:
    pat = re.compile(chk.get("pattern", "^$"))
    fail_ids = []
    for r in rows:
        v = r.get("source_hash")
        if v is None or not pat.match(str(v)):
            fail_ids.append(str(r.get("doc_id", "")))
    return _result_from_failures(chk, col, "pattern", fail_ids, chk.get("pattern"))


def _check_range(rows: list[dict], chk: dict, col: str) -> dict[str, Any]:
    mn, mx = chk.get("min"), chk.get("max")
    fail_ids: list[str] = []
    bad_vals: list[float] = []
    cid = chk.get("id", "")

    if "processing_time_ms" in cid or col == "processing_time_ms":
        for r in rows:
            v = r.get("processing_time_ms")
            try:
                fv = float(v) if v is not None else None
            except Exception:
                fv = None
            if fv is None:
                fail_ids.append(str(r.get("doc_id", "")))
                continue
            if mn is not None and fv < float(mn):
                fail_ids.append(str(r.get("doc_id", "")))
            if mx is not None and fv > float(mx):
                fail_ids.append(str(r.get("doc_id", "")))
        return _result_from_failures(chk, col, "range", fail_ids, f"min>={mn}, max<={mx}")

    for r in rows:
        for f in r.get("extracted_facts") or []:
            v = f.get("confidence")
            if v is None:
                continue
            try:
                fv = float(v)
            except Exception:
                fail_ids.append(str(f.get("fact_id", "")))
                continue
            if mn is not None and fv < float(mn):
                fail_ids.append(str(f.get("fact_id", "")))
                bad_vals.append(fv)
            elif mx is not None and fv > float(mx):
                fail_ids.append(str(f.get("fact_id", "")))
                bad_vals.append(fv)
    msg = None
    if bad_vals:
        msg = (
            "confidence is in 0–100 range, not 0.0–1.0. Breaking change detected."
            if max(bad_vals) > 1.0
            else None
        )
    return _result_from_failures(
        chk,
        col,
        "range",
        fail_ids,
        f"min>={mn}, max<={mx}",
        extra_message=msg,
    )


def _check_array_min(rows: list[dict], chk: dict) -> dict[str, Any]:
    min_items = int(chk.get("min_items", 1))
    fail_ids = []
    for r in rows:
        ef = r.get("extracted_facts") or []
        if len(ef) < min_items:
            fail_ids.append(str(r.get("doc_id", "")))
    return _result_from_failures(
        chk, "extracted_facts", "array_min_items", fail_ids, f"len>={min_items}"
    )


def _check_enum_entities(rows: list[dict], chk: dict) -> dict[str, Any]:
    allowed = set(chk.get("values") or [])
    fail_ids = []
    for r in rows:
        for e in r.get("entities") or []:
            if str(e.get("type")) not in allowed:
                fail_ids.append(str(e.get("entity_id", "")))
    return _result_from_failures(chk, chk["column_name"], "enum", fail_ids, str(allowed))


def _check_regex_field(rows: list[dict], chk: dict) -> dict[str, Any]:
    pat = re.compile(chk.get("pattern", ".*"))
    field = chk.get("column_name", "extraction_model")
    key = field.split(".")[-1]
    fail_ids = []
    for r in rows:
        v = r.get(key)
        if v is None or not pat.match(str(v)):
            fail_ids.append(str(r.get("doc_id") or r.get("event_id", "")))
    return _result_from_failures(chk, field, "regex", fail_ids, chk.get("pattern"))


def _check_entity_refs(rows: list[dict]) -> dict[str, Any]:
    chk = {"id": "week3.entity_refs.valid", "severity": "CRITICAL"}
    fail_ids = []
    for r in rows:
        ent = {e["entity_id"] for e in (r.get("entities") or []) if e.get("entity_id")}
        for f in r.get("extracted_facts") or []:
            for ref in f.get("entity_refs") or []:
                if ref not in ent:
                    fail_ids.append(str(f.get("fact_id", "")))
    return _result_from_failures(
        chk,
        "extracted_facts[*].entity_refs",
        "entity_refs_in_entities",
        fail_ids,
        "refs in entities[]",
    )


def _check_statistical_drift(
    rows: list[dict], chk: dict, contract_id: str, baselines: dict[str, Any]
) -> dict[str, Any]:
    """Independent from range checks: compares current mean to stored mean/std (WARN >2σ, FAIL >3σ)."""
    vals: list[float] = []
    if str(chk.get("id", "")).startswith("week5"):
        for r in rows:
            v = r.get("sequence_number")
            if v is not None:
                try:
                    vals.append(float(v))
                except Exception:
                    pass
    else:
        for r in rows:
            for f in r.get("extracted_facts") or []:
                v = f.get("confidence")
                if v is not None:
                    try:
                        vals.append(float(v))
                    except Exception:
                        pass
    if not vals:
        return {
            "check_id": chk["id"],
            "column_name": chk["column_name"],
            "check_type": "statistical_drift",
            "status": "WARN",
            "actual_value": "no numeric samples",
            "expected": "baseline mean/std",
            "severity": "LOW",
            "records_failing": 0,
            "sample_failing": [],
            "message": "No numeric values to profile for drift.",
        }
    import statistics

    mean = statistics.mean(vals)
    std = statistics.stdev(vals) if len(vals) > 1 else 0.0
    key = f"{contract_id}:{chk['id']}"
    b = baselines.get(key)
    if not b:
        baselines[key] = {"mean": mean, "std": max(std, 1e-9), "n": len(vals)}
        return {
            "check_id": chk["id"],
            "column_name": chk["column_name"],
            "check_type": "statistical_drift",
            "status": "PASS",
            "actual_value": f"mean={mean:.4f} (baseline established)",
            "expected": "baseline",
            "severity": "LOW",
            "records_failing": 0,
            "sample_failing": [],
            "message": "Established statistical baseline for drift detection.",
        }
    bm, bs = float(b["mean"]), max(float(b["std"]), 1e-9)
    dev = abs(mean - bm) / bs if bs else 0.0
    status = "FAIL" if dev > 3 else ("WARN" if dev > 2 else "PASS")
    sev = "HIGH" if status == "WARN" else ("CRITICAL" if status == "FAIL" else "LOW")
    return {
        "check_id": chk["id"],
        "column_name": chk["column_name"],
        "check_type": "statistical_drift",
        "status": status,
        "actual_value": f"mean={mean:.4f}, dev={dev:.2f} stddev",
        "expected": f"within 2-3 stddev of baseline mean={bm:.4f}",
        "severity": sev,
        "records_failing": 0,
        "sample_failing": [],
        "message": "Mean drift vs baseline." if status != "PASS" else "Stable vs baseline.",
    }


def _check_ts_order(rows: list[dict]) -> dict[str, Any]:
    fail_ids = []
    for r in rows:
        o, rec = r.get("occurred_at"), r.get("recorded_at")
        to, tr = _parse_iso(str(o or "")), _parse_iso(str(rec or ""))
        if to and tr and tr < to:
            fail_ids.append(str(r.get("event_id", "")))
    return _result_from_failures(
        {"id": "week5.recorded_after_occurred", "severity": "CRITICAL"},
        "recorded_at vs occurred_at",
        "timestamp_order",
        fail_ids,
        "recorded_at >= occurred_at",
    )


def _check_monotonic(rows: list[dict]) -> dict[str, Any]:
    by_agg: dict[str, list[tuple]] = {}
    for r in rows:
        aid = str(r.get("aggregate_id", ""))
        by_agg.setdefault(aid, []).append((int(r.get("sequence_number", 0)), str(r.get("event_id", ""))))
    fail_ids = []
    for _aid, seqs in by_agg.items():
        seqs.sort(key=lambda x: x[0])
        for expected, (s, eid) in enumerate(seqs, start=1):
            if s != expected:
                fail_ids.append(eid)
    return _result_from_failures(
        {"id": "week5.sequence.monotonic", "severity": "CRITICAL"},
        "sequence_number",
        "monotonic_per_aggregate",
        fail_ids,
        "1..n without gaps per aggregate",
    )


def _check_json_schema(rows: list[dict], chk: dict) -> dict[str, Any]:
    if not jsonschema:
        return {
            "check_id": chk["id"],
            "column_name": "payload",
            "check_type": "json_schema",
            "status": "ERROR",
            "actual_value": None,
            "expected": "jsonschema package",
            "severity": "LOW",
            "records_failing": 0,
            "sample_failing": [],
            "message": "jsonschema not installed",
        }
    sp = ROOT / chk.get("schema_path", "")
    schema = json.loads(sp.read_text(encoding="utf-8"))
    fail_ids = []
    for r in rows:
        try:
            jsonschema.validate(instance=r.get("payload"), schema=schema)
        except Exception:
            fail_ids.append(str(r.get("event_id", "")))
    return _result_from_failures(chk, "payload", "json_schema", fail_ids, "DocumentProcessed schema")


def _check_pascal_registered(rows: list[dict], chk: dict) -> dict[str, Any]:
    reg = set(chk.get("registry") or [])
    fail_ids = []
    for r in rows:
        et = str(r.get("event_type", ""))
        if et not in reg or not (et and et[0].isupper()):
            fail_ids.append(str(r.get("event_id", "")))
    return _result_from_failures(chk, "event_type", "pascalcase_registered", fail_ids, str(reg))


def _check_semver(rows: list[dict]) -> dict[str, Any]:
    fail_ids = []
    for r in rows:
        v = str(r.get("schema_version", ""))
        if not re.match(r"^\d+\.\d+(\.\d+)?$", v):
            fail_ids.append(str(r.get("event_id", "")))
    return _result_from_failures(
        {"id": "week5.schema_version.semver", "severity": "LOW"},
        "schema_version",
        "semver",
        fail_ids,
        "semver pattern",
    )


def _result_from_failures(
    chk: dict,
    col: str,
    ctype: str,
    fail_ids: list[str],
    expected: str,
    extra_message: str | None = None,
) -> dict[str, Any]:
    n = len(fail_ids)
    status = "PASS" if n == 0 else "FAIL"
    return {
        "check_id": chk.get("id", ""),
        "column_name": col,
        "check_type": ctype,
        "status": status,
        "actual_value": f"failing={n}" if n else "ok",
        "expected": expected,
        "severity": chk.get("severity", "MEDIUM") if status == "FAIL" else "LOW",
        "records_failing": n,
        "sample_failing": fail_ids[:5],
        "message": extra_message or ("" if status == "PASS" else f"{n} records failed {ctype}"),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="ValidationRunner")
    ap.add_argument("--contract", required=True, help="Contract YAML path")
    ap.add_argument("--data", required=True, help="JSONL data path")
    ap.add_argument("--output", help="Report JSON path (default: stdout)")
    ap.add_argument(
        "--mode",
        choices=("AUDIT", "WARN", "ENFORCE"),
        default="AUDIT",
        help="AUDIT=log only; WARN=exit non-zero on CRITICAL FAIL; ENFORCE=exit on CRITICAL or HIGH FAIL",
    )
    args = ap.parse_args()

    cpath = Path(args.contract).resolve()
    dpath = Path(args.data).resolve()
    contract = yaml.safe_load(cpath.read_text(encoding="utf-8"))
    rows = load_jsonl(dpath)

    results, _ = run_checks(contract, rows, dpath, mode=args.mode)

    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    warned = sum(1 for r in results if r["status"] == "WARN")
    errored = sum(1 for r in results if r["status"] == "ERROR")

    report = {
        "report_id": str(uuid.uuid4()),
        "contract_id": (contract.get("enforcer") or {}).get("contract_id") or contract.get("id", ""),
        "snapshot_id": sha256_file(dpath),
        "run_timestamp": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "mode": args.mode,
        "total_checks": len(results),
        "passed": passed,
        "failed": failed,
        "warned": warned,
        "errored": errored,
        "results": results,
        "exit_policy_code": exit_code_for_mode(args.mode, results),
    }

    out = json.dumps(report, indent=2)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(out, encoding="utf-8")
        print("Wrote", args.output)
    else:
        print(out)

    import sys

    sys.exit(exit_code_for_mode(args.mode, results))


if __name__ == "__main__":
    main()
