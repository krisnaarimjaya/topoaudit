"""
topology/base_rule.py
Base class, metadata schema, and geometry helper utilities for TopoAudit rules.
"""

from abc import ABC, abstractmethod
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from qgis.core import (
    QgsGeometry,
    QgsVectorLayer,
    QgsWkbTypes,
)

from ..core.crs_utils import MetricTransformContext
from ..core.models import TopologyError, TopologyRule


@dataclass(frozen=True)
class ParamSpec:
    """Declarative parameter definition for dynamic UI generation in AddRuleDialog."""
    key: str
    label: str
    param_type: str  # "float", "bool", "str"
    default: Any
    unit: str = ""
    min_val: float = 0.0
    max_val: float = 1e9
    decimals: int = 3
    step: float = 0.5
    placeholder: str = ""
    tooltip: str = ""


@dataclass(frozen=True)
class RuleMetadata:
    """Declarative metadata used by both RuleRegistry and UI dialogs."""
    code: str
    display_name: str
    category: str                      # POLYGON, LINE, POINT, INTER_LAYER, GENERAL
    target_categories: Tuple[str, ...] # Allowed geometry categories for Layer A
    ref_categories: Tuple[str, ...] = ()
    default_tolerance: float = 0.001
    default_severity: str = "CRITICAL"
    description: str = ""
    aliases: Tuple[str, ...] = ()
    auto_generate: bool = False        # Included when auto-generating rules from metadata
    param_specs: Tuple[ParamSpec, ...] = ()


