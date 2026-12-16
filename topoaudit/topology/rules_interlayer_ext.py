"""
topology/rules_interlayer_ext.py
High-Performance PyQGIS Native Inter-Layer Topology Rules:
- INTER_LINE_MUST_NOT_INTERSECT_POLYGON: Line must be completely disjoint from reference polygons
- INTER_LINE_MUST_BE_COVERED_BY_POLYGON: Line must lie inside reference polygons
- INTER_LINE_MAX_CROSSINGS: Line must not cross the same reference line more than N times
- INTER_POLYGON_MUST_NOT_OVERLAP_LAYER: Polygon A must not overlap Polygon B
- INTER_POLYGON_MATCH_OVERLAP: Polygon A must overlap Polygon B by at least min_overlap_pct %
- INTER_POINT_MUST_COINCIDE_POINT: Point A must coincide with a Point B within tolerance (m)

Uses C++ QgsSpatialIndex, Adaptive Subdivide (>1,024 vertices -> <=512-vertex tiles) on
large reference polygons, DE-9IM fast predicates, and multi-threaded run_parallel_chunks
(up to 16 workers) for province-scale performance.
"""

from collections import defaultdict
import math
import time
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

from ..core.crs_utils import (
    _resolve_effective_source_crs,
    build_layer_to_crs_transform,
    build_metric_context,
)
from ..core.logger import log_info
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

SUBDIVIDE_THRESHOLD = 1024
SUBDIVIDE_MAX_NODES = 512


def _index_reference_layer(
    layer_b: QgsVectorLayer,
    metric_crs,
    is_cancelled: Callable[[], bool],
    on_sub=None,
    label: str = "reference",
    subdivide_polygons: bool = False,
    chunk_lines: bool = False,
) -> Tuple[List[Tuple[int, QgsGeometry]], QgsSpatialIndex]:
    """
    Load, drop Z/M, project to metric_crs, and R-tree index layer_b cleanly.
    - subdivide_polygons=True: huge polygons (>1,024 vertices) are subdivided into <=512-vertex tiles.
    - chunk_lines=True: long lines (>128 vertices) are sliced into tight 128-vertex sub-polylines.
    Returns (tiles_list[(orig_fid, tile_geom)], spatial_index_keyed_by_tile_idx).
    """
    src_b = _resolve_effective_source_crs(layer_b)
    b_to_metric = build_layer_to_crs_transform(src_b, metric_crs)
    tiles: List[Tuple[int, QgsGeometry]] = []
    index = QgsSpatialIndex()

    total_b = max(1, int(layer_b.featureCount()))
    loaded = 0
    req = QgsFeatureRequest().setSubsetOfAttributes([])
    for feat in layer_b.getFeatures(req):
        if is_cancelled():
            return tiles, index
        loaded += 1
        if on_sub and (loaded % 2000 == 0 or loaded == total_b):
            on_sub(
                0.20 * min(1.0, loaded / total_b),
                f"Indexing {label} ({loaded:,}/{total_b:,})...",
            )
        geom = feat.geometry()
        if not geom or geom.isNull() or geom.isEmpty():
            continue
        g_b = drop_zm(geom)
        if b_to_metric is not None and not g_b.isEmpty():
            g_b.transform(b_to_metric)
        if g_b.isEmpty():
            continue

        fid = feat.id()
        gtype_b = QgsWkbTypes.geometryType(g_b.wkbType())
        n_coords = g_b.constGet().nCoordinates() if g_b.constGet() is not None else 0
        parts_to_add: List[QgsGeometry] = [g_b]
        if (
            subdivide_polygons
            and gtype_b == QgsWkbTypes.GeometryType.PolygonGeometry
            and n_coords > SUBDIVIDE_THRESHOLD
        ):
            sub = g_b.subdivide(SUBDIVIDE_MAX_NODES)
            if sub and not sub.isEmpty():
                sub_parts = explode_geometry(sub, QgsWkbTypes.GeometryType.PolygonGeometry)
                if sub_parts:
                    parts_to_add = sub_parts
        elif chunk_lines and gtype_b == QgsWkbTypes.GeometryType.LineGeometry and n_coords > LINE_CHUNK_VERTICES:
            polylines = g_b.asMultiPolyline() if g_b.isMultipart() else [g_b.asPolyline()]
            sliced: List[QgsGeometry] = []
            step = LINE_CHUNK_VERTICES - 1
            for pl in polylines:
                if len(pl) < 2:
                    continue
                for start in range(0, len(pl) - 1, step):
                    sub_pts = pl[start : start + LINE_CHUNK_VERTICES]
                    if len(sub_pts) >= 2:
                        sliced.append(QgsGeometry.fromPolylineXY(sub_pts))
            if sliced:
                parts_to_add = sliced

        for part in parts_to_add:
            if part.isEmpty():
                continue
            tid = len(tiles)
            tiles.append((fid, part))
            idx_feat = QgsFeature(tid)
            idx_feat.setGeometry(part)
            index.addFeature(idx_feat)
    return tiles, index


def _build_orig_crs_bbox_index(
    tiles: List[Tuple[int, QgsGeometry]],
    ctx,
) -> QgsSpatialIndex:
    """
    Build a lightweight R-tree of reference tile bounding boxes in Layer A's ORIGINAL CRS.
    Allows skipping 90-98% of Layer A features BEFORE running expensive PROJ UTM transforms!
    """
    orig_index = QgsSpatialIndex()
    for tid, (_, geom_m) in enumerate(tiles):
        bb_m = geom_m.boundingBox()
        if bb_m.isNull():
            continue
        # Pad slightly so perfectly horizontal/vertical lines (height==0 or width==0) are never skipped
        pad = 1.0
        padded = QgsRectangle(
            bb_m.xMinimum() - pad,
            bb_m.yMinimum() - pad,
            bb_m.xMaximum() + pad,
            bb_m.yMaximum() + pad,
        )
        bb_geom = QgsGeometry.fromRect(padded)
        bb_orig = ctx.reverse(bb_geom) if ctx.is_transformed else bb_geom
        if bb_orig and not bb_orig.isEmpty():
            f = QgsFeature(tid)
            f.setGeometry(bb_orig)
            orig_index.addFeature(f)
    return orig_index


LINE_CHUNK_VERTICES = 128


def _load_target_line_chunks(
    layer_a: QgsVectorLayer,
    ctx,
    orig_bbox_index: QgsSpatialIndex,
    is_cancelled: Callable[[], bool],
    on_sub=None,
    label: str = "target",
) -> Tuple[List[Tuple[int, QgsGeometry]], int]:
    """
    Ultra-fast loader for long lines (e.g. province-wide contour lines):
    1. Rejects any line whose overall bbox misses orig_bbox_index immediately (0 PROJ, 0 GEOS).
    2. For large lines (>128 vertices), slices polylines into 128-vertex sub-polylines in
       ORIGINAL CRS and rejects 95-99% of chunks whose tiny bbox misses orig_bbox_index
       BEFORE calling expensive PROJ UTM transforms!
    """
    items: List[Tuple[int, QgsGeometry]] = []
    total_a = max(1, int(layer_a.featureCount()))
    loaded = 0
    req = QgsFeatureRequest().setSubsetOfAttributes([])
    for feat in layer_a.getFeatures(req):
        if is_cancelled():
            return items, loaded
        loaded += 1
        if on_sub and (loaded % 3000 == 0 or loaded == total_a):
            on_sub(
                0.20 + 0.25 * min(1.0, loaded / total_a),
                f"Scanning {label} ({loaded:,}/{total_a:,}, {len(items):,} candidate chunks)...",
            )
        geom = feat.geometry()
        if not geom or geom.isNull() or geom.isEmpty():
            continue
        if not orig_bbox_index.intersects(geom.boundingBox()):
            continue

        fid = feat.id()
        n_coords = geom.constGet().nCoordinates() if geom.constGet() is not None else 0
        if n_coords <= LINE_CHUNK_VERTICES:
            g_a = ctx.forward(geom)
            if not g_a.isEmpty():
                items.append((fid, g_a))
            continue

        # Slice long line into tight 128-vertex sub-polylines in original CRS
        g2d = drop_zm(geom)
        polylines = g2d.asMultiPolyline() if g2d.isMultipart() else [g2d.asPolyline()]
        for pl in polylines:
            n_pts = len(pl)
            if n_pts < 2:
                continue
            step = LINE_CHUNK_VERTICES - 1
            for start in range(0, n_pts - 1, step):
                sub_pts = pl[start : start + LINE_CHUNK_VERTICES]
                if len(sub_pts) < 2:
                    continue
                xs = [p.x() for p in sub_pts]
                ys = [p.y() for p in sub_pts]
                sub_bb = QgsRectangle(min(xs), min(ys), max(xs), max(ys))
                if not orig_bbox_index.intersects(sub_bb):
                    continue
                sub_g = QgsGeometry.fromPolylineXY(sub_pts)
                g_m = ctx.forward(sub_g)
                if not g_m.isEmpty():
                    items.append((fid, g_m))
    return items, loaded


