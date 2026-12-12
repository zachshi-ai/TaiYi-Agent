#!/usr/bin/env bash
# Build an internal macOS app. Developer ID signing and notarization are separate.
set -euo pipefail

if [[ "$(uname -s)" != Darwin ]]; then
  echo "Taiyi.app must be built on macOS." >&2
  exit 1
fi
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --dmg ) ]]; then
  echo "Usage: bash deploy/macos/build.sh [--dmg]" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
BUILD_VENV="$ROOT/.build-venv"
echo "==> Preparing build venv at $BUILD_VENV"
python3 -m venv "$BUILD_VENV"
source "$BUILD_VENV/bin/activate"
python -m pip install --quiet --upgrade pip
python -m pip install --quiet ".[live]" "pyinstaller>=6,<7"

echo "==> Building Taiyi.app with PyInstaller"
python -m PyInstaller deploy/macos/Taiyi.spec --noconfirm --clean
test -x dist/Taiyi.app/Contents/MacOS/Taiyi
echo "==> Built: $ROOT/dist/Taiyi.app"

if [[ "${1:-}" == "--dmg" ]]; then
  DMG="$ROOT/dist/Taiyi.dmg"
  echo "==> Packaging $DMG"
  STAGE="$(mktemp -d)"
  trap 'rm -rf "$STAGE"' EXIT
  ditto "$ROOT/dist/Taiyi.app" "$STAGE/Taiyi.app"
  ln -s /Applications "$STAGE/Applications"
  hdiutil create -volname "Taiyi" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
  hdiutil verify "$DMG"
  echo "==> Built: $DMG"
fi

echo "Verify with: python3 deploy/macos/smoke.py"
