"""
topology/rules_ogc.py
General & geometry quality rules: OGC Validity, Duplicate Vertices, Must Be Single Part.
"""

import math
from typing import Callable, List, Optional

from qgis.core import (
    QgsGeometry,
    QgsPointXY,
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
class OgcValidityRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="OGC_VALIDITY",
        display_name="[General] OGC Geometry Validity (Simple Feature Access)",
        category="GENERAL",
        target_categories=("POLYGON", "LINE", "POINT", "UNKNOWN"),
        default_tolerance=0.0,
        default_severity="CRITICAL",
        description="Checks for NULL/empty geometries and OGC/GEOS invalidity (self-intersections, bow-ties, invalid rings).",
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

        for feat in layer_a.getFeatures():
            if is_cancelled():
                break

            fid = feat.id()
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="GEOMETRI_KOSONG",
                        feature_id=fid,
                        severity="WARNING",
                        description="Geometry is NULL or Empty.",
                    )
                )
                continue

            if not geom.isGeosValid():
                val_errors = geom.validateGeometry(QgsGeometry.ValidatorGeos)
                if val_errors:
                    for verr in val_errors:
                        err_geom = (
                            QgsGeometry.fromPointXY(verr.where())
                            if verr.hasWhere()
                            else QgsGeometry(geom)
                        )
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="OGC_INVALID_GEOMETRY",
                                feature_id=fid,
                                severity=rule.severity,
                                description=f"Invalid OGC: {verr.what()}",
                                orig_geom=err_geom,
                            )
                        )
                else:
                    errors.append(
                        make_error(
                            ctx=ctx,
                            source_name=source_name,
                            source_path=source_path,
                            layer_name=rule.target_layer,
                            rule_type="OGC_INVALID_GEOMETRY",
                            feature_id=fid,
                            severity=rule.severity,
                            description="Geometry fails OGC/GEOS validity check.",
                            orig_geom=geom,
                        )
                    )

        return errors


@RuleRegistry.register
class MustBeSinglePartRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MUST_BE_SINGLE_PART",
        display_name="[General] Must Be Single Part (No Multipart Features)",
        category="LINE",
        target_categories=("LINE", "POLYGON"),
        default_tolerance=0.0,
        default_severity="WARNING",
        description="Detects multipart features (>1 part). Touching line parts are merged cleanly to match ArcGIS Pro reporting.",
        aliases=("LINE_MUST_BE_SINGLE_PART",),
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

        for feat in layer_a.getFeatures():
            if is_cancelled():
                break

            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty() or not geom.isMultipart():
                continue

            raw_parts = explode_geometry(geom)
            if len(raw_parts) <= 1:
                continue

            fid = feat.id()
            gtype = QgsWkbTypes.geometryType(geom.wkbType())
            is_line = gtype == QgsWkbTypes.LineGeometry

            # ArcGIS Pro merges touching line parts before emitting multipart error geometries
            if is_line:
                merged = drop_zm(ctx.forward(geom)).mergeLines()
                report_parts = explode_geometry(merged, QgsWkbTypes.LineGeometry)
            else:
                report_parts = [drop_zm(ctx.forward(p)) for p in raw_parts]

            for k, part_metric in enumerate(report_parts):
                if part_metric.isEmpty():
                    continue
                extra = f", length {part_metric.length():.2f} m" if is_line else f", area {part_metric.area():.2f} m²"
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="MUST_BE_SINGLE_PART",
                        feature_id=fid,
                        severity=rule.severity,
                        description=f"Multipart feature ({len(raw_parts)} raw parts, segment #{k + 1}{extra})",
                        metric_geom=part_metric,
                    )
                )

        return errors


@RuleRegistry.register
class DuplicateVerticesRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="DUPLICATE_VERTICES",
        display_name="[General] Duplicate / Redundant Vertices",
        category="GENERAL",
        target_categories=("POLYGON", "LINE"),
        default_tolerance=0.001,
        default_severity="WARNING",
        description="Detects consecutive vertices closer than the spatial tolerance on polygon rings or line segments.",
        aliases=("POLYGON_DUPLICATE_VERTICES", "LINE_DUPLICATE_VERTICES"),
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
        max_errors = int(rule.params.get("max_errors", 50000))

        for feat in layer_a.getFeatures():
            if is_cancelled() or len(errors) >= max_errors:
                break

            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            fid = feat.id()
            g_metric = drop_zm(ctx.forward(geom))
            gtype = QgsWkbTypes.geometryType(g_metric.wkbType())

            coord_sequences = []
            if gtype == QgsWkbTypes.PolygonGeometry:
                polys = g_metric.asMultiPolygon() if g_metric.isMultipart() else [g_metric.asPolygon()]
                for poly in polys:
                    for ring in poly:
                        coord_sequences.append((ring, True))
            elif gtype == QgsWkbTypes.LineGeometry:
                lines = g_metric.asMultiPolyline() if g_metric.isMultipart() else [g_metric.asPolyline()]
                for line in lines:
                    coord_sequences.append((line, False))

            for pts, is_ring in coord_sequences:
                n_pts = len(pts)
                if n_pts < 2:
                    continue
                # For closed polygon rings, ignore the closing vertex == start vertex
                limit = n_pts - 1 if is_ring else n_pts
                for i in range(limit - 1):
                    dx = pts[i + 1].x() - pts[i].x()
                    dy = pts[i + 1].y() - pts[i].y()
                    dist_sq = dx * dx + dy * dy
                    if dist_sq < tol_sq:
                        dist = math.sqrt(dist_sq)
                        pt_geom = QgsGeometry.fromPointXY(QgsPointXY(pts[i + 1].x(), pts[i + 1].y()))
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="DUPLICATE_VERTEX",
                                feature_id=fid,
                                severity=rule.severity,
                                description=f"Duplicate/redundant vertex (distance {dist:.5f} m < {tol} m) at vertex #{i + 1}",
                                metric_geom=pt_geom,
                            )
                        )
                        if len(errors) >= max_errors:
                            break

        return errors
