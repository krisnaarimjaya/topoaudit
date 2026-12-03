"""
topology/rules_polygon.py
PyQGIS Native Polygon topology rules: Must Not Overlap, Must Not Have Gaps.
Uses QgsSpatialIndex (C++ R-tree) for O(N log N) performance.
"""

from typing import Callable, Dict, List, Optional

from qgis.core import (
    QgsFeature,
    QgsGeometry,
    QgsSpatialIndex,
    QgsVectorLayer,
    QgsWkbTypes,
)

from ..core.crs_utils import build_metric_context
from ..core.models import TopologyError, TopologyRule
from .base_rule import (
    BaseTopologyRule,
    RuleMetadata,
    drop_zm,
    explode_geometry,
    make_error,
)
from .registry import RuleRegistry


@RuleRegistry.register
class PolygonOverlapRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MUST_NOT_OVERLAP",
        display_name="[Polygon] Must Not Overlap",
        category="POLYGON",
        target_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description="Detects overlapping polygons within the same layer using R-tree spatial indexing and explodes disjoint overlap areas.",
        aliases=("POLYGON_OVERLAP",),
        auto_generate=True,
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

        geoms: Dict[int, QgsGeometry] = {}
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
            geoms[fid] = g_metric
            idx_feat = QgsFeature(fid)
            idx_feat.setGeometry(g_metric)
            index.addFeature(idx_feat)

        for fid_a, geom_a in geoms.items():
            if is_cancelled():
                break

            candidates = index.intersects(geom_a.boundingBox())
            # Filter to fid_b > fid_a to avoid duplicate pair checks
            candidates = [fid_b for fid_b in candidates if fid_b > fid_a]
            if not candidates:
                continue

            engine_a = QgsGeometry.createGeometryEngine(geom_a.constGet())
            engine_a.prepareGeometry()

            for fid_b in candidates:
                if is_cancelled():
                    break
                geom_b = geoms[fid_b]
                try:
                    if not engine_a.intersects(geom_b.constGet()):
                        continue
                    inter = geom_a.intersection(geom_b)
                    if not inter or inter.isEmpty():
                        continue
                    for poly_part in explode_geometry(inter, QgsWkbTypes.PolygonGeometry):
                        area = poly_part.area()
                        if area > tol_sq:
                            errors.append(
                                make_error(
                                    ctx=ctx,
                                    source_name=source_name,
                                    source_path=source_path,
                                    layer_name=rule.target_layer,
                                    rule_type="POLYGON_OVERLAP",
                                    feature_id=fid_a,
                                    ref_feature_id=fid_b,
                                    severity=rule.severity,
                                    description=f"Polygon overlaps FID {fid_b} (area {area:.4f} m²)",
                                    metric_geom=poly_part,
                                )
                            )
                except Exception:
                    continue

        return errors


@RuleRegistry.register
class PolygonGapsRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="POLYGON_GAPS",
        display_name="[Polygon] Must Not Have Gaps",
        category="POLYGON",
        target_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description="Detects interior gaps/voids between adjacent polygons using GEOS Unary Union (properly handles 3D/ZM MultiPolygons).",
        aliases=("MUST_NOT_HAVE_GAPS",),
        auto_generate=False,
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
        include_outer = bool(rule.params.get("include_outer_boundary", False))

        poly_geoms: List[QgsGeometry] = []
        for feat in layer_a.getFeatures():
            if is_cancelled():
                return errors
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            g_metric = drop_zm(ctx.forward(geom))
            if not g_metric.isEmpty():
                if not g_metric.isGeosValid():
                    g_metric = g_metric.makeValid()
                for p in explode_geometry(g_metric, QgsWkbTypes.PolygonGeometry):
                    if not p.isEmpty():
                        poly_geoms.append(p)

        if len(poly_geoms) < 2:
            return errors

        merged = QgsGeometry.unaryUnion(poly_geoms)
        if not merged or merged.isEmpty():
            return errors

        gap_idx = 1
        for poly_part in explode_geometry(merged, QgsWkbTypes.PolygonGeometry):
            if is_cancelled():
                break
            rings = poly_part.asPolygon()
            if not rings:
                continue

            if include_outer:
                outer_line = QgsGeometry.fromPolylineXY(rings[0])
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="POLYGON_GAP",
                        feature_id=f"OUTER_{gap_idx:03d}",
                        severity="INFO",
                        description=f"Outer coverage boundary (perimeter {outer_line.length():.2f} m)",
                        metric_geom=outer_line,
                    )
                )

            # rings[0] is exterior, rings[1:] are interior holes (gaps)
            for hole_ring in rings[1:]:
                if is_cancelled():
                    break
                hole_poly = QgsGeometry.fromPolygonXY([hole_ring])
                hole_area = hole_poly.area()
                if hole_area > tol_sq:
                    errors.append(
                        make_error(
                            ctx=ctx,
                            source_name=source_name,
                            source_path=source_path,
                            layer_name=rule.target_layer,
                            rule_type="POLYGON_GAP",
                            feature_id=f"GAP_{gap_idx:03d}",
                            severity=rule.severity,
                            description=f"Interior gap between polygons (area {hole_area:.4f} m²)",
                            metric_geom=hole_poly,
                        )
                    )
                    gap_idx += 1

        return errors
