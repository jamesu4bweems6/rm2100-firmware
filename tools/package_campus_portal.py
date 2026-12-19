"""Build a standalone campus portal add-on from an explicit file list."""
import gzip
import hashlib
import io
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    'etc/config/campusauth',
    'etc/init.d/campus-portal',
    'usr/share/campus-portal/control.uc',
    'usr/share/campus-portal/http.uc',
    'usr/share/campus-portal/portal.uc',
    'usr/share/campus-portal/worker.uc',
    'usr/share/luci/menu.d/luci-app-campus-portal.json',
    'usr/share/rpcd/acl.d/luci-app-campus-portal.json',
    'usr/share/rpcd/ucode/campus-portal',
    'www/luci-static/resources/view/campus-portal-v3.js',
)


def add(archive, name, src, mode=0o644):
    data = (ROOT / src).read_bytes()
    if b'\r' in data:
        raise ValueError(f'{src} contains CR characters')
    meta = tarfile.TarInfo(name)
    meta.size, meta.mode = len(data), mode
    archive.addfile(meta, io.BytesIO(data))


def main():
    output = ROOT / 'firmware-out/campus-portal-addon.tar.gz'
    output.parent.mkdir(parents=True, exist_ok=True)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        add(archive, 'install.sh', 'tools/install_campus_portal.sh', 0o755)
        add(archive, 'README.md', 'docs/campus-portal.md')
        for path in FILES:
            mode = 0o755 if path.startswith('etc/init.d/') else 0o644
            if path == 'etc/config/campusauth':
                config = (ROOT / 'files' / path).read_text(encoding='utf-8')
                for key in ('username', 'password'):
                    if [line.strip() for line in config.splitlines() if key in line] != [f"option {key} ''"]:
                        raise ValueError(f'Refusing to package nonempty {key}')
                mode = 0o600
            add(archive, 'files/' + path, 'files/' + path, mode)
    output.write_bytes(gzip.compress(raw.getvalue(), mtime=0))
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix('.gz.sha256').write_text(f'{digest}  {output.name}\n', encoding='ascii', newline='\n')
    print(output)


if __name__ == '__main__':
    main()
