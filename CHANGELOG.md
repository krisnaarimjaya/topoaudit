# Changelog — TopoAudit QGIS Plugin

All notable changes to **TopoAudit** are documented in this file.

## [2.3.0] — 2026-12-16

### Added
- **Generalization & Positional Displacement Rule (`INTER_MAX_DISPLACEMENT`)** (`topology/rules_interlayer_ext.py`, `ui/rule_illustrations.py`):
  - Measures metric displacement between evaluated/generalized features (Layer A) and source/reference features (Ref B) for **Point, Line, and Polygon** layers.
  - Configurable `max_displacement` (m), `search_radius` (m), `use_hausdorff` (fast $O((|A|+|B|) \log N)$ Bidirectional R-tree Symmetric Hausdorff mode without quadratic GEOS stalls), `match_attribute_field` (automatically skips irrelevant Ref B features before projection and builds per-key R-trees), and `flag_unmatched`.
  - Uses `QgsSpatialIndex(FlagStoreFeatureGeometries)`, 128-vertex reference slicing, `last_tid` tile cache, exact **Triangle Inequality** vertex skipping, and automatic interior sampling on long simplified segments.
  - Renders displacement vector segments on the Map Canvas and logs **Mean, Max, RMSE, and indicative CE90 (`1.5175 × RMSE`)** to `topoaudit.log`.
- **3 First-Class Attribute & Domain Validation Rules in Tab 2 (Now 29 Built-In Rules)** (`topology/rules_attribute.py`, `ui/rule_illustrations.py`, `ui/dialogs.py`):
  - **`ATTR_NOT_NULL`**: Multi-field single-pass check (`field_names` multi-select dropdown + `check_whitespace`) flagging features with NULL or empty values in one or more mandatory columns.
  - **`ATTR_DOMAIN_VALUES`**: Validates attribute values against an allowed domain list; automatically extracts **QGIS `ValueMap` / FileGDB / GeoPackage coded-value domains** during Tab 1 Audit (and from loaded Schema Templates) with auto-fill + interactive **`Pick (N)`** checklist showing both code and description.
  - **`ATTR_NUMERIC_INTERVAL`**: Validates numeric step/interval multiples (e.g. contour intervals 5/10/20/100 m) and optional `[Min, Max]` range bounds.
  - Full Tab 2 integration: Save/Load Rules JSON presets, live Map Preview, Click-to-Zoom & Flash, 2-Way Map Selection, 5-Way cascading filters, and GPKG/Excel/CSV export.
- **Optional Schema Template Validation Integrated into Tab 1 Data Audit** (`core/schema_validator.py`, `ui/schema_dialog.py`, `ui/dock_widget.py`):
  - Compare audited layers (Active QGIS Project, Single File/GDB, or Batch Folder multi-GDB) against a `.json` schema template or a reference `.gdb`/`.gpkg`/`.shp`/`.geojson` dataset.
  - Includes **`Pair...`** (`TemplateLayerMappingDialog` with **`Check Matched Only`** working even before the first Audit run and visual target pairing), **`Save Tpl`** (exports starter `.json` template including detected domains), inline **`SCHEMA ERR (N)`** status badges & filter, and **`Schema Report`** dialog with Excel/CSV export.
- **Documentation & Header `User Guide` Button** (`docs/USER_GUIDE.md`, `ui/dock_widget.py`):
  - Added comprehensive online User Guide & Technical Reference covering all UI workflows, all 29 rules, underlying algorithms, parameter recommendations, Measurement CRS, and Interactive Repair, accessible via the **`User Guide`** button in the TopoAudit header.

### Fixed & Improved
- Stabilized `AddRuleDialog` layout with fixed-height Preview Card (`176 px`) and always-visible scrollable `Advanced Parameters` container (`132 px`) so long descriptions never clip and rule/layer lists never jump vertically when switching rules.
- Reduced `TopoAuditDockWidget` minimum vertical size hint (`832 px` → `446 px`) so the bottom status bar and progress bar remain visible in Docked, Pop-Out, and Maximized modes on compact laptop screens.

## [2.2.0] — 2026-12-13

