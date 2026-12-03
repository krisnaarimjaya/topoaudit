# TopoAudit — QGIS Plugin

**TopoAudit** adalah plugin QGIS berbasis **PyQGIS Native** untuk **Audit Struktur Data Spasial** (multi-format) dan **Validasi Topologi / QC Geometri** dengan *live preview* langsung di **QGIS Map Canvas**.

## Fitur Utama
- **Multi-Format Data Audit (Tab 1)**:
  - Mendukung **Layer Aktif Proyek QGIS** (PostGIS, GPKG, GDB, SHP, GeoJSON, WFS, Memory Layer), **Single File/GDB**, dan **Batch Folder Scan**.
  - Mengaudit struktur layer, Feature Dataset (GDB), tipe geometri & dimensi (2D/3D ZM), SRID/CRS, jumlah fitur, Primary Key, GlobalID, dan rincian kolom atribut.
- **Validasi Topologi & QC Geometri (Tab 2)**:
  - 13 aturan topologi terdaftar (OGC Validity, Polygon Overlap & Gaps, Line Dangles, Pseudo Nodes, Line Intersect, Line Overlap, Self-Intersect, Self-Overlap, Single Part, Duplicate Vertices, Point Duplicates, dan 3 aturan Inter-Layer).
  - Arsitektur **Rule Registry** yang mudah diperluas.
  - Menggunakan `QgsSpatialIndex` (C++ R-tree) untuk performa cepat $O(N \log N)$ dan auto-reproyeksi UTM metrik *on-the-fly* untuk data geografis.
- **Live Map Canvas Preview & Export**:
  - Hasil error otomatis ditampilkan sebagai layer grup **`TopoAudit Errors`** (`Error_Point`, `Error_Line`, `Error_Polygon`) di QGIS dengan simbologi kontras.
  - Klik baris error di tabel $\rightarrow$ otomatis **Zoom & Flash** di peta QGIS.
  - Export laporan ke **Excel (`.xlsx`)**, **CSV (`.csv`)**, dan **GeoPackage (`.gpkg`)** 3 layer dengan **CRS asli terjaga**.

## Cara Instalasi di QGIS (Install from ZIP)
1. Bangun paket plugin bersih:
   ```powershell
   python scripts\build_zip.py
   ```
   File ZIP akan dibuat di `dist\topoaudit-2.0.0.zip`.
2. Di QGIS Desktop, buka **Plugins $\rightarrow$ Manage and Install Plugins... $\rightarrow$ Install from ZIP**.
3. Pilih `dist\topoaudit-2.0.0.zip` lalu klik **Install Plugin**.
4. Aktifkan **TopoAudit** dari menu **Vector $\rightarrow$ TopoAudit** atau ikon toolbar.

## Menjalankan Uji Otomatis (Headless PyQGIS)
```powershell
& "C:\Program Files\QGIS 3.44.12\bin\python-qgis-ltr.bat" -u tests\test_phase2_integration.py
& "C:\Program Files\QGIS 3.44.12\bin\python-qgis-ltr.bat" -u tests\benchmark_arcgis.py
```
