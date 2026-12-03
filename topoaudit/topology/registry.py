"""
topology/registry.py
Extensible Rule Registry for TopoAudit.
Adding a new topology rule in the future only requires decorating a BaseTopologyRule subclass.
"""

import json
from typing import Dict, List, Optional, Type

from ..core.models import TopologyRule
from .base_rule import BaseTopologyRule, RuleMetadata


class RuleRegistry:
    """Central registry mapping rule codes (and legacy aliases) to rule implementations."""

    _rules: Dict[str, BaseTopologyRule] = {}
    _aliases: Dict[str, str] = {}

    @classmethod
    def register(cls, rule_cls: Type[BaseTopologyRule]) -> Type[BaseTopologyRule]:
        instance = rule_cls()
        code = instance.meta.code
        cls._rules[code] = instance
        cls._aliases[code] = code
        for alias in instance.meta.aliases:
            cls._aliases[alias] = code
        return rule_cls

    @classmethod
    def get(cls, rule_code: str) -> Optional[BaseTopologyRule]:
        canonical = cls._aliases.get(rule_code)
        if canonical is None:
            return None
        return cls._rules.get(canonical)

    @classmethod
    def canonical_code(cls, rule_code: str) -> str:
        return cls._aliases.get(rule_code, rule_code)

    @classmethod
    def all_metadata(cls) -> List[RuleMetadata]:
        return [r.meta for r in cls._rules.values()]

    @classmethod
    def generate_default_rules(
        cls,
        layers_info: List[Dict],
        default_tolerance: float = 0.001,
    ) -> List[TopologyRule]:
        """Auto-generate intra-layer rules from layer geometry categories."""
        rules: List[TopologyRule] = []
        idx = 1
        auto_metas = [r.meta for r in cls._rules.values() if r.meta.auto_generate]

        for row in layers_info:
            layer_name = row.get("layer_name")
            cat = str(row.get("geom_category", "UNKNOWN")).upper()
            geom_type = str(row.get("geom_type", "Unknown"))
            if not layer_name or cat == "TABLE":
                continue

            for meta in auto_metas:
                if cat in meta.target_categories:
                    tol = 0.0 if meta.default_tolerance == 0.0 else default_tolerance
                    rules.append(
                        TopologyRule(
                            rule_id=f"R_{idx:03d}",
                            rule_type=meta.code,
                            target_layer=layer_name,
                            target_geom_type=geom_type,
                            tolerance=tol,
                            severity=meta.default_severity,
                            enabled=True,
                        )
                    )
                    idx += 1
        return rules


def save_rules_to_json(
    rules: List[TopologyRule],
    filepath: str,
    profile_name: str = "TopoAudit Rule Profile",
) -> None:
    payload = {
        "profile_name": profile_name,
        "total_rules": len(rules),
        "rules": [r.to_dict() for r in rules],
    }
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def load_rules_from_json(filepath: str) -> List[TopologyRule]:
    with open(filepath, "r", encoding="utf-8") as f:
        payload = json.load(f)
    return [TopologyRule.from_dict(item) for item in payload.get("rules", [])]
