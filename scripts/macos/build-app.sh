#!/bin/bash
# 只构建和安装独立窗口。可传入输出目录，用于另存或测试。
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$src/../.." && pwd)
dest=${1:-"$HOME/Applications"}
mkdir -p "$dest"
dest=$(cd "$dest" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/texlate-app.XXXXXXXX")
trap 'rm -rf "$work"' EXIT

app="$work/TeXlate.app"
icons="$work/TeXlate.iconset"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$icons"
"$repo/.venv/bin/python" - "$repo" "$app/Contents/Info.plist" <<'PYTHON'
import plistlib
import sys
import tomllib
from pathlib import Path

repo, output = map(Path, sys.argv[1:])
version = tomllib.loads((repo / "pyproject.toml").read_text())["project"]["version"]
info = plistlib.loads((repo / "scripts/macos/Info.plist").read_bytes())
info["CFBundleShortVersionString"] = info["CFBundleVersion"] = version
output.write_bytes(plistlib.dumps(info))
PYTHON
xcrun swiftc -target "$(uname -m)-apple-macos14.0" "$src/main.swift" -o "$app/Contents/MacOS/TeXlate"

# 复用 Web 图标的矢量原件，并按 macOS 图标网格留透明边。
sips -z 824 824 -s format png "$repo/web/public/texlate.svg" --out "$work/art.png" >/dev/null
sips -p 1024 1024 "$work/art.png" --out "$work/icon.png" >/dev/null
for size in 16 32 128 256 512; do
  name="$icons/icon_${size}x${size}"
  sips -z "$size" "$size" "$work/icon.png" --out "$name.png" >/dev/null
  sips -z "$((size * 2))" "$((size * 2))" "$work/icon.png" --out "$name@2x.png" >/dev/null
done
iconutil -c icns "$icons" -o "$app/Contents/Resources/TeXlate.icns"
codesign --force --sign - "$app"
ditto "$app" "$dest/TeXlate.app"
echo "$dest/TeXlate.app"
