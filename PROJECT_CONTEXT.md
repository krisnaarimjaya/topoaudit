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

---

## 4. Rencana Selanjutnya (Fase 3 & 4)
1. **Uji Coba Nyata di QGIS Desktop**:
   - Instal `dist/topoaudit-2.0.0.zip` via QGIS Plugin Manager, uji UI DockWidget, Map Canvas preview, Zoom & Flash, dan kumpulkan *feedback* UX langsung dari pengguna.
2. **Pemolesan UX & Fitur Fase 3**:
   - Perbaikan UI/UX berdasarkan hasil uji coba di QGIS Desktop.
   - Opsi parameter aturan lanjutan di `AddRuleDialog` (mis. `include_touch_interior`, `include_outer_boundary`).
   - Tambahan tombol *Load Layer to Map* dari Tab 1 Audit, ringkasan error per aturan di sheet Summary Excel, serta opsi *export filtered errors only*.
   - Menuntaskan 2 selisih kecil pada `TRANSPORTASI_LN` jika diperlukan.
3. **Fase 4 — Rilis & Dokumentasi**:
   - Pengujian lintas versi QGIS (3.28–3.44 LTR), pengujian dataset besar, dokumentasi bilingual (ID/EN), dan penyiapan rilis `v2.0.0`.
