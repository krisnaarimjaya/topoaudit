"""
topology/rules_line.py
PyQGIS Native Line topology rules using QgsSpatialIndex (C++ R-tree):
- Must Not Have Dangles (with T-junction awareness)
- Must Not Have Pseudo Nodes (R-tree + Union-Find clustering, no grid boundary bug)
- Must Not Intersect (crossings, T-junction interior touches, and overlap segments)
- Must Not Overlap (exploded single-part overlap segments)
- Must Not Self-Intersect (segment-level exact crossing points + self-overlap segments)
- Must Not Self-Overlap (segment-level + native mergeLines, zero Shapely dependency)
"""

from collections import defaultdict
from typing import Callable, Dict, List, Optional, Set, Tuple

from qgis.core import (
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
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


def _extract_polylines(geom: QgsGeometry) -> List[List[QgsPointXY]]:
    """Extract list of vertex sequences from a 2D LineString or MultiLineString."""
    if not geom or geom.isEmpty():
        return []
    if geom.isMultipart():
        return [pl for pl in geom.asMultiPolyline() if len(pl) >= 2]
    pl = geom.asPolyline()
    return [pl] if len(pl) >= 2 else []


def _extract_endpoints(geom: QgsGeometry) -> List[Tuple[float, float]]:
    """Extract all (x, y) start and end points of every polyline part."""
    eps: List[Tuple[float, float]] = []
    for pl in _extract_polylines(geom):
        eps.append((pl[0].x(), pl[0].y()))
        eps.append((pl[-1].x(), pl[-1].y()))
    return eps


def _is_near_any(x: float, y: float, pts: List[Tuple[float, float]], tol_sq: float) -> bool:
    for px, py in pts:
        dx = x - px
        dy = y - py
        if (dx * dx + dy * dy) <= tol_sq:
            return True
    return False


def _merge_line_geoms(segs: List[QgsGeometry], tol: float) -> List[QgsGeometry]:
    """Merge contiguous line segments and return exploded single-part LineStrings > tol."""
    if not segs:
        return []
    if len(segs) == 1:
        return [segs[0]] if segs[0].length() > tol else []
    collected = QgsGeometry.collectGeometry(segs)
    merged = collected.mergeLines()
    return [p for p in explode_geometry(merged, QgsWkbTypes.LineGeometry) if p.length() > tol]


def _load_metric_lines(
    layer: QgsVectorLayer,
    ctx,
    is_cancelled: Callable[[], bool],
) -> Tuple[Dict[int, QgsGeometry], QgsSpatialIndex]:
    """Load all non-empty 2D metric line geometries and build a C++ QgsSpatialIndex."""
    geoms: Dict[int, QgsGeometry] = {}
    index = QgsSpatialIndex()
    for feat in layer.getFeatures():
        if is_cancelled():
            break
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
    return geoms, index


# ==============================================================================
# 1. Must Not Have Dangles
# ==============================================================================

@RuleRegistry.register
class LineDanglesRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MUST_NOT_HAVE_DANGLES",
        display_name="[Line] Must Not Have Dangles",
        category="LINE",
        target_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description="Detects free line endpoints (dangles) not connected to any other line endpoint or interior (T-junction aware).",
        aliases=("LINE_DANGLE",),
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

        geoms, line_index = _load_metric_lines(layer_a, ctx, is_cancelled)
        if not geoms:
            return errors

        for fid, geom in geoms.items():
            if is_cancelled():
                break

            polylines = _extract_polylines(geom)
            for p_idx, pl in enumerate(polylines):
                p_start = pl[0]
                p_end = pl[-1]

                # Closed loop has no dangles
                dx = p_start.x() - p_end.x()
                dy = p_start.y() - p_end.y()
                if (dx * dx + dy * dy) <= tol_sq:
                    continue

                for ep_label, pt in (("Start", p_start), ("End", p_end)):
                    pt_geom = QgsGeometry.fromPointXY(pt)
                    rect = QgsRectangle(pt.x() - tol, pt.y() - tol, pt.x() + tol, pt.y() + tol)
                    connected = False

                    for other_fid in line_index.intersects(rect):
                        if other_fid == fid:
                            continue
                        if geoms[other_fid].distance(pt_geom) <= tol:
                            connected = True
                            break

                    # Also check if connected to another part of the same multipart feature
                    if not connected and len(polylines) > 1:
                        for q_idx, other_pl in enumerate(polylines):
                            if q_idx == p_idx:
                                continue
                            other_part = QgsGeometry.fromPolylineXY(other_pl)
                            if other_part.distance(pt_geom) <= tol:
                                connected = True
                                break

                    if not connected:
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="LINE_DANGLE",
                                feature_id=fid,
                                severity=rule.severity,
                                description=f"Dangling endpoint ({ep_label}) not connected to network.",
                                metric_geom=pt_geom,
                            )
                        )

        return errors


