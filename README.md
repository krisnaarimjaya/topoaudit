# TopoAudit v2.3.0 — QGIS Plugin

> **Multi-Format Spatial Data Auditor, High-Performance Topology Validator & Interactive Repair Tool for QGIS**
>
> *Plugin QGIS berbasis PyQGIS Native untuk Audit Struktur Data Spasial (multi-format), Validasi Topologi Berperforma Tinggi (skala jutaan fitur), dan Perbaikan Interaktif Aman (`Ctrl+Z` Undo).*

---

## English Guide

> **Full Documentation**: See the complete [User Guide & Technical Reference (`docs/USER_GUIDE.md`)](docs/USER_GUIDE.md) for detailed explanations of every UI feature, all 29 built-in rules, underlying algorithms, parameter recommendations, Measurement CRS options, and Interactive Repair workflows (also accessible via the **`User Guide`** button inside TopoAudit).

### Key Features
1. **Multi-Format Spatial Data Audit & Optional Schema Validation (Tab 1)**:
   - Supports **Active QGIS Project Layers** (PostGIS, GeoPackage, FileGDB, Shapefile, GeoJSON, WFS, Memory), **Single File / `.gdb`**, and **Batch Folder** recursive scan.
   - Audits Feature Dataset (FileGDB), Geometry Type & Dimension (2D / 3D ZM), SRID/CRS, Record Count, Primary Key, GlobalID, auto-detected **QGIS `ValueMap` / FileGDB / GeoPackage coded-value domains**, and full attribute schema (double-click any row).
   - **Optional Schema Template Validation**: Attach a `.json` template or reference `.gdb`/`.gpkg`/`.shp`/`.geojson` to automatically verify layer, geometry, SRID, field, and field-type compliance across every audited source/folder, with **`Pair...`** (subset selection & renamed-layer pairing), **`Save Tpl`** (starter JSON export), inline `SCHEMA ERR` filtering, and **Schema Report** (Excel/CSV).
   - One-click **Load to Map** button & right-click context menu to add audited layers directly into QGIS.
   - Export audit reports to **Excel (`.xlsx`)** and **CSV (`.csv`)**.

