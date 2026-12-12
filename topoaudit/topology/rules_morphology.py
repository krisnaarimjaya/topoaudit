"""
topology/rules_morphology.py
PyQGIS Native Geometry Morphology & Dimension QC Rules:
- MIN_LINE_LENGTH: Minimum line segment length (m)
- MIN_POLYGON_AREA: Minimum polygon area / MMU check (m²)
- MIN_VERTEX_ANGLE: Sharp bend / spike vertex angle check (degrees)
- MIN_FEATURE_SPACING: Minimum edge-to-edge spacing between nearby features (m)

All measurements are performed in an automatic metric CRS context (UTM)
while preserving the layer's original CRS in every reported TopologyError.
"""

import math
from typing import Callable, Dict, List, Optional, Tuple

from qgis.core import (
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
    QgsSpatialIndex,
    QgsVectorLayer,
    QgsWkbTypes,
)

from ..core.crs_utils import build_geometry_measurer, build_metric_context
from ..core.logger import log_warning
from ..core.models import TopologyError, TopologyRule
from .base_rule import (
    BaseTopologyRule,
    ParamSpec,
    RuleMetadata,
    drop_zm,
    explode_geometry,
    make_error,
    run_parallel_chunks,
)
from .registry import RuleRegistry


def _vertex_angle_deg(p_prev: QgsPointXY, p_curr: QgsPointXY, p_next: QgsPointXY) -> Optional[float]:
    """Compute interior bend angle in degrees [0, 180] at p_curr between segments (p_prev->p_curr) and (p_curr->p_next)."""
    ux = p_prev.x() - p_curr.x()
    uy = p_prev.y() - p_curr.y()
    vx = p_next.x() - p_curr.x()
    vy = p_next.y() - p_curr.y()
    len_u = math.hypot(ux, uy)
    len_v = math.hypot(vx, vy)
    if len_u <= 1e-9 or len_v <= 1e-9:
        return None
    cos_theta = max(-1.0, min(1.0, (ux * vx + uy * vy) / (len_u * len_v)))
    return math.degrees(math.acos(cos_theta))


@RuleRegistry.register
class MinLineLengthRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MIN_LINE_LENGTH",
        display_name="[Line] Minimum Line Length",
        category="LINE",
        target_categories=("LINE",),
        default_tolerance=0.0,
        default_severity="WARNING",
        description=(
            "Detects line features whose metric length is shorter than the configured minimum threshold. "
            "Example: identifying short road, railway, coastline, river, or contour fragments left over after generalization."
        ),
        aliases=("SHORT_LINE",),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="min_length",
                label="Min Length",
                param_type="float",
                default=25.0,
                unit="m",
                min_val=0.001,
                max_val=1e7,
                decimals=3,
                step=5.0,
                tooltip="Flag any line feature shorter than this length (e.g. 12.5 m coastline, 25 m road, 1000 m contour).",
            ),
            ParamSpec(
                key="measurement_crs",
                label="Measurement CRS",
                param_type="crs_choice",
                default="ELLIPSOIDAL",
                tooltip="CRS / method for length calculation: ELLIPSOIDAL (Geodesic default), AUTO_UTM, LAYER_CRS, ESRI:54002 (Equidistant), or any custom EPSG:/ESRI: code.",
            ),
            ParamSpec(
                key="check_per_part",
                label="Check each multipart segment separately",
                param_type="bool",
                default=False,
                tooltip="If checked, evaluates each individual part of a MultiLineString rather than its combined length.",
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
        measurer = build_geometry_measurer(layer_a, str(rule.params.get("measurement_crs", "ELLIPSOIDAL")))
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        min_len = max(1e-6, float(rule.params.get("min_length", 25.0)))
        per_part = bool(rule.params.get("check_per_part", False))
        total_feats = max(1, int(layer_a.featureCount()))
        processed = 0

        req = QgsFeatureRequest().setSubsetOfAttributes([])
        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                break
            processed += 1
            if on_sub and (processed % 2000 == 0 or processed == total_feats):
                on_sub(
                    min(1.0, processed / total_feats),
                    f"{rule.target_layer}: checking line lengths ({processed:,}/{total_feats:,})...",
                )
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            if per_part:
                parts = explode_geometry(drop_zm(geom), QgsWkbTypes.GeometryType.LineGeometry)
                for p_idx, part in enumerate(parts, start=1):
                    length_m = measurer.measure_length(part)
                    if 0.0 < length_m < min_len:
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="MIN_LINE_LENGTH",
                                feature_id=str(feat.id()),
                                severity=rule.severity,
                                description=f"Line part #{p_idx} length {length_m:.2f} m < {min_len:.2f} m [{measurer.label}]",
                                orig_geom=part,
                            )
                        )
            else:
                length_m = measurer.measure_length(geom)
                if 0.0 < length_m < min_len:
                    errors.append(
                        make_error(
                            ctx=ctx,
                            source_name=source_name,
                            source_path=source_path,
                            layer_name=rule.target_layer,
                            rule_type="MIN_LINE_LENGTH",
                            feature_id=str(feat.id()),
                            severity=rule.severity,
                            description=f"Line length {length_m:.2f} m < {min_len:.2f} m [{measurer.label}]",
                            orig_geom=drop_zm(geom),
                        )
                    )
        return errors


