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

### Pasca-Rilis `v2.0.1` – `v2.0.3` — Selesai
- **`v2.0.1` (Security & Full Qt6 Compatibility)**:
  - Lulus 100% **Bandit Security Scan** (0 Critical, 0 Warnings, 0 Info) & **Qt6 Check** di `plugins.qgis.org` (Plugin ID `7287`, `supportsQt6=True`).
- **`v2.0.2` (PostGIS PK Safe Repair, Collapsed Invalid Delete & 2-Way Preview Sync)**:
  - Deteksi dinamis Primary Key provider (`pkAttributeIndexes()`, mis. `smid`, `gid`, `ogc_fid`) + `ConstraintUnique` via `QgsVectorLayerUtils.createFeature()` + fallback `MAX(pk) + 1` untuk tabel PostGIS tanpa sequence.
  - Aksi klik kanan **`Delete Invalid / Collapsed Feature`** pada `OGC_INVALID_GEOMETRY` untuk garis/poligon kolaps (panjang/luas 0).
  - Sinkronisasi seleksi 2 arah khusus antara Tabel Error ↔ Layer Preview (`Error_Point` / `Error_Line` / `Error_Polygon`), menjaga filter `Status` dan tidak mengganggu editing layer sumber.
- **`v2.0.3` (Auto Light/Dark Mode & In-Place Edit Topology Rule)**:
  - Modul tema adaptif (`topoaudit/ui/theme.py`) otomatis mengikuti tema QGIS (*Default Light*, *Night Mapping*, *Blend of Gray*, OS Dark Mode) untuk DockWidget, KPI card, warna status tabel, dialog, dan 15 ilustrasi vektor `QPainter`, lengkap dengan guard *re-entrancy* `QTimer.singleShot` agar buka panel instan (~77 ms) di bawah QSS gelap tanpa freeze.
  - Dialog **`EditRuleDialog`** (via tombol **`Edit`** atau **double-click** baris rule) untuk mengubah `Tolerance (m)`, `Severity`, `Reference Layer (B)`, dan seluruh `Advanced Parameters` di tempat tanpa hapus-tambah ulang.

### Roadmap Pengembangan Bertahap (`v2.1.0` – `v2.3.0`)
Setiap rilis dirancang fokus, teruji otomatis di PyQGIS, bebas temuan Bandit/Qt6, dan tetap 100% *vendor-neutral* sekaligus menjawab kebutuhan nyata formulir QC Peta Dasar/RBI.

#### 1. `v2.1.0` — Selesai: UX QC Bertahap (Big Data) & Aturan Morfologi Geometri (*Kelompok A*)
- **UX QC Bertahap untuk Data Besar**:
  1. **Klik Kanan `Run Selected Rule(s) Only` + `Check All / Uncheck All`** di tabel Topology Rules (eksekusi 1 atau beberapa rule terpilih tanpa harus *uncheck* belasan checkbox manual).
  2. **Mode *Incremental / Merge Results***: Saat menjalankan ulang 1 rule tertentu, hanya error untuk pasangan `(Layer, Rule)` tersebut yang diperbarui — hasil error dan status `FIXED`/`EXCEPTION` milik rule lain tetap utuh (disertai tombol `Clear Errors`).
  3. **Kolom Status/Progres `Result` per Rule**: Menampilkan ringkasan status & durasi eksekusi setiap rule (`Pending`, `0 err (1.4s)`, `17 err (6m 54s)`).
  4. **Pintasan `Re-Run Rule` (*Verify Fix*)**: Memverifikasi ulang 1 rule setelah repair tanpa mengulang rule berat lainnya.
- **Kelompok A — 4 Aturan Morfologi & Dimensi Geometri (Single-Layer, PyQGIS Native + Ilustrasi Vektor)**:
  1. **`MIN_LINE_LENGTH`**: Deteksi segmen garis di bawah panjang minimum (`min_length` dalam meter, opsional pengecualian batas AOI) — menjawab QC panjang minimum garis pantai, kontur, jaringan sungai, dan jalan/KA.
  2. **`MIN_POLYGON_AREA`**: Deteksi poligon di bawah luas minimum / MMU (`min_area` dalam m²) — menjawab QC MMU pulau kecil, tubuh air darat, dan pulau di darat.
  3. **`MIN_VERTEX_ANGLE`**: Deteksi sudut lancip / *spike* pada garis/poligon (`min_angle_deg`, mis. `< 60°`) — menjawab QC sudut tajam garis pantai.
  4. **`MIN_FEATURE_SPACING`**: Deteksi fitur paralel/kluster yang berjarak kurang dari ambang minimum (`min_distance` dalam meter) — menjawab QC agregasi kluster tambak/kolam/rawa dan kolaps jalan/rel paralel.

