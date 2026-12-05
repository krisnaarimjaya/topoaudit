"""
topology/rules_line.py
PyQGIS Native Line topology rules using QgsSpatialIndex (C++ R-tree):
- Must Not Have Dangles (with T-junction awareness)
- Must Not Have Pseudo Nodes (R-tree + Union-Find clustering, no grid boundary bug)
- Must Not Intersect (crossings, T-junction interior touches, and overlap segments)
- Must Not Overlap (exploded single-part overlap segments)
- Must Not Self-Intersect (segment-level exact crossing points + self-overlap segments)
- Must Not Self-Overlap (segment-level + native mergeLines)
"""

from collections import defaultdict
from typing import Callable, Dict, List, Optional, Set, Tuple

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

from ..core.crs_utils import build_metric_context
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
    return [p for p in explode_geometry(merged, QgsWkbTypes.GeometryType.LineGeometry) if p.length() > tol]


def _resolve_field_names(layer: QgsVectorLayer, raw_fields: str) -> List[str]:
    """Resolve comma-separated field names case-insensitively against layer.fields()."""
    if not raw_fields or not str(raw_fields).strip():
        return []
    lookup = {f.name().lower(): f.name() for f in layer.fields()}
    resolved: List[str] = []
    for token in str(raw_fields).split(","):
        t = token.strip().lower()
        if t and t in lookup and lookup[t] not in resolved:
            resolved.append(lookup[t])
    return resolved


