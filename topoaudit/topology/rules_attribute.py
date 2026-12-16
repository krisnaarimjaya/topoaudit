"""
topology/rules_attribute.py
PyQGIS Native Attribute & Domain Validation Rules for TopoAudit (Tab 2 Topology QC):
- ATTR_NOT_NULL: Field must not be NULL, empty, or whitespace-only
- ATTR_DOMAIN_VALUES: Field value must belong to an allowed domain list
- ATTR_NUMERIC_INTERVAL: Numeric field must be a multiple of a step (e.g. contour interval) and/or within [min, max]

Because these are first-class BaseTopologyRule plugins, they support:
- Multi-rule presets (Save/Load Rules JSON alongside spatial topology rules)
- Right-click Run This Rule Only, Incremental Keep, and per-rule Result timings
- Live spatial preview on QGIS Map Canvas (Error_Point / Error_Line / Error_Polygon),
  click-to-Zoom & Flash, 2-way Map selection, 5-way filters, and GPKG/Excel/CSV export.
"""

import logging
import math
from typing import Any, Callable, List, Optional, Set

from qgis.core import QgsFeatureRequest, QgsVectorLayer

from ..core.crs_utils import build_metric_context
from ..core.models import TopologyError, TopologyRule
from .base_rule import BaseTopologyRule, ParamSpec, RuleMetadata, drop_zm, make_error
from .registry import RuleRegistry


def _is_null_or_blank(val: Any, check_whitespace: bool = True) -> bool:
    if val is None:
        return True
    is_null_fn = getattr(val, "isNull", None)
    if callable(is_null_fn):
        try:
            if is_null_fn():
                return True
        except Exception as exc:
            logging.getLogger("topoaudit_plugin").debug("Attribute isNull check skipped: %s", exc)
    if isinstance(val, str):
        return (val.strip() == "") if check_whitespace else (val == "")
    return False


def _to_finite_float(val: Any) -> Optional[float]:
    if _is_null_or_blank(val, True):
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _resolve_field_index(layer: QgsVectorLayer, field_name: str) -> int:
    """Resolve field index by exact name first, then case-insensitive fallback."""
    if not field_name:
        return -1
    idx = layer.fields().indexOf(field_name)
    if idx >= 0:
        return idx
    low = field_name.lower()
    for i, f in enumerate(layer.fields()):
        if f.name().lower() == low:
            return i
    return -1


@RuleRegistry.register
class AttributeNotNullRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="ATTR_NOT_NULL",
        display_name="[Attribute] Field Must Not Be NULL / Empty",
        category="ATTRIBUTE",
        target_categories=("POLYGON", "LINE", "POINT"),
        default_tolerance=0.0,
        default_severity="CRITICAL",
        description=(
            "Flags features where one or more selected attribute fields are NULL, empty, or whitespace-only. "
            "Example: checking multiple mandatory columns (such as classification codes, names, and elevation fields) "
            "in a single pass."
        ),
        aliases=("FIELD_NOT_NULL", "NOT_NULL"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="field_names",
                label="Attribute Field(s)",
                param_type="field_multi",
                default="",
                placeholder="Select one or more fields...",
                tooltip="Select one or more attribute fields to check for NULL or empty values in a single pass.",
            ),
            ParamSpec(
                key="check_whitespace",
                label="Treat whitespace-only text as empty",
                param_type="bool",
                default=True,
                tooltip="When checked, strings containing only spaces/tabs are also flagged as empty.",
            ),
        ),
    )

    def validate(
        self,
        layer_a: QgsVectorLayer,
        rule: TopologyRule,
        source_name: str,
        source_path: str,
        layer_b: Optional[QgsVectorLayer] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[TopologyError]:
        errors: List[TopologyError] = []
        raw_fields = str(
            rule.params.get("field_names", "") or rule.params.get("field_name", "") or ""
        ).strip()
        if not raw_fields:
            return errors

        field_pairs = []
        seen_idx = set()
        for token in raw_fields.split(","):
            fname = token.strip()
            if not fname:
                continue
            idx = _resolve_field_index(layer_a, fname)
            if idx >= 0 and idx not in seen_idx:
                seen_idx.add(idx)
                field_pairs.append((idx, layer_a.fields().at(idx).name()))

        if not field_pairs:
            return errors

        check_ws = bool(rule.params.get("check_whitespace", True))
        ctx = build_metric_context(layer_a)
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)

        req = QgsFeatureRequest().setSubsetOfAttributes([idx for idx, _ in field_pairs])
        total = max(1, int(layer_a.featureCount()))
        scanned = 0
        fields_label = ", ".join(name for _, name in field_pairs[:3])
        if len(field_pairs) > 3:
            fields_label += f" (+{len(field_pairs) - 3})"

        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                return errors
            scanned += 1
            if on_sub and (scanned % 5000 == 0 or scanned == total):
                on_sub(
                    min(1.0, scanned / total),
                    f"{rule.target_layer}: checking [{fields_label}] ({scanned:,}/{total:,})...",
                )
            missing = [
                actual_name
                for idx, actual_name in field_pairs
                if _is_null_or_blank(feat.attribute(idx), check_ws)
            ]
            if not missing:
                continue

            geom = feat.geometry()
            g_orig = drop_zm(geom) if (geom and not geom.isNull() and not geom.isEmpty()) else None
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="ATTR_NOT_NULL",
                    feature_id=str(feat.id()),
                    severity=rule.severity,
                    description=(
                        f"Feature FID {feat.id()} has NULL or empty value in field(s): "
                        f"{', '.join(missing)}"
                    ),
                    orig_geom=g_orig,
                )
            )
        return errors