# ==============================================================================
# 2. Must Not Have Pseudo Nodes
# ==============================================================================

@RuleRegistry.register
class LinePseudoNodesRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="LINE_MUST_NOT_HAVE_PSEUDO_NODES",
        display_name="[Line] Must Not Have Pseudo Nodes",
        category="LINE",
        target_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description="Detects pseudo nodes where exactly 2 lines meet with no branching, using R-tree clustering (no grid boundary artifacts).",
        aliases=("MUST_NOT_HAVE_PSEUDO_NODES", "MUST_NOT_HAVE_PSEUDOS"),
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

        geoms, line_index = _load_metric_lines(layer_a, ctx, is_cancelled)
        if not geoms:
            return errors

        # Index every endpoint in a dedicated QgsSpatialIndex
        endpoints: List[Tuple[int, float, float]] = []
        ep_index = QgsSpatialIndex()

        for fid, geom in geoms.items():
            if is_cancelled():
                return errors
            for pl in _extract_polylines(geom):
                for pt in (pl[0], pl[-1]):
                    ep_id = len(endpoints)
                    endpoints.append((fid, pt.x(), pt.y()))
                    idx_f = QgsFeature(ep_id)
                    idx_f.setGeometry(QgsGeometry.fromPointXY(pt))
                    ep_index.addFeature(idx_f)

        n_eps = len(endpoints)
        if n_eps < 2:
            return errors

        # Union-Find clustering within exact radius tol (immune to grid boundary splits)
        parent = list(range(n_eps))

        def find(a: int) -> int:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for ep_id in range(n_eps):
            if is_cancelled():
                return errors
            _, x, y = endpoints[ep_id]
            rect = QgsRectangle(x - tol, y - tol, x + tol, y + tol)
            for other_id in ep_index.intersects(rect):
                if other_id <= ep_id:
                    continue
                _, ox, oy = endpoints[other_id]
                dx = x - ox
                dy = y - oy
                if (dx * dx + dy * dy) <= tol_sq:
                    union(ep_id, other_id)

        clusters: Dict[int, List[int]] = defaultdict(list)
        for ep_id in range(n_eps):
            clusters[find(ep_id)].append(ep_id)

        for members in clusters.values():
            if is_cancelled():
                break
            # Must connect exactly 2 endpoints from 2 distinct features
            if len(members) != 2:
                continue
            f1, x1, y1 = endpoints[members[0]]
            f2, x2, y2 = endpoints[members[1]]
            if f1 == f2:
                continue

            nx = (x1 + x2) * 0.5
            ny = (y1 + y2) * 0.5
            pt_geom = QgsGeometry.fromPointXY(QgsPointXY(nx, ny))
            rect = QgsRectangle(nx - tol, ny - tol, nx + tol, ny + tol)

            # Exclude T-junctions where a 3rd line passes through this point
            is_junction = False
            for other_fid in line_index.intersects(rect):
                if other_fid == f1 or other_fid == f2:
                    continue
                if geoms[other_fid].distance(pt_geom) <= tol:
                    is_junction = True
                    break

            if is_junction:
                continue

            fid_a, fid_b = (f1, f2) if f1 < f2 else (f2, f1)
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="LINE_MUST_NOT_HAVE_PSEUDO_NODES",
                    feature_id=fid_a,
                    ref_feature_id=fid_b,
                    severity=rule.severity,
                    description=f"Pseudo node: exactly 2 lines meet (FID {fid_a} & FID {fid_b}) with no branch.",
                    metric_geom=pt_geom,
                )
            )

        return errors


