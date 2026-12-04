#!/usr/bin/env bash
# Builds a noarch RPM from this checkout.  Needs rpm-build:  sudo dnf install rpm-build
# The RPM ends up in ~/rpmbuild/RPMS/noarch/ (or $RPM_TOPDIR/RPMS/noarch/).
set -euo pipefail
cd "$(dirname "$0")/.."
VER="$(grep -m1 '^version' pyproject.toml | cut -d'"' -f2)"
TOP="${RPM_TOPDIR:-$HOME/rpmbuild}"
mkdir -p "$TOP"/{SOURCES,BUILD,RPMS,SRPMS}
tar czf "$TOP/SOURCES/av1-scout-$VER.tar.gz" --exclude=__pycache__ --exclude=.git --exclude=docs \
    --exclude='*.rpm' --transform "s,^\.,av1-scout-$VER," .
rpmbuild -bb --define "_topdir $TOP" --define "pkgver $VER" packaging/av1-scout.spec
echo "Built: $(ls "$TOP"/RPMS/noarch/av1-scout-"$VER"-*.rpm)"
