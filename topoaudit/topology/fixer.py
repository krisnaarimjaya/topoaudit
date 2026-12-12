"""
topology/fixer.py
Interactive, user-reviewed topology repair engine for TopoAudit.
All edits run inside QGIS's native edit buffer (beginEditCommand / endEditCommand)
without auto-committing, so the user can inspect changes on the Map Canvas,
Undo (Ctrl+Z) if needed, and Save Layer Edits when satisfied.
"""

from dataclasses import dataclass
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

from qgis.core import (
    QgsFeature,
    QgsFeatureRequest,
    QgsFieldConstraints,
    QgsGeometry,
    QgsMapLayer,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorDataProvider,
    QgsVectorLayer,
    QgsVectorLayerUtils,
    QgsWkbTypes,
)

from ..core.crs_utils import build_metric_context
from ..core.logger import log_error, log_info, log_warning
from ..core.models import TopologyError
from .base_rule import drop_zm, explode_geometry


@dataclass(frozen=True)
class FixAction:
    """Declarative right-click repair action for a specific error rule_type."""
    action_id: str
    label: str
    tooltip: str = ""


# ==============================================================================
# Declarative Registry of Available Right-Click Repair Actions per rule_type
# ==============================================================================

RULE_FIX_ACTIONS: Dict[str, List[FixAction]] = {
    "OGC_INVALID_GEOMETRY": [
        FixAction("fix_make_valid", "Repair Invalid Geometry (makeValid)", "Rebuild geometry into a valid OGC structure"),
        FixAction("fix_delete_invalid", "Delete Invalid / Collapsed Feature", "Delete degenerate zero-length or zero-area invalid feature that cannot be repaired by makeValid"),
    ],
    "GEOMETRI_KOSONG": [
        FixAction("fix_delete_empty", "Delete Empty Feature", "Remove feature with NULL/empty geometry"),
    ],
    "DUPLICATE_VERTEX": [
        FixAction("fix_remove_dup_vertices", "Remove Duplicate Vertices", "Remove consecutive redundant vertices within tolerance"),
    ],
    "MUST_BE_SINGLE_PART": [
        FixAction("fix_explode_singlepart", "Explode Multipart into Singlepart Features", "Split multipart feature into separate singlepart records (copies attributes)"),
    ],
    "LINE_DANGLE": [
        FixAction("fix_snap_dangle", "Snap Endpoint to Nearest Line (Undershoot)", "Snap the dangling endpoint onto the closest segment of the nearest line"),
        FixAction("fix_trim_overshoot", "Trim Overshoot Tail at Intersection", "Cut off only the overshoot tail past the nearest intersecting line, keeping the main line intact"),
        FixAction("fix_delete_overshoot", "Delete Entire Dangling Feature", "Delete the entire dangling line feature (use only for tiny stray fragments)"),
    ],
    "LINE_MUST_NOT_HAVE_PSEUDO_NODES": [
        FixAction("fix_merge_keep_a", "Merge Lines (Keep FID A Attributes)", "Merge FID A and FID B into one continuous line keeping FID A attributes"),
        FixAction("fix_merge_keep_b", "Merge Lines (Keep FID B Attributes)", "Merge FID A and FID B into one continuous line keeping FID B attributes"),
    ],
    "POINT_DUPLICATE": [
        FixAction("fix_delete_dup_b", "Delete Duplicate Point (Keep FID A)", "Delete FID B and keep FID A"),
        FixAction("fix_delete_dup_a", "Delete Duplicate Point (Keep FID B)", "Delete FID A and keep FID B"),
    ],
    "POLYGON_OVERLAP": [
        FixAction("fix_subtract_a", "Subtract Overlap from Feature A", "Clip overlapping area out of FID A (FID B stays intact)"),
        FixAction("fix_subtract_b", "Subtract Overlap from Feature B", "Clip overlapping area out of FID B (FID A stays intact)"),
    ],
    "POLYGON_GAP": [
        FixAction("fix_create_gap_poly", "Create New Polygon in Gap", "Insert a new polygon feature filling the interior gap"),
    ],
    "LINE_INTERSECTION": [
        FixAction("fix_split_lines", "Split Both Lines at Intersection", "Split FID A and FID B at the crossing point into connected segments"),
    ],
    "LINE_OVERLAP": [
        FixAction("fix_subtract_line_a", "Subtract Overlap from Line A", "Remove overlapping segment from FID A (FID B stays intact)"),
        FixAction("fix_subtract_line_b", "Subtract Overlap from Line B", "Remove overlapping segment from FID B (FID A stays intact)"),
    ],
    "MIN_LINE_LENGTH": [
        FixAction("fix_delete_short_line", "Delete Short Line Feature", "Remove line feature below minimum length threshold"),
    ],
    "MIN_POLYGON_AREA": [
        FixAction("fix_merge_into_neighbor", "Merge Small Polygon into Largest Adjacent Neighbor", "Combine sliver/small polygon into its largest touching neighbor and remove the sliver"),
        FixAction("fix_delete_small_polygon", "Delete Small Polygon Feature", "Remove polygon feature below minimum MMU area threshold"),
    ],
    "MIN_VERTEX_ANGLE": [
        FixAction("fix_remove_spike_vertex", "Remove Sharp Spike Vertex", "Delete the sharp bend vertex at the flagged coordinate while keeping the rest of the geometry intact"),
    ],
}


