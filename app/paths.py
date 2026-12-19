import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_app_root_dir() -> Path:
    """Return the application directory (beside the executable when frozen, else project root)."""
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else PROJECT_ROOT


def get_resource_path(relative_path: str) -> Path:
    """Resolve a bundled asset path for both source runs and PyInstaller builds."""
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else PROJECT_ROOT
    return root / relative_path


def get_data_dir() -> Path:
    """Return the writable per-user data directory for EstudioIA."""
    override = os.environ.get("ESTUDIO_IA_DATA_DIR", "").strip()
    if override:
        data_dir = Path(override)
    else:
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        data_dir = base / "EstudioIA"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_uploads_dir() -> Path:
    """Return the writable directory where uploaded PDFs and images are stored."""
    uploads = get_data_dir() / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    return uploads


def get_default_library_dir() -> Path:
    """Return the default folder where subjects and PDFs can be organized on disk."""
    override = os.environ.get("ESTUDIO_IA_LIBRARY_DIR", "").strip()
    if override:
        return Path(override)
    return get_app_root_dir() / "Materiales"


def get_db_path() -> Path:
    """Return the path to the local SQLite study database."""
    return get_data_dir() / "study.db"


def get_config_path() -> Path:
    """Return the path to the local configuration file."""
    return get_data_dir() / "config.json"


def get_preset_config_path() -> Path | None:
    """Return optional preset_config.json bundled alongside the executable or project."""
    candidate = get_app_root_dir() / "preset_config.json"
    return candidate if candidate.is_file() else None
