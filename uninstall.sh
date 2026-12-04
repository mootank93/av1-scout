#!/usr/bin/env bash
# Removes the user-level install made by install.sh.  Add --purge to also delete settings and the scan cache.
set -euo pipefail
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
rm -rf "$DATA/av1-scout"
rm -f "$HOME/.local/bin/av1-scout" "$HOME/.local/bin/av1-scout-gui" \
      "$DATA/applications/av1-scout.desktop" "$DATA/icons/hicolor/scalable/apps/av1-scout.svg"
command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$DATA/icons/hicolor" 2>/dev/null || true
if [ "${1:-}" = "--purge" ]; then
    rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/av1-scout" "${XDG_CACHE_HOME:-$HOME/.cache}/av1-scout"
    echo "Removed settings and the scan cache too."
fi
echo "AV1 Scout was removed."
