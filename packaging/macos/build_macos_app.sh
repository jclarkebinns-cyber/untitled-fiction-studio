#!/usr/bin/env bash
# =============================================================================
# Build Script for "Untitled Fiction Studio.app" (macOS Native Application)
# Includes:
#   - Native Objective-C Cocoa + WKWebView window host (macos_native_window.m)
#   - In-process ctypes Objective-C WKWebView fallback (zero compiler/pip deps)
#   - Custom obsidian AppIcon.icns
#   - Bundled studio_harness & story-studio-seed
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
DIST_DIR="${ROOT_DIR}/dist"
APP_NAME="Untitled Fiction Studio.app"
APP_BUNDLE="${DIST_DIR}/${APP_NAME}"

MODE="portable"
BUNDLE_PERSONAL_CLOUD=0
for arg in "$@"; do
  case "${arg}" in
    --freeze) MODE="freeze" ;;
    --bundle-personal-cloud) BUNDLE_PERSONAL_CLOUD=1 ;;
  esac
done

echo "==> Building ${APP_NAME} (mode: ${MODE})..."
rm -rf "${APP_BUNDLE}"
mkdir -p "${DIST_DIR}"

if [[ "${MODE}" == "freeze" ]] && command -v pyinstaller >/dev/null 2>&1; then
  pyinstaller --noconfirm --clean \
    --distpath "${DIST_DIR}" \
    --workpath "${ROOT_DIR}/build/pyinstaller" \
    "${SCRIPT_DIR}/UntitledFictionStudio.spec"
  echo "==> Built frozen bundle at: ${APP_BUNDLE}"
  exit 0
fi

# Construct standard macOS .app bundle hierarchy
CONTENTS_DIR="${APP_BUNDLE}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"

mkdir -p "${MACOS_DIR}"
mkdir -p "${RESOURCES_DIR}"

# 1. Copy Info.plist and native Cocoa Objective-C window host source
cp "${SCRIPT_DIR}/Info.plist" "${CONTENTS_DIR}/Info.plist"
cp "${SCRIPT_DIR}/macos_native_window.m" "${RESOURCES_DIR}/macos_native_window.m"

# 2. Generate AppIcon.icns
python3 "${SCRIPT_DIR}/generate_icns.py" "${RESOURCES_DIR}/AppIcon.icns"

# 3. Bundle studio_harness package (strip caches and personal cloud configs unless explicitly opted in)
cp -r "${ROOT_DIR}/studio_harness" "${RESOURCES_DIR}/studio_harness"
rm -rf "${RESOURCES_DIR}/studio_harness/__pycache__"
if [[ "${BUNDLE_PERSONAL_CLOUD}" != "1" ]]; then
  rm -f "${RESOURCES_DIR}/studio_harness/firebase_config.json" "${RESOURCES_DIR}/studio_harness/cloud_url.txt"
fi

# Build a guaranteed-clean empty starter seed (never copies live drafts, backups, .trash, or auth tokens)
SEED_UNTITLED="${RESOURCES_DIR}/story-studio-seed/pieces/untitled"
mkdir -p "${SEED_UNTITLED}/versions"
: > "${SEED_UNTITLED}/draft.md"
: > "${SEED_UNTITLED}/versions/v001.md"
printf '[]\n' > "${SEED_UNTITLED}/seeds.json"

# 4. If building directly on macOS with clang, precompile native Cocoa binary into Contents/MacOS
if [[ "$(uname -s)" == "Darwin" ]] && /usr/bin/xcode-select -p >/dev/null 2>&1 && [[ -x "/usr/bin/clang" ]]; then
  /usr/bin/clang -O2 -fobjc-arc -framework Cocoa -framework WebKit \
    "${RESOURCES_DIR}/macos_native_window.m" \
    -o "${MACOS_DIR}/UntitledFictionStudioNative" || true
fi

# 5. Create native macOS executable entrypoint (Contents/MacOS/UntitledFictionStudio)
cat << 'EOF' > "${MACOS_DIR}/UntitledFictionStudio"
#!/usr/bin/env bash
set -euo pipefail

MACOS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONTENTS_DIR="$(cd "${MACOS_DIR}/.." && pwd)"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"

export PYTHONPATH="${RESOURCES_DIR}:${PYTHONPATH:-}"
export STUDIO_DESKTOP_APP="1"
export STUDIO_RESOURCES_DIR="${RESOURCES_DIR}"
export STUDIO_SEED_DIR="${RESOURCES_DIR}/story-studio-seed"
export STUDIO_WORKSPACE_DIR="${STUDIO_WORKSPACE_DIR:-${HOME}/Documents/StoryStudio}"

# Resolve Python 3 binary across macOS Homebrew (Apple Silicon & Intel) and Xcode/System
PYTHON_BIN=""
for candidate in \
  "${STUDIO_PYTHON:-}" \
  "/opt/homebrew/bin/python3" \
  "/usr/local/bin/python3" \
  "$(command -v python3 || true)" \
  "/usr/bin/python3"; do
  if [[ -n "${candidate}" && -x "${candidate}" ]]; then
    PYTHON_BIN="${candidate}"
    break
  fi
done

if [[ -z "${PYTHON_BIN}" ]]; then
  osascript -e 'display alert "Python 3 Required" message "Untitled Fiction Studio requires Python 3.10+ installed on macOS." as critical' >/dev/null 2>&1 || true
  exit 1
fi

exec "${PYTHON_BIN}" -m studio_harness.macos_app "$@"
EOF

chmod +x "${MACOS_DIR}/UntitledFictionStudio"

# Optional ad-hoc codesign and .dmg creation when run on macOS
if [[ "$(uname -s)" == "Darwin" ]]; then
  if command -v codesign >/dev/null 2>&1; then
    codesign --force --deep --sign - "${APP_BUNDLE}" >/dev/null 2>&1 || true
  fi
  if command -v hdiutil >/dev/null 2>&1; then
    DMG_STAGE="${ROOT_DIR}/build/dmg-stage"
    DMG_OUT="${DIST_DIR}/Untitled-Fiction-Studio.dmg"
    rm -rf "${DMG_STAGE}" "${DMG_OUT}"
    mkdir -p "${DMG_STAGE}"
    cp -R "${APP_BUNDLE}" "${DMG_STAGE}/"
    ln -s /Applications "${DMG_STAGE}/Applications"
    hdiutil create -volname "Untitled Fiction Studio" \
      -srcfolder "${DMG_STAGE}" \
      -ov -format UDZO "${DMG_OUT}" >/dev/null 2>&1 || true
    rm -rf "${DMG_STAGE}"
  fi
fi

echo "==> Successfully built: ${APP_BUNDLE}"
echo "    Executable: ${MACOS_DIR}/UntitledFictionStudio"
echo "    Icon:       ${RESOURCES_DIR}/AppIcon.icns"
echo "    Native UI:  ${RESOURCES_DIR}/macos_native_window.m (Cocoa + WKWebView)"
echo "    User Workspace on Launch: ~/Documents/StoryStudio"
