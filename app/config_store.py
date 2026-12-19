import json
from dataclasses import dataclass
from pathlib import Path

from app import paths

VALID_PROVIDERS = {"gemini", "nvidia"}
DEFAULT_UPDATE_REPO = "alenv514/EstudioIA"


def infer_provider(api_key: str, explicit_provider: str = "") -> str:
    """Resolve provider from explicit setting or API key prefix."""
    cleaned = (explicit_provider or "").strip().lower()
    if cleaned in VALID_PROVIDERS:
        return cleaned
    if (api_key or "").strip().startswith("nvapi-"):
        return "nvidia"
    return "gemini"


@dataclass
class AppConfig:
    """Local application settings persisted on the user's PC."""

    provider: str = "gemini"
    api_key: str = ""
    model_name: str = ""
    library_dir: str = ""
    update_repo: str = DEFAULT_UPDATE_REPO


def _read_config_file(path: Path) -> AppConfig | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    api_key = str(raw.get("api_key", "")).strip()
    provider = infer_provider(api_key, str(raw.get("provider", "")))
    return AppConfig(
        provider=provider,
        api_key=api_key,
        model_name=str(raw.get("model_name", "")).strip(),
        library_dir=str(raw.get("library_dir", "")).strip(),
        update_repo=str(raw.get("update_repo") or DEFAULT_UPDATE_REPO).strip(),
    )


def load_config(preset_path: Path | None = None) -> AppConfig:
    """Load saved configuration, falling back to an optional preset file."""
    saved = _read_config_file(paths.get_config_path())
    if saved is not None:
        return saved
    fallback = preset_path if preset_path is not None else paths.get_preset_config_path()
    if fallback is not None:
        preset = _read_config_file(fallback)
        if preset is not None:
            return preset
    return AppConfig()


def save_config(
    api_key: str,
    model_name: str,
    library_dir: str = "",
    provider: str = "",
    update_repo: str = DEFAULT_UPDATE_REPO,
) -> AppConfig:
    """Persist provider, API key, model selection, library folder, and update repo atomically."""
    clean_key = api_key.strip()
    resolved_provider = infer_provider(clean_key, provider)
    cfg = AppConfig(
        provider=resolved_provider,
        api_key=clean_key,
        model_name=model_name.strip(),
        library_dir=library_dir.strip(),
        update_repo=update_repo.strip() or DEFAULT_UPDATE_REPO,
    )
    target = paths.get_config_path()
    tmp = target.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "provider": cfg.provider,
                "api_key": cfg.api_key,
                "model_name": cfg.model_name,
                "library_dir": cfg.library_dir,
                "update_repo": cfg.update_repo,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    tmp.replace(target)
    return cfg


def public_config_view(cfg: AppConfig) -> dict:
    """Return a UI-safe settings view without exposing the raw API key."""
    key = cfg.api_key
    if len(key) >= 4:
        masked = f"...{key[-4:]}"
    elif key:
        masked = "***"
    else:
        masked = ""
    return {
        "configured": bool(key),
        "provider": cfg.provider,
        "api_key_masked": masked,
        "model_name": cfg.model_name,
        "library_dir": cfg.library_dir,
        "default_library_dir": str(paths.get_default_library_dir()),
        "update_repo": cfg.update_repo,
    }