2. **29 PyQGIS Native Topology, Morphology, Displacement & Attribute Rules (Tab 2)**:
   - Zero external geometry library dependencies (`QgsSpatialIndex`, `QgsGeometryEngine`, `QgsDistanceArea`, GEOS C++).
   - Automatic on-the-fly UTM metric projection for geographic CRS (including custom compound geographic CRS such as `GCS_SRGI2013` / `EPSG:9469` and `Undefined` / EPSG:0 geographic layers), plus configurable **`Measurement CRS`** (`ELLIPSOIDAL` Geodesic, `ESRI:54034` Equal Area, `ESRI:54002` Equidistant, `EPSG:6933`, `EPSG:3035`, `EPSG:5070`, `AUTO_UTM`, `LAYER_CRS`, or any custom `EPSG:/ESRI:` code) while preserving the **original CRS** in all error outputs.
   - **Multi-Threaded Parallel Engine** (up to 16 worker threads) + **Adaptive Subdivide** (`>1,024` vertices → `≤512`-vertex tiles) + **C++ Fast-Paths** — tested on **1,578,279 1:5,000 land-cover polygons** (`MUST_NOT_OVERLAP` completed in **6 min 54 s** / ~3,812 polygons/sec) and **300,000+ errors** (instant ~120 ms table filtering).

   | Category | Rule Code | Advanced Parameters |
   | :--- | :--- | :--- |
   | **General** | `OGC_VALIDITY` | — |
   | **General** | `MUST_BE_SINGLE_PART` | — |
   | **General** | `DUPLICATE_VERTICES` | `max_errors` |
   | **General** | `MIN_VERTEX_ANGLE` | `min_angle_deg` (°) |
   | **General** | `MIN_FEATURE_SPACING` | `min_distance` (m), `same_attribute_field` |
   | **Polygon** | `MUST_NOT_OVERLAP` | `min_overlap_area` (m²) |
   | **Polygon** | `POLYGON_GAPS` | `max_gap_area` (m²), `include_outer_boundary` |
   | **Polygon** | `MIN_POLYGON_AREA` | `min_area` (m² MMU), `measurement_crs`, `check_per_part` |
   | **Line** | `MUST_NOT_HAVE_DANGLES` | `search_radius` (m, undershoot), `max_overshoot` (m) |
   | **Line** | `LINE_MUST_NOT_HAVE_PSEUDO_NODES` | `attribute_fields` (multi-select dropdown), `ignore_closed_loops` |
   | **Line** | `LINE_MUST_NOT_INTERSECT` | `include_touch_interior`, `z_level_field` |
   | **Line** | `LINE_MUST_NOT_OVERLAP` | `min_overlap_length` (m) |
   | **Line** | `MUST_NOT_SELF_INTERSECT` | — |
   | **Line** | `LINE_MUST_NOT_SELF_OVERLAP` | — |
   | **Line** | `MIN_LINE_LENGTH` | `min_length` (m), `measurement_crs`, `check_per_part` |
   | **Point** | `POINT_DUPLICATES` | `same_attribute_field` |
   | **Inter-Layer** | `INTER_POINT_IN_POLYGON` | `strict_interior` |
   | **Inter-Layer** | `INTER_LINE_CROSSES_POLY_BOUNDARY` | — |
   | **Inter-Layer** | `INTER_BOUNDARY_COVERED_BY_LINE` | — |
   | **Inter-Layer** | `INTER_LINE_MUST_NOT_INTERSECT_POLYGON` | `allow_boundary_touch` |
   | **Inter-Layer** | `INTER_LINE_MUST_BE_COVERED_BY_POLYGON` | `only_intersecting_lines`, `only_same_polygon_excursions`, `max_excursion_offset` (m) |
   | **Inter-Layer** | `INTER_LINE_MAX_CROSSINGS` | `max_crossings` |
   | **Inter-Layer** | `INTER_POLYGON_MUST_NOT_OVERLAP_LAYER` | `min_overlap_area` (m²) |
   | **Inter-Layer** | `INTER_POLYGON_MATCH_OVERLAP` | `min_overlap_pct` (%) |
   | **Inter-Layer** | `INTER_POINT_MUST_COINCIDE_POINT` | `tolerance` (m) |
   | **Inter-Layer** | `INTER_MAX_DISPLACEMENT` | `max_displacement` (m), `search_radius` (m), `use_hausdorff`, `match_attribute_field`, `flag_unmatched` |
   | **Attribute** | `ATTR_NOT_NULL` | `field_names` (multi-select), `check_whitespace` |
   | **Attribute** | `ATTR_DOMAIN_VALUES` | `field_name`, `allowed_values` (auto-detected ValueMap `Pick` + CSV), `case_sensitive`, `ignore_null` |
   | **Attribute** | `ATTR_NUMERIC_INTERVAL` | `field_name`, `multiple_of`, `min_value`, `max_value`, `ignore_null` |

3. **Enhanced Rule Builder, In-Place Editor & Big Data Incremental QC**:
   - Crisp theme-aware vector illustrations + real-world examples for all 29 rules.
   - Multi-select Rules and multi-select Target Layers with **bidirectional cascading geometry filtering** and automatic compatible pairing; double-click or click **`Edit`** to modify any rule in place (`EditRuleDialog`).
   - **Incremental Big Data Workflow**: right-click any rule(s) → **`Run This Rule Only`** / **`Run Selected Rule(s) Only`**, **`Check All` / `Uncheck All`**, per-rule **`Result`** status & duration badges, **`Keep`** (merge results while preserving `FIXED`/`EXCEPTION` statuses from other rules), and **`Clear Errors`**.
   - Save / Load rule profiles via **`Save Rules`** / **`Load Rules`** (JSON).