def get_available_fixes(rule_type: str) -> List[FixAction]:
    """Return available right-click repair actions for a given error rule_type."""
    return list(RULE_FIX_ACTIONS.get(rule_type, []))


def resolve_project_layer(layer_name: str) -> Optional[QgsVectorLayer]:
    """Find a live vector layer in the active QGIS project by name."""
    project = QgsProject.instance()
    if not project:
        return None
    for lyr in project.mapLayers().values():
        if (
            isinstance(lyr, QgsVectorLayer)
            and lyr.type() == QgsMapLayer.LayerType.VectorLayer
            and lyr.isValid()
            and not lyr.customProperty("topoaudit_error_layer")
            and lyr.name() == layer_name
        ):
            return lyr
    return None


def check_layer_editable(layer: Optional[QgsVectorLayer], layer_name: str) -> Tuple[bool, str]:
    """Verify the target layer is loaded in QGIS and supports geometry editing."""
    if layer is None or not layer.isValid():
        return (
            False,
            f"Layer '{layer_name}' is not loaded in the active QGIS Project. "
            "Load it into QGIS first to apply interactive repairs.",
        )
    caps = layer.dataProvider().capabilities()
    can_edit = bool(caps & QgsVectorDataProvider.Capability.ChangeGeometries)
    if not can_edit:
        return (
            False,
            f"Layer '{layer_name}' is read-only (e.g. FileGDB / WFS). "
            "Export/Save it as GeoPackage (.gpkg) and load into QGIS to enable interactive repair.",
        )
    return True, ""


# ==============================================================================
# Internal Geometry & Feature Helpers
# ==============================================================================

def _coerce_geom_for_layer(geom: QgsGeometry, layer: QgsVectorLayer) -> QgsGeometry:
    """
    Ensure geometry strictly matches the target layer's geometry family (Point/Line/Polygon)
    and Multi* requirement so OGR/FileGDB/GPKG commits never fail on GeometryCollection or wrong types.
    """
    if not geom or geom.isNull() or geom.isEmpty():
        return QgsGeometry()

    out = QgsGeometry(geom)
    target_gtype = QgsWkbTypes.geometryType(layer.wkbType())
    cur_flat = QgsWkbTypes.flatType(out.wkbType())
    cur_gtype = QgsWkbTypes.geometryType(out.wkbType())

    # Unwrap GeometryCollection or mismatched geometry types (e.g. from makeValid/difference)
    if cur_flat == QgsWkbTypes.Type.GeometryCollection or cur_gtype != target_gtype:
        matching_parts = [drop_zm(p) for p in explode_geometry(out, target_gtype) if not p.isEmpty()]
        if not matching_parts:
            return QgsGeometry()
        out = matching_parts[0] if len(matching_parts) == 1 else QgsGeometry.collectGeometry(matching_parts)

    if QgsWkbTypes.isMultiType(layer.wkbType()) and not out.isMultipart():
        out.convertToMultiType()
    if QgsWkbTypes.flatType(out.wkbType()) == QgsWkbTypes.Type.GeometryCollection:
        return QgsGeometry()
    return out


def _is_integer_field(fld) -> bool:
    """Return True if a QgsField represents an integer/serial type (Qt5 & Qt6 safe)."""
    tname = (fld.typeName() or "").lower()
    return any(tok in tname for tok in ("int", "serial", "long"))


def _parse_int(val) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    s = str(val).strip()
    if s and (s.isdigit() or (s.startswith("-") and s[1:].isdigit())):
        return int(s)
    return None