@RuleRegistry.register
class AttributeDomainValuesRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="ATTR_DOMAIN_VALUES",
        display_name="[Attribute] Field Value Must Match Allowed Domain",
        category="ATTRIBUTE",
        target_categories=("POLYGON", "LINE", "POINT"),
        default_tolerance=0.0,
        default_severity="WARNING",
        description=(
            "Flags features whose attribute value is not in the configured comma-separated list of allowed domain "
            "values. Example: validating road classes, land-cover codes, or standardized classification domains."
        ),
        aliases=("DOMAIN_CHECK", "ALLOWED_VALUES"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="field_name",
                label="Attribute Field",
                param_type="field_single",
                default="",
                tooltip="Attribute field to validate against the allowed domain list.",
            ),
            ParamSpec(
                key="allowed_values",
                label="Allowed Values (CSV)",
                param_type="domain_csv",
                default="",
                placeholder="e.g. 1, 2, 3 or pick from domain...",
                tooltip=(
                    "Comma-separated list of valid domain values. Auto-populated from QGIS / GDB / GPKG "
                    "coded-value domains or Tab 1 Schema Template when available — click 'Pick...' to choose."
                ),
            ),
            ParamSpec(
                key="case_sensitive",
                label="Case-sensitive text matching",
                param_type="bool",
                default=False,
                tooltip="When checked, 'Road' and 'ROAD' are treated as different values.",
            ),
            ParamSpec(
                key="ignore_null",
                label="Ignore NULL / empty values",
                param_type="bool",
                default=False,
                tooltip="When checked, NULL/empty values are skipped (use ATTR_NOT_NULL to check them separately).",
            ),
        ),
    )

    def validate(
        self,
        layer_a: QgsVectorLayer,
        rule: TopologyRule,
        source_name: str,
        source_path: str,
        layer_b: Optional[QgsVectorLayer] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[TopologyError]:
        errors: List[TopologyError] = []
        field_name = str(rule.params.get("field_name", "") or "").strip()
        raw_allowed = str(rule.params.get("allowed_values", "") or "").strip()
        if not field_name or not raw_allowed:
            return errors
        idx = _resolve_field_index(layer_a, field_name)
        if idx < 0:
            return errors

        case_sens = bool(rule.params.get("case_sensitive", False))
        ignore_null = bool(rule.params.get("ignore_null", False))
        tokens = [v.strip() for v in raw_allowed.split(",") if v.strip()]
        if not tokens:
            return errors

        allowed_set: Set[str] = set(tokens) if case_sens else {v.lower() for v in tokens}
        actual_name = layer_a.fields().at(idx).name()
        ctx = build_metric_context(layer_a)
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)

        req = QgsFeatureRequest().setSubsetOfAttributes([idx])
        total = max(1, int(layer_a.featureCount()))
        scanned = 0

        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                return errors
            scanned += 1
            if on_sub and (scanned % 5000 == 0 or scanned == total):
                on_sub(
                    min(1.0, scanned / total),
                    f"{rule.target_layer}: checking domain '{actual_name}' ({scanned:,}/{total:,})...",
                )
            val = feat.attribute(idx)
            if _is_null_or_blank(val, True):
                if ignore_null:
                    continue
                display_val = "NULL"
            else:
                s_val = str(val).strip()
                cmp_val = s_val if case_sens else s_val.lower()
                if cmp_val in allowed_set:
                    continue
                # Also allow numeric equivalence (e.g. 100.0 matching "100")
                num = _to_finite_float(val)
                if num is not None:
                    norm_num = f"{num:g}"
                    if (norm_num if case_sens else norm_num.lower()) in allowed_set:
                        continue
                display_val = s_val

            geom = feat.geometry()
            g_orig = drop_zm(geom) if (geom and not geom.isNull() and not geom.isEmpty()) else None
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="ATTR_DOMAIN_VALUES",
                    feature_id=str(feat.id()),
                    severity=rule.severity,
                    description=(
                        f"Feature FID {feat.id()} has value '{display_val}' in field '{actual_name}' "
                        f"outside allowed domain"
                    ),
                    orig_geom=g_orig,
                )
            )
        return errors


