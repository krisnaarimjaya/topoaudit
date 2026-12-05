# TopoAudit v2.0.0 — QGIS Plugin

> **Multi-Format Spatial Data Auditor, High-Performance Topology Validator & Interactive Repair Tool for QGIS**
>
> *Plugin QGIS berbasis PyQGIS Native untuk Audit Struktur Data Spasial (multi-format), Validasi Topologi Berperforma Tinggi (skala jutaan fitur), dan Perbaikan Interaktif Aman (`Ctrl+Z` Undo).*

---

## English Guide

### Key Features
1. **Multi-Format Spatial Data Audit (Tab 1)**:
   - Supports **Active QGIS Project Layers** (PostGIS, GeoPackage, FileGDB, Shapefile, GeoJSON, WFS, Memory), **Single File / `.gdb`**, and **Batch Folder** recursive scan.
   - Audits Feature Dataset (FileGDB), Geometry Type & Dimension (2D / 3D ZM), SRID/CRS, Record Count, Primary Key, GlobalID, and full attribute schema (double-click any row).
   - One-click **Load to Map** button & right-click context menu to add audited layers directly into QGIS.
   - Export audit reports to **Excel (`.xlsx`)** and **CSV (`.csv`)**.

2. **15 PyQGIS Native Topology Rules & Advanced Parameters (Tab 2)**:
   - Zero external geometry library dependencies (`QgsSpatialIndex`, `QgsGeometryEngine`, GEOS C++).
   - Automatic on-the-fly UTM metric projection for geographic CRS (including custom compound geographic CRS such as `GCS_SRGI2013` / `EPSG:9469`), while preserving the **original CRS** in all error outputs.
   - **Multi-Threaded Parallel Engine** (up to 16 worker threads) + **Adaptive Subdivide** (`>1,024` vertices → `≤512`-vertex tiles) + **C++ Fast-Paths** — tested on **1,578,279 1:5,000 land-cover polygons** (`MUST_NOT_OVERLAP` completed in **6 min 54 s** / ~3,812 polygons/sec).

   | Category | Rule Code | Advanced Parameters |
   | :--- | :--- | :--- |
   | **General** | `OGC_VALIDITY` | — |
   | **General** | `MUST_BE_SINGLE_PART` | — |
   | **General** | `DUPLICATE_VERTICES` | `max_errors` |
   | **Polygon** | `MUST_NOT_OVERLAP` | `min_overlap_area` (m²) |
   | **Polygon** | `POLYGON_GAPS` | `max_gap_area` (m²), `include_outer_boundary` |
   | **Line** | `MUST_NOT_HAVE_DANGLES` | `search_radius` (m, undershoot), `max_overshoot` (m) |
   | **Line** | `LINE_MUST_NOT_HAVE_PSEUDO_NODES` | `attribute_fields` (multi-select dropdown), `ignore_closed_loops` |
   | **Line** | `LINE_MUST_NOT_INTERSECT` | `include_touch_interior`, `z_level_field` |
   | **Line** | `LINE_MUST_NOT_OVERLAP` | `min_overlap_length` (m) |
   | **Line** | `MUST_NOT_SELF_INTERSECT` | — |
   | **Line** | `LINE_MUST_NOT_SELF_OVERLAP` | — |
   | **Point** | `POINT_DUPLICATES` | `same_attribute_field` |
   | **Inter-Layer** | `INTER_POINT_IN_POLYGON` | `strict_interior` |
   | **Inter-Layer** | `INTER_LINE_CROSSES_POLY_BOUNDARY` | — |
   | **Inter-Layer** | `INTER_BOUNDARY_COVERED_BY_LINE` | — |

3. **Enhanced Rule Builder (`Add Topology Rule(s)`)**:
   - Crisp vector illustrations + real-world examples for every rule.
   - Multi-select Rules and multi-select Target Layers with **bidirectional cascading geometry filtering** and automatic compatible pairing.
   - Save / Load rule profiles via **`Save Rules`** / **`Load Rules`** (JSON).

4. **User-Reviewed Interactive Repair (Right-Click Menu, Undo-Safe)**:
   - Right-click any single row or multi-selected rows in the **Topology Errors** table to repair geometries inside QGIS's native **Edit Buffer** (`beginEditCommand` / `endEditCommand`) — **no auto-commit**, so you can inspect results on the Map Canvas, press **`Ctrl+Z` (Undo)** anytime, and click **Save Layer Edits** when ready.
   - **Live Hover-Highlight**: hovering over `FID A` / `FID B` repair options flashes the exact feature in **Cyan (A)** or **Orange (B)** directly on the Map Canvas.
   - Supported repair actions: *Repair Invalid Geometry (`makeValid`)*, *Delete Empty Feature*, *Remove Duplicate Vertices* (exact metric), *Explode Multipart to Singlepart*, *Snap Undershoot Endpoint to Nearest Line*, *Trim Overshoot Tail at Intersection*, *Delete Entire Dangling Feature*, *Merge Pseudo Nodes (Keep FID A / B)*, *Subtract Polygon/Line Overlap (A / B)*, *Create New Polygon in Gap*, *Split Crossing Lines*, *Delete Duplicate Point (Keep A / B)*, plus *Mark as Exception* / *Restore to Open*.

