#!/bin/bash
# Package the committed Studio revision and this local native launcher.
set -euo pipefail
cd "$(dirname "$0")/../.."
name="Phosphene Ref2VA"
dest="${PHOSPHENE_BUILD_DEST:-$HOME/Applications/$name.app}"
rev="$(git rev-parse --verify "${PHOSPHENE_BUILD_REV:-HEAD}^{commit}")"
[[ ! -e "$dest" ]] || { echo "Move the existing $dest aside before installing." >&2; exit 1; }
mkdir -p "$HOME/Applications"
tmp="$(mktemp -d "$HOME/Applications/.phos-build.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
bundle="$tmp/$name.app"
res="$bundle/Contents/Resources"
mkdir -p "$res" "$bundle/Contents/MacOS"
echo "$rev" > "$res/revision"
git archive --format=tar "$rev" | gzip -1 > "$res/studio.tar.gz"
git archive "$rev" agents | tar -xf - -C "$res"
cp scripts/mac_ref2va/launch.py "$res/"
cp /Applications/Phosphene.app/Contents/Resources/AppIcon.icns "$res/"
version=$(git show "$rev:VERSION")
cat > "$bundle/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>com.topchiyev.phosphene.ref2va</string>
<key>CFBundleName</key><string>$name</string>
<key>CFBundleDisplayName</key><string>$name</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleExecutable</key><string>PhospheneRef2VA</string>
<key>CFBundleIconFile</key><string>AppIcon</string>
<key>CFBundleShortVersionString</key><string>$version</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
xcrun swiftc -swift-version 5 -target arm64-apple-macos14.0 -O scripts/mac_ref2va/main.swift -o "$bundle/Contents/MacOS/PhospheneRef2VA"
plutil -lint "$bundle/Contents/Info.plist"
codesign --sign - --force "$bundle"
codesign --verify --deep --strict "$bundle"
mv "$bundle" "$dest"
echo "$dest"