def _load_target_features(
    layer_a: QgsVectorLayer,
    ctx,
    is_cancelled: Callable[[], bool],
    on_sub=None,
    label: str = "target",
    orig_bbox_index: Optional[QgsSpatialIndex] = None,
    subdivide_polygons: bool = False,
    metric_bbox_index: Optional[QgsSpatialIndex] = None,
) -> List[Tuple[int, QgsGeometry]]:
    """
    Load and transform layer_a features into metric CRS on the calling thread.
    - orig_bbox_index: skips Layer A features whose original-CRS bbox misses all ref tiles BEFORE PROJ.
    - subdivide_polygons=True: adaptively subdivides huge Layer A polygons (>1,024 vertices) into
      <=512-vertex tiles (and skips tiles missing metric_bbox_index) to eliminate 99% straggler stalls!
    """
    items: List[Tuple[int, QgsGeometry]] = []
    total_a = max(1, int(layer_a.featureCount()))
    loaded = 0
    req = QgsFeatureRequest().setSubsetOfAttributes([])
    for feat in layer_a.getFeatures(req):
        if is_cancelled():
            return items
        loaded += 1
        if on_sub and (loaded % 3000 == 0 or loaded == total_a):
            on_sub(
                0.20 + 0.15 * min(1.0, loaded / total_a),
                f"Scanning {label} ({loaded:,}/{total_a:,}, {len(items):,} candidates)...",
            )
        geom = feat.geometry()
        if not geom or geom.isNull() or geom.isEmpty():
            continue
        if orig_bbox_index is not None and not orig_bbox_index.intersects(geom.boundingBox()):
            continue
        g_a = ctx.forward(geom)
        if g_a.isEmpty():
            continue
        fid = feat.id()
        if (
            subdivide_polygons
            and QgsWkbTypes.geometryType(g_a.wkbType()) == QgsWkbTypes.GeometryType.PolygonGeometry
            and g_a.constGet() is not None
            and g_a.constGet().nCoordinates() > SUBDIVIDE_THRESHOLD
        ):
            sub = g_a.subdivide(SUBDIVIDE_MAX_NODES)
            if sub and not sub.isEmpty():
                sub_parts = explode_geometry(sub, QgsWkbTypes.GeometryType.PolygonGeometry)
                if sub_parts:
                    for sp in sub_parts:
                        if sp.isEmpty():
                            continue
                        if metric_bbox_index is not None and not metric_bbox_index.intersects(sp.boundingBox()):
                            continue
                        items.append((fid, sp))
                    continue
        items.append((fid, g_a))
    return items


@RuleRegistry.register
class LineMustNotIntersectPolygonRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_LINE_MUST_NOT_INTERSECT_POLYGON",
        display_name="[Inter-Layer] Line Must Not Intersect Polygon",
        category="INTER_LAYER",
        target_categories=("LINE",),
        ref_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description=(
            "Detects any line that enters or crosses inside a reference polygon (including lines wholly inside the polygon). "
            "Example: elevation contour lines must not cross or run inside standing water bodies (lakes, reservoirs, ponds)."
        ),
        aliases=("LINE_DISJOINT_POLYGON",),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="allow_boundary_touch",
                label="Allow touching outer polygon boundary only",
                param_type="bool",
                default=True,
                tooltip="When checked, lines merely touching the polygon edge without entering its interior are permitted.",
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
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        tol = max(1e-6, float(rule.tolerance))
        allow_touch = bool(rule.params.get("allow_boundary_touch", True))

        t0 = time.perf_counter()
        tiles, index = _index_reference_layer(
            layer_b, ctx.metric_crs, is_cancelled, on_sub, layer_b.name(), subdivide_polygons=True
        )
        t1 = time.perf_counter()
        if not tiles or is_cancelled():
            return errors

        orig_bbox_idx = _build_orig_crs_bbox_index(tiles, ctx)
        items_a, total_scanned = _load_target_line_chunks(
            layer_a, ctx, orig_bbox_idx, is_cancelled, on_sub, rule.target_layer
        )
        t2 = time.perf_counter()
        if not items_a or is_cancelled():
            log_info(
                f"INTER_LINE_MUST_NOT_INTERSECT_POLYGON phases | index_B={t1 - t0:.2f}s ({len(tiles):,} tiles) | "
                f"scan_A={t2 - t1:.2f}s ({len(items_a):,} chunks from {total_scanned:,} lines) | check=0.00s"
            )
            return errors

        def _worker(chunk: List[Tuple[int, QgsGeometry]], stop_ev):
            hits: List[Tuple[int, int, QgsGeometry, bool]] = []
            for fid_a, g_a in chunk:
                if stop_ev.is_set():
                    break
                cand_tids = index.intersects(g_a.boundingBox())
                if not cand_tids:
                    continue
                eng_a = QgsGeometry.createGeometryEngine(g_a.constGet())
                if len(cand_tids) > 1:
                    eng_a.prepareGeometry()

                for tid in cand_tids:
                    pid, poly_g = tiles[tid]
                    if allow_touch:
                        if not eng_a.relatePattern(poly_g.constGet(), "1********"):
                            continue
                    else:
                        if not eng_a.intersects(poly_g.constGet()):
                            continue
                    inter = g_a.intersection(poly_g)
                    if not inter or inter.isEmpty():
                        continue
                    line_parts = explode_geometry(inter, QgsWkbTypes.GeometryType.LineGeometry)
                    if line_parts:
                        for lp in line_parts:
                            if lp.length() > tol:
                                hits.append((fid_a, pid, lp, True))
                    elif not allow_touch:
                        hits.append((fid_a, pid, inter, False))
            return hits

        def _on_chunk_done(done: int, total: int, _res):
            if on_sub and total > 0:
                on_sub(
                    0.45 + 0.55 * min(1.0, done / total),
                    f"{rule.target_layer}: checking {done:,}/{total:,} candidate chunks...",
                )

        raw_hits = run_parallel_chunks(items_a, _worker, is_cancelled, on_chunk_done=_on_chunk_done if on_sub else None)
        t3 = time.perf_counter()
        log_info(
            f"INTER_LINE_MUST_NOT_INTERSECT_POLYGON phases | index_B={t1 - t0:.2f}s ({len(tiles):,} tiles) | "
            f"scan_A={t2 - t1:.2f}s ({len(items_a):,} chunks from {total_scanned:,} lines) | check={t3 - t2:.2f}s"
        )
        for fid_a, pid, err_g, is_line in raw_hits:
            desc = (
                f"Line FID {fid_a} intersects polygon FID {pid} in '{rule.reference_layer}' "
                f"(inside length {err_g.length():.2f} m)"
                if is_line
                else f"Line FID {fid_a} touches polygon FID {pid} in '{rule.reference_layer}'"
            )
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="INTER_LINE_MUST_NOT_INTERSECT_POLYGON",
                    feature_id=str(fid_a),
                    ref_feature_id=str(pid),
                    ref_layer_name=rule.reference_layer,
                    severity=rule.severity,
                    description=desc,
                    metric_geom=err_g,
                )
            )
        return errors