5. **UX, Filtering, Exports & Logging**:
   - **Dual-Monitor Friendly**: `Pop Out` / `Dock` and `Maximize` / `Restore` controls + compact dockable mode (`minWidth=260px`) + horizontal scroll on all tables.
   - **5-Way Cascading Error Filter**: `Layers`, `Rules`, `Severity`, `Geom`, `Status` + `Reset` + **`Filtered`** export toggle.
   - **Exports**: 3-layer CRS-preserving **GeoPackage** (`Error_Point`, `Error_Line`, `Error_Polygon`), **Excel** (with per-`(Layer, Rule)` Summary + Execution Timings), and **CSV**.
   - **Structured Rotating Logger**: live tab in QGIS *Log Messages* (`TopoAudit`) + persistent `topoaudit.log` (`2 MB × 5` backups) accessible via the one-click **`Log`** button in the header.

### Installation (QGIS 3.22 – 3.44 LTR)
1. Download or build the plugin ZIP:
   ```powershell
   & "C:\Program Files\QGIS 3.44.12\bin\python-qgis-ltr.bat" scripts\build_zip.py
   ```
   Output: `dist/topoaudit-2.0.0.zip`.
2. In QGIS Desktop, open **Plugins → Manage and Install Plugins... → Install from ZIP**.
3. Select `dist/topoaudit-2.0.0.zip` and click **Install Plugin**.
4. Open **TopoAudit** from **Vector → TopoAudit** or the toolbar icon.

### Quick-Start Workflow
1. **Tab 1 — Data Audit**: Select **Active QGIS Project Layers** (or Single File / Batch Folder) → click **Run Audit**. Double-click any row to inspect fields, or click **Load to Map** to load external layers into QGIS.
2. **Tab 2 — Topology QC**: Click **Auto Rules** or **`+ Add`** (choose multiple rules/layers & configure Advanced Parameters) → click **Run QC**.
3. **Inspect & Repair**: Filter errors using the 5 cascading dropdowns → click a row to **Zoom & Flash** → **right-click** to apply Undo-safe repairs or mark exceptions → **Run QC** again to verify → **Save Layer Edits** in QGIS → export **GPKG / Excel / CSV**.

---

## Panduan Bahasa Indonesia

### Ringkasan Fitur Utama
- **Audit Data Spasial Multi-Format (Tab 1)**: Mendukung layer aktif proyek QGIS, satu file/FileGDB (`.gdb`, `.gpkg`, `.shp`, `.geojson`), hingga pemindaian folder batch; dilengkapi inspeksi skema atribut, tombol **`Load to Map`**, serta ekspor Excel & CSV.
- **15 Aturan Topologi PyQGIS Native + Parameter Lanjutan (Tab 2)**:
  - Dilengkapi ilustrasi vektor, multi-select rule & target layer dengan **cascading filter geometri 2 arah**, serta parameter lanjutan (seperti *Search Radius* `2.5 m` untuk *undershoot* sungai/jalan, *Ignore If Attributes Differ* dengan dropdown multi-select field hasil audit, *Max Gap Area*, *Z-Level Field* jembatan/jalan layang, dll.).
  - **Performa Skala Provinsi**: Menggunakan **C++ fast-path**, **Multi-Threading paralel** (hingga 16 worker), dan **Adaptive Subdivide** (teruji pada **1.578.279 poligon** Penutup Lahan 1:5.000 seluruh Sulawesi dalam **6 menit 54 detik**).
- **Perbaikan Interaktif Klik Kanan (*Undo-Safe*)**:
  - Klik kanan 1 atau banyak baris error di tabel untuk memperbaiki geometri langsung di **Edit Buffer QGIS** (mendukung **`Ctrl+Z` Undo** sebelum Anda klik *Save Layer Edits*), lengkap dengan **hover-highlight FID A (biru cyan) & FID B (oranye)** di Map Canvas.
- **Monitoring & Laporan Lengkap**:
  - **5-Way Cascading Filter** (`Layers`, `Rules`, `Severity`, `Geom`, `Status`), opsi ekspor **`Filtered`** (*filtered errors only*), ekspor GeoPackage 3 layer dengan **CRS asli terjaga**, Excel dengan ringkasan per `(Layer, Rule)` + durasi eksekusi, serta tombol **`Log`** 1-klik (`topoaudit.log` rotasi otomatis 2 MB × 5 arsip).

### Cara Instalasi
1. Di QGIS Desktop, buka **Plugins → Manage and Install Plugins... → Install from ZIP**.
2. Pilih `dist/topoaudit-2.0.0.zip` lalu klik **Install Plugin**.
3. Buka panel melalui menu **Vector → TopoAudit** atau ikon TopoAudit di toolbar.

---

## Automated Verification (Headless PyQGIS)
```powershell
$py = "C:\Program Files\QGIS 3.44.12\bin\python-qgis-ltr.bat"
& $py tests\test_add_rule_dialog.py
& $py tests\test_reviewer_params.py
& $py tests\test_topology_fixer.py
& $py tests\test_phase2_integration.py
```
