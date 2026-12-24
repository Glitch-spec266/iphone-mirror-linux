#!/usr/bin/env bash
# Installs iPhone Mirroring for the current user. Safe to run again.
#   ./install.sh                    everything
#   ./install.sh --no-live-typing   keep the iphone-control you already have (no 8 minute build, but typing is pasted and slow)
set -euo pipefail

# UxPlay after 1.73.7: that release refuses every PIN from iOS 27.
UXPLAY_COMMIT=026f9ba0a59d41002958e32f594c50d4be12c687
# iphone-control v0.5.3
CONTROL_COMMIT=a09141f2657dbf195b84b587d6fbcf67d52fc949
VIDEO_BUFFER=4194304

here=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
data="${XDG_DATA_HOME:-$HOME/.local/share}/iphone-mirror"
bin="$HOME/.local/bin"
patch="$here/patches/iphone-control-keys.patch"

live_typing=1
case "${1:-}" in
    "") ;;
    --no-live-typing) live_typing=0 ;;
    *) sed -n '2,4s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac

[ "$(id -u)" != 0 ] || { echo "Run this as your own user, not as root."; exit 1; }
say() { printf '\n==> %s\n' "$*"; }

say "Packages"
if command -v pacman >/dev/null; then
    packages=(base-devel git cmake usbmuxd avahi openssl libplist dbus libx11 gtk4 python-gobject
        gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav gst-plugin-va)
    [ "$live_typing" = 0 ] || command -v cargo >/dev/null || packages+=(rust)
    mapfile -t missing < <(pacman -T "${packages[@]}" || true)
    if [ "${#missing[@]}" -gt 0 ] && [ -n "${missing[0]}" ]; then
        sudo pacman -S --needed "${missing[@]}"
    else
        echo "Nothing missing."
    fi
else
    echo "Only Arch packages are installed for you. On another system, install what the README lists first."
fi
needed=(git cmake cc)
[ "$live_typing" = 0 ] || needed+=(cargo)
for tool in "${needed[@]}"; do
    command -v "$tool" >/dev/null || { echo "Missing: $tool"; exit 1; }
done

mkdir -p "$data/bin" "$data/app" "$bin" "${XDG_CACHE_HOME:-$HOME/.cache}"
build=$(mktemp -d "${XDG_CACHE_HOME:-$HOME/.cache}/iphone-mirror.XXXXXX")
trap 'rm -rf "$build"' EXIT

# fetch <url> <commit> <folder>
fetch() {
    git init -q "$3"
    git -C "$3" fetch -q --depth 1 "$1" "$2"
    git -C "$3" checkout -q FETCH_HEAD
}
# built <program> <version>: true when that version is already installed
built() { [ -x "$data/bin/$1" ] && [ "$(cat "$data/bin/$1.version" 2>/dev/null)" = "$2" ]; }
jobs=$(( ($(nproc) + 3) / 4 ))  # each compiler can take over 1 GB of memory

say "UxPlay (receives the phone's picture and sound)"
if built uxplay "$UXPLAY_COMMIT"; then
    echo "Already built."
else
    fetch https://github.com/FDH2/UxPlay "$UXPLAY_COMMIT" "$build/uxplay"
    cmake -S "$build/uxplay" -B "$build/uxplay/build" >"$build/log" 2>&1 &&
        cmake --build "$build/uxplay/build" -j "$jobs" >>"$build/log" 2>&1 || { tail -30 "$build/log"; exit 1; }
    install -m755 "$build/uxplay/build/uxplay" "$data/bin/uxplay"
    echo "$UXPLAY_COMMIT" >"$data/bin/uxplay.version"
fi

if [ "$live_typing" = 1 ]; then
    say "iphone-control with live typing (touches and keys; the first build takes about 8 minutes)"
    version="$CONTROL_COMMIT $(sha256sum <"$patch" | cut -c1-16)"
    if built iphone-control "$version"; then
        echo "Already built."
    else
        fetch https://github.com/Derrors/iphone-control "$CONTROL_COMMIT" "$build/iphone-control"
        git -C "$build/iphone-control" apply "$patch"
        (cd "$build/iphone-control" && cargo build --release --locked -j "$jobs" -p iphone-control)
        install -m755 "$build/iphone-control/target/release/iphone-control" "$data/bin/iphone-control"
        echo "$version" >"$data/bin/iphone-control.version"
    fi
    if systemctl --user cat iphone-control.service >/dev/null 2>&1; then
        # Yours stays installed; this makes its service run the build with live typing.
        drop_in="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/iphone-control.service.d"
        mkdir -p "$drop_in"
        printf '# Written by iphone-mirror-linux. Delete this file to go back to your own iphone-control.\n[Service]\nExecStart=\nExecStart="%s" daemon\n' \
            "$data/bin/iphone-control" >"$drop_in/iphone-mirror.conf"
        systemctl --user daemon-reload
        systemctl --user restart iphone-control.service
    else
        "$data/bin/iphone-control" service install
    fi
    [ -e "$bin/iphone-control" ] || ln -sfn "$data/bin/iphone-control" "$bin/iphone-control"
elif ! command -v iphone-control >/dev/null && [ ! -x "$bin/iphone-control" ]; then
    echo "--no-live-typing needs iphone-control: https://github.com/Derrors/iphone-control"
    exit 1
fi

say "The app"
install -m755 "$here/iphone-mirror" "$data/app/iphone-mirror"
install -m644 "$here/iphone_control_client.py" "$data/app/iphone_control_client.py"
ln -sfn "$data/app/iphone-mirror" "$bin/iphone-mirror"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
sed "s|@EXEC@|$bin/iphone-mirror|" "$here/iphone-mirror.desktop" >"$apps/io.github.glitch_spec266.IphoneMirror.desktop"

say "System settings"
if [ "$(cat /proc/sys/net/core/rmem_max)" -lt "$VIDEO_BUFFER" ]; then
    echo "Fast video needs a larger network buffer (net.core.rmem_max)."
    echo "net.core.rmem_max = $VIDEO_BUFFER" | sudo tee /etc/sysctl.d/60-iphone-mirror.conf >/dev/null
    sudo sysctl -q -p /etc/sysctl.d/60-iphone-mirror.conf
fi
systemctl is-active --quiet avahi-daemon || sudo systemctl enable --now avahi-daemon
echo "Done."

say "Next"
echo "1. Plug in the iPhone, unlock it, and run: iphone-control setup"
echo "2. Open \"iPhone Mirroring\" from your apps, or run: iphone-mirror"
case ":$PATH:" in *":$bin:"*) ;; *) echo "($bin is not in your PATH: add it, or use the full path.)" ;; esac
