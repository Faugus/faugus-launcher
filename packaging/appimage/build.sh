#!/bin/sh
set -e

TAG="$1"
PKGREL="${2:-1}"
if [ -z "$TAG" ]; then
	echo "Usage: $0 <release-tag> [package-release]" >&2
	echo "Example: $0 2.0.0 1" >&2
	exit 1
fi

if [ ! -f /etc/arch-release ] || { [ ! -f /.dockerenv ] && [ ! -f /run/.containerenv ]; }; then
	echo "Run this inside an Arch Linux container: it installs Faugus to /usr." >&2
	exit 1
fi

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"

APP_ID="io.github.Faugus.faugus-launcher"
REPO_URL="https://github.com/Faugus/faugus-launcher"
QUICK_SHARUN_URL="https://raw.githubusercontent.com/pkgforge-dev/Anylinux-AppImages/refs/heads/main/useful-tools/quick-sharun.sh"
ARCH=$(uname -m)

BUILD_ROOT="$SCRIPT_DIR/appimage-build"
RELEASE_TAR="$BUILD_ROOT/faugus-launcher-$TAG.tar.gz"
RELEASE_SRC_ROOT="$BUILD_ROOT/release-src"
MESON_BUILD_DIR="$BUILD_ROOT/build"
QUICK_SHARUN="$BUILD_ROOT/quick-sharun.sh"

for cmd in meson ninja python3 curl tar msgfmt patchelf strace xvfb-run; do
	if ! command -v "$cmd" >/dev/null 2>&1; then
		echo "Missing required tool: $cmd" >&2
		exit 1
	fi
done

rm -rf "$BUILD_ROOT"
mkdir -p "$BUILD_ROOT" "$RELEASE_SRC_ROOT"

echo "Downloading release $TAG..."
if [ "$FROM_GIT" = "true" ] && [ -n "$SOURCE_TARBALL" ]; then
	cp "$SOURCE_TARBALL" "$RELEASE_TAR"
else
	curl -fL -o "$RELEASE_TAR" "$REPO_URL/archive/refs/tags/$TAG.tar.gz"
fi
curl -fL -o "$QUICK_SHARUN" "$QUICK_SHARUN_URL"

tar -xzf "$RELEASE_TAR" -C "$RELEASE_SRC_ROOT"
SOURCE_DIR=$(find "$RELEASE_SRC_ROOT" -mindepth 1 -maxdepth 1 -type d)
if [ -z "$SOURCE_DIR" ]; then
	echo "Could not find extracted source directory" >&2
	exit 1
fi

meson setup "$MESON_BUILD_DIR" "$SOURCE_DIR" --prefix=/usr
ninja -C "$MESON_BUILD_DIR"

export OUTPATH="$SCRIPT_DIR"
export VERSION="$TAG-$PKGREL"

ninja -C "$MESON_BUILD_DIR" install

PY_DYNLOAD=$(python3 -c 'import sysconfig; print(sysconfig.get_path("platstdlib"))')/lib-dynload
PIL_DIR=$(python3 -c 'import PIL, os; print(os.path.dirname(PIL.__file__))')

export APPDIR="$BUILD_ROOT/AppDir"
export OUTNAME="Faugus-$TAG-$PKGREL-$ARCH.AppImage"
export DEPLOY_PYTHON=1
export USE_HOST_DRIVERS=1
export MAIN_BIN=faugus-launcher
export DESKTOP="/usr/share/applications/$APP_ID.desktop"
export ICON="/usr/share/icons/hicolor/scalable/apps/$APP_ID.svg"

sh "$QUICK_SHARUN" \
	/usr/bin/faugus-launcher \
	"$PY_DYNLOAD"/_ssl.* \
	"$PY_DYNLOAD"/_hashlib.* \
	"$PIL_DIR"/*.so \
	/usr/lib/libgtk-4.so* \
	/usr/lib/libadwaita-1.so* \
	/usr/lib/libmanette-0.2.so* \
	/usr/lib/libwebkitgtk-6.0.so* \
	/usr/lib/libjavascriptcoregtk-6.0.so*

cat > "$APPDIR/bin/faugus-launcher" <<'WRAPPER'
#!/bin/sh
case "$1" in
	--shortcut) shift; exec python3 -m faugus.shortcut "$@";;
	--game)     shift; exec python3 -m faugus.runner --game "$@";;
	--run)      shift; msg="$1"; shift; exec python3 -m faugus.runner "$msg" "$@";;
	--daemon)   shift; exec python3 -m faugus.backup_daemon --daemon;;
	*)          exec python3 -m faugus.launcher "$@";;
esac
WRAPPER
chmod +x "$APPDIR/bin/faugus-launcher"

echo 'WEBKIT_DMABUF_RENDERER_FORCE_SHM=1' >> "$APPDIR/.env"

python3 -m compileall -q -j0 "$APPDIR"/lib/python3*

rm -f "$OUTPATH/$OUTNAME"
sh "$QUICK_SHARUN" --make-appimage

echo
echo "Built: $OUTPATH/$OUTNAME"
