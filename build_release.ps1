param(
    [Parameter(Mandatory = $true)]
    [string]$Version
)

$ErrorActionPreference = "Stop"
$cleanVer = $Version.Trim().TrimStart("v", "V")

if ($cleanVer -notmatch '^\d+\.\d+\.\d+$') {
    throw "Usa formato semantico, por ejemplo: 1.0.1"
}

if (Test-Path "dist\EstudioIA") {
    $distRoot = (Resolve-Path "dist\EstudioIA").Path
    $distLocked = Get-Process -Name "EstudioIA" -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -and $_.Path.StartsWith($distRoot, [System.StringComparison]::OrdinalIgnoreCase)
    }
    if ($distLocked) {
        throw "Cierra EstudioIA.exe de dist\EstudioIA antes de generar el release."
    }
}

Set-Content -Path "app\version.py" -Value @"
APP_VERSION = "$cleanVer"


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse version strings like 'v1.2.3' into integer tuples for comparison."""
    cleaned = (raw or "").strip().lstrip("vV")
    core = cleaned.split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for piece in core.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            return (0,)
        parts.append(int(digits))
    return tuple(parts) if parts else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True when latest represents a strictly newer version than current."""
    a = parse_version(latest)
    b = parse_version(current)
    width = max(len(a), len(b))
    a_pad = a + (0,) * (width - len(a))
    b_pad = b + (0,) * (width - len(b))
    return a_pad > b_pad
"@ -Encoding UTF8

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

.\.venv\Scripts\pyinstaller.exe --noconfirm estudio_ia.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (Test-Path "dist\EstudioIA\Materiales") { Remove-Item -Recurse -Force "dist\EstudioIA\Materiales" }
Copy-Item -Path "Materiales" -Destination "dist\EstudioIA\Materiales" -Recurse -Force

New-Item -ItemType Directory -Path "release" -Force | Out-Null
$zipPath = "release\EstudioIA-v$cleanVer.zip"
if (Test-Path $zipPath) { Remove-Item -Force $zipPath }
Compress-Archive -Path "dist\EstudioIA" -DestinationPath $zipPath

Write-Host "Release listo (sin preset_config.json): $zipPath"