4. **User-Reviewed Interactive Repair (Right-Click Menu, Undo-Safe & PostGIS-Safe)**:
   - Right-click any single row or multi-selected rows in the **Topology Errors** table to repair geometries inside QGIS's native **Edit Buffer** (`beginEditCommand` / `endEditCommand`) — **no auto-commit**, so you can inspect results on the Map Canvas, press **`Ctrl+Z` (Undo)** anytime, and click **Save Layer Edits** when ready. Dynamically handles PostGIS / database primary keys & sequences (`smid`, `gid`, `ogc_fid`, etc.) via `QgsVectorLayerUtils.createFeature()`.
   - **Live Hover-Highlight & Instant Preview Sync**: hovering over `FID A` / `FID B` repair options flashes the exact feature in **Cyan (A)** or **Orange (B)** directly on the Map Canvas; resolved markers are removed incrementally without rebuilding large preview layers.
   - Supported repair actions (21 actions): *Repair Invalid Geometry (`makeValid`)*, *Delete Invalid / Collapsed Feature*, *Delete Empty Feature*, *Remove Duplicate Vertices* (exact metric), *Explode Multipart to Singlepart*, *Snap Undershoot Endpoint to Nearest Line*, *Trim Overshoot Tail at Intersection*, *Delete Entire Dangling Feature*, *Merge Pseudo Nodes (Keep FID A / B)*, *Subtract Polygon/Line Overlap (A / B)*, *Create New Polygon in Gap*, *Split Crossing Lines*, *Delete Duplicate Point (Keep A / B)*, *Delete Short Line*, *Merge Small Polygon into Largest Adjacent Neighbor*, *Delete Small Polygon*, *Remove Sharp Spike Vertex*, plus *Mark as Exception* / *Restore to Open*.

5. **UX, Dual Light/Dark Mode, 2-Way Map Sync, Filtering, Exports & Logging**:
   - **Auto Light / Dark Mode**: Automatically adapts to QGIS Default, Night Mapping, and Blend of Gray themes (full Qt5 & Qt6 compatibility).
   - **Dual-Monitor Friendly**: `Pop Out` / `Dock` and `Maximize` / `Restore` controls + compact dockable mode (`minWidth=260px`) + horizontal scroll on all tables.
   - **5-Way Cascading Filter + `Selected` Only + 2-Way Preview Sync**: `Layers`, `Rules`, `Severity`, `Geom`, `Status`, **`Selected`** (live-syncs with selections on `Error_Point`/`Error_Line`/`Error_Polygon`), `Reset`, and **`Filtered`** export toggle — stays responsive (~120 ms) even with 300,000+ errors.
   - **Exports**: 3-layer CRS-preserving **GeoPackage** (`Error_Point`, `Error_Line`, `Error_Polygon`), **Excel** (with per-`(Layer, Rule)` Summary + Execution Timings), and **CSV**.
   - **Structured Rotating Logger**: live tab in QGIS *Log Messages* (`TopoAudit`) + persistent `topoaudit.log` (`2 MB × 5` backups) accessible via the one-click **`Log`** button in the header.

### Installation (QGIS 3.22 – 3.44 LTR / Qt6 Ready)
1. Install directly from **QGIS Plugin Manager** (*Plugins → Manage and Install Plugins → search "TopoAudit"*), or install from ZIP using `dist/topoaudit-2.3.0.zip`.
2. Open **TopoAudit** from **Vector → TopoAudit** or the toolbar icon.

### Quick-Start Workflow
1. **Tab 1 — Data Audit (+ Optional Schema Check)**: Select **Active QGIS Project Layers** (or Single File / Batch Folder). Optionally attach a `.json` / `.gdb` / `.gpkg` **Schema Template** (`Pair...` to select/pair layers) → click **Run Audit**. Double-click any row to inspect fields, click **Schema Issues** for structural details, or click **Load to Map** to load external layers into QGIS.
2. **Tab 2 — Topology & Attribute QC**: Click **Auto Rules** or **`+ Add`** (choose from 29 spatial topology, morphology, displacement, and attribute/domain rules & configure Advanced Parameters) → click **Run QC**.
3. **Inspect & Repair**: Filter errors using the 5 cascading dropdowns → click a row to **Zoom & Flash** → **right-click** to apply Undo-safe repairs or mark exceptions → **Run QC** again to verify → **Save Layer Edits** in QGIS → export **GPKG / Excel / CSV**.

---

## Panduan Bahasa Indonesia

> **Dokumentasi Lengkap**: Baca [User Guide & Technical Reference (`docs/USER_GUIDE.md`)](docs/USER_GUIDE.md) untuk panduan detail setiap fitur, 29 aturan bawaan, algoritma, rekomendasi parameter, Measurement CRS, dan Interactive Repair (dapat dibuka langsung lewat tombol **`User Guide`** di header TopoAudit).

