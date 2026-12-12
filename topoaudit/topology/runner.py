"""
topology/runner.py
Orchestrates execution of TopologyRules across one or more multi-format DataSourceItems.
"""

import os
import time
from typing import Callable, Dict, List, Optional, Tuple

from ..core.data_source import DataSourceItem, open_vector_layer
from ..core.logger import log_error, log_info, log_warning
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
    rule_timings: List[Dict] = []
    stats = {
        "total_sources": len(sources),
        "total_rules": len(enabled_rules),
        "total_errors": 0,
        "critical_errors": 0,
        "warning_errors": 0,
        "info_errors": 0,
        "duration_sec": 0.0,
        "rule_timings": rule_timings,
    }

    total_steps = max(1, len(sources) * max(1, len(enabled_rules)))
    current_step = 0
    t_session_start = time.perf_counter()
    workers_est = min(16, max(2, (os.cpu_count() or 4) - 2))
    log_info(
        f"=== TOPOLOGY QC START | sources={len(sources)} | rules={len(enabled_rules)} | "
        f"cpu_cores={os.cpu_count() or 1} (pool_max={workers_est}) ==="
    )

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

            step_idx = current_step
            current_step += 1
            if on_progress:
                on_progress(
                    step_idx * 1000,
                    total_steps * 1000,
                    f"[{current_step}/{total_steps}] {src.source_name} -> {rule.target_layer} ({rule.rule_type})",
                )

            rule_impl = RuleRegistry.get(rule.rule_type)
            if rule_impl is None:
                if on_log:
                    on_log(f"Unknown rule '{rule.rule_type}', skipped.")
                continue

            layer_a = get_lyr(rule.target_layer)
            if layer_a is None:
                log_warning(f"Layer '{rule.target_layer}' not found in '{src.source_name}', skipped {rule.rule_type}.")
                continue

            layer_b = None
            if rule.reference_layer:
                layer_b = get_lyr(rule.reference_layer)
                if layer_b is None:
                    log_warning(f"Reference layer '{rule.reference_layer}' not found, skipped {rule.rule_type}.")
                    continue

            feat_cnt = max(0, int(layer_a.featureCount()))
            crs_label = layer_a.crs().authid() or layer_a.crs().description() or "Undefined"
            params_str = ", ".join(f"{k}={v}" for k, v in (rule.params or {}).items()) or "-"
            t_rule_start = time.perf_counter()

            def _subprogress(frac: float, msg: str, _s=step_idx, _t=total_steps):
                clamped = max(0.0, min(1.0, float(frac)))
                if on_progress:
                    on_progress(int((_s + clamped) * 1000), _t * 1000, msg)
                elif on_log:
                    on_log(msg)

            try:
                if on_log:
                    setattr(rule, "_on_status", on_log)
                setattr(rule, "_on_subprogress", _subprogress)
                rule_errors = rule_impl.validate(
                    layer_a=layer_a,
                    rule=rule,
                    source_name=src.source_name,
                    source_path=src.source_path,
                    layer_b=layer_b,
                    cancel_check=is_cancelled,
                )
            except Exception as exc:
                dt_err = time.perf_counter() - t_rule_start
                log_error(
                    f"RULE FAILED | {src.source_name} -> {rule.target_layer} ({rule.rule_type}) "
                    f"after {dt_err:.2f}s: {exc}",
                    exc=exc,
                )
                rule_timings.append({
                    "source": src.source_name,
                    "layer": rule.target_layer,
                    "rule_type": rule.rule_type,
                    "features": feat_cnt,
                    "errors": 0,
                    "duration_sec": round(dt_err, 3),
                    "status": "FAILED",
                })
                if on_log:
                    on_log(f"Error validating {rule.target_layer} ({rule.rule_type}): {exc}")
                continue
            finally:
                if hasattr(rule, "_on_status"):
                    delattr(rule, "_on_status")
                if hasattr(rule, "_on_subprogress"):
                    delattr(rule, "_on_subprogress")

            dt_rule = time.perf_counter() - t_rule_start
            rate = (feat_cnt / dt_rule) if dt_rule > 0 else 0.0
            status_tag = "CANCELLED" if is_cancelled() else "OK"
            log_info(
                f"RULE {status_tag} | {rule.target_layer} ({feat_cnt:,} feats, {crs_label}) | "
                f"{rule.rule_type} [tol={rule.tolerance:g}m, params={params_str}] | "
                f"errors={len(rule_errors):,} | time={dt_rule:.2f}s ({rate:,.0f} feats/s)"
            )
            rule_timings.append({
                "source": src.source_name,
                "layer": rule.target_layer,
                "rule_type": rule.rule_type,
                "features": feat_cnt,
                "errors": len(rule_errors),
                "duration_sec": round(dt_rule, 3),
                "status": status_tag,
            })

            if on_progress:
                on_progress(
                    current_step * 1000,
                    total_steps * 1000,
                    f"[{current_step}/{total_steps}] Completed {rule.target_layer} ({rule.rule_type})",
                )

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

    total_dt = time.perf_counter() - t_session_start
    stats["duration_sec"] = round(total_dt, 3)
    final_status = "CANCELLED" if is_cancelled() else "COMPLETED"
    log_info(
        f"=== TOPOLOGY QC {final_status} | total_errors={stats['total_errors']:,} "
        f"(CRIT={stats['critical_errors']:,}, WARN={stats['warning_errors']:,}, INFO={stats['info_errors']:,}) "
        f"| total_time={total_dt:.2f}s ==="
    )

    return all_errors, stats