def _next_integer_pk(layer: QgsVectorLayer, field_idx: int, offset: int = 0) -> int:
    """Compute next available integer PK across committed provider rows and active edit buffer."""
    max_val = 0
    provider_max = _parse_int(layer.maximumValue(field_idx))
    if provider_max is not None:
        max_val = max(max_val, provider_max)

    buf = layer.editBuffer()
    if buf is not None:
        for feat in buf.addedFeatures().values():
            parsed = _parse_int(feat.attribute(field_idx))
            if parsed is not None:
                max_val = max(max_val, parsed)
    return max_val + 1 + offset


def _create_feature_for_insert(
    layer: QgsVectorLayer,
    new_geom: QgsGeometry,
    src_feat: Optional[QgsFeature] = None,
    pk_offset: int = 0,
) -> QgsFeature:
    """
    Create a new QgsFeature safe for committing to PostGIS, GeoPackage, SpatiaLite, SHP, or Memory.
    Respects dynamic provider Primary Keys (e.g. PostGIS 'smid', 'gid', 'ogc_fid'), UNIQUE constraints,
    and database sequences (nextval / Autogenerate) via QgsVectorLayerUtils.createFeature().
    """
    provider = layer.dataProvider()
    pk_idxs: Set[int] = set(provider.pkAttributeIndexes()) if provider else set()
    unique_idxs: Set[int] = set(pk_idxs)

    fields = layer.fields()
    for idx, fld in enumerate(fields):
        constraints = fld.constraints().constraints()
        if constraints & QgsFieldConstraints.Constraint.ConstraintUnique:
            unique_idxs.add(idx)
        elif fld.name().lower() in ("fid", "objectid", "ogc_fid", "gid"):
            unique_idxs.add(idx)

    attrs_dict: Dict[int, object] = {}
    src_attrs = list(src_feat.attributes()) if src_feat is not None else []

    for idx, fld in enumerate(fields):
        if idx not in unique_idxs:
            if src_feat is not None and idx < len(src_attrs):
                attrs_dict[idx] = src_attrs[idx]
            continue

        # Primary key / UNIQUE column: let DB sequence or layer default handle it if available
        default_clause = provider.defaultValueClause(idx) if provider else ""
        default_def = layer.defaultValueDefinition(idx)
        if default_clause or default_def.isValid():
            continue

        # Fallback for PostGIS/DB integer PK tables without SERIAL/sequence (e.g. imported 'smid')
        if idx in pk_idxs and _is_integer_field(fld):
            attrs_dict[idx] = _next_integer_pk(layer, idx, offset=pk_offset)

    coerced_geom = _coerce_geom_for_layer(new_geom, layer)
    return QgsVectorLayerUtils.createFeature(layer, coerced_geom, attrs_dict)


def _clone_feature_for_insert(
    src_feat: QgsFeature,
    layer: QgsVectorLayer,
    new_geom: QgsGeometry,
    pk_offset: int = 0,
) -> QgsFeature:
    """Create a new QgsFeature copying non-PK attributes safely for any provider."""
    return _create_feature_for_insert(layer, new_geom, src_feat=src_feat, pk_offset=pk_offset)


def _to_int_fid(val) -> Optional[int]:
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _error_point_xy(err: TopologyError) -> Optional[QgsPointXY]:
    if err.coord_x is not None and err.coord_y is not None:
        return QgsPointXY(float(err.coord_x), float(err.coord_y))
    if err.geometry_wkt:
        g = QgsGeometry.fromWkt(err.geometry_wkt)
        if g and not g.isEmpty():
            c = g.centroid().asPoint()
            return QgsPointXY(c.x(), c.y())
    return None