@RuleRegistry.register
class LineCoveredByPolygonRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_LINE_MUST_BE_COVERED_BY_POLYGON",
        display_name="[Inter-Layer] Line Must Be Covered By Polygon",
        category="INTER_LAYER",
        target_categories=("LINE",),
        ref_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description=(
            "Detects lines or line segments extending outside the reference polygon layer. "
            "Example: verifying that road/railway centerlines stay inside road/rail surface polygons, "
            "or river centerlines passing through water bodies remain inside those polygons."
        ),
        aliases=("LINE_INSIDE_POLYGON",),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="only_intersecting_lines",
                label="Check only lines that intersect Reference Layer (B)",
                param_type="bool",
                default=False,
                tooltip=(
                    "When checked, ignores lines completely outside Layer B and only evaluates lines "
                    "that intersect at least one polygon in Layer B."
                ),
            ),
            ParamSpec(
                key="only_same_polygon_excursions",
                label="Only flag same-polygon excursions (centerline drift)",
                param_type="bool",
                default=False,
                tooltip=(
                    "Ideal for continuous river/road networks where polygons only exist where width >= MMU: "
                    "ignores tributaries, side branches, headwaters, and narrow gaps between separate polygons — "
                    "flagging ONLY outside segments that leave and re-enter the EXACT SAME polygon."
                ),
            ),
            ParamSpec(
                key="max_excursion_offset",
                label="Max Drift Offset (0 = any)",
                param_type="float",
                default=0.0,
                unit="m",
                min_val=0.0,
                max_val=10000.0,
                decimals=1,
                step=5.0,
                tooltip=(
                    "Used with same-polygon excursions: ignores wide side loops / bypass channels whose vertices "
                    "swing farther than this distance from the polygon edge (e.g. 25 m keeps riverbank/road-edge drifts "
                    "while ignoring 100 m neighborhood loop roads)."
                ),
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
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        tol = max(1e-6, float(rule.tolerance))
        only_excursions = bool(rule.params.get("only_same_polygon_excursions", False))
        max_offset = max(0.0, float(rule.params.get("max_excursion_offset", 0.0)))
        only_intersecting = bool(rule.params.get("only_intersecting_lines", False)) or only_excursions

        tiles, index = _index_reference_layer(
            layer_b, ctx.metric_crs, is_cancelled, on_sub, layer_b.name(), subdivide_polygons=True
        )
        if not tiles or is_cancelled():
            return errors

        orig_bbox_idx = _build_orig_crs_bbox_index(tiles, ctx) if only_intersecting else None
        items_a = _load_target_features(
            layer_a, ctx, is_cancelled, on_sub, rule.target_layer, orig_bbox_index=orig_bbox_idx
        )
        if not items_a or is_cancelled():
            return errors

        touch_eps = max(tol, 0.05)

        def _worker(chunk: List[Tuple[int, QgsGeometry]], stop_ev):
            hits: List[Tuple[int, QgsGeometry, bool]] = []
            for fid_a, g_a in chunk:
                if stop_ev.is_set():
                    break
                bb = g_a.boundingBox()
                search_bb = QgsRectangle(bb.xMinimum() - tol, bb.yMinimum() - tol, bb.xMaximum() + tol, bb.yMaximum() + tol)
                cand_pairs = [tiles[tid] for tid in index.intersects(search_bb) if g_a.intersects(tiles[tid][1])]
                if not cand_pairs:
                    if not only_intersecting:
                        hits.append((fid_a, g_a, True))
                    continue

                cand_polys = [p for _, p in cand_pairs]
                cover_geom = cand_polys[0] if len(cand_polys) == 1 else QgsGeometry.unaryUnion(cand_polys)
                if tol > 1e-4:
                    cover_geom = cover_geom.buffer(tol, 4)
                outside = g_a.difference(cover_geom)
                if not outside or outside.isEmpty():
                    continue
                for lp in explode_geometry(outside, QgsWkbTypes.GeometryType.LineGeometry):
                    if lp.length() <= tol:
                        continue
                    if only_excursions:
                        pl = lp.asPolyline()
                        if len(pl) < 2:
                            continue
                        pt_start = QgsGeometry.fromPointXY(pl[0])
                        pt_end = QgsGeometry.fromPointXY(pl[-1])
                        start_pids = {pid for pid, pg in cand_pairs if pg.distance(pt_start) <= touch_eps}
                        if not start_pids:
                            continue
                        end_pids = {pid for pid, pg in cand_pairs if pg.distance(pt_end) <= touch_eps}
                        if not (start_pids & end_pids):
                            continue
                        if max_offset > 0.0:
                            # Ignore wide side loops / bypass channels swinging far away from the polygon edge
                            if any(cover_geom.distance(QgsGeometry.fromPointXY(v)) > max_offset for v in pl):
                                continue
                    hits.append((fid_a, lp, False))
            return hits

        def _on_chunk_done(done: int, total: int, _res):
            if on_sub and total > 0:
                on_sub(
                    0.35 + 0.65 * min(1.0, done / total),
                    f"{rule.target_layer}: checking {done:,}/{total:,} lines...",
                )

        raw_hits = run_parallel_chunks(items_a, _worker, is_cancelled, on_chunk_done=_on_chunk_done if on_sub else None)
        for fid_a, err_g, completely_outside in raw_hits:
            desc = (
                f"Line FID {fid_a} lies completely outside '{rule.reference_layer}' (length {err_g.length():.2f} m)"
                if completely_outside
                else f"Line FID {fid_a} extends {err_g.length():.2f} m outside '{rule.reference_layer}'"
            )
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="INTER_LINE_MUST_BE_COVERED_BY_POLYGON",
                    feature_id=str(fid_a),
                    ref_layer_name=rule.reference_layer,
                    severity=rule.severity,
                    description=desc,
                    metric_geom=err_g,
                )
            )
        return errors


