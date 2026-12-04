#!/usr/bin/env bash
# User-level installer for AV1 Scout (no root needed).
#   ./install.sh          install, using the system PySide6
#   ./install.sh --venv   install, downloading PySide6 into a private environment
set -euo pipefail

APP=av1-scout
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN="$HOME/.local/bin"
DEST="$DATA/$APP"

command -v python3 >/dev/null || { echo "python3 is required."; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 3.10 or newer is required."; exit 1; }

PY=python3
if ! python3 -c 'import PySide6' 2>/dev/null; then
    if [ "${1:-}" = "--venv" ]; then
        echo "Creating a private environment with PySide6 (this downloads a few hundred MB)..."
        python3 -m venv "$DEST/venv"
        "$DEST/venv/bin/pip" install --quiet PySide6
        PY="$DEST/venv/bin/python"
    else
        echo "PySide6 isn't installed for this Python. Pick one:"
        echo "  sudo dnf install python3-pyside6     (Fedora / Nobara)"
        echo "  ./install.sh --venv                  (works anywhere, downloads PySide6)"
        exit 1
    fi
fi

mkdir -p "$DEST/app" "$BIN" "$DATA/applications" "$DATA/icons/hicolor/scalable/apps"
rm -rf "$DEST/app/av1_scout"
cp -r "$HERE/av1_scout" "$DEST/app/"
find "$DEST/app" -name __pycache__ -prune -exec rm -rf {} +

launcher() {   # launcher <command name> <python module>
    cat > "$BIN/$1" <<LAUNCH
#!/bin/sh
exec "$PY" -c 'import sys; sys.path.insert(0, "$DEST/app"); from $2 import main; sys.exit(main())' "\$@"
LAUNCH
    chmod +x "$BIN/$1"
}
launcher av1-scout-gui av1_scout.gui
launcher av1-scout av1_scout.__main__

cp "$HERE/av1_scout/assets/av1-scout.svg" "$DATA/icons/hicolor/scalable/apps/av1-scout.svg"
sed "s|^Exec=.*|Exec=$BIN/av1-scout-gui|" "$HERE/packaging/av1-scout.desktop" > "$DATA/applications/av1-scout.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$DATA/icons/hicolor" 2>/dev/null || true

for tool in ffprobe HandBrakeCLI; do
    command -v "$tool" >/dev/null || echo "Note: $tool wasn't found on your PATH. Install it (ffmpeg / HandBrake-cli) before scanning or encoding."
done
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) echo "Note: $BIN isn't on your PATH. The menu entry works anyway; add it to run av1-scout-gui from a terminal." ;;
esac
echo "Installed. Find \"AV1 Scout\" in your application menu, or run: $BIN/av1-scout-gui"
