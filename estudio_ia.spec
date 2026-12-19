import os
import shutil

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

webview_datas, webview_binaries, webview_hiddenimports = collect_all("webview")
certifi_datas = collect_data_files("certifi")
genai_hiddenimports = collect_submodules("google.genai")

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=webview_binaries,
    datas=[
        ("templates", "templates"),
        ("static", "static"),
        *webview_datas,
        *certifi_datas,
    ],
    hiddenimports=[
        "flask",
        "pydantic",
        "pypdf",
        "PIL",
        *webview_hiddenimports,
        *genai_hiddenimports,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="EstudioIA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="EstudioIA",
)

shutil.copy2("EstudioIA.exe.config", os.path.join(DISTPATH, "EstudioIA", "EstudioIA.exe.config"))
