import os
import threading
from pathlib import Path

from app import config_store, db, files_service, paths

_SYNC_LOCK = threading.Lock()


def resolve_library_dir(explicit_dir: Path | None = None) -> Path:
    """Resolve the active subjects library folder honoring env override, config, and default."""
    if explicit_dir is not None:
        return explicit_dir
    env_override = os.environ.get("ESTUDIO_IA_LIBRARY_DIR", "").strip()
    if env_override:
        return Path(env_override)
    cfg = config_store.load_config()
    if cfg.library_dir:
        return Path(cfg.library_dir)
    return paths.get_default_library_dir()


def _iter_subject_files(subject_dir: Path) -> list[Path]:
    files: list[Path] = []
    for item in sorted(subject_dir.rglob("*")):
        if not item.is_file():
            continue
        rel_parts = item.relative_to(subject_dir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if item.suffix.lower() not in files_service.LIBRARY_EXTENSIONS:
            continue
        files.append(item)
    return files


def sync_library(explicit_dir: Path | None = None) -> dict:
    """Synchronize subject subfolders and files from the library folder into SQLite."""
    with _SYNC_LOCK:
        return _sync_library_locked(explicit_dir)


def _sync_library_locked(explicit_dir: Path | None = None) -> dict:
    root = resolve_library_dir(explicit_dir)
    added = 0
    updated = 0
    removed = 0
    skipped_errors: list[str] = []

    if not root.is_dir():
        return {
            "library_dir": str(root),
            "exists": False,
            "added": 0,
            "updated": 0,
            "removed": 0,
            "skipped_errors": [],
        }

    for subdir in sorted(root.iterdir()):
        if not subdir.is_dir() or subdir.name.startswith("."):
            continue

        topic = db.find_topic_by_folder(subdir.name)
        if topic is None:
            topic_id = db.create_topic(
                subdir.name,
                description=f"Sincronizado desde carpeta {subdir.name}",
                folder_name=subdir.name,
            )
        else:
            topic_id = topic["id"]

        existing_sources = db.list_sources(topic_id)
        by_ext_path = {
            s["external_path"]: s for s in existing_sources if s.get("external_path")
        }
        seen_paths: set[str] = set()

        for file_path in _iter_subject_files(subdir):
            resolved_str = str(file_path.resolve())
            seen_paths.add(resolved_str)
            stat = file_path.stat()
            sig = f"{stat.st_size}:{stat.st_mtime_ns}"

            prev = by_ext_path.get(resolved_str)
            if prev is not None and prev.get("file_sig") == sig:
                continue

            try:
                raw_bytes = file_path.read_bytes()
                kind, mime_type, extracted_text, page_count = files_service.inspect_file_bytes(
                    file_path.name, raw_bytes, allow_text_files=True
                )
            except (files_service.FileValidationError, OSError) as exc:
                skipped_errors.append(f"{subdir.name}/{file_path.name}: {exc}")
                continue

            if prev is not None:
                db.update_synced_source(prev["id"], extracted_text, page_count, sig)
                updated += 1
            else:
                stored_path = None if kind == "text" else resolved_str
                db.add_source(
                    topic_id=topic_id,
                    kind=kind,
                    filename=file_path.name,
                    mime_type=mime_type,
                    stored_path=stored_path,
                    extracted_text=extracted_text,
                    page_count=page_count,
                    external_path=resolved_str,
                    file_sig=sig,
                )
                added += 1

        for ext_path, src in by_ext_path.items():
            if ext_path not in seen_paths:
                db.delete_source(src["id"])
                removed += 1

    return {
        "library_dir": str(root),
        "exists": True,
        "added": added,
        "updated": updated,
        "removed": removed,
        "skipped_errors": skipped_errors,
    }
