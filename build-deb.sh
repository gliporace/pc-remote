#!/bin/bash
# Builds dist/pc-remote_*_all.deb. Requires dpkg and gettext.
set -e
cd "$(dirname "$(readlink -f "$0")")"
version=$(cat VERSION)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/DEBIAN" "$stage/usr/share/doc/pc-remote" dist
cp -R usr "$stage/"
rm -rf "$stage/usr/share/locale"
find "$stage" -name __pycache__ -prune -exec rm -rf {} +
for po in po/*.po; do
    directory="$stage/usr/share/locale/$(basename "$po" .po)/LC_MESSAGES"
    mkdir -p "$directory"
    msgfmt -c -o "$directory/pc-remote.mo" "$po"
done
cp VERSION "$stage/usr/lib/pc-remote/"
cp LICENSE "$stage/usr/share/doc/pc-remote/copyright"
sed "s/@VERSION@/$version/" debian/control.in > "$stage/DEBIAN/control"
install -m 755 debian/postrm "$stage/DEBIAN/postrm"
chmod -R u=rwX,go=rX "$stage"
dpkg-deb --root-owner-group --build "$stage" "dist/pc-remote_${version}_all.deb"
