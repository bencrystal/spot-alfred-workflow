#!/bin/zsh
# Package Workflow/ into Spot.alfredworkflow (prefs.plist, i.e. your own credentials, is never included).
set -e
cd "$(dirname "$0")"
VERSION=$(/usr/libexec/PlistBuddy -c 'Print :version' Workflow/info.plist)
mkdir -p build
OUT="build/Spot-$VERSION.alfredworkflow"
rm -f "$OUT"
(cd Workflow && zip -qr -X "../$OUT" . -x 'prefs.plist' '.DS_Store' '__pycache__/*')
echo "$OUT"