# ==============================================================================
# 3. Must Not Intersect (Crossings + Interior Touches + Overlap Segments)
# ==============================================================================

@RuleRegistry.register
class LineIntersectRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="LINE_MUST_NOT_INTERSECT",
        display_name="[Line] Must Not Intersect",
        category="LINE",
        target_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description="Detects line-to-line crossings, interior T-touches, and overlapping segments (matches ArcGIS Pro Must Not Intersect).",
        aliases=("LINE_INTERSECT", "LINE_INTERSECTION"),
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

        geoms, line_index = _load_metric_lines(layer_a, ctx, is_cancelled)
        if not geoms:
            return errors

        endpoints_map: Dict[int, List[Tuple[float, float]]] = {
            fid: _extract_endpoints(g) for fid, g in geoms.items()
        }

        for fid_a, geom_a in geoms.items():
            if is_cancelled():
                break

            candidates = [fb for fb in line_index.intersects(geom_a.boundingBox()) if fb > fid_a]
            if not candidates:
                continue

            engine_a = QgsGeometry.createGeometryEngine(geom_a.constGet())
            engine_a.prepareGeometry()
            eps_a = endpoints_map[fid_a]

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

                    # 1. Line overlap parts (reported as LineString errors, just like ArcGIS Pro)
                    line_parts = explode_geometry(inter, QgsWkbTypes.LineGeometry)
                    overlap_segs = _merge_line_geoms(line_parts, tol)
                    for seg in overlap_segs:
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="LINE_INTERSECTION",
                                feature_id=fid_a,
                                ref_feature_id=fid_b,
                                severity=rule.severity,
                                description=f"Line overlaps/intersects FID {fid_b} along {seg.length():.3f} m",
                                metric_geom=seg,
                            )
                        )

                    # 2. Point intersection parts
                    # Default (ArcGIS Pro 'Must Not Intersect'): interior-interior crossings only
                    # (excludes endpoint-endpoint and endpoint-interior T-touches).
                    # Set params={'include_touch_interior': True} for 'Must Not Intersect Or Touch Interior'.
                    include_touch_interior = bool(rule.params.get("include_touch_interior", False))
                    eps_b = endpoints_map[fid_b]
                    for pt_geom in explode_geometry(inter, QgsWkbTypes.PointGeometry):
                        # Skip points already covered by a 1D overlap segment
                        if any(ov.distance(pt_geom) <= tol for ov in overlap_segs):
                            continue
                        pt = pt_geom.asPoint()
                        is_ep_a = _is_near_any(pt.x(), pt.y(), eps_a, tol_sq)
                        is_ep_b = _is_near_any(pt.x(), pt.y(), eps_b, tol_sq)
                        if include_touch_interior:
                            if is_ep_a and is_ep_b:
                                continue
                        else:
                            if is_ep_a or is_ep_b:
                                continue
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="LINE_INTERSECTION",
                                feature_id=fid_a,
                                ref_feature_id=fid_b,
                                severity=rule.severity,
                                description=f"Line intersects FID {fid_b} at interior point",
                                metric_geom=pt_geom,
                            )
                        )
                except Exception:
                    continue

        return errors


# ==============================================================================
# 4. Must Not Overlap (Line-to-Line)
# ==============================================================================

