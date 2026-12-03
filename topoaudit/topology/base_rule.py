"""
topology/base_rule.py
Base class, metadata schema, and geometry helper utilities for TopoAudit rules.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from qgis.core import (
    QgsGeometry,
    QgsVectorLayer,
    QgsWkbTypes,
)

from ..core.crs_utils import MetricTransformContext
from ..core.models import TopologyError, TopologyRule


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
    if gtype == QgsWkbTypes.PointGeometry:
        return "Point"
    if gtype == QgsWkbTypes.LineGeometry:
        return "LineString"
    if gtype == QgsWkbTypes.PolygonGeometry:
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

    if flat_type == QgsWkbTypes.GeometryCollection:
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
    """Return a 2D clone of geom (drops Z and M values for clean 2D topological ops)."""
    g = QgsGeometry(geom)
    g.get().dropZValue()
    g.get().dropMValue()
    return g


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