### Added
- **6 Advanced Inter-Layer Topology Rules (Now 25 Built-In Rules)** (`topology/rules_interlayer_ext.py`, `ui/rule_illustrations.py`):
  - **`INTER_LINE_MUST_NOT_INTERSECT_POLYGON`**: Full disjoint check flagging lines crossing or lying wholly inside reference polygons, with optional `allow_boundary_touch` parameter.
  - **`INTER_LINE_MUST_BE_COVERED_BY_POLYGON`**: Flags line segments extending outside reference polygons, with optional `only_intersecting_lines`, `only_same_polygon_excursions` (centerline-drift mode ignoring tributaries, side branches, headwaters, and narrow gaps between separate polygons), and `max_excursion_offset` (m, ignores wide side loops / bypass channels).
  - **`INTER_LINE_MAX_CROSSINGS`**: Flags line pairs whose distinct crossing count exceeds `max_crossings` (default `1`, symmetric with automatic smaller-layer indexing and 128-vertex chunk slicing).
  - **`INTER_POLYGON_MUST_NOT_OVERLAP_LAYER`**: Flags overlapping areas between two distinct polygon layers (`min_overlap_area` m²) with dual-side Adaptive Subdivide (>1,024 vertices) and `unaryUnion` fragment merging.
  - **`INTER_POLYGON_MATCH_OVERLAP`**: Verifies that each polygon in Layer A overlaps Layer B by at least `min_overlap_pct` % (default `90.0%`).
  - **`INTER_POINT_MUST_COINCIDE_POINT`**: Verifies that each point in Layer A coincides with a point in Layer B within `tolerance` (m).
  - Crisp theme-aware `QPainter` vector illustrations, multi-threaded `run_parallel_chunks` execution, original-CRS bounding-box pre-filtering, and clear `Layer (A)` vs `Ref (B)` guidance for all 6 new rules.

### Fixed
- Synced `Selected` filter cleanly when clearing selection on `Error_Point`/`Error_Line`/`Error_Polygon` and kept all displayed `Selected` rows highlighted consistently.

## [2.1.0] — 2026-12-12

### Added
- **4 Geometry Morphology & Dimension QC Rules (Now 19 Built-In Rules)** (`topology/rules_morphology.py`, `ui/rule_illustrations.py`, `topology/fixer.py`):
  - **`MIN_LINE_LENGTH`**: Flags line features (or individual multipart segments) shorter than `min_length` (m) with configurable **`Measurement CRS`** (`ELLIPSOIDAL` Geodesic default, `ESRI:54002` Equidistant, `AUTO_UTM`, `LAYER_CRS`, or any custom `EPSG:/ESRI:` code); includes Undo-safe **`Delete Short Line Feature`** repair.
  - **`MIN_POLYGON_AREA`**: Flags polygons (or parts) below the Minimum Mapping Unit `min_area` (m²) with configurable **`Measurement CRS`** (`ELLIPSOIDAL` Geodesic default, `ESRI:54034` World Cylindrical Equal Area, `EPSG:6933`, `EPSG:3035`, `EPSG:5070`, `AUTO_UTM`, `LAYER_CRS`, or any custom `EPSG:/ESRI:` code); includes Undo-safe **`Merge Small Polygon into Largest Adjacent Neighbor`** and **`Delete Small Polygon Feature`** repairs.
  - **`MIN_VERTEX_ANGLE`**: Flags sharp bend / spike vertices with interior angle strictly below `min_angle_deg` (°) on both lines and closed polygon rings; includes Undo-safe **`Remove Sharp Spike Vertex`** repair.
  - **`MIN_FEATURE_SPACING`**: Multi-threaded C++ R-tree proximity check flagging distinct feature pairs with edge-to-edge distance `0 < d < min_distance` (m), with optional `same_attribute_field` filter and exact `shortestLine` connector geometry.
  - Crisp theme-aware `QPainter` vector illustrations for all 4 new rules.
- **Big Data Incremental QC Workflow** (`ui/dock_widget.py`):
  - Added **`Result`** column on the Topology Rules table showing per-rule status, error count, and execution time (`Pending`, `0 err (1.2s)`, `17 err (6m 54s)`, `Stopped`).
  - Added right-click context menu on Topology Rules table: **`Run This Rule Only`** / **`Run Selected Rule(s) Only`**, **`Edit Rule...`**, **`Check Only Selected`**, **`Check All Rules`**, **`Uncheck All Rules`**, and **`Delete Selected Rule(s)`**.
  - Added **`Keep`** (Incremental / Merge Results) mode: re-running a rule replaces only that rule's errors while preserving existing errors and `FIXED`/`EXCEPTION` statuses from other rules, paired with a one-click **`Clear Errors`** button.
  - Added **`Selected`** ("Show Selected Only") filter checkbox on the Error Table that automatically narrows the table to only the currently selected error rows (and live-updates whenever the user selects markers on `Error_Point` / `Error_Line` / `Error_Polygon`).
- **300,000+ Error Performance Optimization** (`ui/dock_widget.py`, `ui/map_preview.py`):
  - Rewrote 5-way cascading filter into a single-pass facet counter with bounded 5,000-row table rendering (filtering 300,000 errors in ~120 ms while retaining 100% of errors for exact counts, Map Canvas selection sync, and lossless GPKG/Excel/CSV export).
  - Added incremental `remove_error_features()` on `MapPreviewManager` so Interactive Repair and Mark Exception remove only the resolved marker(s) in milliseconds without rebuilding 200k+ preview geometries.

### Fixed
- Automatically detect geographic lon/lat coordinates on `Undefined` (EPSG:0) layers in `core/crs_utils.py` so metric tolerances/distances transform on-the-fly to local UTM instead of being treated as degrees.
- Merged duplicate `changeEvent()` definitions in `ui/dock_widget.py` into a single Qt6-safe handler (eliminating Flake8 `F811`).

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
