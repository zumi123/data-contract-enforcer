"""Load contract_registry.yaml for blast radius, report actions, and schema analyzer."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "contracts" / "contract_registry.yaml"


def load_registry() -> dict[str, Any]:
    if not REGISTRY_PATH.exists():
        return {"interfaces": []}
    return yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8")) or {"interfaces": []}


def find_by_check_id(check_id: str) -> dict[str, Any] | None:
    for iface in load_registry().get("interfaces", []):
        if check_id in (iface.get("runner_check_ids") or []):
            return iface
    return None


def find_by_producer_contract(contract_id: str) -> list[dict[str, Any]]:
    return [
        i
        for i in load_registry().get("interfaces", [])
        if i.get("contract_id") == contract_id
    ]


def all_interfaces() -> list[dict[str, Any]]:
    return list(load_registry().get("interfaces", []))