@RuleRegistry.register
class MinPolygonAreaRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MIN_POLYGON_AREA",
        display_name="[Polygon] Minimum Polygon Area (MMU)",
        category="POLYGON",
        target_categories=("POLYGON",),
        default_tolerance=0.0,
        default_severity="WARNING",
        description=(
            "Detects polygon features smaller than the configured Minimum Mapping Unit (MMU) area threshold. "
            "Example: finding sliver polygons, tiny islands, or water bodies below target scale MMU (e.g. 156.25 m² or 625 m²)."
        ),
        aliases=("SMALL_POLYGON", "MMU_AREA"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="min_area",
                label="Min Area (MMU)",
                param_type="float",
                default=625.0,
                unit="m²",
                min_val=0.001,
                max_val=1e12,
                decimals=2,
                step=25.0,
                tooltip="Flag any polygon smaller than this area (e.g. 156.25 m² small islands, 625 m² 1:50k water bodies).",
            ),
            ParamSpec(
                key="measurement_crs",
                label="Measurement CRS",
                param_type="crs_choice",
                default="ELLIPSOIDAL",
                tooltip="CRS / method for area calculation: ELLIPSOIDAL (Geodesic default), ESRI:54034 (World Cylindrical Equal Area), EPSG:6933, EPSG:3035, EPSG:5070, AUTO_UTM, LAYER_CRS, or any custom EPSG:/ESRI: code.",
            ),
            ParamSpec(
                key="check_per_part",
                label="Check each multipart polygon separately",
                param_type="bool",
                default=False,
                tooltip="If checked, evaluates each individual part of a MultiPolygon rather than its total combined area.",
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
        measurer = build_geometry_measurer(layer_a, str(rule.params.get("measurement_crs", "ELLIPSOIDAL")))
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        min_area = max(1e-6, float(rule.params.get("min_area", 625.0)))
        per_part = bool(rule.params.get("check_per_part", False))
        total_feats = max(1, int(layer_a.featureCount()))
        processed = 0

        req = QgsFeatureRequest().setSubsetOfAttributes([])
        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                break
            processed += 1
            if on_sub and (processed % 2000 == 0 or processed == total_feats):
                on_sub(
                    min(1.0, processed / total_feats),
                    f"{rule.target_layer}: checking polygon areas ({processed:,}/{total_feats:,})...",
                )
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            if per_part:
                parts = explode_geometry(drop_zm(geom), QgsWkbTypes.GeometryType.PolygonGeometry)
                for p_idx, part in enumerate(parts, start=1):
                    area_m2 = measurer.measure_area(part)
                    if 0.0 < area_m2 < min_area:
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="MIN_POLYGON_AREA",
                                feature_id=str(feat.id()),
                                severity=rule.severity,
                                description=f"Polygon part #{p_idx} area {area_m2:.2f} m² < {min_area:.2f} m² [{measurer.label}]",
                                orig_geom=part,
                            )
                        )
            else:
                area_m2 = measurer.measure_area(geom)
                if 0.0 < area_m2 < min_area:
                    errors.append(
                        make_error(
                            ctx=ctx,
                            source_name=source_name,
                            source_path=source_path,
                            layer_name=rule.target_layer,
                            rule_type="MIN_POLYGON_AREA",
                            feature_id=str(feat.id()),
                            severity=rule.severity,
                            description=f"Polygon area {area_m2:.2f} m² < {min_area:.2f} m² [{measurer.label}]",
                            orig_geom=drop_zm(geom),
                        )
                    )
        return errors


