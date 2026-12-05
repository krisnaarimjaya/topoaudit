"""
topology/rules_interlayer.py
PyQGIS Native Inter-Layer topology rules:
- Point Must Be Inside Polygon
- Line Must Not Cross Polygon Boundary
- Polygon Boundary Must Be Covered By Line
All rules harmonize CRS automatically and use QgsSpatialIndex for fast lookups.
"""

from typing import Callable, Dict, List, Optional

from qgis.core import (
    QgsFeature,
    QgsGeometry,
    QgsSpatialIndex,
    QgsVectorLayer,
    QgsWkbTypes,
)

from ..core.crs_utils import build_layer_to_crs_transform, build_metric_context
from ..core.models import TopologyError, TopologyRule
from .base_rule import (
    BaseTopologyRule,
    ParamSpec,
    RuleMetadata,
    drop_zm,
    explode_geometry,
    make_error,
)
from .registry import RuleRegistry


@RuleRegistry.register
class PointInPolygonRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_POINT_IN_POLYGON",
        display_name="[Inter-Layer] Point Must Be Inside Polygon",
        category="INTER_LAYER",
        target_categories=("POINT",),
        ref_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description=(
            "Detects points that fall outside all reference polygons (auto-harmonizes CRS). "
            "Example: checking that every building or address point lies inside a valid administrative or parcel boundary."
        ),
        param_specs=(
            ParamSpec(
                key="strict_interior",
                label="Strict Interior (Exclude Boundary)",
                param_type="bool",
                default=False,
                tooltip="When checked, points lying exactly on the polygon boundary are also flagged as errors.",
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
        if layer_b is None:
            return errors

        ctx = build_metric_context(layer_a)
        b_to_metric = build_layer_to_crs_transform(layer_b.crs(), ctx.metric_crs)
        is_cancelled = cancel_check or (lambda: False)
        strict_interior = bool(rule.params.get("strict_interior", False))

        polys: Dict[int, QgsGeometry] = {}
        index = QgsSpatialIndex()

        for feat in layer_b.getFeatures():
            if is_cancelled():
                return errors
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            g_b = QgsGeometry(geom)
            if b_to_metric is not None:
                g_b.transform(b_to_metric)
            g_b = drop_zm(g_b)
            if g_b.isEmpty():
                continue
            fid = feat.id()
            polys[fid] = g_b
            idx_feat = QgsFeature(fid)
            idx_feat.setGeometry(g_b)
            index.addFeature(idx_feat)

        if not polys:
            return errors

        for pt_feat in layer_a.getFeatures():
            if is_cancelled():
                break
            pt_geom = pt_feat.geometry()
            if not pt_geom or pt_geom.isNull() or pt_geom.isEmpty():
                continue

            pt_metric = drop_zm(ctx.forward(pt_geom))
            candidates = index.intersects(pt_metric.boundingBox())
            inside = False
            for pid in candidates:
                poly_g = polys[pid]
                if strict_interior:
                    if poly_g.contains(pt_metric):
                        inside = True
                        break
                else:
                    if poly_g.intersects(pt_metric):
                        inside = True
                        break

            if not inside:
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="POINT_OUTSIDE_POLYGON",
                        feature_id=pt_feat.id(),
                        ref_layer_name=rule.reference_layer,
                        severity=rule.severity,
                        description=f"Point lies outside reference polygon layer '{rule.reference_layer}'.",
                        orig_geom=pt_geom,
                    )
                )

        return errors


