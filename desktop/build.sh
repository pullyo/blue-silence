#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
APP="build/Blue Silence Studio.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O -parse-as-library Sources/*.swift -o "$APP/Contents/MacOS/BlueSilence"
ditto Engine "$APP/Contents/Resources/Engine"
cp Resources/Mascot.png "$APP/Contents/Resources/Mascot.png"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Blue Silence Mission Preview</string>
<key>CFBundleDisplayName</key><string>Blue Silence Mission Preview</string>
<key>CFBundleIdentifier</key><string>com.pullyo.bluesilence.mission-preview</string>
<key>CFBundleExecutable</key><string>BlueSilence</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>0.4.0</string>
<key>CFBundleVersion</key><string>3</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
/usr/bin/codesign --force --sign - "$APP"