def _split_line_at_point(geom: QgsGeometry, split_pt: QgsPointXY) -> Optional[Tuple[QgsGeometry, QgsGeometry]]:
    """Split a 2D LineString/MultiLineString at the closest location to split_pt."""
    g2d = drop_zm(geom)
    polylines = g2d.asMultiPolyline() if g2d.isMultipart() else [g2d.asPolyline()]
    polylines = [pl for pl in polylines if len(pl) >= 2]
    if not polylines:
        return None

    best_part = -1
    best_dist_sq = float("inf")
    best_proj: Optional[QgsPointXY] = None
    best_after_vtx = -1

    for p_idx, pl in enumerate(polylines):
        part_g = QgsGeometry.fromPolylineXY(pl)
        dist_sq, proj_pt, after_vtx, _ = part_g.closestSegmentWithContext(split_pt, 0.0)
        if dist_sq >= 0.0 and dist_sq < best_dist_sq and after_vtx > 0:
            best_dist_sq = dist_sq
            best_part = p_idx
            best_proj = proj_pt
            best_after_vtx = after_vtx

    if best_part < 0 or best_proj is None:
        return None

    target_pl = polylines[best_part]
    part1_pts = list(target_pl[:best_after_vtx]) + [best_proj]
    part2_pts = [best_proj] + list(target_pl[best_after_vtx:])

    g1 = QgsGeometry.fromPolylineXY(part1_pts)
    g2 = QgsGeometry.fromPolylineXY(part2_pts)
    if g1.length() <= 1e-9 or g2.length() <= 1e-9:
        return None

    # Preserve any untouched parts of a multipart feature on g1
    if len(polylines) > 1:
        other_parts = [pl for idx, pl in enumerate(polylines) if idx != best_part]
        g1 = QgsGeometry.fromMultiPolylineXY(other_parts + [part1_pts])
    return g1, g2


# ==============================================================================
# Single-Error Fix Implementations (Must be called inside an active edit session)
# ==============================================================================

