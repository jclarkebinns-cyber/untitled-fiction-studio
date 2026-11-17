"""py2app setup configuration for Untitled Fiction Studio.app."""

from pathlib import Path
from setuptools import setup

ROOT = Path(__file__).resolve().parent.parent.parent

APP = [str(ROOT / "studio_harness" / "macos_app.py")]
DATA_FILES = [
    (
        "studio_harness/static",
        [
            str(ROOT / "studio_harness" / "static" / "index.html"),
            str(ROOT / "studio_harness" / "static" / "icon.png"),
        ],
    ),
    ("", [str(ROOT / "packaging" / "macos" / "macos_native_window.m")]),
]
OPTIONS = {
    "argv_emulation": False,
    "packages": ["studio_harness"],
    "plist": {
        "CFBundleName": "Untitled Fiction Studio",
        "CFBundleDisplayName": "Untitled Fiction Studio",
        "CFBundleIdentifier": "studio.untitled.fiction",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "100",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,
    },
}

setup(
    name="Untitled Fiction Studio",
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
