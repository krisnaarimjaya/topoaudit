"""
core/logger.py
Structured dual-channel logger for TopoAudit:
1. QGIS native Message Log Panel (tab: 'TopoAudit') for live monitoring.
2. Persistent rotating log file (2 MB x 5 backups = max ~12 MB) under the active
   QGIS profile folder (<profile>/topoaudit_logs/topoaudit.log) for performance
   benchmarking and bug/error diagnostics.
"""

import logging
from logging.handlers import RotatingFileHandler
import os
import traceback
from typing import Optional

try:
    from qgis.core import Qgis, QgsApplication, QgsMessageLog
except Exception:  # pragma: no cover
    Qgis = None
    QgsApplication = None
    QgsMessageLog = None

LOG_TAG = "TopoAudit"
MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MB per file
BACKUP_COUNT = 5                 # Up to 5 rotated archives (~12 MB max total)

_logger_instance: Optional[logging.Logger] = None
_log_file_path: Optional[str] = None


def get_log_dir() -> str:
    """Resolve persistent log directory inside the active QGIS user profile."""
    base_dir = ""
    if QgsApplication is not None:
        try:
            base_dir = QgsApplication.qgisSettingsDirPath() or ""
        except Exception:
            base_dir = ""

    if not base_dir or "qgis" not in base_dir.lower():
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        base_dir = os.path.join(appdata, "QGIS", "QGIS3", "profiles", "default")

    log_dir = os.path.normpath(os.path.join(base_dir, "topoaudit_logs"))
    os.makedirs(log_dir, exist_ok=True)
    return log_dir


def get_log_file_path() -> str:
    """Return absolute path to topoaudit.log (ensuring directory exists)."""
    global _log_file_path
    if _log_file_path is None:
        _log_file_path = os.path.join(get_log_dir(), "topoaudit.log")
    return _log_file_path


def _get_logger() -> logging.Logger:
    global _logger_instance
    if _logger_instance is not None:
        return _logger_instance

    logger = logging.getLogger("topoaudit_plugin")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        log_path = get_log_file_path()
        handler = RotatingFileHandler(
            log_path,
            maxBytes=MAX_LOG_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    _logger_instance = logger
    return logger


def _push_qgis_log(msg: str, level_name: str) -> None:
    if QgsMessageLog is None or Qgis is None:
        return
    try:
        lvl_map = {
            "INFO": Qgis.MessageLevel.Info,
            "WARNING": Qgis.MessageLevel.Warning,
            "ERROR": Qgis.MessageLevel.Critical,
        }
        QgsMessageLog.logMessage(msg, LOG_TAG, lvl_map.get(level_name, Qgis.MessageLevel.Info))
    except Exception as exc:
        _ = exc  # Headless QGIS environment without MessageLog GUI


def log_info(msg: str) -> None:
    """Log an informational message to both topoaudit.log and QGIS Message Log."""
    try:
        _get_logger().info(msg)
    except Exception as exc:
        _ = exc
    _push_qgis_log(msg, "INFO")


def log_warning(msg: str) -> None:
    """Log a warning message to both topoaudit.log and QGIS Message Log."""
    try:
        _get_logger().warning(msg)
    except Exception as exc:
        _ = exc
    _push_qgis_log(msg, "WARNING")


def log_error(msg: str, exc: Optional[BaseException] = None) -> None:
    """Log an error (and optional full traceback) to topoaudit.log and QGIS Message Log."""
    full_msg = msg
    if exc is not None:
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        full_msg = f"{msg}\n{tb.rstrip()}"
    try:
        _get_logger().error(full_msg)
    except Exception as log_exc:
        _ = log_exc
    _push_qgis_log(full_msg, "ERROR")
