# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller Specification for Untitled Fiction Studio.app (macOS Native Bundle)."""

from pathlib import Path

ROOT_DIR = Path(SPECPATH).resolve().parent.parent

block_cipher = None

a = Analysis(
    [str(ROOT_DIR / "studio_harness" / "macos_app.py")],
    pathex=[str(ROOT_DIR)],
    binaries=[],
    datas=[
        (str(ROOT_DIR / "studio_harness" / "static"), "studio_harness/static"),
        (str(ROOT_DIR / "story-studio" / "pieces" / "untitled" / "draft.md"), "story-studio-seed/pieces/untitled"),
        (str(ROOT_DIR / "story-studio" / "pieces" / "untitled" / "seeds.json"), "story-studio-seed/pieces/untitled"),
        (str(ROOT_DIR / "story-studio" / "pieces" / "untitled" / "versions" / "v001.md"), "story-studio-seed/pieces/untitled/versions"),
        (str(ROOT_DIR / "packaging" / "macos" / "macos_native_window.m"), "."),
    ],
    hiddenimports=[
        "studio_harness",
        "studio_harness.models",
        "studio_harness.workspace",
        "studio_harness.profiler",
        "studio_harness.tracing_lenses",
        "studio_harness.session",
        "studio_harness.cloud_sync",
        "studio_harness.server",
        "studio_harness.macos_app",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="UntitledFictionStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Untitled Fiction Studio",
)

app = BUNDLE(
    coll,
    name="Untitled Fiction Studio.app",
    icon=None,
    bundle_identifier="studio.untitled.fiction",
    info_plist={
        "CFBundleName": "Untitled Fiction Studio",
        "CFBundleDisplayName": "Untitled Fiction Studio",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "100",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    },
)