@RuleRegistry.register
class LineMaxCrossingsRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_LINE_MAX_CROSSINGS",
        display_name="[Inter-Layer] Line Max Crossings With Reference Line",
        category="INTER_LAYER",
        target_categories=("LINE",),
        ref_categories=("LINE",),
        default_tolerance=0.001,
        default_severity="WARNING",
        description=(
            "Flags any line pair across two layers whose distinct crossing count exceeds the configured maximum (symmetric: A/B order does not change results). "
            "Example: Layer (A) = contour lines, Ref (B) = rivers — verifying a contour never crosses the same river more than once."
        ),
        aliases=("MAX_LINE_CROSSINGS",),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="max_crossings",
                label="Max Allowed Crossings",
                param_type="float",
                default=1.0,
                unit="times",
                min_val=0.0,
                max_val=100.0,
                decimals=0,
                step=1.0,
                tooltip="Maximum allowed distinct crossing points between a feature in Layer A and a single feature in Layer B (e.g. 1 for contour vs river).",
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
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        tol = max(1e-6, float(rule.tolerance))
        max_cross = max(0, int(round(float(rule.params.get("max_crossings", 1.0)))))

        t0 = time.perf_counter()
        # Symmetric optimization: ALWAYS index the smaller layer (e.g. 53k rivers instead of 1.37M contours!)
        cnt_a = max(0, int(layer_a.featureCount()))
        cnt_b = max(0, int(layer_b.featureCount()))
        swap_order = cnt_a > 0 and cnt_b > 0 and cnt_a < cnt_b
        small_lyr, large_lyr = (layer_a, layer_b) if swap_order else (layer_b, layer_a)

        tiles, index = _index_reference_layer(
            small_lyr, ctx.metric_crs, is_cancelled, on_sub, small_lyr.name(), chunk_lines=True
        )
        t1 = time.perf_counter()
        if not tiles or is_cancelled():
            return errors

        # Build bbox pre-filter index in large_lyr's original CRS
        large_ctx = build_metric_context(large_lyr) if swap_order else ctx
        orig_bbox_idx = _build_orig_crs_bbox_index(tiles, large_ctx)
        items_large, total_scanned = _load_target_line_chunks(
            large_lyr, large_ctx, orig_bbox_idx, is_cancelled, on_sub, large_lyr.name()
        )
        # If large_lyr had a different UTM zone than ctx.metric_crs, reproject candidate chunks into ctx.metric_crs
        if swap_order and large_ctx.metric_crs != ctx.metric_crs:
            xform_l2m = build_layer_to_crs_transform(large_ctx.metric_crs, ctx.metric_crs)
            if xform_l2m is not None:
                reproj_items = []
                for fid_l, g_l in items_large:
                    g_c = QgsGeometry(g_l)
                    g_c.transform(xform_l2m)
                    if not g_c.isEmpty():
                        reproj_items.append((fid_l, g_c))
                items_large = reproj_items

        t2 = time.perf_counter()
        if not items_large or is_cancelled():
            return errors

        def _worker(chunk: List[Tuple[int, QgsGeometry]], stop_ev):
            hits: List[Tuple[int, int, QgsGeometry]] = []
            for fid_large, g_large in chunk:
                if stop_ev.is_set():
                    break
                cand_tids = index.intersects(g_large.boundingBox())
                if not cand_tids:
                    continue
                eng_l = QgsGeometry.createGeometryEngine(g_large.constGet())
                if len(cand_tids) > 1:
                    eng_l.prepareGeometry()
                for tid in cand_tids:
                    fid_small, g_small = tiles[tid]
                    if not eng_l.intersects(g_small.constGet()):
                        continue
                    inter = g_large.intersection(g_small)
                    if not inter or inter.isEmpty():
                        continue
                    fa, fb = (fid_small, fid_large) if swap_order else (fid_large, fid_small)
                    for pt in explode_geometry(inter, QgsWkbTypes.GeometryType.PointGeometry):
                        hits.append((fa, fb, pt))
            return hits

        def _on_chunk_done(done: int, total: int, _res):
            if on_sub and total > 0:
                on_sub(
                    0.45 + 0.55 * min(1.0, done / total),
                    f"{rule.target_layer}: checking {done:,}/{total:,} candidate chunks...",
                )

        raw_pts = run_parallel_chunks(items_large, _worker, is_cancelled, on_chunk_done=_on_chunk_done if on_sub else None)

        # Aggregate crossing points across all 128-vertex chunks by (fid_a, fid_b)
        pair_pts: Dict[Tuple[int, int], List[QgsGeometry]] = defaultdict(list)
        for fid_a, rid, pt in raw_pts:
            pair_pts[(fid_a, rid)].append(pt)

        for (fid_a, rid), pts in pair_pts.items():
            if len(pts) <= max_cross:
                continue
            unique_pts: List[QgsGeometry] = []
            for p in pts:
                if all(p.distance(up) > tol for up in unique_pts):
                    unique_pts.append(p)
            if len(unique_pts) > max_cross:
                err_g = (
                    unique_pts[0]
                    if len(unique_pts) == 1
                    else QgsGeometry.collectGeometry(unique_pts)
                )
                errors.append(
                    make_error(
                        ctx=ctx,
                        source_name=source_name,
                        source_path=source_path,
                        layer_name=rule.target_layer,
                        rule_type="INTER_LINE_MAX_CROSSINGS",
                        feature_id=str(fid_a),
                        ref_feature_id=str(rid),
                        ref_layer_name=rule.reference_layer,
                        severity=rule.severity,
                        description=(
                            f"Line FID {fid_a} crosses '{rule.reference_layer}' FID {rid} "
                            f"{len(unique_pts)} time(s) (max allowed: {max_cross})"
                        ),
                        metric_geom=err_g,
                    )
                )

        t3 = time.perf_counter()
        log_info(
            f"INTER_LINE_MAX_CROSSINGS phases (swapped={swap_order}) | "
            f"index_small={t1 - t0:.2f}s ({len(tiles):,} chunks) | "
            f"scan_large={t2 - t1:.2f}s ({len(items_large):,} chunks from {total_scanned:,} lines) | check={t3 - t2:.2f}s"
        )
        return errors


@RuleRegistry.register
class PolygonMustNotOverlapLayerRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_POLYGON_MUST_NOT_OVERLAP_LAYER",
        display_name="[Inter-Layer] Polygon Must Not Overlap Reference Polygon",
        category="INTER_LAYER",
        target_categories=("POLYGON",),
        ref_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description=(
            "Detects overlapping areas between polygons in Layer (A) and polygons in Ref (B) (symmetric). "
            "Example: Layer (A) = non-marine land cover, Ref (B) = marine exclusion or protected zone polygons."
        ),
        aliases=("INTER_POLYGON_DISJOINT",),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="min_overlap_area",
                label="Min Overlap Area",
                param_type="float",
                default=0.0,
                unit="m²",
                min_val=0.0,
                max_val=1e9,
                decimals=3,
                step=1.0,
                tooltip="0 = use tolerance². > 0 = ignore micro-sliver overlaps smaller than this area.",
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
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        tol = max(1e-6, float(rule.tolerance))
        min_ov_area = max(tol * tol, float(rule.params.get("min_overlap_area", 0.0)))

        tiles, index = _index_reference_layer(
            layer_b, ctx.metric_crs, is_cancelled, on_sub, layer_b.name(), subdivide_polygons=True
        )
        if not tiles or is_cancelled():
            return errors

        orig_bbox_idx = _build_orig_crs_bbox_index(tiles, ctx)
        items_a = _load_target_features(
            layer_a,
            ctx,
            is_cancelled,
            on_sub,
            rule.target_layer,
            orig_bbox_index=orig_bbox_idx,
            subdivide_polygons=True,
            metric_bbox_index=index,
        )
        if not items_a or is_cancelled():
            return errors

        def _worker(chunk: List[Tuple[int, QgsGeometry]], stop_ev):
            hits: List[Tuple[int, int, QgsGeometry]] = []
            for fid_a, g_a in chunk:
                if stop_ev.is_set():
                    break
                cand_tids = index.intersects(g_a.boundingBox())
                if not cand_tids:
                    continue
                eng_a = QgsGeometry.createGeometryEngine(g_a.constGet())
                if len(cand_tids) > 1:
                    eng_a.prepareGeometry()
                for tid in cand_tids:
                    pid, poly_b = tiles[tid]
                    if not eng_a.relatePattern(poly_b.constGet(), "2********"):
                        continue
                    inter = g_a.intersection(poly_b)
                    if not inter or inter.isEmpty():
                        continue
                    for pp in explode_geometry(inter, QgsWkbTypes.GeometryType.PolygonGeometry):
                        if pp.area() > min_ov_area:
                            hits.append((fid_a, pid, pp))
            return hits

        def _on_chunk_done(done: int, total: int, _res):
            if on_sub and total > 0:
                on_sub(
                    0.35 + 0.65 * min(1.0, done / total),
                    f"{rule.target_layer}: checking {done:,}/{total:,} polygon tiles...",
                )

        raw_hits = run_parallel_chunks(items_a, _worker, is_cancelled, on_chunk_done=_on_chunk_done if on_sub else None)
        # Merge overlap fragments that straddled a subdivide grid boundary for the same (fid_a, pid) pair
        pair_parts: Dict[Tuple[int, int], List[QgsGeometry]] = defaultdict(list)
        for fid_a, pid, pp in raw_hits:
            pair_parts[(fid_a, pid)].append(pp)

        for (fid_a, pid), parts in pair_parts.items():
            final_parts = parts
            if len(parts) > 1:
                merged = QgsGeometry.unaryUnion(parts)
                if merged and not merged.isEmpty():
                    final_parts = explode_geometry(merged, QgsWkbTypes.GeometryType.PolygonGeometry) or parts
            for pp in final_parts:
                if pp.area() > min_ov_area:
                    errors.append(
                        make_error(
                            ctx=ctx,
                            source_name=source_name,
                            source_path=source_path,
                            layer_name=rule.target_layer,
                            rule_type="INTER_POLYGON_MUST_NOT_OVERLAP_LAYER",
                            feature_id=str(fid_a),
                            ref_feature_id=str(pid),
                            ref_layer_name=rule.reference_layer,
                            severity=rule.severity,
                            description=f"Polygon FID {fid_a} overlaps '{rule.reference_layer}' FID {pid} by {pp.area():.2f} m²",
                            metric_geom=pp,
                        )
                    )
        return errors


