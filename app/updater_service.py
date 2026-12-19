import hashlib
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import requests

from app import paths, version

REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ALLOWED_DOWNLOAD_HOSTS = (
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
CRT_DLL_PREFIXES = ("ucrtbase.dll", "vcruntime", "msvcp", "concrt", "api-ms-win-")
MAX_UPDATE_ZIP_BYTES = 350 * 1024 * 1024


class UpdateError(RuntimeError):
    """User-friendly update check or installation error in Spanish."""


def is_frozen_install() -> bool:
    """Return True when running from the packaged PyInstaller executable."""
    return bool(getattr(sys, "frozen", False))


def _default_requester(method: str, url: str, headers=None, timeout: int = 20, stream: bool = False):
    return requests.request(method, url, headers=headers, timeout=timeout, stream=stream)


def _default_launcher(script_path: Path) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        ["cmd.exe", "/c", str(script_path)],
        creationflags=flags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def normalize_update_repo(raw: str) -> str:
    """Normalize a GitHub repo reference or URL into 'owner/repo'."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    cleaned = cleaned.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    parts = [p for p in cleaned.split("/") if p]
    if len(parts) >= 2:
        candidate = f"{parts[0]}/{parts[1]}"
    else:
        candidate = cleaned
    if not REPO_PATTERN.fullmatch(candidate):
        raise UpdateError("Ingresa el repositorio en formato 'usuario/repositorio' (ej. ana/estudioia).")
    return candidate


def _validate_github_download_url(url: str) -> str:
    clean = (url or "").strip()
    parsed = urlparse(clean)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not any(
        host == allowed or host.endswith(f".{allowed}") for allowed in ALLOWED_DOWNLOAD_HOSTS
    ):
        raise UpdateError("La URL de descarga no pertenece a GitHub HTTPS.")
    return clean


def _pick_zip_asset(assets: list) -> dict | None:
    zips = [
        a
        for a in (assets or [])
        if isinstance(a, dict) and str(a.get("name") or "").lower().endswith(".zip")
    ]
    if not zips:
        return None
    for item in zips:
        if "estudioia" in str(item.get("name") or "").lower():
            return item
    return zips[0]


def check_for_update(
    update_repo: str,
    current_version: str = version.APP_VERSION,
    requester: Callable | None = None,
) -> dict:
    """Query GitHub Releases latest endpoint for an available update."""
    repo = normalize_update_repo(update_repo)
    if not repo:
        raise UpdateError("Configura primero el repositorio de GitHub en Ajustes de IA.")

    req = requester or _default_requester
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        resp = req(
            "GET",
            url,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "EstudioIA-Updater"},
            timeout=15,
            stream=False,
        )
    except Exception as exc:
        raise UpdateError("No se pudo conectar con GitHub. Verifica tu conexión a internet.") from exc

    if resp.status_code == 404:
        raise UpdateError("No se encontró el repositorio o aún no hay un Release publicado en GitHub.")
    if resp.status_code in (403, 429):
        raise UpdateError("GitHub limitó temporalmente las consultas. Intenta de nuevo en unos minutos.")
    if not resp.ok:
        raise UpdateError(f"GitHub devolvió un error ({resp.status_code}) al buscar actualizaciones.")

    data = resp.json()
    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name:
        raise UpdateError("El último Release en GitHub no tiene etiqueta de versión.")
    latest_ver = tag_name.lstrip("vV")
    update_available = version.is_newer_version(latest_ver, current_version)
    asset = _pick_zip_asset(data.get("assets", []))
    if update_available and asset is None:
        raise UpdateError(f"La versión {latest_ver} no tiene un archivo .zip adjunto en GitHub Releases.")

    digest_raw = str(asset.get("digest") or "").strip() if asset else ""
    sha256_hex = digest_raw[7:].strip() if digest_raw.lower().startswith("sha256:") else ""
    return {
        "repo": repo,
        "current_version": current_version,
        "latest_version": latest_ver,
        "update_available": update_available,
        "release_notes": str(data.get("body") or "").strip(),
        "release_url": str(data.get("html_url") or ""),
        "asset_name": str(asset.get("name") or "") if asset else "",
        "download_url": str(asset.get("browser_download_url") or "") if asset else "",
        "sha256": sha256_hex,
        "size_bytes": int(asset.get("size") or 0) if asset else 0,
    }


def _is_unchanged_crt_dll(info: zipfile.ZipInfo, install_dir: Path | None) -> bool:
    if install_dir is None or info.is_dir():
        return False
    parts = Path(info.filename).parts
    if "_internal" not in parts:
        return False
    idx = parts.index("_internal")
    rel_parts = parts[idx + 1 :]
    if not rel_parts:
        return False
    if not rel_parts[-1].lower().startswith(CRT_DLL_PREFIXES):
        return False
    existing = install_dir / "_internal" / Path(*rel_parts)
    return existing.is_file() and existing.stat().st_size == info.file_size


def _safe_extract_zip(zip_path: Path, staging_dir: Path, install_dir: Path | None = None) -> None:
    staging_root = staging_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise UpdateError(f"El archivo descargado está dañado ({bad_member}).")
        to_extract: list[zipfile.ZipInfo] = []
        for info in zf.infolist():
            member_path = Path(info.filename)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise UpdateError("El paquete .zip contiene rutas no permitidas.")
            target = (staging_root / member_path).resolve()
            if not target.is_relative_to(staging_root) and target != staging_root:
                raise UpdateError("El paquete .zip contiene rutas fuera de destino.")
            if not _is_unchanged_crt_dll(info, install_dir):
                to_extract.append(info)
        for info in to_extract:
            zf.extract(info, staging_root)


def _locate_package_root(staging_dir: Path) -> Path:
    if (staging_dir / "EstudioIA.exe").is_file():
        return staging_dir
    for candidate in sorted(staging_dir.glob("*/EstudioIA.exe")):
        if candidate.is_file():
            return candidate.parent
    raise UpdateError("El paquete .zip descargado no contiene EstudioIA.exe.")


def download_and_stage_update(
    download_url: str,
    version_tag: str,
    expected_sha256: str = "",
    requester: Callable | None = None,
    install_dir: Path | None = None,
) -> Path:
    """Download, verify, and extract a GitHub Release zip into local staging."""
    safe_url = _validate_github_download_url(download_url)
    safe_tag = re.sub(r"[^A-Za-z0-9._-]+", "_", (version_tag or "latest")).strip("_") or "latest"
    updates_dir = paths.get_data_dir() / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)

    zip_path = updates_dir / f"update_{safe_tag}.zip"
    staging_dir = updates_dir / f"staging_{safe_tag}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    req = requester or _default_requester
    try:
        resp = req("GET", safe_url, headers={"User-Agent": "EstudioIA-Updater"}, timeout=90, stream=True)
    except Exception as exc:
        raise UpdateError("Falló la descarga de la actualización. Verifica tu conexión.") from exc

    if not resp.ok:
        raise UpdateError(f"No se pudo descargar el paquete ({resp.status_code}).")

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with open(zip_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > MAX_UPDATE_ZIP_BYTES:
                    raise UpdateError("El archivo de actualización supera el límite permitido.")
                fh.write(chunk)
                hasher.update(chunk)
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    finally:
        close_fn = getattr(resp, "close", None)
        if callable(close_fn):
            close_fn()

    actual_sha256 = hasher.hexdigest().lower()
    if expected_sha256 and actual_sha256 != expected_sha256.strip().lower():
        zip_path.unlink(missing_ok=True)
        raise UpdateError("La verificación de integridad SHA-256 del paquete falló.")

    try:
        _safe_extract_zip(zip_path, staging_dir, install_dir=install_dir)
        return _locate_package_root(staging_dir)
    except UpdateError:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    except zipfile.BadZipFile as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise UpdateError("El archivo descargado no es un .zip válido.") from exc


def write_windows_update_script(
    package_root: Path,
    install_dir: Path,
    target_pid: int | None = None,
    relaunch: bool = True,
) -> Path:
    """Create a detached Windows batch script to swap files safely and preserve user assets."""
    updates_dir = paths.get_data_dir() / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    script_path = updates_dir / "apply_update.bat"

    pid_val = os.getpid() if target_pid is None else int(target_pid)
    src_str = str(package_root.resolve())
    dst_str = str(install_dir.resolve())
    staging_parent = package_root.parent if package_root.parent.name.startswith("staging_") else package_root
    if package_root.name.startswith("staging_"):
        staging_parent = package_root
    staging_str = str(staging_parent.resolve())

    lines = [
        "@echo off",
        "chcp 65001 >nul",
        f'set "TARGET_PID={pid_val}"',
        f'set "SRC_DIR={src_str}"',
        f'set "DST_DIR={dst_str}"',
        f'set "STAGING_DIR={staging_str}"',
        'set /a TRIES=0',
    ]
    if pid_val > 0:
        lines.extend(
            [
                "ping -n 2 127.0.0.1 >nul",
                ":wait_loop",
                "set /a TRIES+=1",
                "if %TRIES% GTR 15 goto swap_files",
                'tasklist /NH /FI "PID eq %TARGET_PID%" 2>nul | find "%TARGET_PID%" >nul',
                "if not errorlevel 1 (",
                "  ping -n 2 127.0.0.1 >nul",
                "  goto wait_loop",
                ")",
            ]
        )

    lines.extend(
        [
            ":swap_files",
            'if not exist "%DST_DIR%" mkdir "%DST_DIR%"',
            'copy /Y "%SRC_DIR%\\EstudioIA.exe" "%DST_DIR%\\EstudioIA.exe" >nul',
            'if exist "%SRC_DIR%\\EstudioIA.exe.config" copy /Y "%SRC_DIR%\\EstudioIA.exe.config" "%DST_DIR%\\EstudioIA.exe.config" >nul',
            'if exist "%SRC_DIR%\\_internal" (',
            '  xcopy "%SRC_DIR%\\_internal" "%DST_DIR%\\_internal\\" /E /I /Y /Q >nul',
            ")",
            'if exist "%SRC_DIR%\\Materiales" (',
            '  xcopy "%SRC_DIR%\\Materiales" "%DST_DIR%\\Materiales\\" /E /I /D /Y /Q >nul',
            ")",
            'if exist "%SRC_DIR%\\preset_config.json" if not exist "%DST_DIR%\\preset_config.json" (',
            '  copy /Y "%SRC_DIR%\\preset_config.json" "%DST_DIR%\\preset_config.json" >nul',
            ")",
            'if exist "%STAGING_DIR%" rmdir /S /Q "%STAGING_DIR%"',
        ]
    )
    if relaunch:
        lines.append('start "" "%DST_DIR%\\EstudioIA.exe"')
    lines.append("exit /b 0")

    script_path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    return script_path


def install_update_and_schedule_restart(
    update_repo: str,
    install_dir: Path | None = None,
    requester: Callable | None = None,
    launcher: Callable[[Path], None] | None = None,
) -> dict:
    """Check, download, stage, and launch Windows self-update swap script."""
    if install_dir is None and not is_frozen_install():
        raise UpdateError(
            "La instalación automática solo aplica al programa compilado (EstudioIA.exe)."
        )

    info = check_for_update(update_repo, requester=requester)
    if not info["update_available"]:
        return {"ok": True, "restarting": False, "version": info["current_version"]}

    target_dir = install_dir if install_dir is not None else paths.get_app_root_dir()
    staged_root = download_and_stage_update(
        info["download_url"],
        info["latest_version"],
        expected_sha256=info["sha256"],
        requester=requester,
        install_dir=target_dir,
    )
    script_path = write_windows_update_script(staged_root, target_dir)
    (launcher or _default_launcher)(script_path)
    return {"ok": True, "restarting": True, "version": info["latest_version"]}
