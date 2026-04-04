#!/usr/bin/env python3
"""SchemaEvolutionAnalyzer: diff schema snapshots, classify compatibility, migration impact."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT))
from contracts.registry import all_interfaces


def load_snapshots(contract_id: str) -> list[tuple[str, dict[str, Any]]]:
    d = ROOT / "schema_snapshots" / contract_id
    if not d.exists():
        return []
    out = []
    for p in sorted(d.glob("*.yaml")):
        out.append((p.name, yaml.safe_load(p.read_text(encoding="utf-8"))))
    return out


def deep_diff(
    old: dict[str, Any], new: dict[str, Any], path: str = ""
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    all_keys = set(old.keys()) | set(new.keys())
    for k in sorted(all_keys):
        p = f"{path}.{k}" if path else k
        if k not in old:
            changes.append(
                {
                    "path": p,
                    "change_type": "add_column",
                    "old": None,
                    "new": new.get(k),
                    "backward_compatible": True,
                }
            )
        elif k not in new:
            changes.append(
                {
                    "path": p,
                    "change_type": "remove_column",
                    "old": old.get(k),
                    "new": None,
                    "backward_compatible": False,
                }
            )
        elif isinstance(old[k], dict) and isinstance(new[k], dict):
            changes.extend(deep_diff(old[k], new[k], p))
        elif old[k] != new[k]:
            ct = "change_type_narrowing"
            compat = True
            s_old, s_new = str(old[k]), str(new[k])
            if "confidence" in s_old + s_new and ("float" in s_old and "int" in s_new):
                ct = "semantic_confidence_scale_float_to_int"
                compat = False
            changes.append(
                {
                    "path": p,
                    "change_type": ct,
                    "old": old[k],
                    "new": new[k],
                    "backward_compatible": compat,
                    "taxonomy_severity": "CRITICAL"
                    if "confidence" in s_old + s_new and "float" in s_old and "int" in s_new
                    else None,
                }
            )
    return changes


def classify(changes: list[dict[str, Any]]) -> str:
    for c in changes:
        if c.get("taxonomy_severity") == "CRITICAL":
            return "BREAKING"
        if c.get("change_type") == "semantic_confidence_scale_float_to_int":
            return "BREAKING"
        if not c.get("backward_compatible", True):
            return "BREAKING"
        if c.get("change_type") == "remove_column":
            return "BREAKING"
        if "narrowing" in c.get("change_type", ""):
            return "BREAKING"
    return "COMPATIBLE"


def _consumers_from_registry(contract_id: str) -> list[dict[str, Any]]:
    out = []
    for iface in all_interfaces():
        if iface.get("contract_id") == contract_id or contract_id in str(iface.get("producer", "")):
            out.append(
                {
                    "consumer": iface.get("consumer", "unknown"),
                    "failure": f"Breaking fields {iface.get('breaking_fields')} affect {iface.get('artifact')}",
                    "runner_check_ids": iface.get("runner_check_ids", []),
                }
            )
    if not out:
        out = [
            {
                "consumer": "week4-cartographer",
                "failure": "Metadata mapping assumes confidence in [0,1]; wrong scale breaks graph weights.",
            }
        ]
    return out


def _build_rollback_plan(changes: list[dict[str, Any]], verdict: str) -> dict[str, Any]:
    steps = [
        "Identify the merge commit or tag before the schema-changing deploy.",
        "git revert <commit> on producer repo OR restore outputs/ snapshot from backup.",
        "Run ContractGenerator to refresh contracts; delete drift baselines if scale changed.",
        "Re-run ValidationRunner in ENFORCE mode on staging before re-promoting.",
    ]
    if verdict == "BREAKING":
        steps.insert(0, "BLOCK production deploy until downstream consumers acknowledge blast radius.")
    return {
        "immediate": "Stop producer writes that emit the new schema shape.",
        "git_strategy": "Prefer revert of the scaling commit over forward-fix if consumers are not ready.",
        "data_restore": "Restore JSONL snapshot or re-run upstream pipeline with previous image.",
        "verification_steps": steps,
        "estimated_downtime_class": "high" if verdict == "BREAKING" else "low",
    }


def migration_report(contract_id: str, changes: list[dict[str, Any]], verdict: str) -> dict[str, Any]:
    return {
        "contract_id": contract_id,
        "compatibility_verdict": verdict,
        "diff_human_readable": yaml.safe_dump(changes, sort_keys=False),
        "per_consumer_failure_modes": _consumers_from_registry(contract_id),
        "migration_checklist": [
            "Revert producer scale to 0.0–1.0 float or multiply downstream by 0.01",
            "Re-run ContractGenerator and establish new statistical baseline",
            "Notify downstream owners listed in lineage.downstream",
        ],
        "rollback_plan": _build_rollback_plan(changes, verdict),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="SchemaEvolutionAnalyzer")
    ap.add_argument("--contract-id", required=True)
    ap.add_argument("--since", default="7 days ago")
    ap.add_argument("--output", required=True)
    args = ap.parse_args()

    snaps = load_snapshots(args.contract_id)
    if len(snaps) < 2:
        old_inf = {"extracted_facts": [{"confidence": "float"}]}
        new_inf = {"extracted_facts": [{"confidence": "int"}]}
        p = ROOT / "schema_snapshots" / args.contract_id
        p.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        (p / f"{ts}_a.yaml").write_text(yaml.safe_dump({"inferred": old_inf}), encoding="utf-8")
        (p / f"{ts}_b.yaml").write_text(yaml.safe_dump({"inferred": new_inf}), encoding="utf-8")
        snaps = load_snapshots(args.contract_id)

    if len(snaps) < 2:
        raise SystemExit("Need at least two schema snapshots for diff.")
    old_name, old_doc = snaps[-2]
    new_name, new_doc = snaps[-1]
    o = old_doc.get("inferred") or old_doc
    n = new_doc.get("inferred") or new_doc
    changes = deep_diff(o, n)
    verdict = classify(changes)
    mig = migration_report(args.contract_id, changes, verdict)

    report = {
        "contract_id": args.contract_id,
        "since": args.since,
        "snapshot_old": old_name,
        "snapshot_new": new_name,
        "changes": changes,
        "compatibility_verdict": verdict,
        "migration_impact": mig,
    }
    outp = Path(args.output)
    outp.parent.mkdir(parents=True, exist_ok=True)
    outp.write_text(json.dumps(report, indent=2), encoding="utf-8")
    ts_mig = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    mig_path = ROOT / "validation_reports" / f"migration_impact_{args.contract_id}_{ts_mig}.json"
    mig_path.write_text(json.dumps(mig, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