def _apply_single_fix_in_edit_buffer(
    layer: QgsVectorLayer,
    err: TopologyError,
    action_id: str,
    tolerance: float = 0.001,
    search_radius: float = 50.0,
) -> Tuple[bool, str]:
    fid_a = _to_int_fid(err.feature_id)
    fid_b = _to_int_fid(err.ref_feature_id) if err.ref_feature_id is not None else None

    if action_id == "fix_make_valid":
        if fid_a is None:
            return False, "Invalid feature ID."
        feat = layer.getFeature(fid_a)
        if not feat.isValid():
            return False, f"FID {fid_a} not found."
        raw_g = feat.geometry()
        wkb = raw_g.wkbType()
        clean_g = drop_zm(raw_g) if (QgsWkbTypes.hasZ(wkb) or QgsWkbTypes.hasM(wkb)) else raw_g
        fixed = clean_g.makeValid()
        coerced = _coerce_geom_for_layer(fixed, layer)
        if coerced.isEmpty():
            target_label = QgsWkbTypes.geometryDisplayString(QgsWkbTypes.geometryType(layer.wkbType()))
            collapsed_to = (
                QgsWkbTypes.geometryDisplayString(QgsWkbTypes.geometryType(fixed.wkbType()))
                if (fixed and not fixed.isEmpty())
                else "Empty"
            )
            return (
                False,
                f"FID {fid_a} is a collapsed/degenerate geometry (makeValid produced {collapsed_to}) "
                f"and cannot become a valid {target_label}. Use 'Delete Invalid / Collapsed Feature' to remove it.",
            )
        ok = layer.changeGeometry(fid_a, coerced)
        return ok, f"Repaired invalid geometry on FID {fid_a}." if ok else f"Failed updating FID {fid_a}."

    if action_id == "fix_delete_invalid":
        if fid_a is None:
            return False, "Invalid feature ID."
        ok = layer.deleteFeature(fid_a)
        return ok, f"Deleted invalid/collapsed feature FID {fid_a}." if ok else f"Failed deleting FID {fid_a}."

    if action_id == "fix_delete_empty":
        if fid_a is None:
            return False, "Invalid feature ID."
        ok = layer.deleteFeature(fid_a)
        return ok, f"Deleted empty feature FID {fid_a}." if ok else f"Failed deleting FID {fid_a}."

    if action_id == "fix_remove_dup_vertices":
        if fid_a is None:
            return False, "Invalid feature ID."
        feat = layer.getFeature(fid_a)
        if not feat.isValid():
            return False, f"FID {fid_a} not found."
        ctx = build_metric_context(layer)
        # Remove duplicate nodes in exact metric CRS (matches DuplicateVerticesRule detection 100%)
        g_metric = ctx.forward(feat.geometry())
        if g_metric.isEmpty():
            return False, f"FID {fid_a} has empty geometry."
        g_metric.removeDuplicateNodes(max(1e-6, float(tolerance)))
        repaired = ctx.reverse(g_metric)
        coerced = _coerce_geom_for_layer(repaired, layer)
        if coerced.isEmpty():
            return False, f"Repaired geometry for FID {fid_a} became empty."
        ok = layer.changeGeometry(fid_a, coerced)
        return ok, f"Removed duplicate vertices on FID {fid_a}." if ok else f"Failed updating FID {fid_a}."

    if action_id == "fix_explode_singlepart":
        if fid_a is None:
            return False, "Invalid feature ID."
        feat = layer.getFeature(fid_a)
        if not feat.isValid():
            return False, f"FID {fid_a} not found."
        target_gtype = QgsWkbTypes.geometryType(layer.wkbType())
        parts = [p for p in explode_geometry(feat.geometry(), target_gtype) if not p.isEmpty()]
        if len(parts) <= 1:
            return False, f"FID {fid_a} is already singlepart."
        coerced_first = _coerce_geom_for_layer(parts[0], layer)
        if coerced_first.isEmpty():
            return False, f"Failed coercing part 1 of FID {fid_a}."
        ok = layer.changeGeometry(fid_a, coerced_first)
        if not ok:
            return False, f"Failed updating FID {fid_a}."
        new_feats = []
        for p in parts[1:]:
            cp = _coerce_geom_for_layer(p, layer)
            if not cp.isEmpty():
                new_feats.append(_clone_feature_for_insert(feat, layer, cp, pk_offset=len(new_feats)))
        ok_add = layer.addFeatures(new_feats) if new_feats else True
        return ok_add, f"Exploded FID {fid_a} into {1 + len(new_feats)} singlepart features."

    if action_id == "fix_delete_overshoot":
        if fid_a is None:
            return False, "Invalid feature ID."
        ok = layer.deleteFeature(fid_a)
        return ok, f"Deleted dangling feature FID {fid_a}." if ok else f"Failed deleting FID {fid_a}."

    if action_id == "fix_trim_overshoot":
        if fid_a is None:
            return False, "Invalid feature ID."
        feat = layer.getFeature(fid_a)
        if not feat.isValid():
            return False, f"FID {fid_a} not found."
        err_pt = _error_point_xy(err)
        if err_pt is None:
            return False, "Missing error coordinate for overshoot."

        geom_2d = drop_zm(feat.geometry())
        if geom_2d.isEmpty():
            return False, f"FID {fid_a} has empty geometry."

        # Find all intersection points between FID A and other lines in the layer
        err_pt_geom = QgsGeometry.fromPointXY(err_pt)
        req = QgsFeatureRequest().setFilterRect(geom_2d.boundingBox()).setSubsetOfAttributes([])
        best_cut_pt: Optional[QgsPointXY] = None
        best_cut_dist = float("inf")

        for other in layer.getFeatures(req):
            if other.id() == fid_a:
                continue
            og = drop_zm(other.geometry())
            if og.isEmpty() or not geom_2d.intersects(og):
                continue
            inter = geom_2d.intersection(og)
            if not inter or inter.isEmpty():
                continue
            for pt_g in explode_geometry(inter, QgsWkbTypes.GeometryType.PointGeometry):
                d = pt_g.distance(err_pt_geom)
                # Ignore the dangling endpoint itself (must be a distinct crossing point)
                if d > 1e-9 and d < best_cut_dist:
                    best_cut_dist = d
                    best_cut_pt = pt_g.asPoint()

        if best_cut_pt is None:
            return (
                False,
                f"No intersecting line found on FID {fid_a} to trim. "
                "Use 'Snap Endpoint' for undershoots or 'Delete Entire Dangling Feature' for stray fragments.",
            )

        split_res = _split_line_at_point(geom_2d, best_cut_pt)
        if split_res is None:
            return False, f"Could not split FID {fid_a} at the intersection point."

        g1, g2 = split_res
        # Keep the part that does NOT contain the dangling overshoot endpoint (the farther/main body)
        d1 = g1.distance(err_pt_geom)
        d2 = g2.distance(err_pt_geom)
        kept = g2 if d1 < d2 else g1
        if kept.isEmpty():
            return False, f"Trimmed geometry for FID {fid_a} is empty."

        ok = layer.changeGeometry(fid_a, _coerce_geom_for_layer(kept, layer))
        return ok, f"Trimmed overshoot tail on FID {fid_a} cleanly at intersection."

    if action_id == "fix_snap_dangle":
        if fid_a is None:
            return False, "Invalid feature ID."
        feat = layer.getFeature(fid_a)
        if not feat.isValid():
            return False, f"FID {fid_a} not found."
        err_pt = _error_point_xy(err)
        if err_pt is None:
            return False, "Missing error coordinate for dangle."

        # Strip Z/M into a clean 2D clone so NaN Z/M values (common in FileGDB) never break vertex ops
        geom_2d = drop_zm(feat.geometry())
        if geom_2d.isEmpty():
            return False, f"FID {fid_a} has empty geometry."

        # Compute exact nearest snap point in metric CRS to avoid degree-unit epsilon underflow (1e-8 deg^2 ~ 11 m!)
        ctx = build_metric_context(layer)
        err_pt_metric_g = ctx.forward(QgsGeometry.fromPointXY(err_pt))
        if err_pt_metric_g.isEmpty():
            return False, "Failed transforming error point to metric CRS."
        err_pt_m = err_pt_metric_g.asPoint()

        eff_radius = max(float(search_radius), 5.0)
        pad = (eff_radius / 111000.0) * 1.2 if ctx.is_transformed else eff_radius * 1.2
        search_rect = QgsRectangle(err_pt.x() - pad, err_pt.y() - pad, err_pt.x() + pad, err_pt.y() + pad)

        best_snap_m: Optional[QgsPointXY] = None
        best_dist_sq = float("inf")
        req = QgsFeatureRequest().setFilterRect(search_rect).setSubsetOfAttributes([])
        for other in layer.getFeatures(req):
            if other.id() == fid_a:
                continue
            og_m = ctx.forward(other.geometry())
            if og_m.isEmpty():
                continue
            d_sq, pt_on_seg, _, _ = og_m.closestSegmentWithContext(err_pt_m, 0.0)
            if d_sq >= 0.0 and not pt_on_seg.isEmpty() and d_sq < best_dist_sq:
                best_dist_sq = d_sq
                best_snap_m = pt_on_seg

        if best_snap_m is None:
            return False, f"No nearby line found within {eff_radius:g} m to snap FID {fid_a}."

        best_snap_orig_g = ctx.reverse(QgsGeometry.fromPointXY(best_snap_m))
        if best_snap_orig_g.isEmpty():
            return False, "Failed transforming snap point back to layer CRS."
        best_snap = best_snap_orig_g.asPoint()

        # Locate exact endpoint vertex on clean 2D geometry and move it to best_snap
        _, vtx_idx, _, _, _ = geom_2d.closestVertex(err_pt)
        if vtx_idx < 0:
            return False, f"Could not locate endpoint vertex on FID {fid_a}."
        if not geom_2d.moveVertex(best_snap.x(), best_snap.y(), vtx_idx):
            return False, f"Failed moving vertex on FID {fid_a}."
        ok = layer.changeGeometry(fid_a, _coerce_geom_for_layer(geom_2d, layer))
        return ok, f"Snapped dangling endpoint of FID {fid_a} to nearest line."

    if action_id in ("fix_merge_keep_a", "fix_merge_keep_b"):
        if fid_a is None or fid_b is None:
            return False, "Pseudo node merge requires both FID A and FID B."
        keep_fid, drop_fid = (fid_a, fid_b) if action_id == "fix_merge_keep_a" else (fid_b, fid_a)
        f_keep = layer.getFeature(keep_fid)
        f_drop = layer.getFeature(drop_fid)
        if not f_keep.isValid() or not f_drop.isValid():
            return False, f"Features FID {keep_fid} / {drop_fid} not found (may already be merged)."
        combined = drop_zm(f_keep.geometry()).combine(drop_zm(f_drop.geometry()))
        merged = combined.mergeLines()
        if not merged or merged.isEmpty():
            return False, "Failed merging line geometries."
        ok1 = layer.changeGeometry(keep_fid, _coerce_geom_for_layer(merged, layer))
        ok2 = layer.deleteFeature(drop_fid) if ok1 else False
        return (ok1 and ok2), f"Merged FID {drop_fid} into FID {keep_fid}."

    if action_id in ("fix_delete_dup_b", "fix_delete_dup_a"):
        drop_fid = fid_b if action_id == "fix_delete_dup_b" else fid_a
        if drop_fid is None:
            return False, "Target feature ID not found."
        ok = layer.deleteFeature(drop_fid)
        return ok, f"Deleted duplicate point FID {drop_fid}." if ok else f"Failed deleting FID {drop_fid}."

    if action_id in ("fix_subtract_a", "fix_subtract_b", "fix_subtract_line_a", "fix_subtract_line_b"):
        if fid_a is None or fid_b is None:
            return False, "Overlap subtraction requires both FID A and FID B."
        target_fid, clip_fid = (
            (fid_a, fid_b) if action_id in ("fix_subtract_a", "fix_subtract_line_a") else (fid_b, fid_a)
        )
        f_tgt = layer.getFeature(target_fid)
        f_clip = layer.getFeature(clip_fid)
        if not f_tgt.isValid() or not f_clip.isValid():
            return False, f"Features FID {target_fid} / {clip_fid} not found."
        diff = drop_zm(f_tgt.geometry()).difference(drop_zm(f_clip.geometry()))
        if not diff or diff.isEmpty():
            ok = layer.deleteFeature(target_fid)
            return ok, f"FID {target_fid} was completely overlapped by FID {clip_fid} — deleted FID {target_fid}."
        ok = layer.changeGeometry(target_fid, _coerce_geom_for_layer(diff, layer))
        return ok, f"Subtracted overlap with FID {clip_fid} from FID {target_fid}."

    if action_id == "fix_create_gap_poly":
        if not err.geometry_wkt:
            return False, "Gap geometry WKT is missing."
        gap_geom = QgsGeometry.fromWkt(err.geometry_wkt)
        if not gap_geom or gap_geom.isEmpty():
            return False, "Invalid gap geometry."
        new_f = _create_feature_for_insert(layer, gap_geom, src_feat=None)
        ok = layer.addFeatures([new_f])
        return ok, "Created new polygon feature filling the gap."

    if action_id == "fix_split_lines":
        if fid_a is None or fid_b is None:
            return False, "Line split requires both FID A and FID B."
        err_pt = _error_point_xy(err)
        if err_pt is None:
            return False, "Missing intersection point."
        split_count = 0
        for fid in (fid_a, fid_b):
            f = layer.getFeature(fid)
            if not f.isValid():
                continue
            res = _split_line_at_point(f.geometry(), err_pt)
            if res is None:
                continue
            g1, g2 = res
            if layer.changeGeometry(fid, _coerce_geom_for_layer(g1, layer)):
                if layer.addFeatures([_clone_feature_for_insert(f, layer, g2)]):
                    split_count += 1
        if split_count == 0:
            return False, "Could not split lines at the intersection point."
        return True, f"Split {split_count} line feature(s) at intersection (FID {fid_a} & FID {fid_b})."

    if action_id in ("fix_delete_short_line", "fix_delete_small_polygon"):
        if fid_a is None:
            return False, "Invalid feature ID."
        ok = layer.deleteFeature(fid_a)
        label = "short line" if action_id == "fix_delete_short_line" else "small polygon"
        return ok, f"Deleted {label} FID {fid_a}." if ok else f"Failed deleting FID {fid_a}."

    if action_id == "fix_merge_into_neighbor":
        if fid_a is None:
            return False, "Invalid feature ID."
        feat = layer.getFeature(fid_a)
        if not feat.isValid():
            return False, f"FID {fid_a} not found."
        geom_a = drop_zm(feat.geometry())
        if geom_a.isEmpty():
            return False, f"FID {fid_a} has empty geometry."

        req = QgsFeatureRequest().setFilterRect(geom_a.boundingBox()).setSubsetOfAttributes([])
        best_neighbor = None
        best_area = -1.0
        for cand in layer.getFeatures(req):
            if cand.id() == fid_a:
                continue
            cg = drop_zm(cand.geometry())
            if cg.isEmpty() or not geom_a.intersects(cg):
                continue
            c_area = cg.area()
            if c_area > best_area:
                best_area = c_area
                best_neighbor = (cand.id(), cg)

        if best_neighbor is None:
            return False, f"No adjacent touching polygon found for FID {fid_a}. Use 'Delete Small Polygon Feature' instead."

        nbr_fid, nbr_geom = best_neighbor
        merged = nbr_geom.combine(geom_a)
        coerced = _coerce_geom_for_layer(merged, layer)
        if coerced.isEmpty():
            return False, f"Failed merging FID {fid_a} into neighbor FID {nbr_fid}."
        ok1 = layer.changeGeometry(nbr_fid, coerced)
        ok2 = layer.deleteFeature(fid_a) if ok1 else False
        return (ok1 and ok2), f"Merged small polygon FID {fid_a} into adjacent neighbor FID {nbr_fid}."

    if action_id == "fix_remove_spike_vertex":
        if fid_a is None:
            return False, "Invalid feature ID."
        feat = layer.getFeature(fid_a)
        if not feat.isValid():
            return False, f"FID {fid_a} not found."
        err_pt = _error_point_xy(err)
        if err_pt is None:
            return False, "Missing spike vertex coordinate."
        geom_2d = drop_zm(feat.geometry())
        if geom_2d.isEmpty():
            return False, f"FID {fid_a} has empty geometry."
        _, vtx_idx, _, _, _ = geom_2d.closestVertex(err_pt)
        if vtx_idx < 0:
            return False, f"Could not locate sharp vertex on FID {fid_a}."
        if not geom_2d.deleteVertex(vtx_idx):
            return False, f"Could not remove sharp vertex on FID {fid_a} (minimum vertex count reached)."
        coerced = _coerce_geom_for_layer(geom_2d, layer)
        if coerced.isEmpty():
            return False, f"Geometry of FID {fid_a} became empty after removing spike vertex."
        ok = layer.changeGeometry(fid_a, coerced)
        return ok, f"Removed sharp spike vertex on FID {fid_a}."

    return False, f"Unsupported repair action: {action_id}"


