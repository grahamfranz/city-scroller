#!/bin/sh
# Registers City Scroller with xfce4-screensaver. Run with sudo.
# xfce4-screensaver only launches hacks that live in /usr/libexec/xscreensaver,
# so we symlink the script there and point the .desktop entry at the link.
set -e
SRC="$(cd "$(dirname "$0")" && pwd)/cityscroller.py"
install -d /usr/libexec/xscreensaver
ln -sf "$SRC" /usr/libexec/xscreensaver/city-scroller
install -d /usr/local/share/applications/screensavers
cat > /usr/local/share/applications/screensavers/city-scroller.desktop <<DESK
[Desktop Entry]
Name=City Scroller
Comment=Slowly pans across isometric pixel-art renderings of real cities, built from OpenStreetMap data.
TryExec=/usr/libexec/xscreensaver/city-scroller
Exec=/usr/libexec/xscreensaver/city-scroller
StartupNotify=false
Terminal=false
Type=Application
Categories=Screensaver;
DESK
echo "Installed. Reopen Screensaver Preferences."
