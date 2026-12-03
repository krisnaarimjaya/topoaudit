"""
topology/runner.py
Orchestrates execution of TopologyRules across one or more multi-format DataSourceItems.
"""

from typing import Callable, Dict, List, Optional, Tuple

from ..core.data_source import DataSourceItem, open_vector_layer
from ..core.models import TopologyError, TopologyRule
from .registry import RuleRegistry


def run_topology_validation(
    sources: List[DataSourceItem],
    rules: List[TopologyRule],
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_error: Optional[Callable[[TopologyError], None]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[List[TopologyError], Dict[str, int]]:
    """
    Execute all enabled rules across all given DataSourceItems.
    Returns (all_errors, stats).
    """
    is_cancelled = cancel_check or (lambda: False)
    enabled_rules = [r for r in rules if r.enabled]

    all_errors: List[TopologyError] = []
    stats = {
        "total_sources": len(sources),
        "total_rules": len(enabled_rules),
        "total_errors": 0,
        "critical_errors": 0,
        "warning_errors": 0,
        "info_errors": 0,
    }

    total_steps = max(1, len(sources) * max(1, len(enabled_rules)))
    current_step = 0

    for src in sources:
        if is_cancelled():
            break

        if on_log:
            on_log(f"Validating source: {src.source_name}")

        # Cache opened QgsVectorLayers per source so repeated rules on same layer are fast
        layer_cache = {}

        def get_lyr(layer_name: str):
            if layer_name not in layer_cache:
                layer_cache[layer_name] = open_vector_layer(
                    src.source_path, layer_name, src.source_format
                )
            return layer_cache[layer_name]

        for rule in enabled_rules:
            if is_cancelled():
                break

            current_step += 1
            if on_progress:
                on_progress(
                    current_step,
                    total_steps,
                    f"[{current_step}/{total_steps}] {src.source_name} -> {rule.target_layer} ({rule.rule_type})",
                )

            rule_impl = RuleRegistry.get(rule.rule_type)
            if rule_impl is None:
                if on_log:
                    on_log(f"Unknown rule '{rule.rule_type}', skipped.")
                continue

            layer_a = get_lyr(rule.target_layer)
            if layer_a is None:
                continue

            layer_b = None
            if rule.reference_layer:
                layer_b = get_lyr(rule.reference_layer)
                if layer_b is None:
                    continue

            try:
                rule_errors = rule_impl.validate(
                    layer_a=layer_a,
                    rule=rule,
                    source_name=src.source_name,
                    source_path=src.source_path,
                    layer_b=layer_b,
                    cancel_check=is_cancelled,
                )
            except Exception as exc:
                if on_log:
                    on_log(f"Error validating {rule.target_layer} ({rule.rule_type}): {exc}")
                continue

            for err in rule_errors:
                all_errors.append(err)
                stats["total_errors"] += 1
                if err.severity == "CRITICAL":
                    stats["critical_errors"] += 1
                elif err.severity == "WARNING":
                    stats["warning_errors"] += 1
                else:
                    stats["info_errors"] += 1
                if on_error:
                    on_error(err)

        layer_cache.clear()

    return all_errors, stats