@RuleRegistry.register
class MinVertexAngleRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MIN_VERTEX_ANGLE",
        display_name="[General] Minimum Vertex Angle (No Sharp Spikes)",
        category="GENERAL",
        target_categories=("LINE", "POLYGON"),
        default_tolerance=0.0,
        default_severity="WARNING",
        description=(
            "Detects sharp bends or spike vertices where the interior angle between consecutive segments is smaller "
            "than the configured threshold. Example: detecting acute coastline or boundary spikes with angle < 60°."
        ),
        aliases=("SHARP_ANGLE", "SPIKE_VERTEX"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="min_angle_deg",
                label="Min Interior Angle",
                param_type="float",
                default=60.0,
                unit="°",
                min_val=1.0,
                max_val=179.0,
                decimals=1,
                step=5.0,
                tooltip="Flag any vertex whose interior bend angle is strictly less than this angle in degrees (e.g. 60°).",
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
        on_sub = getattr(rule, "_on_subprogress", None)
        min_angle = max(0.1, min(179.9, float(rule.params.get("min_angle_deg", 60.0))))
        total_feats = max(1, int(layer_a.featureCount()))
        processed = 0

        req = QgsFeatureRequest().setSubsetOfAttributes([])
        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                break
            processed += 1
            if on_sub and (processed % 2000 == 0 or processed == total_feats):
                on_sub(
                    min(1.0, processed / total_feats),
                    f"{rule.target_layer}: checking vertex angles ({processed:,}/{total_feats:,})...",
                )
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            g_m = ctx.forward(geom)
            if g_m.isEmpty():
                continue

            gtype = QgsWkbTypes.geometryType(g_m.wkbType())
            chains: List[Tuple[List[QgsPointXY], bool]] = []

            if gtype == QgsWkbTypes.GeometryType.LineGeometry:
                polys = g_m.asMultiPolyline() if g_m.isMultipart() else [g_m.asPolyline()]
                for pl in polys:
                    if len(pl) >= 3:
                        is_closed = pl[0].distance(pl[-1]) <= 1e-9
                        chains.append((pl[:-1] if is_closed else pl, is_closed))
            elif gtype == QgsWkbTypes.GeometryType.PolygonGeometry:
                mpoly = g_m.asMultiPolygon() if g_m.isMultipart() else [g_m.asPolygon()]
                for poly in mpoly:
                    for ring in poly:
                        if len(ring) >= 4:
                            # Polygon rings repeat first point at end
                            chains.append((ring[:-1], True))

            for pts, is_closed in chains:
                n = len(pts)
                if n < 3:
                    continue
                indices = range(n) if is_closed else range(1, n - 1)
                for idx in indices:
                    p_prev = pts[(idx - 1) % n]
                    p_curr = pts[idx]
                    p_next = pts[(idx + 1) % n]
                    angle = _vertex_angle_deg(p_prev, p_curr, p_next)
                    if angle is not None and angle < min_angle:
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="MIN_VERTEX_ANGLE",
                                feature_id=str(feat.id()),
                                severity=rule.severity,
                                description=f"Sharp vertex angle {angle:.1f}° is below minimum threshold ({min_angle:.1f}°)",
                                metric_geom=QgsGeometry.fromPointXY(p_curr),
                            )
                        )
        return errors