class BaseTopologyRule(ABC):
    """Abstract base class for all TopoAudit topology rules."""

    meta: RuleMetadata

    @abstractmethod
    def validate(
        self,
        layer_a: QgsVectorLayer,
        rule: TopologyRule,
        source_name: str,
        source_path: str,
        layer_b: Optional[QgsVectorLayer] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[TopologyError]:
        """Execute validation and return detected TopologyError instances."""
        raise NotImplementedError


# ==============================================================================
# Geometry Helpers (PyQGIS Native)
# ==============================================================================

def geom_centroid_xy(geom: QgsGeometry) -> Tuple[Optional[float], Optional[float]]:
    """Safely extract representative (x, y) coordinates from any QgsGeometry."""
    if not geom or geom.isEmpty():
        return None, None
    pt_geom = geom.centroid()
    if pt_geom and not pt_geom.isEmpty():
        pt = pt_geom.asPoint()
        return pt.x(), pt.y()
    pt_geom = geom.pointOnSurface()
    if pt_geom and not pt_geom.isEmpty():
        pt = pt_geom.asPoint()
        return pt.x(), pt.y()
    return None, None


def geom_type_label(geom: QgsGeometry) -> str:
    """Normalize QgsGeometry flat type to 'Point', 'LineString', or 'Polygon'."""
    gtype = QgsWkbTypes.geometryType(geom.wkbType())
    if gtype == QgsWkbTypes.GeometryType.PointGeometry:
        return "Point"
    if gtype == QgsWkbTypes.GeometryType.LineGeometry:
        return "LineString"
    if gtype == QgsWkbTypes.GeometryType.PolygonGeometry:
        return "Polygon"
    return "Point"


def explode_geometry(geom: QgsGeometry, target_geom_type: Optional[int] = None) -> List[QgsGeometry]:
    """
    Explode any Multi* or GeometryCollection into a flat list of single-part QgsGeometries.
    Optionally filter by QgsWkbTypes.GeometryType (PointGeometry, LineGeometry, PolygonGeometry).
    """
    if not geom or geom.isEmpty():
        return []

    parts: List[QgsGeometry] = []
    flat_type = QgsWkbTypes.flatType(geom.wkbType())

    if flat_type == QgsWkbTypes.Type.GeometryCollection:
        for sub in geom.asGeometryCollection():
            parts.extend(explode_geometry(sub, target_geom_type))
    elif geom.isMultipart():
        for sub in geom.asGeometryCollection():
            if not sub.isEmpty():
                if target_geom_type is None or QgsWkbTypes.geometryType(sub.wkbType()) == target_geom_type:
                    parts.append(QgsGeometry(sub))
    else:
        if target_geom_type is None or QgsWkbTypes.geometryType(geom.wkbType()) == target_geom_type:
            parts.append(QgsGeometry(geom))

    return parts


def drop_zm(geom: QgsGeometry) -> QgsGeometry:
    """Return a safe 2D clone of geom (drops Z and M without mutating shared C++ state)."""
    if not geom or geom.isNull() or geom.isEmpty():
        return QgsGeometry()
    const_g = geom.constGet()
    if const_g is None:
        return QgsGeometry()
    clone = const_g.clone()
    if clone is None:
        return QgsGeometry()
    clone.dropZValue()
    clone.dropMValue()
    return QgsGeometry(clone)


def run_parallel_chunks(
    items: Sequence[Any],
    worker_fn: Callable[[Sequence[Any], threading.Event], List[Any]],
    is_cancelled: Callable[[], bool],
    on_chunk_done: Optional[Callable[[int, int, List[Any]], None]] = None,
    min_parallel_items: int = 400,
    max_workers: Optional[int] = None,
) -> List[Any]:
    """
    Execute read-only GEOS/spatial-index work across a ThreadPoolExecutor while keeping
    Qt UI event pumping (is_cancelled) and result aggregation strictly on the caller thread.
    """
    total = len(items)
    if total == 0:
        return []

    stop_event = threading.Event()

    # Fast single-thread path for small datasets (avoids pool startup overhead)
    if total < min_parallel_items:
        results = worker_fn(items, stop_event)
        if on_chunk_done:
            on_chunk_done(total, total, results)
        return results

    workers = max_workers or min(16, max(2, (os.cpu_count() or 4) - 2))
    # Aim for ~4-8 chunks per worker for smooth progress updates and good load balancing
    chunk_size = max(100, min(2000, total // max(1, workers * 6)))
    chunks = [items[i : i + chunk_size] for i in range(0, total, chunk_size)]

    all_results: List[Any] = []
    done_items = 0

    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = {}
        chunk_iter = iter(chunks)

        # Keep bounded in-flight futures (2 * workers) so memory stays flat & Stop is instant
        def _submit_next():
            try:
                ch = next(chunk_iter)
                fut = executor.submit(worker_fn, ch, stop_event)
                pending[fut] = len(ch)
                return True
            except StopIteration:
                return False

        for _ in range(workers * 2):
            if not _submit_next():
                break

        while pending:
            if is_cancelled():
                stop_event.set()
                for fut in pending:
                    fut.cancel()
                break

            done_set, _ = wait(list(pending.keys()), timeout=0.15, return_when=FIRST_COMPLETED)
            for fut in done_set:
                ch_len = pending.pop(fut)
                done_items += ch_len
                try:
                    res = fut.result()
                except Exception:
                    res = []
                if res:
                    all_results.extend(res)
                if on_chunk_done:
                    on_chunk_done(done_items, total, res)
                if not stop_event.is_set():
                    _submit_next()

    return all_results


def make_error(
    ctx: MetricTransformContext,
    source_name: str,
    source_path: str,
    layer_name: str,
    rule_type: str,
    feature_id: Any,
    severity: str,
    description: str,
    metric_geom: Optional[QgsGeometry] = None,
    orig_geom: Optional[QgsGeometry] = None,
    ref_feature_id: Optional[Any] = None,
    ref_layer_name: Optional[str] = None,
) -> TopologyError:
    """
    Construct a TopologyError with geometry guaranteed to be in the original layer CRS.
    """
    display_geom = orig_geom
    if display_geom is None and metric_geom is not None and not metric_geom.isEmpty():
        display_geom = ctx.reverse(metric_geom)

    if display_geom is not None and not display_geom.isEmpty():
        cx, cy = geom_centroid_xy(display_geom)
        wkt = display_geom.asWkt()
        gtype = geom_type_label(display_geom)
    else:
        cx, cy, wkt, gtype = None, None, None, "Point"

    return TopologyError(
        source_name=source_name,
        source_path=source_path,
        layer_name=layer_name,
        rule_type=rule_type,
        feature_id=feature_id,
        severity=severity,
        description=description,
        geometry_wkt=wkt,
        geom_type=gtype,
        crs_auth_id=ctx.crs_auth_id,
        coord_x=cx,
        coord_y=cy,
        ref_feature_id=ref_feature_id,
        ref_layer_name=ref_layer_name,
    )
