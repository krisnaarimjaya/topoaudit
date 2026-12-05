"""
topology/rules_polygon.py
PyQGIS Native Polygon topology rules: Must Not Overlap, Must Not Have Gaps.
Uses QgsSpatialIndex (C++ R-tree) for O(N log N) performance.
"""

from collections import defaultdict
from typing import Callable, Dict, List, Optional, Tuple

from qgis.core import (
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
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


@RuleRegistry.register
class PolygonOverlapRule(BaseTopologyRule):
    meta = RuleMetadata(
        code="MUST_NOT_OVERLAP",
        display_name="[Polygon] Must Not Overlap",
        category="POLYGON",
        target_categories=("POLYGON",),
        default_tolerance=0.001,
        default_severity="CRITICAL",
        description=(
            "Detects overlapping areas between polygons in the same layer. "
            "Example: two adjacent land-use parcels or administrative zones accidentally overlapping along their shared border."
        ),
        aliases=("POLYGON_OVERLAP",),
        auto_generate=True,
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
        ctx = build_metric_context(layer_a)
        is_cancelled = cancel_check or (lambda: False)
        on_status = getattr(rule, "_on_status", None)
        on_sub = getattr(rule, "_on_subprogress", None)
        total_feats = max(0, int(layer_a.featureCount()))
        tol = max(1e-6, float(rule.tolerance))
        tol_sq = tol * tol
        min_ov_area = max(tol_sq, float(rule.params.get("min_overlap_area", 0.0)))

        SUBDIVIDE_THRESHOLD = 1024
        SUBDIVIDE_MAX_NODES = 512
        tiles: List[Tuple[int, QgsGeometry]] = []
        index = QgsSpatialIndex()
        subdivided_count = 0

        req = QgsFeatureRequest().setSubsetOfAttributes([])
        loaded = 0
        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                return errors
            loaded += 1
            if (loaded % 2000 == 0) and (on_sub or on_status):
                msg = (
                    f"{rule.target_layer} (MUST_NOT_OVERLAP): indexing {loaded:,}"
                    + (f" / {total_feats:,}" if total_feats > 0 else "")
                    + f" polygons ({len(tiles):,} tiles)..."
                )
                if on_sub:
                    frac = 0.35 * (loaded / max(1, total_feats)) if total_feats > 0 else 0.15
                    on_sub(frac, msg)
                elif on_status:
                    on_status(msg)
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            fid = feat.id()
            # ctx.forward() already returns an isolated 2D clone (Z/M dropped)
            g_metric = ctx.forward(geom)
            if g_metric.isEmpty():
                continue

            # Adaptive Subdivide: split only giant polygons (>1024 vertices, e.g. forest/water with thousands of holes)
            # into <=512-vertex tiles so R-tree bounding boxes stay tight without overhead on normal polygons!
            const_g = g_metric.constGet()
            if const_g is not None and const_g.nCoordinates() > SUBDIVIDE_THRESHOLD:
                sub = g_metric.subdivide(SUBDIVIDE_MAX_NODES)
                sub_parts = (
                    explode_geometry(sub, QgsWkbTypes.GeometryType.PolygonGeometry)
                    if sub and not sub.isEmpty()
                    else []
                )
                if sub_parts:
                    subdivided_count += 1
                    geom_pieces = sub_parts
                else:
                    geom_pieces = [g_metric]
            else:
                geom_pieces = [g_metric]

            for piece in geom_pieces:
                if piece.isEmpty():
                    continue
                tid = len(tiles)
                tiles.append((fid, piece))
                idx_feat = QgsFeature(tid)
                idx_feat.setGeometry(piece)
                index.addFeature(idx_feat)

        tile_ids = list(range(len(tiles)))
        pair_parts: Dict[Tuple[int, int], List[QgsGeometry]] = defaultdict(list)

        def _worker(chunk_tids, stop_event):
            local_hits = []
            for tid_a in chunk_tids:
                if stop_event.is_set():
                    break
                fid_a, geom_a = tiles[tid_a]
                candidates = [
                    tb
                    for tb in index.intersects(geom_a.boundingBox())
                    if tb > tid_a and tiles[tb][0] != fid_a
                ]
                if not candidates:
                    continue

                engine_a = QgsGeometry.createGeometryEngine(geom_a.constGet())
                engine_a.prepareGeometry()

                for tid_b in candidates:
                    if stop_event.is_set():
                        break
                    fid_b, geom_b = tiles[tid_b]
                    try:
                        # Fast prepared GEOS check: skip disjoint AND touching-only adjacent neighbors
                        if not engine_a.intersects(geom_b.constGet()):
                            continue
                        if not engine_a.relatePattern(geom_b.constGet(), "2********"):
                            continue
                        inter = geom_a.intersection(geom_b)
                        if not inter or inter.isEmpty():
                            continue
                        pair_key = (fid_a, fid_b) if fid_a < fid_b else (fid_b, fid_a)
                        for poly_part in explode_geometry(inter, QgsWkbTypes.GeometryType.PolygonGeometry):
                            if poly_part.area() > 0.0:
                                local_hits.append((pair_key, poly_part))
                    except Exception as exc:
                        _ = exc
                        continue
            return local_hits

        def _on_chunk_done(done_cnt: int, total_cnt: int, chunk_hits: list):
            for pair_key, poly_part in chunk_hits:
                pair_parts[pair_key].append(poly_part)
            if on_sub or on_status:
                msg = (
                    f"{rule.target_layer} (MUST_NOT_OVERLAP): checked {done_cnt:,} / {total_cnt:,} "
                    f"tiles ({len(pair_parts):,} overlapping pair(s))..."
                )
                if on_sub:
                    on_sub(0.35 + 0.65 * (done_cnt / max(1, total_cnt)), msg)
                elif on_status:
                    on_status(msg)

        run_parallel_chunks(tile_ids, _worker, is_cancelled, on_chunk_done=_on_chunk_done)

        # Merge any overlap parts that straddled a subdivide grid line for the same (fid_a, fid_b) pair
        for (fid_a, fid_b), parts in pair_parts.items():
            if is_cancelled():
                break
            if len(parts) == 1:
                final_parts = parts
            else:
                merged = QgsGeometry.unaryUnion(parts)
                final_parts = explode_geometry(merged, QgsWkbTypes.GeometryType.PolygonGeometry) if merged and not merged.isEmpty() else parts

            for poly_part in final_parts:
                area = poly_part.area()
                if area > min_ov_area:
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
        description=(
            "Detects interior gaps/voids between adjacent polygons. "
            "Example: narrow sliver gaps left between neighboring land-cover polygons. "
            "Set Max Gap Area > 0 (e.g. 100 m²) to ignore large intentional holes such as lakes."
        ),
        aliases=("MUST_NOT_HAVE_GAPS",),
        auto_generate=False,
        param_specs=(
            ParamSpec(
                key="max_gap_area",
                label="Max Gap Area (Sliver)",
                param_type="float",
                default=0.0,
                unit="m²",
                min_val=0.0,
                max_val=1e9,
                decimals=2,
                step=10.0,
                tooltip="0 = report all interior gaps. > 0 (e.g. 100 m²) = report only gaps with area <= this threshold (ignores large intentional holes like lakes).",
            ),
            ParamSpec(
                key="include_outer_boundary",
                label="Include Outer Coverage Boundary",
                param_type="bool",
                default=False,
                tooltip="Also emit the outer perimeter line of the merged polygon coverage as an INFO record.",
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
        on_status = getattr(rule, "_on_status", None)
        on_sub = getattr(rule, "_on_subprogress", None)
        total_feats = max(0, int(layer_a.featureCount()))
        tol = max(1e-6, float(rule.tolerance))
        tol_sq = tol * tol
        include_outer = bool(rule.params.get("include_outer_boundary", False))
        max_gap_area = max(0.0, float(rule.params.get("max_gap_area", 0.0)))

        poly_geoms: List[QgsGeometry] = []
        req = QgsFeatureRequest().setSubsetOfAttributes([])
        loaded = 0
        for feat in layer_a.getFeatures(req):
            if is_cancelled():
                return errors
            loaded += 1
            if (loaded % 2000 == 0) and (on_sub or on_status):
                msg = (
                    f"{rule.target_layer} (POLYGON_GAPS): loading {loaded:,}"
                    + (f" / {total_feats:,}" if total_feats > 0 else "")
                    + " polygons..."
                )
                if on_sub:
                    on_sub(0.5 * (loaded / max(1, total_feats)) if total_feats > 0 else 0.25, msg)
                elif on_status:
                    on_status(msg)
            geom = feat.geometry()
            if not geom or geom.isNull() or geom.isEmpty():
                continue
            g_metric = ctx.forward(geom)
            if not g_metric.isEmpty():
                if not g_metric.isGeosValid():
                    g_metric = g_metric.makeValid()
                for p in explode_geometry(g_metric, QgsWkbTypes.GeometryType.PolygonGeometry):
                    if not p.isEmpty():
                        poly_geoms.append(p)

        if len(poly_geoms) < 2:
            return errors

        if on_status:
            on_status(f"{rule.target_layer} (POLYGON_GAPS): running GEOS Unary Union on {len(poly_geoms):,} polygon parts...")
        merged = QgsGeometry.unaryUnion(poly_geoms)
        if not merged or merged.isEmpty():
            return errors

        gap_idx = 1
        for poly_part in explode_geometry(merged, QgsWkbTypes.GeometryType.PolygonGeometry):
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
                if hole_area > tol_sq and (max_gap_area <= 0.0 or hole_area <= max_gap_area):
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
