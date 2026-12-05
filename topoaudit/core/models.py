"""
core/models.py
Data models for TopoAudit (Audit & Topology Validation).
"""

from dataclasses import dataclass, asdict, field
from typing import Any, Dict, List, Optional


@dataclass
class AuditRecord:
    """Metadata audit record for a single spatial layer or non-spatial table."""
    source_name: str
    source_path: str
    source_format: str            # GDB, GPKG, SHP, GeoJSON, QGIS Layer, etc.
    feature_dataset: str          # Feature dataset / group name, or "-"
    layer_name: str
    geom_type: str                # Polygon, LineString, Point, Table, etc.
    geom_category: str            # POLYGON, LINE, POINT, TABLE, UNKNOWN
    dimension: str                # 2D, 3D (Z/M), Non-Spatial
    srid: str                     # e.g. "EPSG:54034", "EPSG:4326", "Undefined"
    crs_name: str
    record_count: int
    primary_key: str
    global_id: str                # "YES" / "NO"
    field_count: int
    fields_info: List[Dict[str, Any]] = field(default_factory=list)
    qc_status: str = "OK"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TopologyRule:
    """Definition of a single topology validation rule."""
    rule_id: str
    rule_type: str                          # Canonical rule code (e.g. MUST_NOT_OVERLAP)
    target_layer: str                       # Primary layer name (A)
    reference_layer: Optional[str] = None   # Reference layer name (B) for inter-layer rules
    target_geom_type: str = "Unknown"       # Polygon, LineString, Point, Unknown
    tolerance: float = 0.001                # Spatial tolerance in meters
    severity: str = "CRITICAL"              # CRITICAL, WARNING, INFO
    enabled: bool = True
    params: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TopologyRule":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class TopologyError:
    """Single detected topology error with geometry in original layer CRS."""
    source_name: str
    source_path: str
    layer_name: str
    rule_type: str
    feature_id: Any
    severity: str                           # CRITICAL, WARNING, INFO
    description: str
    geometry_wkt: Optional[str] = None      # WKT in original layer CRS
    geom_type: str = "Point"                # Point, LineString, Polygon
    crs_auth_id: str = ""                   # e.g. "EPSG:54034" or WKT fallback
    coord_x: Optional[float] = None
    coord_y: Optional[float] = None
    ref_feature_id: Optional[Any] = None
    ref_layer_name: Optional[str] = None
    status: str = "OPEN"                    # OPEN, FIXED, EXCEPTION

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