@RuleRegistry.register
class LineOverlapRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="LINE_MUST_NOT_OVERLAP",
        display_name="[Line] Must Not Overlap",
        category="LINE",
        target_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description="Detects overlapping segments between line features and explodes disjoint overlap segments.",
        aliases=("LINE_OVERLAP",),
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

        geoms, line_index = _load_metric_lines(layer_a, ctx, is_cancelled)
        if not geoms:
            return errors

        for fid_a, geom_a in geoms.items():
            if is_cancelled():
                break

            candidates = [fb for fb in line_index.intersects(geom_a.boundingBox()) if fb > fid_a]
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
                    line_parts = explode_geometry(inter, QgsWkbTypes.LineGeometry)
                    for seg in _merge_line_geoms(line_parts, tol):
                        errors.append(
                            make_error(
                                ctx=ctx,
                                source_name=source_name,
                                source_path=source_path,
                                layer_name=rule.target_layer,
                                rule_type="LINE_OVERLAP",
                                feature_id=fid_a,
                                ref_feature_id=fid_b,
                                severity=rule.severity,
                                description=f"Line overlaps FID {fid_b} along {seg.length():.3f} m",
                                metric_geom=seg,
                            )
                        )
                except Exception:
                    continue

        return errors


# ==============================================================================
# Helper for Segment-Level Self-Intersection / Self-Overlap
# ==============================================================================

def _analyze_self_intersections(
    g_metric: QgsGeometry,
    tol: float,
) -> Tuple[List[QgsGeometry], List[QgsGeometry]]:
    """
    Analyze a single line feature at segment level using a local QgsSpatialIndex.
    Returns (point_errors, overlap_line_errors):
    - Ignores normal shared vertex between adjacent segments.
    - Ignores closing vertex of a closed ring (start == end).
    - Ignores pure endpoint-to-endpoint touches between parts of a multipart line.
    """
    tol_sq = tol * tol
    polylines = _extract_polylines(g_metric)
    if not polylines:
        return [], []

    # Build flat list of 2-point segments: (part_idx, seg_idx, part_n_segs, is_closed, seg_geom, p1, p2)
    segments = []
    seg_index = QgsSpatialIndex()

    for p_idx, pl in enumerate(polylines):
        n_segs = len(pl) - 1
        if n_segs < 1:
            continue
        dx = pl[0].x() - pl[-1].x()
        dy = pl[0].y() - pl[-1].y()
        is_closed = (dx * dx + dy * dy) <= tol_sq

        for s_idx in range(n_segs):
            p1, p2 = pl[s_idx], pl[s_idx + 1]
            seg_geom = QgsGeometry.fromPolylineXY([p1, p2])
            if seg_geom.isEmpty() or seg_geom.length() == 0.0:
                continue
            sid = len(segments)
            segments.append((p_idx, s_idx, n_segs, is_closed, seg_geom, p1, p2))
            idx_f = QgsFeature(sid)
            idx_f.setGeometry(seg_geom)
            seg_index.addFeature(idx_f)

    if len(segments) < 2:
        return [], []

    # Part endpoints for filtering pure endpoint-endpoint touches across parts
    part_endpoints = [
        [(pl[0].x(), pl[0].y()), (pl[-1].x(), pl[-1].y())]
        for pl in polylines
    ]

    raw_points: List[Tuple[float, float]] = []
    overlap_segs: List[QgsGeometry] = []

    for i, (pa, sa, na, closed_a, ga, p1a, p2a) in enumerate(segments):
        candidates = [j for j in seg_index.intersects(ga.boundingBox()) if j > i]
        for j in candidates:
            pb, sb, nb, closed_b, gb, p1b, p2b = segments[j]

            same_part = (pa == pb)
            is_adjacent = same_part and (
                (sb == sa + 1) or (closed_a and sa == 0 and sb == na - 1)
            )

            try:
                if not ga.intersects(gb):
                    continue
                inter = ga.intersection(gb)
                if not inter or inter.isEmpty():
                    continue

                # 1D self-overlap (even between adjacent segments folding back!)
                for lp in explode_geometry(inter, QgsWkbTypes.LineGeometry):
                    if lp.length() > tol:
                        overlap_segs.append(lp)

                # 0D self-intersection point (skip normal shared vertex of adjacent segments)
                if not is_adjacent:
                    for pt_g in explode_geometry(inter, QgsWkbTypes.PointGeometry):
                        pt = pt_g.asPoint()
                        # ArcGIS Pro 'Must Not Self-Intersect' allows endpoint touches
                        # (closed loops, P-loops, multipart endpoint touches); only interior-interior
                        # crossings and self-overlaps are errors.
                        if (
                            _is_near_any(pt.x(), pt.y(), part_endpoints[pa], tol_sq)
                            or _is_near_any(pt.x(), pt.y(), part_endpoints[pb], tol_sq)
                        ):
                            continue
                        # Deduplicate intersection points within tolerance
                        if not _is_near_any(pt.x(), pt.y(), raw_points, tol_sq):
                            raw_points.append((pt.x(), pt.y()))
            except Exception:
                continue

    merged_overlaps = _merge_line_geoms(overlap_segs, tol)
    # Exclude 0D points that already lie on a reported 1D self-overlap segment
    pt_geoms = []
    for x, y in raw_points:
        pg = QgsGeometry.fromPointXY(QgsPointXY(x, y))
        if any(ov.distance(pg) <= tol for ov in merged_overlaps):
            continue
        pt_geoms.append(pg)
    return pt_geoms, merged_overlaps