@RuleRegistry.register
class MinFeatureSpacingRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MIN_FEATURE_SPACING",
        display_name="[General] Minimum Feature Spacing (Proximity)",
        category="GENERAL",
        target_categories=("LINE", "POLYGON"),
        default_tolerance=0.0,
        default_severity="WARNING",
        description=(
            "Detects pairs of distinct features whose minimum edge-to-edge distance is greater than zero "
            "but smaller than the configured spacing threshold. Example: parallel roads/railways < 25 m apart "
            "or clustered ponds/swamps < 25 m apart that should be collapsed or aggregated."
        ),
        aliases=("MIN_SPACING", "FEATURE_PROXIMITY"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="min_distance",
                label="Min Spacing",
                param_type="float",
                default=25.0,
                unit="m",
                min_val=0.01,
                max_val=1e6,
                decimals=2,
                step=5.0,
                tooltip="Flag distinct feature pairs closer than this metric edge-to-edge distance (e.g. 25 m).",
            ),
            ParamSpec(
                key="same_attribute_field",
                label="Same Attribute Field",
                param_type="field_single",
                default="",
                tooltip="Optional: only flag nearby pairs that share the same value in this attribute field (leave blank to check all pairs).",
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
        on_sub = getattr(rule, "_on_subprogress", None)
        min_dist = max(1e-4, float(rule.params.get("min_distance", 25.0)))
        attr_field = str(rule.params.get("same_attribute_field", "") or "").strip()

        attr_idx = -1
        if attr_field:
            attr_idx = layer_a.fields().indexFromName(attr_field)
            if attr_idx < 0:
                log_warning(f"MIN_FEATURE_SPACING: attribute field '{attr_field}' not found on {rule.target_layer}; checking all pairs.")

        req = QgsFeatureRequest()
        if attr_idx >= 0:
            req.setSubsetOfAttributes([attr_idx])
        else:
            req.setSubsetOfAttributes([])

        geoms: Dict[int, QgsGeometry] = {}
        attr_vals: Dict[int, str] = {}
        index = QgsSpatialIndex()
        total_feats = max(1, int(layer_a.featureCount()))
        loaded = 0

        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                return errors
            loaded += 1
            if on_sub and (loaded % 2500 == 0 or loaded == total_feats):
                on_sub(
                    0.25 * min(1.0, loaded / total_feats),
                    f"{rule.target_layer}: indexing {loaded:,}/{total_feats:,} features...",
                )
            g = feat.geometry()
            if not g or g.isNull() or g.isEmpty():
                continue
            g_m = ctx.forward(g)
            if g_m.isEmpty():
                continue
            fid = feat.id()
            geoms[fid] = g_m
            if attr_idx >= 0:
                val = feat.attribute(attr_idx)
                attr_vals[fid] = "" if val is None else str(val).strip()
            idx_feat = QgsFeature(fid)
            idx_feat.setGeometry(g_m)
            index.addFeature(idx_feat)

        fids = sorted(geoms.keys())
        if len(fids) < 2:
            return errors

        def _worker(chunk_fids: List[int], stop_ev) -> List[Tuple[int, int, float, QgsGeometry]]:
            hits: List[Tuple[int, int, float, QgsGeometry]] = []
            for fid_a in chunk_fids:
                if stop_ev.is_set():
                    break
                ga = geoms[fid_a]
                bb = ga.boundingBox()
                search_rect = QgsRectangle(
                    bb.xMinimum() - min_dist,
                    bb.yMinimum() - min_dist,
                    bb.xMaximum() + min_dist,
                    bb.yMaximum() + min_dist,
                )
                for fid_b in index.intersects(search_rect):
                    if fid_b <= fid_a:
                        continue
                    if attr_idx >= 0 and attr_vals.get(fid_a) != attr_vals.get(fid_b):
                        continue
                    gb = geoms[fid_b]
                    dist = ga.distance(gb)
                    if 0.0 < dist < min_dist:
                        conn = ga.shortestLine(gb)
                        if conn and not conn.isEmpty():
                            hits.append((fid_a, fid_b, dist, conn))
            return hits

        def _on_chunk_done(done: int, total: int, _chunk):
            if on_sub and total > 0:
                on_sub(
                    0.25 + 0.75 * min(1.0, done / total),
                    f"{rule.target_layer}: checking spacing ({done:,}/{total:,} features)...",
                )

        raw_hits = run_parallel_chunks(
            fids,
            _worker,
            is_cancelled,
            on_chunk_done=_on_chunk_done if on_sub else None,
        )

        for fid_a, fid_b, dist, conn_m in raw_hits:
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="MIN_FEATURE_SPACING",
                    feature_id=str(fid_a),
                    ref_feature_id=str(fid_b),
                    severity=rule.severity,
                    description=f"Feature spacing {dist:.2f} m between FID {fid_a} and FID {fid_b} is below minimum ({min_dist:.2f} m)",
                    metric_geom=conn_m,
                )
            )
        return errors
