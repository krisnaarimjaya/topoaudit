# Changelog — TopoAudit QGIS Plugin

All notable changes to **TopoAudit** are documented in this file.

## [2.0.3] — 2026-12-08

### Added & Improved
- **Dual Mode UI Theme Support (Auto Light / Dark Mode)**:
  - Added centralized theme module (`topoaudit/ui/theme.py`) that automatically detects QGIS's active palette (*Default Light*, *Night Mapping*, *Blend of Gray*, or OS Dark Mode) using Qt5/Qt6-compatible `QPalette.ColorRole.Window`.
  - Updated `TopoAuditDockWidget` KPI cards, buttons, status/count labels, and table cell colors (`OPEN`, `FIXED`, `EXCEPTION`, `WARNING`, `CRITICAL`) to adapt cleanly to both Light and Dark modes, with live `changeEvent` re-styling when switching QGIS themes.
  - Updated `AddRuleDialog`, `MultiSelectFieldButton`, and all 15 `QPainter` vector rule illustrations (`rule_illustrations.py`) with high-contrast Dark Mode surfaces, borders, gridlines, and legends.
- **In-Place Topology Rule Editor (`EditRuleDialog`)**:
  - Added **`Edit`** button and **double-click** support on the Topology Rules table (`dock_widget.py`, `dialogs.py`) so users can directly edit `Tolerance (m)`, `Severity`, `Reference Layer (B)`, and all dynamic `Advanced Parameters` (including `MultiSelectFieldButton` attribute dropdowns and `Reset Defaults`) without removing and re-adding rules.

## [2.0.2] — 2026-12-06

### Fixed & Improved
- **PostGIS & Database Primary Key Safe Repair (`fixer.py`)**:
  - Replaced hardcoded PK field clearing with dynamic provider PK detection (`dataProvider().pkAttributeIndexes()`) and `UNIQUE` constraint inspection (`QgsFieldConstraints.Constraint.ConstraintUnique`), resolving PostGIS `duplicate key value violates unique constraint` errors (e.g. `smid`) during feature-creating repairs (`Explode Multipart`, `Split Lines`, `Create Gap Polygon`).
  - Uses `QgsVectorLayerUtils.createFeature()` so database sequences (`nextval(...)` / `Autogenerate`) are respected automatically, with a safe `MAX(pk) + 1` fallback across committed rows and the active edit buffer for integer PK tables without sequences.
- **Degenerate / Collapsed Invalid Geometry Handling (`fixer.py`)**:
  - Added **`Delete Invalid / Collapsed Feature`** right-click repair action on `OGC_INVALID_GEOMETRY` for zero-length lines or zero-area polygons that collapse into lower-dimension geometries under `makeValid()`.
  - Improved `makeValid` failure diagnostics to state the collapsed geometry type clearly.
- **Bidirectional Map Preview ↔ Error Table Sync (`dock_widget.py`, `map_preview.py`)**:
  - Selecting feature(s) on TopoAudit preview layers (`Error_Point`, `Error_Line`, `Error_Polygon`) now automatically selects and scrolls to the matching `OPEN` row(s) in the Topology Error table (preserving the active `Status` filter and never interfering with source-layer selections/edits).
  - Clicking an error row in the table now highlights the corresponding preview marker on the Map Canvas alongside Zoom & Flash.

## [2.0.1] — 2026-12-05

### Security & Compatibility
- **QGIS Plugin Repository Security Scan (100% Pass — 0 Critical, 0 Warnings, 0 Info)**:
  - Replaced `xml.etree.ElementTree` XML parsing in `audit_engine.py` with safe regex + `html.unescape` extraction for FileGDB WKT CRS metadata.
  - Replaced `assert` guard in `fixer.py` with an explicit runtime check.
  - Replaced bare `except Exception: pass/continue` blocks with narrowed exception types and structured warning/error logging.
- **Full Qt6 / QGIS 4 Compatibility**:
  - Updated all 45 unscoped Qt/PyQGIS enums across 11 modules to Qt6-compliant scoped enums (`Qt.DockWidgetArea`, `Qgis.GeometryType`, `Qgis.MessageLevel`, `Qgis.LayerType`, `Qgis.DistanceUnit`, `Qgis.WkbType`, `QgsVectorFileWriter.ActionOnExistingFile`, `QgsVectorFileWriter.WriterError`, `QgsVectorDataProvider.Capability`, `QgsGeometry.ValidationMethod`).
  - Migrated all `.exec_()` dialog/menu calls in `dock_widget.py` to `.exec()`.
  - Enabled `supportsQt6=True` in `metadata.txt`.