#### 2. `v2.2.0` — Selesai: Aturan Topologi Inter-Layer Lanjutan (*Kelompok B*)
- **5 Aturan Relasi Spasial Lintas Layer (PyQGIS Native + Ilustrasi Vektor)**:
  1. **`INTER_LINE_MUST_NOT_INTERSECT_POLYGON`**: Garis harus *disjoint* penuh dari poligon referensi (menangkap garis yang memotong batas maupun yang seluruhnya berada di dalam poligon, mis. kontur vs perairan tergenang).
  2. **`INTER_LINE_MUST_BE_COVERED_BY_POLYGON`**: Garis harus berada sepenuhnya di dalam poligon referensi (mis. jaringan perairan dalam tubuh air darat, jaringan jalan/KA dalam poligon badan jalan/rel).
  3. **`INTER_LINE_MAX_CROSSINGS`**: Membatasi jumlah perpotongan maksimum antar dua fitur garis (`max_crossings`, mis. kontur tidak boleh memotong sungai yang sama > 1 kali).
  4. **`INTER_POLYGON_MATCH` / `INTER_POLYGON_DISJOINT`**: Validasi kecocokan geometri poligon lintas layer (termasuk parameter rasio overlap minimum `%`) serta larangan poligon tertentu berada di dalam poligon referensi (mis. tubuh air darat PL vs Perairan, PL non-laut vs Pulau Laut).
  5. **`INTER_POINT_MUST_COINCIDE_POINT`**: Titik pada Layer A harus berimpit tepat (dalam toleransi) dengan titik pada Layer B (mis. titik relief gunung/bukit vs titik tinggi, atau pergeseran titik hasil generalisasi).

#### 3. `v2.3.0` — Selesai: Validasi Generalisasi, Audit Skema Tab 1, Aturan Atribut/Domain Tab 2 & Dokumentasi User Guide (*Kelompok C & D*)
- **Kelompok C — Validasi Pergeseran Geometri (`INTER_MAX_DISPLACEMENT`)**:
  - Mendukung Point, Line, Polygon dengan per-key C++ `QgsSpatialIndex(FlagStoreFeatureGeometries)`, potongan 128-simpul, `last_tid` tile cache, optimasi eksak *Triangle Inequality*, sampling otomatis segmen lurus panjang, mode 1 arah (ekuivalen *Buffer + Erase*) & mode 2 arah **Bidirectional R-Tree Hausdorff ($O((|A|+|B|)\log N)$)**, marker vektor pergeseran, serta pencatatan otomatis **Mean, Max, RMSE, & indikatif CE90** di `topoaudit.log`.
- **Kelompok D — Audit Skema di Tab 1 & 3 Aturan Atribut/Domain di Tab 2 (Total 29 Aturan Bawaan)**:
  - **Tab 1 (`Data Audit`)**: Baris opsional `Schema:` (`.json` / referensi `.gdb`/`.gpkg`/`.shp`/`.geojson`) yang memvalidasi struktur per sumber/folder secara otomatis + **`Pair...`** (*Check Matched Only* sebelum Run Audit + visual target dropdown), **`Save Tpl`**, status `SCHEMA ERR (N)`, & `SchemaReportDialog` (Excel/CSV).
  - **Tab 2 (`Topology QC`)**: 3 aturan atribut bawaan (`ATTR_NOT_NULL` multi-field, `ATTR_DOMAIN_VALUES` dengan deteksi otomatis QGIS `ValueMap` / GDB / GPKG domain + tombol `Pick (N)`, dan `ATTR_NUMERIC_INTERVAL` kelipatan/rentang numerik) lengkap dengan ilustrasi vektor, Map Preview, Save/Load JSON, dan ekspor GPKG/Excel/CSV.
- **Dokumentasi & Pemolesan UI**:
  - Menyusun `docs/USER_GUIDE.md` lengkap (panduan seluruh fitur, 29 aturan, algoritma, rekomendasi parameter, Measurement CRS, Interactive Repair) + tombol **`User Guide`** di header.
  - Perbaikan layout tetap `AddRuleDialog` (bebas *jumping* & deskripsi tidak terpotong) dan penyusutan tinggi minimum `TopoAuditDockWidget` (`832 px` → `446 px`) agar progress bar selalu tampil pada mode Dock, Pop-Out, dan Maximize.