@RuleRegistry.register
class PolygonMatchOverlapRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_POLYGON_MATCH_OVERLAP",
        display_name="[Inter-Layer] Polygon Must Match Reference Overlap (%)",
        category="INTER_LAYER",
        target_categories=("POLYGON",),
        ref_categories=("POLYGON",),
        default_tolerance=0.0,
        default_severity="WARNING",
        description=(
            "Verifies that each polygon in Layer (A) overlaps Ref (B) by at least the configured % of Layer (A)'s area (order matters!). "
            "Set Layer (A) = evaluated/generalized layer (e.g. 1:50k water bodies) and Ref (B) = source/reference layer (e.g. 1:5k water bodies)."
        ),
        aliases=("INTER_POLYGON_MATCH",),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="min_overlap_pct",
                label="Min Overlap Ratio",
                param_type="float",
                default=90.0,
                unit="%",
                min_val=1.0,
                max_val=100.0,
                decimals=1,
                step=5.0,
                tooltip="Minimum percentage of Layer A polygon area that must be covered by Layer B (e.g. 90% or 99.5%).",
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
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        min_pct = max(0.1, min(100.0, float(rule.params.get("min_overlap_pct", 90.0))))

        tiles, index = _index_reference_layer(
            layer_b, ctx.metric_crs, is_cancelled, on_sub, layer_b.name(), subdivide_polygons=True
        )
        if not tiles or is_cancelled():
            return errors

        items_a = _load_target_features(layer_a, ctx, is_cancelled, on_sub, rule.target_layer)
        if not items_a or is_cancelled():
            return errors

        def _worker(chunk: List[Tuple[int, QgsGeometry]], stop_ev):
            hits: List[Tuple[int, float, QgsGeometry]] = []
            for fid_a, g_a in chunk:
                if stop_ev.is_set():
                    break
                area_a = g_a.area()
                if area_a <= 1e-6:
                    continue
                cand_polys = [tiles[tid][1] for tid in index.intersects(g_a.boundingBox()) if g_a.intersects(tiles[tid][1])]
                if not cand_polys:
                    ov_pct = 0.0
                    err_g = g_a
                else:
                    union_b = cand_polys[0] if len(cand_polys) == 1 else QgsGeometry.unaryUnion(cand_polys)
                    inter = g_a.intersection(union_b)
                    ov_area = inter.area() if (inter and not inter.isEmpty()) else 0.0
                    ov_pct = min(100.0, (ov_area / area_a) * 100.0)
                    if ov_pct >= min_pct:
                        continue
                    diff_g = g_a.difference(union_b)
                    err_g = diff_g if (diff_g and not diff_g.isEmpty()) else g_a
                if ov_pct < min_pct:
                    hits.append((fid_a, ov_pct, err_g))
            return hits

        def _on_chunk_done(done: int, total: int, _res):
            if on_sub and total > 0:
                on_sub(
                    0.35 + 0.65 * min(1.0, done / total),
                    f"{rule.target_layer}: checking {done:,}/{total:,} polygons...",
                )

        raw_hits = run_parallel_chunks(items_a, _worker, is_cancelled, on_chunk_done=_on_chunk_done if on_sub else None)
        for fid_a, ov_pct, err_g in raw_hits:
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="INTER_POLYGON_MATCH_OVERLAP",
                    feature_id=str(fid_a),
                    ref_layer_name=rule.reference_layer,
                    severity=rule.severity,
                    description=(
                        f"Polygon FID {fid_a} overlaps '{rule.reference_layer}' by {ov_pct:.1f}% "
                        f"(required >= {min_pct:.1f}%)"
                    ),
                    metric_geom=err_g,
                )
            )
        return errors


@RuleRegistry.register
class PointMustCoincidePointRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_POINT_MUST_COINCIDE_POINT",
        display_name="[Inter-Layer] Point Must Coincide With Reference Point",
        category="INTER_LAYER",
        target_categories=("POINT",),
        ref_categories=("POINT",),
        default_tolerance=0.01,
        default_severity="CRITICAL",
        description=(
            "Verifies that every point in Layer (A) coincides with a point in Ref (B) within tolerance (order matters!). "
            "Set Layer (A) = subset/evaluated points (e.g. peak/relief points) and Ref (B) = reference/superset points (e.g. spot elevations or source points)."
        ),
        aliases=("POINT_COINCIDE_POINT",),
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
        if layer_b is None:
            return errors

        ctx = build_metric_context(layer_a)
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)
        tol = max(1e-6, float(rule.tolerance))

        tiles, index = _index_reference_layer(
            layer_b, ctx.metric_crs, is_cancelled, on_sub, layer_b.name(), subdivide_polygons=False
        )
        if not tiles or is_cancelled():
            return errors

        items_a = _load_target_features(layer_a, ctx, is_cancelled, on_sub, rule.target_layer)
        if not items_a or is_cancelled():
            return errors

        def _worker(chunk: List[Tuple[int, QgsGeometry]], stop_ev):
            hits: List[Tuple[int, QgsGeometry]] = []
            for fid_a, g_a in chunk:
                if stop_ev.is_set():
                    break
                bb = g_a.boundingBox()
                search_bb = QgsRectangle(bb.xMinimum() - tol, bb.yMinimum() - tol, bb.xMaximum() + tol, bb.yMaximum() + tol)
                matched = False
                for tid in index.intersects(search_bb):
                    if g_a.distance(tiles[tid][1]) <= tol:
                        matched = True
                        break
                if not matched:
                    hits.append((fid_a, g_a))
            return hits

        def _on_chunk_done(done: int, total: int, _res):
            if on_sub and total > 0:
                on_sub(
                    0.35 + 0.65 * min(1.0, done / total),
                    f"{rule.target_layer}: checking {done:,}/{total:,} points...",
                )

        raw_hits = run_parallel_chunks(items_a, _worker, is_cancelled, on_chunk_done=_on_chunk_done if on_sub else None)
        for fid_a, g_a in raw_hits:
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="INTER_POINT_MUST_COINCIDE_POINT",
                    feature_id=str(fid_a),
                    ref_layer_name=rule.reference_layer,
                    severity=rule.severity,
                    description=(
                        f"Point FID {fid_a} has no coinciding point in '{rule.reference_layer}' "
                        f"within {tol:g} m tolerance"
                    ),
                    metric_geom=g_a,
                )
            )
        return errors


