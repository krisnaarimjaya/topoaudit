"""
scripts/build_zip.py
Builds a clean, QGIS-ready plugin ZIP package (dist/topoaudit-<version>.zip)
containing ONLY the 'topoaudit/' plugin directory (no __pycache__, tests, or git files).
"""

import configparser
import os
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(REPO_ROOT, "topoaudit")
DIST_DIR = os.path.join(REPO_ROOT, "dist")

EXCLUDED_DIRS = {"__pycache__", ".git", "tests", ".pytest_cache"}
EXCLUDED_EXTS = {".pyc", ".pyo", ".pyd", ".log", ".bak"}


def read_plugin_version() -> str:
    meta_path = os.path.join(PLUGIN_DIR, "metadata.txt")
    cp = configparser.ConfigParser()
    cp.read(meta_path, encoding="utf-8")
    return cp.get("general", "version", fallback="0.0.0").strip()


def build_zip() -> str:
    version = read_plugin_version()
    os.makedirs(DIST_DIR, exist_ok=True)
    zip_name = f"topoaudit-{version}.zip"
    zip_path = os.path.join(DIST_DIR, zip_name)

    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(PLUGIN_DIR):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS and not d.startswith("."))
            for fn in sorted(files):
                if any(fn.lower().endswith(ext) for ext in EXCLUDED_EXTS):
                    continue
                full_path = os.path.join(root, fn)
                # Ensure archive always starts with 'topoaudit/...'
                rel_path = os.path.relpath(full_path, REPO_ROOT).replace("\\", "/")
                zf.write(full_path, rel_path)
                file_count += 1

    print(f"Built QGIS plugin package: {zip_path} ({file_count} files)")
    return zip_path


if __name__ == "__main__":
    build_zip()