# ==============================================================================
# Public Entry Points (Undo-Safe Edit Buffer Wrapper)
# ==============================================================================

FEATURE_WIDE_ACTIONS = {
    "fix_make_valid",
    "fix_delete_invalid",
    "fix_remove_dup_vertices",
    "fix_explode_singlepart",
    "fix_delete_empty",
    "fix_delete_overshoot",
    "fix_delete_short_line",
    "fix_delete_small_polygon",
    "fix_merge_into_neighbor",
}


def apply_fixes(
    errors: List[TopologyError],
    action_id: str,
    layer: Optional[QgsVectorLayer] = None,
    tolerance: float = 0.001,
    search_radius: float = 50.0,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[int, int, List[str]]:
    """
    Apply a chosen repair action to one or more TopologyErrors on the same layer.
    Wraps all edits in a single QGIS undo command (beginEditCommand / endEditCommand)
    without auto-committing so Ctrl+Z works cleanly.

    Returns (fixed_count, failed_count, messages).
    """
    if not errors:
        return 0, 0, ["No errors selected."]

    layer_name = errors[0].layer_name
    target_layer = layer if layer is not None else resolve_project_layer(layer_name)
    editable, err_msg = check_layer_editable(target_layer, layer_name)
    if not editable:
        return 0, len(errors), [err_msg]

    if target_layer is None:
        return 0, len(errors), [f"Layer '{layer_name}' is not available."]
    if not target_layer.isEditable():
        if not target_layer.startEditing():
            return 0, len(errors), [f"Could not start edit session on layer '{layer_name}'."]

    is_cancelled = cancel_check or (lambda: False)
    fixed_count = 0
    failed_count = 0
    messages: List[str] = []
    total = len(errors)

    # For feature-wide actions (e.g. makeValid on 2,387 rows), avoid repairing the exact same FID repeatedly
    dedupe_fid = action_id in FEATURE_WIDE_ACTIONS
    repaired_fids: Set[str] = set()
    t_fix_start = time.perf_counter()

    target_layer.beginEditCommand(f"TopoAudit Fix: {action_id} ({total} item(s))")
    try:
        for idx, err in enumerate(errors):
            if is_cancelled():
                messages.append("Batch repair cancelled by user.")
                break
            if err.status == "FIXED":
                continue

            fid_key = str(err.feature_id)
            if dedupe_fid and fid_key in repaired_fids:
                err.status = "FIXED"
                fixed_count += 1
            else:
                ok, msg = _apply_single_fix_in_edit_buffer(
                    target_layer, err, action_id, tolerance=tolerance, search_radius=search_radius
                )
                if ok:
                    err.status = "FIXED"
                    fixed_count += 1
                    if dedupe_fid:
                        repaired_fids.add(fid_key)
                else:
                    failed_count += 1
                messages.append(msg)

            if on_progress:
                on_progress(
                    idx + 1,
                    total,
                    f"Repairing {idx + 1:,} / {total:,} ({fixed_count:,} fixed)...",
                )
    except Exception as exc:
        target_layer.destroyEditCommand()
        log_error(f"REPAIR ABORTED | layer={layer_name} | action={action_id}: {exc}", exc=exc)
        return 0, len(errors), [f"Repair aborted due to error: {exc}"]

    dt_fix = time.perf_counter() - t_fix_start
    if fixed_count > 0:
        target_layer.endEditCommand()
        target_layer.triggerRepaint()
        log_info(
            f"REPAIR OK | layer={layer_name} | action={action_id} | "
            f"fixed={fixed_count:,}, failed={failed_count:,} | time={dt_fix:.2f}s"
        )
    else:
        target_layer.destroyEditCommand()
        log_warning(
            f"REPAIR NO-OP | layer={layer_name} | action={action_id} | "
            f"failed={failed_count:,} | reason={messages[0] if messages else '-'}"
        )

    return fixed_count, failed_count, messages
