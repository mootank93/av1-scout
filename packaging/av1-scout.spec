%{!?pkgver:%global pkgver 0.5.0}
%global __os_install_post %{nil}
%global _binary_payload w9.gzdio

Name:       av1-scout
Version:    %{pkgver}
Release:    1
Summary:    Find non-AV1 video in your library and queue it for HandBrake
License:    MIT
URL:        https://github.com/mootank93/av1-scout
Source0:    %{name}-%{version}.tar.gz
BuildArch:  noarch

Requires:   python3 >= 3.10
Requires:   python3-pyside6
Requires:   hicolor-icon-theme
Requires:   /usr/bin/ffprobe
Requires:   /usr/bin/HandBrakeCLI

%description
AV1 Scout scans a folder or drive, shows which videos are not AV1 yet with
per-folder size and codec statistics, lets you tick folders or files up to a
batch size, and runs them through HandBrake with the preset and destination
you choose. Original files are never modified.

%prep
%setup -q

%build

%install
rm -rf %{buildroot}
install -d %{buildroot}/usr/share/av1-scout %{buildroot}/usr/bin \
           %{buildroot}/usr/share/applications %{buildroot}/usr/share/icons/hicolor/scalable/apps
cp -r av1_scout %{buildroot}/usr/share/av1-scout/
find %{buildroot}/usr/share/av1-scout -name __pycache__ -prune -exec rm -rf {} +
cat > %{buildroot}/usr/bin/av1-scout-gui <<'LAUNCH'
#!/usr/bin/python3
import sys
sys.path.insert(0, "/usr/share/av1-scout")
from av1_scout.gui import main
sys.exit(main())
LAUNCH
cat > %{buildroot}/usr/bin/av1-scout <<'LAUNCH'
#!/usr/bin/python3
import sys
sys.path.insert(0, "/usr/share/av1-scout")
from av1_scout.__main__ import main
sys.exit(main())
LAUNCH
chmod 755 %{buildroot}/usr/bin/av1-scout-gui %{buildroot}/usr/bin/av1-scout
install -m 644 packaging/av1-scout.desktop %{buildroot}/usr/share/applications/av1-scout.desktop
install -m 644 av1_scout/assets/av1-scout.svg %{buildroot}/usr/share/icons/hicolor/scalable/apps/av1-scout.svg

%post
/usr/bin/gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || :
/usr/bin/update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || :

%postun
/usr/bin/gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || :
/usr/bin/update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || :

%files
%license LICENSE
%doc README.md
/usr/bin/av1-scout
/usr/bin/av1-scout-gui
/usr/share/av1-scout
/usr/share/applications/av1-scout.desktop
/usr/share/icons/hicolor/scalable/apps/av1-scout.svg

%changelog
* Thu Dec 03 2026 mootank93 <mootank93@users.noreply.github.com> - 0.5.0-1
- Initial package
