import json
from dataclasses import dataclass
from pathlib import Path

from app import paths

VALID_PROVIDERS = {"gemini", "nvidia"}
DEFAULT_UPDATE_REPO = "alenv514/EstudioIA"
DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "nvidia": "nvidia/nemotron-3.5-super-vl-120b-a12b",
}


def infer_provider(api_key: str, explicit_provider: str = "") -> str:
    """Resolve provider from explicit setting or API key prefix."""
    cleaned = (explicit_provider or "").strip().lower()
    if cleaned in VALID_PROVIDERS:
        return cleaned
    if (api_key or "").strip().startswith("nvapi-"):
        return "nvidia"
    return "gemini"


def _mask_key(key: str) -> str:
    if len(key) >= 4:
        return f"...{key[-4:]}"
    return "***" if key else ""


@dataclass
class AppConfig:
    """Local application settings persisted on the user's PC."""

    provider: str = "gemini"
    api_key: str = ""
    model_name: str = ""
    gemini_api_key: str = ""
    gemini_model: str = ""
    nvidia_api_key: str = ""
    nvidia_model: str = ""
    library_dir: str = ""
    update_repo: str = DEFAULT_UPDATE_REPO

    def key_for(self, provider: str) -> str:
        return self.nvidia_api_key if provider == "nvidia" else self.gemini_api_key

    def model_for(self, provider: str) -> str:
        return self.nvidia_model if provider == "nvidia" else self.gemini_model


def _read_config_file(path: Path) -> AppConfig | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None

    legacy_key = str(raw.get("api_key", "")).strip()
    legacy_model = str(raw.get("model_name", "")).strip()
    provider = infer_provider(legacy_key, str(raw.get("provider", "")))

    gemini_key = str(raw.get("gemini_api_key", "")).strip()
    gemini_model = str(raw.get("gemini_model", "")).strip()
    nvidia_key = str(raw.get("nvidia_api_key", "")).strip()
    nvidia_model = str(raw.get("nvidia_model", "")).strip()

    if legacy_key:
        if provider == "nvidia" and not nvidia_key:
            nvidia_key = legacy_key
        elif provider == "gemini" and not gemini_key:
            gemini_key = legacy_key
    if legacy_model:
        if provider == "nvidia" and not nvidia_model:
            nvidia_model = legacy_model
        elif provider == "gemini" and not gemini_model:
            gemini_model = legacy_model

    active_key = (nvidia_key if provider == "nvidia" else gemini_key) or legacy_key
    active_model = (nvidia_model if provider == "nvidia" else gemini_model) or legacy_model

    return AppConfig(
        provider=provider,
        api_key=active_key,
        model_name=active_model,
        gemini_api_key=gemini_key,
        gemini_model=gemini_model,
        nvidia_api_key=nvidia_key,
        nvidia_model=nvidia_model,
        library_dir=str(raw.get("library_dir", "")).strip(),
        update_repo=str(raw.get("update_repo") or DEFAULT_UPDATE_REPO).strip(),
    )


def load_config(preset_path: Path | None = None) -> AppConfig:
    """Load saved configuration, inheriting missing backup keys from optional preset."""
    fallback = preset_path if preset_path is not None else paths.get_preset_config_path()
    preset = _read_config_file(fallback) if fallback is not None else None
    saved = _read_config_file(paths.get_config_path())
    if saved is None:
        return preset if preset is not None else AppConfig()

    if preset is not None:
        if not saved.gemini_api_key and preset.gemini_api_key:
            saved.gemini_api_key = preset.gemini_api_key
            if not saved.gemini_model:
                saved.gemini_model = preset.gemini_model
        if not saved.nvidia_api_key and preset.nvidia_api_key:
            saved.nvidia_api_key = preset.nvidia_api_key
            if not saved.nvidia_model:
                saved.nvidia_model = preset.nvidia_model
    return saved


def get_backup_target(cfg: AppConfig) -> tuple[str, str, str] | None:
    """Return (provider, api_key, model_name) for the inactive backup provider if configured."""
    backup_provider = "nvidia" if cfg.provider == "gemini" else "gemini"
    backup_key = cfg.key_for(backup_provider).strip()
    if not backup_key:
        return None
    backup_model = cfg.model_for(backup_provider).strip() or DEFAULT_MODELS[backup_provider]
    return backup_provider, backup_key, backup_model


def save_config(
    api_key: str,
    model_name: str,
    library_dir: str = "",
    provider: str = "",
    update_repo: str = DEFAULT_UPDATE_REPO,
    preset_path: Path | None = None,
) -> AppConfig:
    """Persist active provider, both providers' keys/models, library folder, and update repo atomically."""
    existing = load_config(preset_path=preset_path)
    clean_key = (api_key or "").strip()
    resolved_provider = infer_provider(clean_key, provider)
    effective_key = clean_key or existing.key_for(resolved_provider)
    clean_model = (model_name or "").strip() or existing.model_for(resolved_provider)

    gemini_key = effective_key if resolved_provider == "gemini" else existing.gemini_api_key
    gemini_model = clean_model if resolved_provider == "gemini" else existing.gemini_model
    nvidia_key = effective_key if resolved_provider == "nvidia" else existing.nvidia_api_key
    nvidia_model = clean_model if resolved_provider == "nvidia" else existing.nvidia_model

    cfg = AppConfig(
        provider=resolved_provider,
        api_key=effective_key,
        model_name=clean_model,
        gemini_api_key=gemini_key,
        gemini_model=gemini_model,
        nvidia_api_key=nvidia_key,
        nvidia_model=nvidia_model,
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
                "gemini_api_key": cfg.gemini_api_key,
                "gemini_model": cfg.gemini_model,
                "nvidia_api_key": cfg.nvidia_api_key,
                "nvidia_model": cfg.nvidia_model,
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
    """Return a UI-safe settings view without exposing raw API keys."""
    return {
        "configured": bool(cfg.api_key),
        "provider": cfg.provider,
        "api_key_masked": _mask_key(cfg.api_key),
        "model_name": cfg.model_name,
        "library_dir": cfg.library_dir,
        "default_library_dir": str(paths.get_default_library_dir()),
        "update_repo": cfg.update_repo,
        "providers": {
            "gemini": {
                "configured": bool(cfg.gemini_api_key),
                "api_key_masked": _mask_key(cfg.gemini_api_key),
                "model_name": cfg.gemini_model,
            },
            "nvidia": {
                "configured": bool(cfg.nvidia_api_key),
                "api_key_masked": _mask_key(cfg.nvidia_api_key),
                "model_name": cfg.nvidia_model,
            },
        },
    }