@RuleRegistry.register
class AttributeNumericIntervalRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="ATTR_NUMERIC_INTERVAL",
        display_name="[Attribute] Numeric Interval / Range Check",
        category="ATTRIBUTE",
        target_categories=("POLYGON", "LINE", "POINT"),
        default_tolerance=0.0,
        default_severity="WARNING",
        description=(
            "Flags features whose numeric attribute is not an exact multiple of the specified interval step "
            "(e.g. contour elevation intervals of 5, 10, 20, or 100 m) and/or falls outside [Min, Max] bounds."
        ),
        aliases=("NUMERIC_INTERVAL", "CONTOUR_INTERVAL", "ATTR_RANGE"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="field_name",
                label="Numeric Field",
                param_type="field_single",
                default="",
                tooltip="Numeric attribute field to check (e.g. elevation or measurement column).",
            ),
            ParamSpec(
                key="multiple_of",
                label="Interval / Multiple Of",
                param_type="float",
                default=0.0,
                min_val=0.0,
                max_val=1e9,
                decimals=4,
                step=5.0,
                tooltip="Required numeric step/interval (e.g. 20 or 100). Set to 0 to skip interval checking.",
            ),
            ParamSpec(
                key="min_value",
                label="Min Value",
                param_type="float",
                default=-1e9,
                min_val=-1e12,
                max_val=1e12,
                decimals=3,
                step=10.0,
                tooltip="Minimum allowed numeric value (inclusive). Leave at default for no lower bound.",
            ),
            ParamSpec(
                key="max_value",
                label="Max Value",
                param_type="float",
                default=1e9,
                min_val=-1e12,
                max_val=1e12,
                decimals=3,
                step=10.0,
                tooltip="Maximum allowed numeric value (inclusive). Leave at default for no upper bound.",
            ),
            ParamSpec(
                key="ignore_null",
                label="Ignore NULL / empty values",
                param_type="bool",
                default=True,
                tooltip="When checked, NULL/empty values are skipped (use ATTR_NOT_NULL to flag them separately).",
            ),
        ),
    )

    def validate(
        self,
        layer_a: QgsVectorLayer,
        rule: TopologyRule,
        source_name: str,
        source_path: str,
        layer_b: Optional[QgsVectorLayer] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[TopologyError]:
        errors: List[TopologyError] = []
        field_name = str(rule.params.get("field_name", "") or "").strip()
        if not field_name:
            return errors
        idx = _resolve_field_index(layer_a, field_name)
        if idx < 0:
            return errors

        step = max(0.0, float(rule.params.get("multiple_of", 0.0)))
        min_v = float(rule.params.get("min_value", -1e9))
        max_v = float(rule.params.get("max_value", 1e9))
        ignore_null = bool(rule.params.get("ignore_null", True))
        check_min = min_v > -9.9e8
        check_max = max_v < 9.9e8
        if step <= 0.0 and not check_min and not check_max:
            return errors

        actual_name = layer_a.fields().at(idx).name()
        ctx = build_metric_context(layer_a)
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)

        req = QgsFeatureRequest().setSubsetOfAttributes([idx])
        total = max(1, int(layer_a.featureCount()))
        scanned = 0

        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                return errors
            scanned += 1
            if on_sub and (scanned % 5000 == 0 or scanned == total):
                on_sub(
                    min(1.0, scanned / total),
                    f"{rule.target_layer}: checking '{actual_name}' ({scanned:,}/{total:,})...",
                )
            val = feat.attribute(idx)
            if _is_null_or_blank(val, True):
                if ignore_null:
                    continue
                reason = f"NULL value in numeric field '{actual_name}'"
            else:
                num = _to_finite_float(val)
                if num is None:
                    reason = f"non-numeric value '{val}' in field '{actual_name}'"
                else:
                    reasons: List[str] = []
                    if step > 0.0:
                        rem = abs(num % step)
                        if min(rem, abs(step - rem)) > 1e-6:
                            reasons.append(f"not a multiple of {step:g}")
                    if (check_min and num < min_v) or (check_max and num > max_v):
                        lo = f"{min_v:g}" if check_min else "-inf"
                        hi = f"{max_v:g}" if check_max else "+inf"
                        reasons.append(f"outside [{lo}, {hi}]")
                    if not reasons:
                        continue
                    reason = f"value {num:g} in '{actual_name}' is {' & '.join(reasons)}"

            geom = feat.geometry()
            g_orig = drop_zm(geom) if (geom and not geom.isNull() and not geom.isEmpty()) else None
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="ATTR_NUMERIC_INTERVAL",
                    feature_id=str(feat.id()),
                    severity=rule.severity,
                    description=f"Feature FID {feat.id()}: {reason}",
                    orig_geom=g_orig,
                )
            )
        return errors
