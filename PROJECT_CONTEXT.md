# PROJECT_CONTEXT.md — TopoAudit QGIS Plugin

Dokumen ini menyimpan konteks pengembangan lengkap **TopoAudit** agar percakapan baru (*New Conversation*) dapat langsung melanjutkan pekerjaan tanpa kehilangan riwayat keputusan teknis.

---

## 1. Visi & Keputusan Arsitektur yang Sudah Disepakati
1. **Nama Plugin**: **`TopoAudit`** (sudah dicek unik & belum ada di `plugins.qgis.org`).
2. **Target Platform**: **QGIS Plugin** (`qgisMinimumVersion=3.22`, diuji di QGIS 3.44.12 LTR) untuk pengguna GIS secara luas (tidak terbatas pada BIG atau format `.gdb` saja).
3. **Engine Utama**: **PyQGIS Native** (`QgsVectorLayer`, `QgsGeometry`, `QgsSpatialIndex`, `QgsCoordinateTransform`) — bebas dependensi eksternal (`shapely`/`pandas` tidak wajib), mendukung semua format yang didukung QGIS (`.gdb`, `.gpkg`, `.shp`, `.geojson`, PostGIS, WFS, Memory Layer).
4. **Prioritas Produk**:
   - Fokus pada **Audit Struktur Data + Deteksi Error Topologi yang akurat** (setara ArcGIS Pro) sebelum masuk ke fitur *auto-fix*.
   - Preview hasil error langsung di **QGIS Map Canvas** via **DockWidget** (`Error_Point`, `Error_Line`, `Error_Polygon` + klik error $\rightarrow$ Zoom & Flash).
   - Aturan topologi baru dapat ditambahkan secara berkala melalui **`RuleRegistry`** (`@RuleRegistry.register`).

---