### Ringkasan Fitur Utama
- **Audit Data Spasial Multi-Format & Validasi Skema Opsional (Tab 1)**: Mendukung layer aktif proyek QGIS, satu file/FileGDB (`.gdb`, `.gpkg`, `.shp`, `.geojson`), hingga pemindaian folder batch; dilengkapi deteksi otomatis domain `ValueMap` QGIS/GDB/GPKG, validasi **Schema Template** (`.json` / `.gdb` / `.gpkg`) lintas sumber/folder + tombol **`Pair...`** & **`Save Tpl`**, tombol **`Load to Map`**, serta ekspor Excel & CSV.
- **29 Aturan Topologi, Morfologi, Pergeseran & Atribut PyQGIS Native (Tab 2)**:
  - Mencakup 26 aturan topologi/morfologi/pergeseran (`INTER_MAX_DISPLACEMENT` dengan pencatatan RMSE & CE90 indikatif + Bidirectional R-tree Hausdorff) dan 3 aturan atribut/domain (`ATTR_NOT_NULL` multi-field, `ATTR_DOMAIN_VALUES` dengan auto-detect domain `Pick`, `ATTR_NUMERIC_INTERVAL`).
  - Dilengkapi ilustrasi vektor (adaptif Light/Dark Mode), multi-select rule & target layer dengan **cascading filter geometri 2 arah**, dialog **Edit Rule di tempat** (double-click / tombol `Edit`), pilihan **`Measurement CRS`** (`ELLIPSOIDAL`, `ESRI:54034` Equal Area, `ESRI:54002` Equidistant, `AUTO_UTM`, atau kode `EPSG:/ESRI:` kustom), serta **UX QC Bertahap** (klik kanan `Run This Rule Only`, kolom `Result`, mode `Keep` / Merge Results, dan `Clear Errors`).
  - **Performa Skala Besar**: Menggunakan **C++ fast-path**, **Multi-Threading paralel** (hingga 16 worker), dan **Adaptive Subdivide** (teruji pada dataset **1,57 juta poligon** skala 1:5.000 dalam **6 menit 54 detik**, serta filter instan ~120 ms pada **300.000+ error**).
- **Perbaikan Interaktif Klik Kanan (*Undo-Safe* & PostGIS-Safe)**:
  - Klik kanan 1 atau banyak baris error di tabel untuk memperbaiki geometri langsung di **Edit Buffer QGIS** (mendukung **`Ctrl+Z` Undo** sebelum Anda klik *Save Layer Edits*, aman untuk Primary Key PostGIS seperti `smid`/`gid`), lengkap dengan **hover-highlight FID A (biru cyan) & FID B (oranye)** di Map Canvas.
- **Monitoring, Sinkronisasi 2 Arah & Laporan Lengkap**:
  - **5-Way Cascading Filter** + checkbox **`Selected`** (sinkron 2 arah dengan seleksi marker di `Error_Point`/`Error_Line`/`Error_Polygon`), opsi ekspor **`Filtered`**, ekspor GeoPackage 3 layer dengan **CRS asli terjaga**, Excel dengan ringkasan per `(Layer, Rule)` + durasi eksekusi, serta tombol **`User Guide`** & **`Log`** 1-klik (`topoaudit.log` rotasi otomatis 2 MB × 5 arsip).

### Cara Instalasi
1. Di QGIS Desktop, buka **Plugins → Manage and Install Plugins... → Install from ZIP**.
2. Pilih `dist/topoaudit-2.3.0.zip` lalu klik **Install Plugin**.
3. Buka panel melalui menu **Vector → TopoAudit** atau ikon TopoAudit di toolbar.

---

## Automated Verification (Headless PyQGIS)
```powershell
$py = "C:\Program Files\QGIS 3.44.12\bin\python-qgis-ltr.bat"
& $py tests\test_add_rule_dialog.py
& $py tests\test_reviewer_params.py
& $py tests\test_topology_fixer.py
& $py tests\test_phase2_integration.py
& $py tests\test_v210_features.py
& $py tests\test_v220_interlayer.py
& $py tests\test_v230_features.py
```
