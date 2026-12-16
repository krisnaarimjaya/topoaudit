# TopoAudit — User Guide & Technical Reference

**TopoAudit** is a PyQGIS-native spatial data auditing, high-performance topology & geometry morphology validation, attribute/domain QC, and Undo-safe interactive repair plugin for **QGIS 3.22+ (Qt5 & Qt6 ready)**.

All validation engines run natively on **PyQGIS / GEOS / PROJ / GDAL** with zero external third-party geometry dependencies, supporting File Geodatabases (`.gdb`), GeoPackages (`.gpkg`), Shapefiles (`.shp`), GeoJSON, PostGIS, and any vector layer loaded in QGIS.

---

## Table of Contents

1. [Interface Overview](#1-interface-overview)
2. [Tab 1 — Multi-Format Data Audit & Schema Validation](#2-tab-1--multi-format-data-audit--schema-validation)
3. [Tab 2 — Topology & Attribute QC Workflow](#3-tab-2--topology--attribute-qc-workflow)
4. [Complete Reference: All 29 Built-In Rules](#4-complete-reference-all-29-built-in-rules)
   - [4.1 OGC & General Geometry Rules (3)](#41-ogc--general-geometry-rules-3)
   - [4.2 Polygon Topology Rules (2)](#42-polygon-topology-rules-2)
   - [4.3 Line Topology Rules (6)](#43-line-topology-rules-6)
   - [4.4 Point Topology Rules (1)](#44-point-topology-rules-1)
   - [4.5 Geometry Morphology & Dimension Rules (4)](#45-geometry-morphology--dimension-rules-4)
   - [4.6 Inter-Layer Topology & Displacement Rules (10)](#46-inter-layer-topology--displacement-rules-10)
   - [4.7 Attribute & Domain Validation Rules (3)](#47-attribute--domain-validation-rules-3)
5. [Measurement CRS Guide](#5-measurement-crs-guide)
6. [Interactive Repair (Undo-Safe)](#6-interactive-repair-undo-safe)
7. [Performance Architecture & Big Data Tips](#7-performance-architecture--big-data-tips)
8. [Exports & Logging](#8-exports--logging)

---

## 1. Interface Overview

TopoAudit opens as a dockable panel inside QGIS with automatic **Light & Dark Mode** adaptation (supporting QGIS Default, Night Mapping, and Blend of Gray themes).

### Header Controls
| Button | Function |
| :--- | :--- |
| **User Guide** | Opens this online User Guide & Rules Reference in your web browser. |
| **Log** | Opens `topoaudit.log` (detailed per-rule timing, throughput, and RMSE/CE90 statistics). **Shift+Click** opens the log folder. |
| **Pop Out / Dock** | Undocks TopoAudit into a standalone resizable window (ideal for dual-monitor setups) or re-attaches it to QGIS. |
| **Maximize / Restore** | Expands the undocked window to full screen or restores its previous size. |

---

## 2. Tab 1 — Multi-Format Data Audit & Schema Validation

Tab 1 inspects spatial metadata across one or many datasets and optionally validates layer/field structure against a schema template.

### Input Modes
1. **Active QGIS Project Layers** — Audits all vector layers currently loaded in the QGIS Layers Panel (automatically excluding TopoAudit's temporary preview layers).
2. **Single File / GDB** — Audits a single `.gdb`, `.gpkg`, `.shp`, or `.geojson` container directly from disk without loading it into QGIS first.
3. **Batch Folder (Scan All Subfolders)** — Recursively discovers and audits all spatial files and `.gdb` containers in a directory tree.

### Optional Schema Template Validation (`Schema:` row)
You can optionally attach a schema template so that **every audited source (including every `.gdb` / `.gpkg` in a Batch Folder)** is automatically checked for structural compliance:
- **Supported template formats**:
  - **JSON Schema Template (`.json`)** — Editable TopoAudit schema definition (layer names, geometry category, expected SRID, required fields, normalized field types, and coded-value domains).
  - **Reference Spatial Dataset (`.gdb`, `.gpkg`, `.shp`, `.geojson`)** — Automatically inspected to extract its layer, field, geometry, SRID, and coded-value domain structure.
- **Controls**:
  - **`File...` / `.gdb...`**: Load a `.json` template or reference dataset.
  - **`Pair...`**: Open **Select & Pair Template Layers** to validate only specific layers inside a multi-layer `.gdb`/`.gpkg` template and/or pair renamed audited layers (e.g., mapping `Contours_25K` to template layer `Contours`). Includes **`Check All`**, **`Uncheck All`**, and **`Check Matched Only`** (works even *before* clicking `Run Audit` so only 1 audit pass is needed).
  - **`×`**: Unload the current schema template.
  - **`Save Tpl`**: Export the currently audited layer structure (including auto-detected QGIS/GDAL coded-value domains) as a starter `.json` template.
  - **`Schema Issues (N)` / `Schema OK (0)`**: Opens the **Schema Validation Report** dialog listing `MISSING_LAYER`, `EXTRA_LAYER`, `GEOM_MISMATCH`, `SRID_MISMATCH`, `MISSING_FIELD`, and `TYPE_MISMATCH` per source, with Excel/CSV export.

### Audit Table & Actions
- **KPI Cards**: `SOURCES`, `LAYERS`, `FEATURES`, `EMPTY` (0-record layers), and `NO SRID` (undefined CRS).
- **Double-click any row**: Opens the **Field Schema Inspector** showing all field names, types, widths, and precisions.
- **Load to Map** (or right-click row): Loads selected disk-based layers directly into the active QGIS Map Canvas.
- **Status Filter**: Filter by `All`, `OK`, `EMPTY (0)`, `NO SRID`, or `SCHEMA ERR`.
- **Excel / CSV**: Exports the complete metadata inventory.

---

## 3. Tab 2 — Topology & Attribute QC Workflow

Tab 2 manages your validation rule matrix, executes checks in parallel, previews errors live on the QGIS Map Canvas, and provides Undo-safe Interactive Repair.

### Building & Managing Rules
- **Auto Rules**: Automatically populates recommended baseline rules (`OGC_INVALID_GEOMETRY`, `MUST_NOT_OVERLAP`, `LINE_MUST_NOT_OVERLAP`, `POINT_DUPLICATES`, etc.) matched to each layer's geometry type.
- **+ Add**: Opens **Add Topology Rule(s)** with vector illustrations, multi-select Rules & Target Layers, bidirectional geometry filtering, and dynamic **Advanced Parameters**.
- **Edit** (or double-click any rule row): Modifies `Tolerance (m)`, `Severity`, `Reference Layer (B)`, and all **Advanced Parameters** in place without deleting and re-adding the rule.
- **Load Rules / Save Rules**: Saves or loads your complete Topology + Attribute QC rule set as a portable `.json` preset.
- **Right-click Menu on Rule Matrix (Big Data Incremental QC)**:
  - **`Run This Rule Only` / `Run Selected Rule(s) Only`**: Executes only the clicked/selected rule(s) without manually unchecking other rules.
  - **`Check Only Selected` / `Check All` / `Uncheck All`**: Rapidly toggles rule checkboxes.
  - **`Result` column**: Displays live per-rule outcomes and timings (e.g., `0 err (1.4s)`, `17 err (6m 54s)`).

### Execution, Incremental Mode & Filtering
- **`Keep` (Incremental Merge Results)**: When checked, re-running a single rule replaces only the errors for that `(Layer, Rule)` pair while preserving errors and `FIXED` / `EXCEPTION` statuses from all other rules.
- **`Clear Errors`**: Clears all accumulated errors from the Error Table.
- **`Preview` / `Clear Map`**: Renders errors into the `TopoAudit Errors` group (`Error_Point`, `Error_Line`, `Error_Polygon`) in original layer CRS.
- **Click any Error row**: Smoothly zooms and flashes the error geometry on the Map Canvas.
- **2-Way Map Selection (`Selected` checkbox)**: Selecting markers on `Error_Point` / `Error_Line` / `Error_Polygon` on the Map Canvas automatically syncs with the Error Table; check **`Selected`** to isolate only those selected errors.
- **5-Way Cascading Filters**: Filter simultaneously by `Layer`, `Rule`, `Severity`, `Geom`, and `Status` (`OPEN`, `FIXED`, `EXCEPTION`).
- **`Filtered` checkbox + `GPKG` / `Excel` / `CSV`**: Exports all errors or only the currently filtered subset.

---

## 4. Complete Reference: All 29 Built-In Rules

> **Note on Metric Tolerances**: For geographic CRS layers (e.g. `EPSG:4326`, `EPSG:9469`) or undefined geographic extents, TopoAudit automatically computes a local metric UTM projection for accurate meter/square-meter calculations and transforms detected error geometries back to the layer's original CRS.

---

### 4.1 OGC & General Geometry Rules (3)

| Code | Target | Default Tol | Description & Algorithm | Key Parameters & Recommendations |
| :--- | :--- | :---: | :--- | :--- |
| **`OGC_INVALID_GEOMETRY`** | Polygon, Line, Point | `0.001 m` | Validates OGC Simple Feature Access compliance using GEOS `validateGeometry(ValidatorGeos)` (detects self-intersecting rings, bow-ties, unclosed rings, collapsed zero-length/zero-area geometries). | *None*. Always recommended as the first QC check before running overlap/gap rules. |
| **`MUST_BE_SINGLE_PART`** | Polygon, Line, Point | `0.001 m` | Checks `constGet().numGeometries() > 1` (fast C++ path) to detect multipart features (`MultiPolygon`, `MultiLineString`, `MultiPoint` containing >1 sub-part). | *None*. Useful when downstream topology or cartographic rules require single-part features. |
| **`DUPLICATE_VERTICES`** | Polygon, Line | `0.001 m` | Uses C++ `removeDuplicateNodes(tol)` fast-path to flag features containing consecutive duplicate or near-duplicate vertices within tolerance. | **Tolerance**: `0.001 m` (1 mm) for clean engineering/topographic data, or `0.01 m`–`0.1 m` for generalized datasets. |

---

### 4.2 Polygon Topology Rules (2)

| Code | Target | Default Tol | Description & Algorithm | Key Parameters & Recommendations |
| :--- | :--- | :---: | :--- | :--- |
| **`MUST_NOT_OVERLAP`** | Polygon | `0.001 m` | Detects overlapping areas between polygons within the same layer. Uses C++ `QgsSpatialIndex` + **Adaptive Subdivide** (polygons with >1,024 vertices are tiled into <=512-vertex tiles) + 16-thread parallel chunks for million-polygon scalability. | **`Min Overlap Area (m²)`** (`min_overlap_area`, default `0.0`): Set to e.g. `0.5`–`1.0 m²` to ignore microscopic digitization slivers. |
| **`POLYGON_GAPS`** | Polygon | `0.001 m` | Detects unintended empty holes/slivers enclosed between adjacent polygons. Dissolves neighborhood polygons via `unaryUnion` in parallel blocks and extracts interior rings (and optionally outer-boundary gaps). | **`Max Gap Area (m²)`** (`max_gap_area`, default `0.0` = unlimited): Set a ceiling (e.g. `1000 m²`) to flag only sliver gaps while ignoring large valid empty areas (e.g. oceans/courtyards). **`Include Outer Boundary`** (`include_outer_boundary`, default `False`). |

---

### 4.3 Line Topology Rules (6)

| Code | Target | Default Tol | Description & Algorithm | Key Parameters & Recommendations |
| :--- | :--- | :---: | :--- | :--- |
| **`MUST_NOT_HAVE_DANGLES`** | Line | `0.001 m` | Detects unconnected line endpoints (undershoots, overshoots, or dead-ends). Indexes all endpoint coordinates and checks segment proximity via `QgsSpatialIndex`. | **`Search Radius (m)`** (`search_radius`, default `0.0` = flag all dangles): When `> 0`, only flags dangles that lie within `search_radius` of another line (isolating real undershoots from valid cul-de-sacs/headwaters). **`Max Overshoot Length (m)`** (`max_overshoot`, default `0.0`): Flags short dangling tails `<= max_overshoot`. |
| **`LINE_MUST_NOT_HAVE_PSEUDO_NODES`** | Line | `0.001 m` | Detects degree-2 nodes where exactly two line segments meet unnecessarily. Groups endpoints in metric space and verifies node valence = 2. | **`Ignore When Attributes Differ`** (`attribute_fields`, multi-select): Select fields (e.g. `ROAD_NAME`, `CLASS`, `ELEV`) so nodes where attributes change are treated as valid splits. **`Ignore Closed Loops`** (`ignore_closed_loops`, default `True`): Excludes ring start/end vertices on closed contour loops or roundabouts. |
| **`LINE_MUST_NOT_INTERSECT`** | Line | `0.001 m` | Detects lines that cross or touch each other's interior without being split at a shared node. Uses C++ R-tree + GEOS `intersection` with endpoint-sharing exclusion. | **`Include Touching Interior`** (`include_touch_interior`, default `True`): Flags T-junctions where an endpoint touches the interior of another line. **`Z-Level / Bridge Field`** (`z_level_field`): Optional elevation/layer field (e.g. `BRIDGE`, `Z_LEVEL`) — crossings between lines with different Z-level values (overpasses/tunnels) are ignored. |
| **`LINE_MUST_NOT_OVERLAP`** | Line | `0.001 m` | Detects shared linear segments where two distinct line features overlap along a length > tolerance. | **`Min Overlap Length (m)`** (`min_overlap_length`, default `0.0`): Ignore tiny overlaps below this threshold. |
| **`LINE_MUST_NOT_SELF_INTERSECT`** | Line | `0.001 m` | Detects lines that cross or touch themselves at interior points (figure-8 loops or spikes). | *None*. |
| **`LINE_MUST_NOT_SELF_OVERLAP`** | Line | `0.001 m` | Detects lines that double back over their own path along a shared segment. | *None*. |

---

### 4.4 Point Topology Rules (1)

| Code | Target | Default Tol | Description & Algorithm | Key Parameters & Recommendations |
| :--- | :--- | :---: | :--- | :--- |
| **`POINT_DUPLICATES`** | Point | `0.001 m` | Detects duplicate or coincident points within tolerance using C++ `QgsSpatialIndex` radius queries. | **`Only Flag If Attribute Matches`** (`same_attribute_field`): Optional field (e.g. `NAME`, `CODE`) so stacked points with different attributes are allowed. |

---

### 4.5 Geometry Morphology & Dimension Rules (4)

| Code | Target | Default Tol | Description & Algorithm | Key Parameters & Recommendations |
| :--- | :--- | :---: | :--- | :--- |
| **`MIN_LINE_LENGTH`** | Line | `0.001 m` | Flags line features shorter than `Min Length (m)`. Uses configurable **`GeometryMeasurer`** (Ellipsoidal Geodesic or any projected Measurement CRS). | **`Min Length (m)`** (`min_length`, default `5.0`): Set according to map scale (e.g. `5 m`–`25 m` for road/river segments or contour stubs). **`Measurement CRS`** (`measurement_crs`, default `ELLIPSOIDAL`). |
| **`MIN_POLYGON_AREA`** | Polygon | `0.001 m` | Flags polygon features smaller than the Minimum Mapping Unit (`Min Area (m²)`). Uses configurable **`GeometryMeasurer`**. | **`Min Area (m²)`** (`min_area`, default `25.0`): Set to your scale's MMU (e.g. `25 m²`, `625 m²`, `2500 m²`). **`Measurement CRS`** (`measurement_crs`, default `ELLIPSOIDAL` or equal-area CRS like `ESRI:54034` / `EPSG:6933`). |
| **`MIN_VERTEX_ANGLE`** | Line, Polygon | `0.001 m` | Scans consecutive vertex triplets `(p1, p2, p3)` in metric CRS and computes the interior turn angle via dot product; flags sharp spikes `< Min Angle (°)`. | **`Min Angle (deg)`** (`min_angle_deg`, default `30.0`): Recommended `15°`–`30°` for general spike detection, or `45°`–`60°` for smooth coastline/contour standards. **`Ignore Segments Longer Than (m)`** (`max_leg_length`, default `0.0` = check all): Restricts checks to tight local spikes. |
| **`MIN_FEATURE_SPACING`** | Line, Polygon | `0.001 m` | Detects disjoint features that lie closer than `Min Distance (m)` to another feature (e.g., parallel roads/railways or clustered ponds that should be aggregated at target scale). Uses C++ R-tree + exact metric distance in 16-thread chunks. | **`Min Distance (m)`** (`min_distance`, default `10.0`). **`Only Flag If Attribute Matches`** (`same_attribute_field`): Useful to check spacing only within the same feature class (e.g., ponds vs ponds). |

---

### 4.6 Inter-Layer Topology & Displacement Rules (10)

> **Important**: For Inter-Layer rules, **Layer (A)** is the **evaluated layer** and **Ref (B)** is the **reference layer**. Always check the rule description in the Add/Edit dialog to verify which layer should be A vs B.

| Code | Layer (A) → Ref (B) | Default Tol | Description & Algorithm | Key Parameters & Recommendations |
| :--- | :--- | :---: | :--- | :--- |
| **`INTER_LINE_MUST_NOT_CROSS_POLY`** | Line → Polygon | `0.001 m` | Flags lines that cross the outer boundary of reference polygons (reports crossing point/segment). | *None*. |
| **`INTER_LINE_MUST_NOT_INTERSECT_POLYGON`** | Line → Polygon | `0.001 m` | Stricter than boundary-only crossing: flags lines that cross **or lie wholly inside** reference polygons (e.g. elevation contours inside lakes/reservoirs). Uses 128-vertex original-CRS line chunking, Adaptive Subdivide on Ref (B), DE-9IM `"1********"`, and 16-thread parallel chunks. | **`Allow Touching Outer Boundary Only`** (`allow_boundary_touch`, default `True`): Allows lines that merely kiss the shoreline/polygon border without entering the interior. |
| **`INTER_LINE_MUST_BE_COVERED_BY_POLYGON`** | Line → Polygon | `0.001 m` | Verifies that lines lie inside reference polygons (e.g. river/road centerlines inside water/road surface polygons). | **`Only Check Lines That Intersect Ref (B)`** (`only_intersecting_lines`, default `True`): Essential for continuous networks that extend beyond polygonized areas. **`Only Flag Same-Polygon Excursions`** (`only_same_polygon_excursions`, default `True`): Flags only centerline drifts that leave and re-enter the *same* polygon (ignoring tributaries/connectors). **`Max Excursion Offset (m)`** (`max_excursion_offset`, default `0.0`): Set e.g. `15 m`–`50 m` to ignore wide valid bypass loops/side canals while catching tight centerline drift. |
| **`INTER_LINE_MAX_CROSSINGS`** | Line → Line | `0.001 m` | Flags pairs of lines `(A, B)` that cross each other more than `Max Crossings` times (e.g. a contour crossing the same river > 1 time). Automatically indexes the smaller layer and slices long lines into 128-vertex chunks. | **`Max Allowed Crossings`** (`max_crossings`, default `1.0`): Set `1` for contour-vs-river checks. |
| **`INTER_POLYGON_MUST_NOT_OVERLAP_LAYER`** | Polygon → Polygon | `0.001 m` | Detects overlaps between polygons of Layer (A) and Layer (B) (e.g. terrestrial land cover vs ocean water body). Uses **dual-side Adaptive Subdivide** (>1,024 vertices) + `unaryUnion` fragment merging to prevent straggler stalls on huge coastline/ocean polygons. | **`Min Overlap Area (m²)`** (`min_overlap_area`, default `0.0`): Set e.g. `1.0 m²` to ignore sub-meter boundary slivers. |
| **`INTER_POLYGON_MATCH_OVERLAP`** | Polygon → Polygon | `0.001 m` | Verifies that every polygon in Layer (A) is covered by Ref (B) by at least `Min Overlap (percent)` (order matters: A = evaluated polygons, B = reference cover). | **`Min Overlap (%)`** (`min_overlap_pct`, default `90.0`): Set `95%`–`100%` for strict geometric agreement checks. |
| **`INTER_POLYGON_BOUNDARY_BY_LINE`** | Polygon → Line | `0.001 m` | Verifies that polygon boundaries in Layer (A) are covered by line features in Ref (B) (e.g. administrative polygons covered by boundary lines). | **Tolerance**: `0.001 m`–`0.1 m`. |
| **`INTER_POINT_IN_POLYGON`** | Point → Polygon | `0.001 m` | Flags points in Layer (A) that fall outside reference polygons in Ref (B). | **`Strict Interior (Exclude Boundary)`** (`strict_interior`, default `False`): When checked, points sitting exactly on the polygon border are also flagged. |
| **`INTER_POINT_MUST_COINCIDE_POINT`** | Point → Point | `0.01 m` | Verifies that every point in Layer (A) coincides with a point in Ref (B) within tolerance (order matters: A = subset/evaluated points, B = reference/superset points). | **Tolerance**: `0.01 m` for exact coincidence, or `0.5 m`–`5.0 m` for positional snapping tolerance. |
| **`INTER_MAX_DISPLACEMENT`** | Point, Line, Polygon → Point, Line, Polygon | `0.001 m` | Measures metric positional displacement between Layer (A) (evaluated / generalized / simplified) and Ref (B) (source / input). Uses per-key C++ `QgsSpatialIndex(FlagStoreFeatureGeometries)`, 128-vertex reference slicing, `last_tid` tile cache, exact **Triangle Inequality** vertex skipping, and automatic interior sampling on long simplified segments. Logs **Mean, Max, RMSE, and indicative CE90 (`1.5175 × RMSE`)** to `topoaudit.log`. | **`Max Displacement (m)`** (`max_displacement`, default `15.0`): Enter the exact allowed shift directly (applies symmetrically to both sides of the reference line; set `0.0` for strict zero-shift points).<br>**`Search Radius (m)`** (`search_radius`, default `50.0`): Recommended **2× to 3× `Max Displacement`** (e.g. `150`–`200 m` for `75 m` limit).<br>**`Use Symmetric Hausdorff Distance`** (`use_hausdorff`, default `False`): **Unchecked** = fast 1-way `A → B` check (mathematically equivalent to *Buffer Ref B + Erase Layer A*, ignoring small source features intentionally removed during generalization). **Checked** = fast $O((|A|+|B|) \log N)$ 2-way Bidirectional R-tree check (`A → B` + `B → A`), also flagging sharp source bends cut off by simplification.<br>**`Match Attribute Field`** (`match_attribute_field`): Strongly recommended for contours/elevations (e.g. `ELEV`) — automatically skips irrelevant Ref (B) features before projection & indexing!<br>**`Flag Unmatched Features`** (`flag_unmatched`, default `False`): Flags Layer (A) features with no Ref (B) match inside `Search Radius`. |

---

### 4.7 Attribute & Domain Validation Rules (3)

Attribute rules run as first-class rules in Tab 2, so they support **Save/Load Rules JSON**, **Map Preview** (highlighting violating features directly on the map), **Click-to-Zoom & Flash**, **2-Way Map Selection**, and **GPKG/Excel/CSV Export**.

| Code | Target | Default Tol | Description & Algorithm | Key Parameters & Recommendations |
| :--- | :--- | :---: | :--- | :--- |
| **`ATTR_NOT_NULL`** | Polygon, Line, Point | `0.0 m` | Scans one or more selected fields in a single pass (`setSubsetOfAttributes`) and flags features where any selected field is `NULL`, empty `""`, or whitespace-only. | **`Attribute Field(s)`** (`field_names`, multi-select): Check all mandatory columns at once (e.g. `CODE`, `NAME`, `ELEV`). **`Treat whitespace-only text as empty`** (`check_whitespace`, default `True`). |
| **`ATTR_DOMAIN_VALUES`** | Polygon, Line, Point | `0.0 m` | Flags features whose attribute value is outside the allowed domain list. Automatically reads **QGIS `ValueMap` / FileGDB / GeoPackage coded-value domains** during Tab 1 Audit (and from any loaded Tab 1 Schema Template). | **`Attribute Field`** (`field_name`): Selecting a field with a detected domain automatically populates `Allowed Values (CSV)` and enables the **`Pick (N)`** checklist button (showing both code and description). **`Allowed Values (CSV)`** (`allowed_values`): Edit freely or pick from domain. **`Case-sensitive`** / **`Ignore NULL`**. |
| **`ATTR_NUMERIC_INTERVAL`** | Polygon, Line, Point | `0.0 m` | Validates numeric values against a required step/interval (modulo check with `1e-6` float tolerance) and/or `[Min, Max]` range bounds. | **`Numeric Field`** (`field_name`). **`Interval / Multiple Of`** (`multiple_of`, default `0.0` = skip): Enter e.g. `5`, `10`, `20`, or `100` for contour elevation intervals. **`Min Value`** / **`Max Value`**: Optional inclusive bounds. **`Ignore NULL`** (default `True`). |

---

## 5. Measurement CRS Guide

Rules **`MIN_LINE_LENGTH`** and **`MIN_POLYGON_AREA`** let you choose the exact **Measurement CRS** so measurements align with your national or project cartographic standard:

| Preset | Description | Best Used For |
| :--- | :--- | :--- |
| **`ELLIPSOIDAL`** *(Default)* | Geodesic measurement on the WGS84/layer ellipsoid (`QgsDistanceArea`). | Universal high-accuracy length and area without projection distortion. |
| **`ESRI:54034`** | World Cylindrical Equal Area | National/regional equal-area MMU standards. |
| **`ESRI:54002`** | World Equidistant Cylindrical | Distance/length standards requiring equidistant projection. |
| **`EPSG:6933`** | WGS 84 / NSIDC EASE-Grid 2.0 Global (Equal Area) | Global equal-area polygon analysis. |
| **`EPSG:3035`** | ETRS89-extended / LAEA Europe | European equal-area MMU standards. |
| **`EPSG:5070`** | NAD83 / Conus Albers | North American equal-area MMU standards. |
| **`AUTO_UTM`** | Local UTM zone derived from layer centroid | Fast local planar metric calculation. |
| **`LAYER_CRS`** | Layer's native CRS units (planar) | When the layer is already in your target projected CRS. |
| *Custom `EPSG:` / `ESRI:`* | Type any valid CRS authority code directly in the dropdown. | Any custom national or local grid. |

---

## 6. Interactive Repair (Undo-Safe)

Right-click any error row (or multi-select multiple rows of the same rule) in the Tab 2 Error Table to open the **Interactive Repair** menu:

- **Live Hover Highlight**: Hovering over a repair action highlights **FID A (cyan)** and **FID B (orange)** live on the Map Canvas so you know exactly which feature will be modified before clicking.
- **100% Undo-Safe**: All repairs execute inside the QGIS Edit Buffer (`beginEditCommand` / `endEditCommand`) and **never auto-commit** — press **`Ctrl+Z`** in QGIS to undo any repair, and click **Save Layer Edits** only when satisfied.
- **Database-Safe Primary Keys**: When splitting or exploding features in **PostGIS** or **GeoPackage**, TopoAudit dynamically detects provider primary keys (`pkAttributeIndexes()`) and `UNIQUE` constraints via `QgsVectorLayerUtils.createFeature()` with `MAX(pk)+1` fallback so commits never fail with duplicate key errors.
- **Available Repairs (20 actions)**:
  - `OGC_INVALID_GEOMETRY`: Make Valid (`makeValid`), Delete Invalid / Collapsed Feature
  - `DUPLICATE_VERTICES`: Remove Duplicate Vertices (exact metric)
  - `MUST_BE_SINGLE_PART`: Explode Multipart to Singlepart (preserves attributes)
  - `MUST_NOT_HAVE_DANGLES`: Snap Undershoot to Nearest Line, Trim Overshoot Tail
  - `LINE_MUST_NOT_HAVE_PSEUDO_NODES`: Merge Lines (Keep FID A / Keep FID B)
  - `MUST_NOT_OVERLAP`: Subtract Overlap from FID A / FID B
  - `POLYGON_GAPS`: Create Gap Polygon (auto-inherits neighbor attributes)
  - `LINE_MUST_NOT_INTERSECT`: Split Crossing Lines at Intersection
  - `POINT_DUPLICATES`: Delete Duplicate Point (FID B)
  - `MIN_LINE_LENGTH`: Delete Short Line Feature
  - `MIN_POLYGON_AREA`: Merge into Largest Adjacent Neighbor, Delete Small Polygon
  - `MIN_VERTEX_ANGLE`: Remove Sharp Spike Vertex
  - *All rules*: Mark as `EXCEPTION` / Reset Status to `OPEN`

---

## 7. Performance Architecture & Big Data Tips

TopoAudit is engineered and benchmarked on province-scale datasets (1.5M+ polygons, 1.3M+ contours):

1. **Run Heavy Rules Incrementally**: Check **`Keep`**, then right-click a single rule and choose **`Run This Rule Only`**. Results merge cleanly without re-running other rules.
2. **Use `Match Attribute Field` on `INTER_MAX_DISPLACEMENT`**: When comparing generalized vs source contours (e.g. 1:250,000 vs 1:5,000), setting `Match Attribute Field` to your elevation column skips 80–90% of irrelevant source contours before projection and builds compact per-elevation R-trees.
3. **Avoid Duplicate Layer Names in QGIS**: In *Active QGIS Project* mode, if you load two versions of the same layer (e.g. source and generalized), rename them distinctly in the QGIS Layers Panel (press `F2`, e.g. `Contours_Source` vs `Contours_Gen`) before running Tab 1 Audit.
4. **Large Error Tables (100,000+ errors)**: TopoAudit caps live UI rendering at 5,000 rows for instant (~120 ms) filtering while keeping 100% of errors in memory — **GPKG, Excel, and CSV exports always include every error**.

---

## 8. Exports & Logging

- **GeoPackage (`.gpkg`)**: Exports up to 3 cleanly separated spatial layers (`Error_Point`, `Error_Line`, `Error_Polygon`) preserving the original CRS, with full attributes (`layer_name`, `rule_type`, `feature_id`, `ref_fid`, `severity`, `status`, `description`).
- **Excel (`.xlsx`)**: Multi-sheet formatted workbook including a **Summary** sheet (error counts per `(Layer, Rule)`, execution duration, and severity breakdown) and detailed error/audit tables.
- **CSV (`.csv`)**: UTF-8 with BOM (opens cleanly in Microsoft Excel).
- **Rotating Log (`topoaudit.log`)**: Stored in `<QGIS Profile>/topoaudit_logs/topoaudit.log` (2 MB × 5 rotating archives) and mirrored to QGIS's **Log Messages → TopoAudit** panel.
