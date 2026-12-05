"""
topology/rules_point.py
PyQGIS Native Point topology rules: Must Be Disjoint (No Duplicate Points).
Uses QgsSpatialIndex (C++ R-tree) for O(N log N) performance.
"""

from typing import Callable, Dict, List, Optional, Tuple

from qgis.core import (
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
    QgsSpatialIndex,
    QgsVectorLayer,
)

from ..core.crs_utils import build_metric_context
from ..core.models import TopologyError, TopologyRule
from .base_rule import BaseTopologyRule, ParamSpec, RuleMetadata, drop_zm, make_error
from .registry import RuleRegistry


@RuleRegistry.register
class PointDuplicatesRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="POINT_DUPLICATES",
        display_name="[Point] Must Be Disjoint (No Duplicate Points)",
        category="POINT",
        target_categories=("POINT",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description=(
            "Detects duplicate or coincident points within the specified tolerance. "
            "Example: two identical place-name (toponym) or utility-pole points placed at the exact same location."
        ),
        aliases=("MUST_BE_DISJOINT",),
        auto_generate=True,
        param_specs=(
            ParamSpec(
                key="same_attribute_field",
                label="Same Attribute Field Only",
                param_type="field_single",
                default="",
                placeholder="(None)",
                tooltip="Optional field name. If set, nearby points are only flagged as duplicates when they share the same attribute value in this field.",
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
        ctx = build_metric_context(layer_a)
        is_cancelled = cancel_check or (lambda: False)
        tol = max(1e-6, float(rule.tolerance))
        tol_sq = tol * tol

        raw_field = str(rule.params.get("same_attribute_field", "")).strip().lower()
        attr_field_name: Optional[str] = None
        if raw_field:
            for f in layer_a.fields():
                if f.name().lower() == raw_field:
                    attr_field_name = f.name()
                    break

        pts: Dict[int, Tuple[float, float, QgsGeometry, object]] = {}
        index = QgsSpatialIndex()

        for feat in layer_a.getFeatures():
            if is_cancelled():
                return errors
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            fid = feat.id()
            g_metric = drop_zm(ctx.forward(geom))
            if g_metric.isEmpty():
                continue
            pt = g_metric.asMultiPoint()[0] if g_metric.isMultipart() else g_metric.asPoint()
            attr_val = feat[attr_field_name] if attr_field_name else None
            pts[fid] = (pt.x(), pt.y(), QgsGeometry(geom), attr_val)

            idx_feat = QgsFeature(fid)
            idx_feat.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(pt.x(), pt.y())))
            index.addFeature(idx_feat)

        for fid_a, (xa, ya, orig_a, val_a) in pts.items():
            if is_cancelled():
                break
            search_rect = QgsRectangle(xa - tol, ya - tol, xa + tol, ya + tol)
            for fid_b in index.intersects(search_rect):
                if fid_b <= fid_a:
                    continue
                xb, yb, _, val_b = pts[fid_b]
                if attr_field_name and val_a != val_b:
                    continue
                dx = xa - xb
                dy = ya - yb
                if (dx * dx + dy * dy) <= tol_sq:
                    errors.append(
                        make_error(
                            ctx=ctx,
                            source_name=source_name,
                            source_path=source_path,
                            layer_name=rule.target_layer,
                            rule_type="POINT_DUPLICATE",
                            feature_id=fid_a,
                            ref_feature_id=fid_b,
                            severity=rule.severity,
                            description=f"Point coincides with FID {fid_b}.",
                            orig_geom=orig_a,
                        )
                    )

        return errors