# ==============================================================================
# 5. Must Not Self-Intersect
# ==============================================================================

@RuleRegistry.register
class LineSelfIntersectRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MUST_NOT_SELF_INTERSECT",
        display_name="[Line] Must Not Self-Intersect",
        category="LINE",
        target_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description="Detects exact self-intersection points and folded-back self-overlap segments (ignores valid closed loops and multipart endpoint touches).",
        aliases=("LINE_SELF_INTERSECT",),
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

        for feat in layer_a.getFeatures():
            if is_cancelled():
                break
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            g_metric = drop_zm(ctx.forward(geom))
            # Fast path: simple geometries cannot self-intersect
            if g_metric.isSimple():
                continue

            fid = feat.id()
            pt_errs, ov_errs = _analyze_self_intersections(g_metric, tol)

            for pt_g in pt_errs:
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="LINE_SELF_INTERSECT",
                        feature_id=fid,
                        severity=rule.severity,
                        description="Line self-intersects at point.",
                        metric_geom=pt_g,
                    )
                )

            for ov_g in ov_errs:
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="LINE_SELF_INTERSECT",
                        feature_id=fid,
                        severity=rule.severity,
                        description=f"Line self-intersects/overlaps itself along {ov_g.length():.3f} m.",
                        metric_geom=ov_g,
                    )
                )

        return errors


# ==============================================================================
# 6. Must Not Self-Overlap
# ==============================================================================

@RuleRegistry.register
class LineSelfOverlapRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="LINE_MUST_NOT_SELF_OVERLAP",
        display_name="[Line] Must Not Self-Overlap",
        category="LINE",
        target_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description="Detects line segments that fold back and overlap themselves (uses native mergeLines, zero Shapely dependency).",
        aliases=("LINE_SELF_OVERLAP",),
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

        for feat in layer_a.getFeatures():
            if is_cancelled():
                break
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            g_metric = drop_zm(ctx.forward(geom))
            if g_metric.isSimple():
                continue

            fid = feat.id()
            _, ov_errs = _analyze_self_intersections(g_metric, tol)
            for ov_g in ov_errs:
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="LINE_SELF_OVERLAP",
                        feature_id=fid,
                        severity=rule.severity,
                        description=f"Line folds back / self-overlaps along {ov_g.length():.3f} m.",
                        metric_geom=ov_g,
                    )
                )

        return errors