def _load_metric_lines(
    layer: QgsVectorLayer,
    ctx,
    is_cancelled: Callable[[], bool],
    attr_fields: Optional[List[str]] = None,
) -> Tuple[Dict[int, QgsGeometry], QgsSpatialIndex, Dict[int, Tuple]]:
    """Load all non-empty 2D metric line geometries, spatial index, and optional attribute tuples."""
    geoms: Dict[int, QgsGeometry] = {}
    attrs: Dict[int, Tuple] = {}
    index = QgsSpatialIndex()
    fields_to_read = attr_fields or []

    req = QgsFeatureRequest()
    if fields_to_read:
        req.setSubsetOfAttributes([layer.fields().indexOf(fn) for fn in fields_to_read])
    else:
        req.setSubsetOfAttributes([])

    for feat in layer.getFeatures(req):
        if is_cancelled():
            break
        geom = feat.geometry()
        if not geom or geom.isNull() or geom.isEmpty():
            continue
        fid = feat.id()
        # ctx.forward() already returns an isolated 2D clone (Z/M dropped)
        g_metric = ctx.forward(geom)
        if g_metric.isEmpty():
            continue
        geoms[fid] = g_metric
        if fields_to_read:
            attrs[fid] = tuple(feat[fn] for fn in fields_to_read)
        idx_feat = QgsFeature(fid)
        idx_feat.setGeometry(g_metric)
        index.addFeature(idx_feat)
    return geoms, index, attrs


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
        description=(
            "Detects free line endpoints (dangles) not connected to another line. "
            "Example: a river tributary or road segment stopping 1.5 m short of the main network (undershoot). "
            "Set Search Radius > 0 (e.g. 2.5 m) to ignore natural headwaters or dead-end streets."
        ),
        aliases=("LINE_DANGLE",),
        auto_generate=True,
        param_specs=(
            ParamSpec(
                key="search_radius",
                label="Search Radius (Undershoot)",
                param_type="float",
                default=0.0,
                unit="m",
                min_val=0.0,
                max_val=10000.0,
                decimals=2,
                step=0.5,
                tooltip="0 = flag all free endpoints. > 0 (e.g. 2.5 m) = flag only free endpoints within this distance of another line (ignores natural headwaters/dead-ends).",
            ),
            ParamSpec(
                key="max_overshoot",
                label="Max Overshoot Length",
                param_type="float",
                default=0.0,
                unit="m",
                min_val=0.0,
                max_val=10000.0,
                decimals=2,
                step=0.5,
                tooltip="0 = disabled. > 0 (e.g. 2.5 m) = also flag short dangling overshoot tails whose length <= this threshold (when their other end is connected).",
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
        search_radius = max(0.0, float(rule.params.get("search_radius", 0.0)))
        max_overshoot = max(0.0, float(rule.params.get("max_overshoot", 0.0)))

        geoms, line_index, _ = _load_metric_lines(layer_a, ctx, is_cancelled)
        if not geoms:
            return errors

        query_r = max(tol, search_radius)

        def _min_dist_to_network(
            pt_xy: QgsPointXY,
            pt_geom: QgsGeometry,
            fid: int,
            part_geoms: Optional[List[QgsGeometry]],
            part_bboxes: Optional[List[QgsRectangle]],
            p_idx: int,
        ) -> Optional[float]:
            """
            Single-pass R-tree + bbox-filtered distance lookup within query_r.
            Returns 0.0 immediately when connected (<= tol), or min_dist (<= query_r), or None.
            """
            px, py = pt_xy.x(), pt_xy.y()
            rect = QgsRectangle(px - query_r, py - query_r, px + query_r, py + query_r)
            min_d: Optional[float] = None

            for other_fid in line_index.intersects(rect):
                if other_fid == fid:
                    continue
                d = geoms[other_fid].distance(pt_geom)
                if d <= tol:
                    return 0.0
                if d <= query_r and (min_d is None or d < min_d):
                    min_d = d

            # Also check other parts of the same multipart feature (pre-cached geoms + bbox rejection)
            if part_geoms is not None and part_bboxes is not None:
                for q_idx, obb in enumerate(part_bboxes):
                    if q_idx == p_idx or not obb.intersects(rect):
                        continue
                    d = part_geoms[q_idx].distance(pt_geom)
                    if d <= tol:
                        return 0.0
                    if d <= query_r and (min_d is None or d < min_d):
                        min_d = d

            return min_d

        on_status = getattr(rule, "_on_status", None)
        on_sub = getattr(rule, "_on_subprogress", None)
        fids = list(geoms.keys())

        def _worker(chunk_fids, stop_event):
            local_hits = []
            for fid in chunk_fids:
                if stop_event.is_set():
                    break
                geom = geoms[fid]
                polylines = _extract_polylines(geom)
                if len(polylines) > 1:
                    part_geoms: Optional[List[QgsGeometry]] = [QgsGeometry.fromPolylineXY(pl) for pl in polylines]
                    part_bboxes: Optional[List[QgsRectangle]] = [pg.boundingBox() for pg in part_geoms]
                else:
                    part_geoms = None
                    part_bboxes = None

                for p_idx, pl in enumerate(polylines):
                    p_start = pl[0]
                    p_end = pl[-1]

                    dx = p_start.x() - p_end.x()
                    dy = p_start.y() - p_end.y()
                    if (dx * dx + dy * dy) <= tol_sq:
                        continue

                    pt_start_g = QgsGeometry.fromPointXY(p_start)
                    pt_end_g = QgsGeometry.fromPointXY(p_end)
                    start_d = _min_dist_to_network(p_start, pt_start_g, fid, part_geoms, part_bboxes, p_idx)
                    end_d = _min_dist_to_network(p_end, pt_end_g, fid, part_geoms, part_bboxes, p_idx)
                    start_conn = (start_d is not None and start_d <= tol)
                    end_conn = (end_d is not None and end_d <= tol)
                    part_len: Optional[float] = None

                    for ep_label, pt_geom, ep_d, is_conn, other_conn in (
                        ("Start", pt_start_g, start_d, start_conn, end_conn),
                        ("End", pt_end_g, end_d, end_conn, start_conn),
                    ):
                        if is_conn:
                            continue

                        if search_radius <= 0.0 and max_overshoot <= 0.0:
                            local_hits.append((fid, f"Dangling endpoint ({ep_label}) not connected to network.", pt_geom))
                            continue

                        flagged = False
                        if search_radius > 0.0 and ep_d is not None and ep_d > tol and ep_d <= search_radius:
                            local_hits.append(
                                (fid, f"Undershoot dangle ({ep_label}): {ep_d:.3f} m from nearest line (<= {search_radius:g} m).", pt_geom)
                            )
                            flagged = True

                        if not flagged and max_overshoot > 0.0 and other_conn:
                            if part_len is None:
                                part_len = (
                                    part_geoms[p_idx].length()
                                    if part_geoms is not None
                                    else QgsGeometry.fromPolylineXY(pl).length()
                                )
                            if part_len <= max_overshoot:
                                local_hits.append(
                                    (fid, f"Overshoot dangle ({ep_label}): short tail {part_len:.3f} m (<= {max_overshoot:g} m).", pt_geom)
                                )
            return local_hits

        def _on_chunk_done(done_cnt: int, total_cnt: int, chunk_hits: list):
            for fid, desc, pt_geom in chunk_hits:
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="LINE_DANGLE",
                        feature_id=fid,
                        severity=rule.severity,
                        description=desc,
                        metric_geom=pt_geom,
                    )
                )
            if on_sub or on_status:
                msg = (
                    f"{rule.target_layer} (MUST_NOT_HAVE_DANGLES): checked {done_cnt:,} / {total_cnt:,} "
                    f"lines ({len(errors):,} dangle(s))..."
                )
                if on_sub:
                    on_sub(0.25 + 0.75 * (done_cnt / max(1, total_cnt)), msg)
                elif on_status:
                    on_status(msg)

        run_parallel_chunks(fids, _worker, is_cancelled, on_chunk_done=_on_chunk_done)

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
        description=(
            "Detects unnecessary split points where exactly two line segments meet without branching. "
            "Example: a continuous road or river split in the middle with identical attributes. "
            "Use Attribute Fields to allow splits where road names or classes change."
        ),
        aliases=("MUST_NOT_HAVE_PSEUDO_NODES", "MUST_NOT_HAVE_PSEUDOS"),
        auto_generate=True,
        param_specs=(
            ParamSpec(
                key="attribute_fields",
                label="Ignore If Attributes Differ",
                param_type="field_multi",
                default="",
                placeholder="Select attribute field(s)...",
                tooltip="Select one or more attribute fields. Meeting lines with different values in any selected field are NOT flagged as pseudo nodes.",
            ),
            ParamSpec(
                key="ignore_closed_loops",
                label="Ignore 2-Feature Closed Loops",
                param_type="bool",
                default=False,
                tooltip="Skip pseudo nodes formed by 2 lines that meet at both ends to form a closed ring.",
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
        attr_fields = _resolve_field_names(layer_a, rule.params.get("attribute_fields", ""))
        ignore_closed_loops = bool(rule.params.get("ignore_closed_loops", False))

        geoms, line_index, attrs = _load_metric_lines(layer_a, ctx, is_cancelled, attr_fields=attr_fields)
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

        # Track pair meeting counts for optional ignore_closed_loops (2-feature rings meet twice)
        pair_meet_counts: Dict[Tuple[int, int], int] = defaultdict(int)
        if ignore_closed_loops:
            for members in clusters.values():
                if len(members) == 2:
                    a, b = endpoints[members[0]][0], endpoints[members[1]][0]
                    if a != b:
                        pair_meet_counts[(a, b) if a < b else (b, a)] += 1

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

            fid_a, fid_b = (f1, f2) if f1 < f2 else (f2, f1)
            if ignore_closed_loops and pair_meet_counts[(fid_a, fid_b)] >= 2:
                continue
            if attr_fields and attrs.get(fid_a) != attrs.get(fid_b):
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
        description=(
            "Detects lines that cross or overlap other lines without a proper junction node. "
            "Example: two roads or contour lines crossing each other without being split at the intersection."
        ),
        aliases=("LINE_INTERSECT", "LINE_INTERSECTION"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="include_touch_interior",
                label="Include Interior T-Touches",
                param_type="bool",
                default=False,
                tooltip="Also flag T-junctions where a line endpoint touches the middle of another line without splitting it.",
            ),
            ParamSpec(
                key="z_level_field",
                label="Grade / Z-Level Field",
                param_type="field_single",
                default="",
                placeholder="(None)",
                tooltip="Optional bridge/overpass elevation field. Crossings between lines with different non-null values in this field are ignored.",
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
        z_fields = _resolve_field_names(layer_a, rule.params.get("z_level_field", ""))[:1]

        geoms, line_index, z_attrs = _load_metric_lines(layer_a, ctx, is_cancelled, attr_fields=z_fields)
        if not geoms:
            return errors

        on_status = getattr(rule, "_on_status", None)
        on_sub = getattr(rule, "_on_subprogress", None)
        include_touch_interior = bool(rule.params.get("include_touch_interior", False))
        endpoints_map: Dict[int, List[Tuple[float, float]]] = {
            fid: _extract_endpoints(g) for fid, g in geoms.items()
        }
        fids = list(geoms.keys())

        def _worker(chunk_fids, stop_event):
            local_hits = []
            for fid_a in chunk_fids:
                if stop_event.is_set():
                    break
                geom_a = geoms[fid_a]
                candidates = [fb for fb in line_index.intersects(geom_a.boundingBox()) if fb > fid_a]
                if not candidates:
                    continue

                engine_a = QgsGeometry.createGeometryEngine(geom_a.constGet())
                engine_a.prepareGeometry()
                eps_a = endpoints_map[fid_a]

                for fid_b in candidates:
                    if stop_event.is_set():
                        break
                    if z_fields:
                        za = z_attrs.get(fid_a, (None,))[0]
                        zb = z_attrs.get(fid_b, (None,))[0]
                        if za is not None and zb is not None and za != zb:
                            continue
                    geom_b = geoms[fid_b]
                    try:
                        if not engine_a.intersects(geom_b.constGet()):
                            continue
                        inter = geom_a.intersection(geom_b)
                        if not inter or inter.isEmpty():
                            continue

                        line_parts = explode_geometry(inter, QgsWkbTypes.GeometryType.LineGeometry)
                        overlap_segs = _merge_line_geoms(line_parts, tol)
                        for seg in overlap_segs:
                            local_hits.append(
                                (fid_a, fid_b, f"Line overlaps/intersects FID {fid_b} along {seg.length():.3f} m", seg)
                            )

                        eps_b = endpoints_map[fid_b]
                        for pt_geom in explode_geometry(inter, QgsWkbTypes.GeometryType.PointGeometry):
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
                            local_hits.append(
                                (fid_a, fid_b, f"Line intersects FID {fid_b} at interior point", pt_geom)
                            )
                    except Exception as exc:
                        _ = exc
                        continue
            return local_hits

        def _on_chunk_done(done_cnt: int, total_cnt: int, chunk_hits: list):
            for fid_a, fid_b, desc, mg in chunk_hits:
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
                        description=desc,
                        metric_geom=mg,
                    )
                )
            if on_sub or on_status:
                msg = (
                    f"{rule.target_layer} (LINE_MUST_NOT_INTERSECT): checked {done_cnt:,} / {total_cnt:,} "
                    f"lines ({len(errors):,} intersection(s))..."
                )
                if on_sub:
                    on_sub(0.25 + 0.75 * (done_cnt / max(1, total_cnt)), msg)
                elif on_status:
                    on_status(msg)

        run_parallel_chunks(fids, _worker, is_cancelled, on_chunk_done=_on_chunk_done)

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
        description=(
            "Detects shared overlapping segments between two different line features. "
            "Example: duplicate road or river centerlines digitized on top of each other along the same path."
        ),
        aliases=("LINE_OVERLAP",),
        auto_generate=True,
        param_specs=(
            ParamSpec(
                key="min_overlap_length",
                label="Min Overlap Length",
                param_type="float",
                default=0.0,
                unit="m",
                min_val=0.0,
                max_val=100000.0,
                decimals=3,
                step=0.5,
                tooltip="0 = use tolerance. > 0 = ignore micro-overlaps shorter than this length.",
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
        min_ov_len = max(tol, float(rule.params.get("min_overlap_length", 0.0)))

        geoms, line_index, _ = _load_metric_lines(layer_a, ctx, is_cancelled)
        if not geoms:
            return errors

        on_status = getattr(rule, "_on_status", None)
        on_sub = getattr(rule, "_on_subprogress", None)
        fids = list(geoms.keys())

        def _worker(chunk_fids, stop_event):
            local_hits = []
            for fid_a in chunk_fids:
                if stop_event.is_set():
                    break
                geom_a = geoms[fid_a]
                candidates = [fb for fb in line_index.intersects(geom_a.boundingBox()) if fb > fid_a]
                if not candidates:
                    continue

                engine_a = QgsGeometry.createGeometryEngine(geom_a.constGet())
                engine_a.prepareGeometry()

                for fid_b in candidates:
                    if stop_event.is_set():
                        break
                    geom_b = geoms[fid_b]
                    try:
                        if not engine_a.intersects(geom_b.constGet()):
                            continue
                        inter = geom_a.intersection(geom_b)
                        if not inter or inter.isEmpty():
                            continue
                        line_parts = explode_geometry(inter, QgsWkbTypes.GeometryType.LineGeometry)
                        for seg in _merge_line_geoms(line_parts, min_ov_len):
                            local_hits.append((fid_a, fid_b, seg))
                    except Exception as exc:
                        _ = exc
                        continue
            return local_hits

        def _on_chunk_done(done_cnt: int, total_cnt: int, chunk_hits: list):
            for fid_a, fid_b, seg in chunk_hits:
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
            if on_sub or on_status:
                msg = (
                    f"{rule.target_layer} (LINE_MUST_NOT_OVERLAP): checked {done_cnt:,} / {total_cnt:,} "
                    f"lines ({len(errors):,} overlap(s))..."
                )
                if on_sub:
                    on_sub(0.25 + 0.75 * (done_cnt / max(1, total_cnt)), msg)
                elif on_status:
                    on_status(msg)

        run_parallel_chunks(fids, _worker, is_cancelled, on_chunk_done=_on_chunk_done)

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
                for lp in explode_geometry(inter, QgsWkbTypes.GeometryType.LineGeometry):
                    if lp.length() > tol:
                        overlap_segs.append(lp)

                # 0D self-intersection point (skip normal shared vertex of adjacent segments)
                if not is_adjacent:
                    for pt_g in explode_geometry(inter, QgsWkbTypes.GeometryType.PointGeometry):
                        pt = pt_g.asPoint()
                        # Standard 'Must Not Self-Intersect' allows endpoint touches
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
            except Exception as exc:
                _ = exc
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
        description=(
            "Detects a single line feature that crosses or folds back over itself (valid closed loops are allowed). "
            "Example: a contour line or road centerline forming an accidental figure-8 loop."
        ),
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

        req = QgsFeatureRequest().setSubsetOfAttributes([])
        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                break
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            g_metric = ctx.forward(geom)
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
        description=(
            "Detects line segments that double back and overlap themselves along the same path. "
            "Example: a digitized line that accidentally retraces part of its own vertices backward."
        ),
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

        req = QgsFeatureRequest().setSubsetOfAttributes([])
        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                break
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue

            g_metric = ctx.forward(geom)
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