@RuleRegistry.register
class LineCrossesPolygonBoundaryRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_LINE_CROSSES_POLY_BOUNDARY",
        display_name="[Inter-Layer] Line Must Not Cross Polygon Boundary",
        category="INTER_LAYER",
        target_categories=("LINE",),
        ref_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description=(
            "Detects lines that cross the outer boundary of reference polygons. "
            "Example: ensuring internal utility or drainage lines do not cross restricted zone boundaries."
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
        if layer_b is None:
            return errors

        ctx = build_metric_context(layer_a)
        b_to_metric = build_layer_to_crs_transform(layer_b.crs(), ctx.metric_crs)
        is_cancelled = cancel_check or (lambda: False)

        boundaries: Dict[int, QgsGeometry] = {}
        index = QgsSpatialIndex()

        for feat in layer_b.getFeatures():
            if is_cancelled():
                return errors
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            g_b = QgsGeometry(geom)
            if b_to_metric is not None:
                g_b.transform(b_to_metric)
            g_b = drop_zm(g_b)
            # Extract boundary line
            boundary = g_b.convertToType(QgsWkbTypes.GeometryType.LineGeometry, True)
            if not boundary or boundary.isEmpty():
                continue
            fid = feat.id()
            boundaries[fid] = boundary
            idx_feat = QgsFeature(fid)
            idx_feat.setGeometry(boundary)
            index.addFeature(idx_feat)

        if not boundaries:
            return errors

        for l_feat in layer_a.getFeatures():
            if is_cancelled():
                break
            l_geom = l_feat.geometry()
            if not l_geom or l_geom.isNull() or l_geom.isEmpty():
                continue

            l_metric = drop_zm(ctx.forward(l_geom))
            candidates = index.intersects(l_metric.boundingBox())
            if not candidates:
                continue

            engine_l = QgsGeometry.createGeometryEngine(l_metric.constGet())
            engine_l.prepareGeometry()

            for pid in candidates:
                b_geom = boundaries[pid]
                try:
                    if not engine_l.crosses(b_geom.constGet()):
                        continue
                    inter = l_metric.intersection(b_geom)
                    if not inter or inter.isEmpty():
                        continue
                    for part in explode_geometry(inter):
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="LINE_CROSSES_BOUNDARY",
                                feature_id=l_feat.id(),
                                ref_feature_id=pid,
                                ref_layer_name=rule.reference_layer,
                                severity=rule.severity,
                                description=f"Line crosses boundary of '{rule.reference_layer}' (FID {pid})",
                                metric_geom=part,
                            )
                        )
                except Exception as exc:
                    _ = exc
                    continue

        return errors


@RuleRegistry.register
class BoundaryCoveredByLineRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_BOUNDARY_COVERED_BY_LINE",
        display_name="[Inter-Layer] Polygon Boundary Must Be Covered By Line",
        category="INTER_LAYER",
        target_categories=("POLYGON",),
        ref_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description=(
            "Detects polygon boundary segments not covered by any reference line within tolerance. "
            "Example: verifying that administrative polygon borders align completely with the official boundary line layer."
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
        if layer_b is None:
            return errors

        ctx = build_metric_context(layer_a)
        b_to_metric = build_layer_to_crs_transform(layer_b.crs(), ctx.metric_crs)
        is_cancelled = cancel_check or (lambda: False)
        tol = max(0.001, float(rule.tolerance))

        lines: Dict[int, QgsGeometry] = {}
        index = QgsSpatialIndex()

        for feat in layer_b.getFeatures():
            if is_cancelled():
                return errors
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            g_b = QgsGeometry(geom)
            if b_to_metric is not None:
                g_b.transform(b_to_metric)
            g_b = drop_zm(g_b)
            if g_b.isEmpty():
                continue
            fid = feat.id()
            lines[fid] = g_b
            idx_feat = QgsFeature(fid)
            idx_feat.setGeometry(g_b)
            index.addFeature(idx_feat)

        for p_feat in layer_a.getFeatures():
            if is_cancelled():
                break
            p_geom = p_feat.geometry()
            if not p_geom or p_geom.isNull() or p_geom.isEmpty():
                continue

            p_metric = drop_zm(ctx.forward(p_geom))
            boundary = p_metric.convertToType(QgsWkbTypes.GeometryType.LineGeometry, True)
            if not boundary or boundary.isEmpty():
                continue

            bbox = boundary.boundingBox()
            bbox.grow(tol)
            candidates = index.intersects(bbox)

            if candidates:
                nearby_buffers = [lines[lid].buffer(tol, 4) for lid in candidates]
                cover_union = QgsGeometry.unaryUnion(nearby_buffers)
                uncovered = boundary.difference(cover_union)
            else:
                uncovered = boundary

            if uncovered and not uncovered.isEmpty():
                for seg in explode_geometry(uncovered, QgsWkbTypes.GeometryType.LineGeometry):
                    seg_len = seg.length()
                    if seg_len > tol:
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="BOUNDARY_NOT_COVERED_BY_LINE",
                                feature_id=p_feat.id(),
                                ref_layer_name=rule.reference_layer,
                                severity=rule.severity,
                                description=f"Uncovered polygon boundary ({seg_len:.3f} m not covered by '{rule.reference_layer}')",
                                metric_geom=seg,
                            )
                        )

        return errors