@RuleRegistry.register
class MaxDisplacementRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="INTER_MAX_DISPLACEMENT",
        display_name="[Inter-Layer] Max Geometry Displacement",
        category="INTER_LAYER",
        target_categories=("POINT", "LINE", "POLYGON"),
        ref_categories=("POINT", "LINE", "POLYGON"),
        default_tolerance=0.001,
        default_severity="WARNING",
        description=(
            "Measures maximum metric displacement between features in Layer (A) (evaluated / generalized / "
            "simplified dataset) and their nearest corresponding geometry in Ref (B) (source / reference dataset). "
            "Flags features whose shift exceeds 'Max Displacement (m)' with a displacement vector marker, "
            "and logs indicative RMSE and CE90 positional accuracy statistics."
        ),
        aliases=("MAX_DISPLACEMENT", "GENERALIZATION_DISPLACEMENT"),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="max_displacement",
                label="Max Displacement",
                param_type="float",
                default=15.0,
                unit=" m",
                min_val=0.0,
                max_val=100000.0,
                decimals=3,
                step=1.0,
                tooltip=(
                    "Maximum allowed positional shift in meters. Set to 0.0 to enforce zero shift "
                    "(falls back to rule Tolerance)."
                ),
            ),
            ParamSpec(
                key="search_radius",
                label="Search Radius",
                param_type="float",
                default=50.0,
                unit=" m",
                min_val=0.1,
                max_val=100000.0,
                decimals=2,
                step=5.0,
                tooltip=(
                    "Maximum radius (m) around each Layer (A) feature to search for matching reference "
                    "features in Ref (B)."
                ),
            ),
            ParamSpec(
                key="use_hausdorff",
                label="Use Symmetric Hausdorff Distance",
                param_type="bool",
                default=False,
                tooltip=(
                    "Unchecked (recommended): measures maximum vertex-to-reference distance from Layer (A) "
                    "to Ref (B) (handles split/merged source segments cleanly). "
                    "Checked: computes strict 2-way symmetric Hausdorff distance against nearby Ref (B) geometry."
                ),
            ),
            ParamSpec(
                key="match_attribute_field",
                label="Match Attribute Field",
                param_type="field_single",
                default="",
                tooltip=(
                    "Optional: only compare features sharing the same attribute value in both Layer (A) "
                    "and Ref (B) (e.g. an ID or elevation field). Leave blank for spatial-only matching."
                ),
            ),
            ParamSpec(
                key="flag_unmatched",
                label="Flag Unmatched Features",
                param_type="bool",
                default=False,
                tooltip=(
                    "If checked, features in Layer (A) that have no corresponding Ref (B) geometry "
                    "within Search Radius are also reported as errors."
                ),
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
        is_cancelled = cancel_check or (lambda: False)
        on_sub = getattr(rule, "_on_subprogress", None)

        max_disp = max(0.0, float(rule.params.get("max_displacement", 15.0)))
        threshold = max(max_disp, float(rule.tolerance)) if max_disp <= 0.0 else max_disp
        search_radius = max(float(rule.params.get("search_radius", 50.0)), threshold, 0.1)
        use_hausdorff = bool(rule.params.get("use_hausdorff", False))
        match_field = str(rule.params.get("match_attribute_field", "") or "").strip()
        flag_unmatched = bool(rule.params.get("flag_unmatched", False))

        # Check if match_field exists on both layers
        idx_a = layer_a.fields().indexOf(match_field) if match_field else -1
        idx_b = layer_b.fields().indexOf(match_field) if match_field else -1
        use_attr_match = idx_a >= 0 and idx_b >= 0

        def _norm_key(val) -> str:
            if val is None:
                return ""
            is_null_fn = getattr(val, "isNull", None)
            if callable(is_null_fn):
                try:
                    if is_null_fn():
                        return ""
                except Exception as exc:
                    log_info(f"[INTER_MAX_DISPLACEMENT] key isNull check skipped: {exc}")
            if isinstance(val, (int, float)):
                if math.isnan(val) or math.isinf(val):
                    return ""
                return f"{float(val):g}"
            s = str(val).strip()
            if not s:
                return ""
            try:
                f = float(s)
                if not math.isnan(f) and not math.isinf(f):
                    return f"{f:g}"
            except ValueError:
                return s
            return s

        t_start = time.perf_counter()

        # Step 1: Load Target Layer (A) FIRST so when match_attribute_field is set we can
        # skip irrelevant Ref (B) features before transforming or indexing them!
        items_a: List[Tuple[int, QgsGeometry, Optional[str]]] = []
        valid_keys: set = set()
        total_a = max(1, int(layer_a.featureCount()))
        loaded_a = 0
        req_a = QgsFeatureRequest()
        req_a.setSubsetOfAttributes([idx_a] if use_attr_match else [])
        for feat in layer_a.getFeatures(req_a):
            if is_cancelled():
                return errors
            loaded_a += 1
            if on_sub and (loaded_a % 2000 == 0 or loaded_a == total_a):
                on_sub(
                    0.15 * min(1.0, loaded_a / total_a),
                    f"Loading {rule.target_layer} ({loaded_a:,}/{total_a:,})...",
                )
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            g_a = drop_zm(geom)
            if ctx.to_metric is not None and not g_a.isEmpty():
                g_a.transform(ctx.to_metric)
            if g_a.isEmpty():
                continue
            key_a = _norm_key(feat.attribute(idx_a)) if use_attr_match else None
            if use_attr_match and key_a:
                valid_keys.add(key_a)
            items_a.append((feat.id(), g_a, key_a))

        if not items_a or is_cancelled():
            return errors

        # Step 2: Always slice Ref (B) into tight 128-vertex R-tree tiles (even in Hausdorff mode!
        # Avoids O(|A|*|B|) quadratic GEOS hausdorffDistance(unaryUnion) hangs on province-scale data).
        src_b = _resolve_effective_source_crs(layer_b)
        b_to_metric = build_layer_to_crs_transform(src_b, ctx.metric_crs)
        # ref_tiles[tid] = (orig_fid, geom, key_b)
        ref_tiles: List[Tuple[int, QgsGeometry, Optional[str]]] = []
        idx_flags = QgsSpatialIndex.Flag.FlagStoreFeatureGeometries
        global_index = QgsSpatialIndex(idx_flags) if not use_attr_match else None
        indices_by_key: Dict[str, QgsSpatialIndex] = {}

        total_b = max(1, int(layer_b.featureCount()))
        loaded_b = 0
        indexed_b = 0
        req_b = QgsFeatureRequest()
        req_b.setSubsetOfAttributes([idx_b] if use_attr_match else [])
        disp_line_chunk = 128  # Balanced 128-vertex R-tree chunks (fast indexing & tight bboxes)

        for feat in layer_b.getFeatures(req_b):
            if is_cancelled():
                return errors
            loaded_b += 1
            if on_sub and (loaded_b % 5000 == 0 or loaded_b == total_b):
                on_sub(
                    0.15 + 0.25 * min(1.0, loaded_b / total_b),
                    f"Indexing {layer_b.name()} ({loaded_b:,}/{total_b:,}, kept {indexed_b:,})...",
                )
            key_b = _norm_key(feat.attribute(idx_b)) if use_attr_match else None
            if use_attr_match and (not key_b or key_b not in valid_keys):
                continue

            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            g_b = drop_zm(geom)
            if b_to_metric is not None and not g_b.isEmpty():
                g_b.transform(b_to_metric)
            if g_b.isEmpty():
                continue

            indexed_b += 1
            fid_b = feat.id()
            gtype_b = QgsWkbTypes.geometryType(g_b.wkbType())
            n_coords = g_b.constGet().nCoordinates() if g_b.constGet() is not None else 0
            parts_to_add: List[QgsGeometry] = [g_b]
            if gtype_b == QgsWkbTypes.GeometryType.PolygonGeometry and n_coords > SUBDIVIDE_THRESHOLD:
                sub = g_b.subdivide(SUBDIVIDE_MAX_NODES)
                if sub and not sub.isEmpty():
                    sub_parts = explode_geometry(sub, QgsWkbTypes.GeometryType.PolygonGeometry)
                    if sub_parts:
                        parts_to_add = sub_parts
            elif gtype_b == QgsWkbTypes.GeometryType.LineGeometry and n_coords > disp_line_chunk:
                polylines = g_b.asMultiPolyline() if g_b.isMultipart() else [g_b.asPolyline()]
                sliced: List[QgsGeometry] = []
                step = disp_line_chunk - 1
                for pl in polylines:
                    if len(pl) < 2:
                        continue
                    for start in range(0, len(pl) - 1, step):
                        sub_pts = pl[start : start + disp_line_chunk]
                        if len(sub_pts) >= 2:
                            sliced.append(QgsGeometry.fromPolylineXY(sub_pts))
                if sliced:
                    parts_to_add = sliced

            target_idx = global_index
            if use_attr_match:
                target_idx = indices_by_key.get(key_b)
                if target_idx is None:
                    target_idx = QgsSpatialIndex(idx_flags)
                    indices_by_key[key_b] = target_idx

            for part_g in parts_to_add:
                tid = len(ref_tiles)
                ref_tiles.append((fid_b, part_g, key_b))
                idx_feat = QgsFeature(tid)
                idx_feat.setGeometry(part_g)
                target_idx.addFeature(idx_feat)

        t_idx = time.perf_counter()
        log_info(
            f"[INTER_MAX_DISPLACEMENT] Prepared {len(items_a):,} target features & "
            f"{indexed_b:,}/{total_b:,} ref features ({len(ref_tiles):,} tiles, "
            f"{len(indices_by_key) if use_attr_match else 1} R-tree(s)) in {t_idx - t_start:.2f}s"
        )

        if not ref_tiles and not flag_unmatched:
            return errors
        if is_cancelled():
            return errors

        mode_label = "BIDIRECTIONAL_HAUSDORFF" if use_hausdorff else "VERTEX_TO_REF"
        sample_step = max(threshold * 0.5, 1.0)

        def _extract_pt_lists(geom_m: QgsGeometry):
            gtype = QgsWkbTypes.geometryType(geom_m.wkbType())
            if gtype == QgsWkbTypes.GeometryType.LineGeometry:
                return (geom_m.asMultiPolyline() if geom_m.isMultipart() else [geom_m.asPolyline()]), True
            if gtype == QgsWkbTypes.GeometryType.PolygonGeometry:
                polys = geom_m.asMultiPolygon() if geom_m.isMultipart() else [geom_m.asPolygon()]
                return [ring for poly in polys for ring in poly], True
            if gtype == QgsWkbTypes.GeometryType.PointGeometry:
                return [geom_m.asMultiPoint() if geom_m.isMultipart() else [geom_m.asPoint()]], False
            return [[QgsPointXY(v.x(), v.y()) for v in geom_m.vertices()]], False

        def _iter_sample_points(pts_seq, densify_long: bool):
            n_pts = len(pts_seq)
            if n_pts == 0:
                return
            prev_pt = pts_seq[0]
            yield prev_pt
            for idx_p in range(1, n_pts):
                cur_pt = pts_seq[idx_p]
                if densify_long and threshold > 0.0:
                    sdx = cur_pt.x() - prev_pt.x()
                    sdy = cur_pt.y() - prev_pt.y()
                    seg_len = math.hypot(sdx, sdy)
                    if seg_len > threshold:
                        n_sub = int(math.ceil(seg_len / sample_step))
                        inv_n = 1.0 / n_sub
                        for k in range(1, n_sub):
                            t = k * inv_n
                            yield QgsPointXY(prev_pt.x() + sdx * t, prev_pt.y() + sdy * t)
                yield cur_pt
                prev_pt = cur_pt

        # Step 3: Forward Pass (Layer A -> Ref B) using last_tid cache + exact Triangle Inequality
        def _worker_forward(chunk: List[Tuple[int, QgsGeometry, Optional[str]]], stop_ev):
            out: List[Tuple[str, int, Optional[int], float, Optional[QgsGeometry]]] = []
            for fid_a, g_a, key_a in chunk:
                if stop_ev.is_set():
                    break

                if use_attr_match:
                    target_idx = indices_by_key.get(key_a) if key_a else None
                else:
                    target_idx = global_index

                if target_idx is None:
                    if flag_unmatched:
                        out.append(("UNM", fid_a, None, -1.0, g_a))
                    continue

                max_v_dist = -1.0
                worst_pt_a = None
                worst_tid: Optional[int] = None
                any_within_radius = False
                out_of_radius_pt: Optional[QgsPointXY] = None

                anchor_x = 0.0
                anchor_y = 0.0
                budget_sq = -1.0
                last_tid: Optional[int] = None
                last_rg: Optional[QgsGeometry] = None

                pt_lists, densify_long = _extract_pt_lists(g_a)
                for pts in pt_lists:
                    for pt_xy in _iter_sample_points(pts, densify_long):
                        px = pt_xy.x()
                        py = pt_xy.y()
                        if budget_sq > 0.0:
                            dx = px - anchor_x
                            dy = py - anchor_y
                            if (dx * dx + dy * dy) <= budget_sq:
                                continue

                        pt_g = QgsGeometry.fromPointXY(pt_xy)
                        tid = None
                        d = float("inf")

                        if last_rg is not None:
                            d_cached = last_rg.distance(pt_g)
                            if d_cached <= threshold:
                                tid = last_tid
                                d = d_cached

                        if tid is None:
                            nn = target_idx.nearestNeighbor(pt_xy, 1, search_radius)
                            if not nn:
                                if out_of_radius_pt is None:
                                    out_of_radius_pt = pt_xy
                                budget_sq = -1.0
                                continue
                            tid = nn[0]
                            rg = ref_tiles[tid][1]
                            d = rg.distance(pt_g)
                            last_tid = tid
                            last_rg = rg

                        any_within_radius = True
                        if d > max_v_dist:
                            max_v_dist = d
                            worst_pt_a = pt_xy
                            worst_tid = tid

                        ceiling = threshold if threshold >= max_v_dist else max_v_dist
                        margin = ceiling - d
                        if margin > 0.0:
                            anchor_x = px
                            anchor_y = py
                            budget_sq = margin * margin
                        else:
                            budget_sq = -1.0

                if not any_within_radius:
                    if flag_unmatched:
                        out.append(("UNM", fid_a, None, -1.0, g_a))
                    continue

                if out_of_radius_pt is not None and search_radius > threshold and max_v_dist <= threshold:
                    out.append((
                        "ERR",
                        fid_a,
                        ref_tiles[worst_tid][0] if worst_tid is not None else None,
                        search_radius,
                        QgsGeometry.fromPointXY(out_of_radius_pt),
                    ))
                    continue

                if max_v_dist < 0.0:
                    continue

                worst_ref_fid = ref_tiles[worst_tid][0] if worst_tid is not None else None
                if max_v_dist <= threshold:
                    out.append(("STAT", fid_a, worst_ref_fid, max_v_dist, None))
                    continue

                worst_pt_b = None
                if worst_pt_a is not None and worst_tid is not None:
                    np_g = ref_tiles[worst_tid][1].nearestPoint(QgsGeometry.fromPointXY(worst_pt_a))
                    if np_g and not np_g.isEmpty():
                        worst_pt_b = np_g.asPoint()

                if worst_pt_a is not None and worst_pt_b is not None and worst_pt_a != worst_pt_b:
                    err_g = QgsGeometry.fromPolylineXY([worst_pt_a, worst_pt_b])
                elif worst_pt_a is not None:
                    err_g = QgsGeometry.fromPointXY(worst_pt_a)
                else:
                    err_g = g_a
                out.append(("ERR", fid_a, worst_ref_fid, max_v_dist, err_g))
            return out

        fwd_weight = 0.35 if use_hausdorff else 0.60

        def _on_fwd_done(done: int, total: int, _res):
            if on_sub and total > 0:
                on_sub(
                    0.40 + fwd_weight * min(1.0, done / total),
                    f"{rule.target_layer}: checking forward A->B ({done:,}/{total:,})...",
                )

        raw_results = run_parallel_chunks(
            items_a, _worker_forward, is_cancelled, on_chunk_done=_on_fwd_done if on_sub else None
        )

        # Track per-feature max displacement & worst error so Reverse Pass (B->A) can merge cleanly
        feat_best_disp: Dict[int, float] = {}
        feat_err_map: Dict[int, Tuple[Optional[int], float, QgsGeometry]] = {}
        unmatched_list: List[Tuple[int, QgsGeometry]] = []

        for kind, fid_a, ref_fid, disp, err_g in raw_results:
            if kind == "STAT":
                feat_best_disp[fid_a] = max(feat_best_disp.get(fid_a, 0.0), disp)
            elif kind == "ERR" and err_g is not None:
                feat_best_disp[fid_a] = max(feat_best_disp.get(fid_a, 0.0), disp)
                prev = feat_err_map.get(fid_a)
                if prev is None or disp > prev[1]:
                    feat_err_map[fid_a] = (ref_fid, disp, err_g)
            elif kind == "UNM" and err_g is not None:
                unmatched_list.append((fid_a, err_g))

        # Step 4 (Symmetric Hausdorff Mode): Fast O(N log N) Reverse Pass (Ref B -> Layer A).
        # Catches source bends/promontories cut off by generalized straight chords without quadratic GEOS!
        if use_hausdorff and not is_cancelled():
            a_tiles: List[Tuple[int, QgsGeometry]] = []
            a_global_idx = QgsSpatialIndex(idx_flags) if not use_attr_match else None
            a_indices_by_key: Dict[str, QgsSpatialIndex] = {}

            for fid_a, g_a, key_a in items_a:
                if is_cancelled():
                    return errors
                gtype_a = QgsWkbTypes.geometryType(g_a.wkbType())
                n_coords_a = g_a.constGet().nCoordinates() if g_a.constGet() is not None else 0
                a_parts: List[QgsGeometry] = [g_a]
                if gtype_a == QgsWkbTypes.GeometryType.PolygonGeometry and n_coords_a > SUBDIVIDE_THRESHOLD:
                    sub_a = g_a.subdivide(SUBDIVIDE_MAX_NODES)
                    if sub_a and not sub_a.isEmpty():
                        sp = explode_geometry(sub_a, QgsWkbTypes.GeometryType.PolygonGeometry)
                        if sp:
                            a_parts = sp
                elif gtype_a == QgsWkbTypes.GeometryType.LineGeometry and n_coords_a > disp_line_chunk:
                    pls = g_a.asMultiPolyline() if g_a.isMultipart() else [g_a.asPolyline()]
                    sl: List[QgsGeometry] = []
                    step_a = disp_line_chunk - 1
                    for pl in pls:
                        if len(pl) < 2:
                            continue
                        for st in range(0, len(pl) - 1, step_a):
                            sub_pts = pl[st : st + disp_line_chunk]
                            if len(sub_pts) >= 2:
                                sl.append(QgsGeometry.fromPolylineXY(sub_pts))
                    if sl:
                        a_parts = sl

                a_idx = a_global_idx
                if use_attr_match:
                    if not key_a:
                        continue
                    a_idx = a_indices_by_key.get(key_a)
                    if a_idx is None:
                        a_idx = QgsSpatialIndex(idx_flags)
                        a_indices_by_key[key_a] = a_idx

                for part_a in a_parts:
                    atid = len(a_tiles)
                    a_tiles.append((fid_a, part_a))
                    af = QgsFeature(atid)
                    af.setGeometry(part_a)
                    a_idx.addFeature(af)

            # Pre-filter Ref (B) tiles: only inspect Ref tiles whose bbox is within search_radius of Layer (A)
            near_ref_tiles: List[Tuple[int, QgsGeometry, Optional[str]]] = []
            for rfid, rg, rkey in ref_tiles:
                if is_cancelled():
                    return errors
                a_idx = a_indices_by_key.get(rkey) if use_attr_match else a_global_idx
                if a_idx is None:
                    continue
                rbb = rg.boundingBox()
                qbb = QgsRectangle(
                    rbb.xMinimum() - search_radius,
                    rbb.yMinimum() - search_radius,
                    rbb.xMaximum() + search_radius,
                    rbb.yMaximum() + search_radius,
                )
                if a_idx.intersects(qbb):
                    near_ref_tiles.append((rfid, rg, rkey))

            def _worker_reverse(chunk: List[Tuple[int, QgsGeometry, Optional[str]]], stop_ev):
                rev_hits: List[Tuple[int, int, float, QgsGeometry]] = []
                for rfid, rg, rkey in chunk:
                    if stop_ev.is_set():
                        break
                    a_idx = a_indices_by_key.get(rkey) if use_attr_match else a_global_idx
                    if a_idx is None:
                        continue

                    anchor_x = 0.0
                    anchor_y = 0.0
                    budget_sq = -1.0
                    last_atid: Optional[int] = None
                    last_ag: Optional[QgsGeometry] = None

                    # Per-tile worst reverse shift grouped by nearest fid_a
                    local_best: Dict[int, Tuple[float, QgsPointXY, int]] = {}
                    pt_lists_b, _ = _extract_pt_lists(rg)
                    for pts in pt_lists_b:
                        for pt_xy in pts:
                            px = pt_xy.x()
                            py = pt_xy.y()
                            if budget_sq > 0.0:
                                dx = px - anchor_x
                                dy = py - anchor_y
                                if (dx * dx + dy * dy) <= budget_sq:
                                    continue

                            pt_g = QgsGeometry.fromPointXY(pt_xy)
                            atid = None
                            d = float("inf")

                            if last_ag is not None:
                                d_cached = last_ag.distance(pt_g)
                                if d_cached <= threshold:
                                    atid = last_atid
                                    d = d_cached

                            if atid is None:
                                nn = a_idx.nearestNeighbor(pt_xy, 1, search_radius)
                                if not nn:
                                    budget_sq = -1.0
                                    continue
                                atid = nn[0]
                                ag = a_tiles[atid][1]
                                d = ag.distance(pt_g)
                                last_atid = atid
                                last_ag = ag

                            if d > threshold:
                                fid_a = a_tiles[atid][0]
                                prev_h = local_best.get(fid_a)
                                if prev_h is None or d > prev_h[0]:
                                    local_best[fid_a] = (d, pt_xy, atid)
                                budget_sq = -1.0
                            else:
                                margin = threshold - d
                                if margin > 0.0:
                                    anchor_x = px
                                    anchor_y = py
                                    budget_sq = margin * margin
                                else:
                                    budget_sq = -1.0

                    for fid_a, (d_max, pt_b, atid) in local_best.items():
                        np_a = a_tiles[atid][1].nearestPoint(QgsGeometry.fromPointXY(pt_b))
                        pt_a = np_a.asPoint() if (np_a and not np_a.isEmpty()) else None
                        if pt_a is not None and pt_a != pt_b:
                            err_g = QgsGeometry.fromPolylineXY([pt_b, pt_a])
                        else:
                            err_g = QgsGeometry.fromPointXY(pt_b)
                        rev_hits.append((fid_a, rfid, d_max, err_g))
                return rev_hits

            def _on_rev_done(done: int, total: int, _res):
                if on_sub and total > 0:
                    on_sub(
                        0.75 + 0.25 * min(1.0, done / total),
                        f"{rule.target_layer}: checking reverse B->A ({done:,}/{total:,} ref tiles)...",
                    )

            if near_ref_tiles:
                rev_results = run_parallel_chunks(
                    near_ref_tiles,
                    _worker_reverse,
                    is_cancelled,
                    on_chunk_done=_on_rev_done if on_sub else None,
                )
                for fid_a, rfid, d_rev, err_g in rev_results:
                    feat_best_disp[fid_a] = max(feat_best_disp.get(fid_a, 0.0), d_rev)
                    prev = feat_err_map.get(fid_a)
                    if prev is None or d_rev > prev[1]:
                        feat_err_map[fid_a] = (rfid, d_rev, err_g)

        for fid_a, (ref_fid, disp, err_g) in feat_err_map.items():
            ref_note = f", nearest ref FID {ref_fid}" if ref_fid is not None else ""
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="INTER_MAX_DISPLACEMENT",
                    feature_id=str(fid_a),
                    ref_feature_id=str(ref_fid) if ref_fid is not None else None,
                    ref_layer_name=rule.reference_layer,
                    severity=rule.severity,
                    description=(
                        f"Feature FID {fid_a} displacement {disp:.3f} m exceeds max {threshold:g} m "
                        f"({mode_label}{ref_note})"
                    ),
                    metric_geom=err_g,
                )
            )

        for fid_a, err_g in unmatched_list:
            errors.append(
                make_error(
                    ctx=ctx,
                    source_name=source_name,
                    source_path=source_path,
                    layer_name=rule.target_layer,
                    rule_type="INTER_MAX_DISPLACEMENT",
                    feature_id=str(fid_a),
                    ref_layer_name=rule.reference_layer,
                    severity=rule.severity,
                    description=(
                        f"Feature FID {fid_a} has no matching feature in '{rule.reference_layer}' "
                        f"within {search_radius:g} m search radius"
                    ),
                    metric_geom=err_g,
                )
            )

        matched_disps = list(feat_best_disp.values())

        if matched_disps:
            n_m = len(matched_disps)
            mean_d = sum(matched_disps) / n_m
            max_d = max(matched_disps)
            rmse = math.sqrt(sum(d * d for d in matched_disps) / n_m)
            ce90 = 1.5175 * rmse
            log_info(
                f"[INTER_MAX_DISPLACEMENT] {rule.target_layer} vs {rule.reference_layer} ({mode_label}): "
                f"matched={n_m:,}, flagged={len(errors):,}, mean={mean_d:.3f}m, max={max_d:.3f}m, "
                f"RMSE={rmse:.3f}m, indicative CE90={ce90:.3f}m"
            )

        return errors