## [2.0.0] — 2026-12-05

### Added
- **Multi-Format Spatial Data Audit (Tab 1)**:
  - Supports **Active QGIS Project** layers (PostGIS, GPKG, GDB, SHP, GeoJSON, WFS, Memory), **Single File / FileGDB**, and **Batch Folder** recursive scan (with `.gdb` directory pruning).
  - Audits Feature Dataset (GDB), Geometry Type & Dimension (2D/3D ZM), SRID/CRS, Feature Count, Primary Key, GlobalID, and full attribute schema (`FieldDetailDialog`).
  - One-click **Load to Map** button and right-click context menu on audited layers.
  - Export audit reports to **Excel (`.xlsx`)** and **CSV (`.csv`)**.
- **15 PyQGIS Native Topology Rules (Tab 2)**:
  - **General**: `OGC_VALIDITY`, `MUST_BE_SINGLE_PART`, `DUPLICATE_VERTICES`.
  - **Polygon**: `MUST_NOT_OVERLAP`, `POLYGON_GAPS`.
  - **Line**: `MUST_NOT_HAVE_DANGLES`, `LINE_MUST_NOT_HAVE_PSEUDO_NODES`, `LINE_MUST_NOT_INTERSECT`, `LINE_MUST_NOT_OVERLAP`, `MUST_NOT_SELF_INTERSECT`, `LINE_MUST_NOT_SELF_OVERLAP`.
  - **Point**: `POINT_DUPLICATES`.
  - **Inter-Layer**: `INTER_POINT_IN_POLYGON`, `INTER_LINE_CROSSES_POLY_BOUNDARY`, `INTER_BOUNDARY_COVERED_BY_LINE`.
- **Enhanced Add Topology Rule(s) Builder**:
  - Crisp `QPainter` vector illustrations and vendor-neutral descriptions with real-world GIS examples for all 15 rules.
  - Multi-select Rules and multi-select Target Layers with **bidirectional cascading geometry filtering** and automatic geometry-compatible pairing.
  - Dynamic **Advanced Parameters** (`search_radius`, `max_overshoot`, `attribute_fields` multi-select dropdown from Tab 1 Audit, `ignore_closed_loops`, `max_gap_area`, `include_outer_boundary`, `min_overlap_area`, `min_overlap_length`, `include_touch_interior`, `z_level_field`, `same_attribute_field`, `strict_interior`).
- **Interactive Right-Click Repair (Undo-Safe)**:
  - 16 user-reviewed repair actions executed inside QGIS's native Edit Buffer (`beginEditCommand` / `endEditCommand`) without auto-commit (`Ctrl+Z` Undo supported).
  - Live Map Canvas **hover-highlight** distinguishing `FID A` (cyan) and `FID B` (orange) with actual FID numbers and attribute name hints.
  - Automatic sibling-row status propagation (`OPEN` / `FIXED` / `EXCEPTION`), automatic Map Canvas preview refresh, and live progress bar + `Stop` support for batch repairs.
- **High-Performance Engine & Structured Logging**:
  - C++ fast-paths (`removeDuplicateNodes`, `numGeometries`, `setSubsetOfAttributes`), **Multi-Threading** (`ThreadPoolExecutor` up to 16 workers), and **Adaptive Subdivide** (`>1,024` vertices → `≤512`-vertex tiles) validated on **1,578,279 polygons** (`MUST_NOT_OVERLAP` completed in **414.07 s**, ~3,812 polygons/s).
  - Automatic on-the-fly metric UTM transformation for both standard geographic CRS and custom compound geographic CRS (e.g. `GCS_SRGI2013` / `EPSG:9469`), preserving original CRS in all outputs.
  - Dual-channel rotating logger (`QgsMessageLog` tab `TopoAudit` + `<profile>/topoaudit_logs/topoaudit.log`, 2 MB × 5 backups) with one-click **`Log`** button.
- **UX & Reporting**:
  - Dual-monitor **Pop Out / Dock** & **Maximize / Restore** window controls, compact dockable layout (`minWidth=260px`), vertical `QSplitter`, and smooth pixel-level horizontal scrolling on all tables.
  - **5-Way Cascading Error Filters** (`Layers`, `Rules`, `Severity`, `Geom`, `Status`) + `Reset` + **`Filtered`** export checkbox.
  - CRS-preserving 3-layer GeoPackage export (`Error_Point`, `Error_Line`, `Error_Polygon`), CSV export with `Status`, and Excel report with per-`(Layer, Rule)` summary and execution timings.