## 2. Lokasi Repositori & Data Referensi
- **Root Repository Aktif**: `C:\Users\Lenovo\Documents\APLIKASI\TopoAudit`
- **Paket Plugin QGIS Murni**: `C:\Users\Lenovo\Documents\APLIKASI\TopoAudit\topoaudit\`
- **Data Sampel Benchmark (ArcGIS Pro Ground Truth)**:
  `C:\Users\Lenovo\Documents\BIG_2026\08_PROTOTIPE\AUDIT_DATA\sampel_Topology\2025_PETA_DASAR_RTRW_DEMAK_UPDATE_FEBRUARI.gdb`
  *(Berisi 11 layer spasial SRID `ESRI:54034` dan 3 set ground-truth ArcGIS Pro: Garis, Poligon, Titik).*
- **Prototipe Lama (Referensi saja)**: `C:\Users\Lenovo\Documents\BIG_2026\08_PROTOTIPE\AUDIT_DATA\`

---

## 3. Status Progres Saat Ini

### Fase 1 — Selesai (Benchmark Akurasi & Performa vs ArcGIS Pro)
- 13 aturan topologi PyQGIS Native dibangun di `topoaudit/topology/` dengan `QgsSpatialIndex` ($O(N \log N)$).
- Hasil `tests/benchmark_arcgis.py` pada GDB Demak (**14 dari 16 skenario 100% cocok persis dengan ArcGIS Pro**, 2,7×–32× lebih cepat):
  - Cocok 100%: `PERAIRAN_LN` (Pseudo Nodes 31, Intersect 35p+2l, Overlap 2l, Self-Intersect 0p+9l, Self-Overlap 9l, Single Part 381l), `KONTUR_LN` (Single Part 53l), `PERAIRAN_AR` (Overlap 1a), `PENUTUP_LAHAN_AR` (Overlap 62a, Gaps 3a+1l), `TOPONIM_PT` (Disjoint 435p), `TRANSPORTASI_LN` (Single Part 115l, Intersect 141p+2l, Overlap 2l).
  - Selisih sangat kecil tersisa (opsional dituntaskan): `TRANSPORTASI_LN` Self-Intersect (7p vs 8p) dan Pseudo Nodes (537 vs 541).

### Fase 2 — Selesai (QGIS Plugin Skeleton, Multi-Format, Exporters, & Map Preview)
- `topoaudit/core/data_source.py` & `audit_engine.py`: mendukung Active QGIS Project + Single/Batch `.gdb`, `.gpkg`, `.shp`, `.geojson` + deteksi Feature Dataset GDB.
- `topoaudit/exporters/spatial_exporter.py`: ekspor `.gpkg` 3 layer terpisah (`Error_Point`, `Error_Line`, `Error_Polygon`) dengan **CRS asli terjaga** (`ESRI:54034`).
- `topoaudit/exporters/report_exporter.py`: ekspor Excel (`.xlsx` via `openpyxl`) & CSV.
- `topoaudit/plugin.py`, `ui/dock_widget.py`, `ui/dialogs.py`, `ui/map_preview.py`: DockWidget 2 tab, tombol Stop/Cancel, filter error, auto-preview di Map Canvas (`TopoAudit Errors`), klik baris error $\rightarrow$ Zoom & Flash.
- `scripts/build_zip.py`: membangun `dist/topoaudit-2.0.0.zip` siap *Install from ZIP* di QGIS.
- Seluruh 7 uji integrasi di `tests/test_phase2_integration.py` **PASS**.

### Fase 3 — Selesai (Pemolesan UX, Parameter Lanjutan, Interactive Repair, & Performa Skala Provinsi)
- **UX Dual-Monitor, Docking Kompak & Tabel**:
  - Tombol `Pop Out` / `Dock` + `Maximize` (native Windows `Qt.Window` dengan Minimize/Maximize/Close untuk layar kedua), lebar dock kompak (`minWidth=260px`, grid filter 2×3), `QSplitter` vertikal antara Rule Matrix & Error Table, serta horizontal scroll mulus (`ScrollPerPixel`) di semua tabel.
  - **5-Way Cascading Error Filter** (`All Layers`, `All Rules`, `All Severity`, `All Geom`, `All Status` + `Reset`) dengan jumlah error real-time.
  - Tombol **`Load to Map`** (+ klik kanan) di Tab 1 Data Audit, checkbox **`Filtered`** (*export filtered errors only*) untuk GPKG/Excel/CSV, serta sheet **Summary** Excel berisi breakdown per `(Layer, Rule)` + durasi eksekusi + kolom `Status`.
- **Add Topology Rule(s) & Parameter Lanjutan** (`ui/dialogs.py`, `ui/rule_illustrations.py`):
  - Ilustrasi vektor `QPainter` untuk seluruh 15 aturan topologi + deskripsi berbahasa Inggris bebas merek pihak ketiga lengkap dengan contoh kasus.
  - Multi-select Rules & Target Layers dengan **cascading filter 2 arah** + auto-pairing geometri.
  - Parameter lanjutan dinamis (`ParamSpec`): `search_radius` & `max_overshoot` (Dangles), `attribute_fields` via **multi-select dropdown hasil Audit Tab 1** & `ignore_closed_loops` (Pseudo Nodes), `max_gap_area` & `include_outer_boundary` (Polygon Gaps), `min_overlap_area` / `min_overlap_length`, `include_touch_interior` & `z_level_field` (Line Intersect), `same_attribute_field` (Point Duplicates), dan `strict_interior` (Point in Polygon).
- **Perbaikan Interaktif Klik Kanan (*User-Reviewed Interactive Repair*)** (`topology/fixer.py`):
  - 16 aksi perbaikan aman di dalam **Edit Buffer QGIS** (`beginEditCommand`/`endEditCommand` — mendukung `Ctrl+Z` Undo tanpa auto-commit) mencakup `makeValid`, `removeDuplicateNodes` metrik eksak, `Explode Multipart`, `Snap Undershoot` (CRS metrik), `Trim Overshoot Tail`, `Merge Pseudo Nodes` (Keep FID A/B), `Subtract Overlap A/B`, `Create Gap Polygon`, `Split Crossing Lines`, dan `Delete Duplicate Point`.
  - **Live hover-highlight** FID A (biru cyan) & FID B (oranye) di Map Canvas saat mengarahkan kursor di menu klik kanan, propagasi status `FIXED` ke baris saudara, auto-refresh preview Map Canvas, dan progress bar + `Stop` untuk batch repair.
- **Performa Skala Provinsi & Structured Logging** (`core/logger.py`, `base_rule.py`, `rules_ogc.py`, `rules_polygon.py`, `rules_line.py`):
  - **C++ fast-path** (`removeDuplicateNodes`, `numGeometries()`, `setSubsetOfAttributes`), **Multi-Threading** (`run_parallel_chunks` hingga 16 worker thread), dan **Adaptive Subdivide** (`>1.024` simpul → petak `≤512` simpul) + perbaikan stabilitas `MultiLineStringZM`/`NaN` dan CRS geografis kustom (`GCS_SRGI2013` / `EPSG:9469`).
  - **Benchmark Skala Besar (Data Produksi)**: `PenutupLahan` 1:5.000 seluruh Sulawesi (**1.578.279 poligon**, `EPSG:9469`) → `MUST_NOT_OVERLAP` tuntas dalam **414,07 detik (6 menit 54 detik, ~3.812 poligon/detik)** menemukan 17 overlap tanpa crash.
  - **Dual-Channel Rotating Logger** (`QgsMessageLog` tab `TopoAudit` + `<profile>/topoaudit_logs/topoaudit.log`, 2 MB × 5 arsip) + tombol 1-klik **`Log`** di header.
- Seluruh 4 suite uji otomatis (`test_phase2_integration.py`, `test_add_rule_dialog.py`, `test_reviewer_params.py`, `test_topology_fixer.py`) **PASS**.

### Fase 4 — Selesai (Rilis `v2.0.0` & Dokumentasi)
- **Verifikasi Lintas Versi & Integritas Paket**:
  - Seluruh 4 suite uji otomatis (26/26 assertions) **PASS** pada QGIS 3.44.12 LTR; seluruh PyQGIS API terverifikasi kompatibel dengan `qgisMinimumVersion=3.22` hingga `3.44 LTR`.
  - Paket rilis final `dist/topoaudit-2.0.0.zip` (28 file bersih, bebas `__pycache__`/`.pyc`/file uji, bebas penyebutan merek pihak ketiga, `experimental=False`).
- **Dokumentasi Bilingual & Changelog**:
  - `README.md` bilingual lengkap (English + Bahasa Indonesia) berisi panduan instalasi, alur kerja *quick-start*, tabel 15 aturan + parameter lanjutan, panduan *Interactive Repair*, serta instruksi pengujian otomatis.
  - `CHANGELOG.md` dan `topoaudit/metadata.txt` siap rilis **`v2.0.0`**.
