"""Build the Linux MMD candidate on top of the pinned Windows RC source archive."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from build_release import ADDON_NAME, ROOT, archive, sha


OVERLAY = ROOT / 'candidates' / 'linux-mmd' / 'overlay'
MEMBERS = (
    'linux_file_guard.py',
    'linux_file_guard_failure.py',
    'retarget_mmd_camera_ui.py',
    'retarget_mmd_import_ui.py',
)
MANIFEST = 'exchange-runtime-manifest.json'


def build(base_addon, output):
    publication = json.loads((ROOT / 'PUBLICATION.json').read_text(encoding='utf-8'))
    baseline = publication['runtime_snapshot']['files']
    prefix = 'rigging_workflow/'
    with ZipFile(base_addon) as base:
        expected_names = {prefix + name for name in baseline}
        if set(base.namelist()) != expected_names or len(base.namelist()) != len(expected_names):
            raise ValueError('Base archive members differ from the Windows RC snapshot')
        files = {name: base.read(prefix + name) for name in baseline}
    if {name: sha(data) for name, data in files.items()} != baseline:
        raise ValueError('Base archive bytes differ from the Windows RC snapshot')
    for name in MEMBERS:
        files[name] = (OVERLAY / name).read_bytes()
    notice = (OVERLAY / 'LINUX-MMD-NOTICES.md').read_bytes()
    files['THIRD_PARTY_NOTICES.md'] = files['THIRD_PARTY_NOTICES.md'].rstrip() + b'\n\n' + notice
    manifest = json.loads(files[MANIFEST])
    manifest['host']['os'] = 'Linux x86_64'
    manifest['scope'] = 'Linux MMD motion and camera import candidate on Blender 5.3.0'
    manifest['files'] = {name: sha(data) for name, data in files.items() if name != MANIFEST}
    files[MANIFEST] = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
    output.parent.mkdir(parents=True, exist_ok=True)
    return archive(output, [(prefix + name, data) for name, data in files.items()])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-addon', type=Path, default=ROOT / 'dist' / ADDON_NAME)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist' / 'rigging_workflow-1.0.0-rc.1-linux-mmd-candidate.zip')
    args = parser.parse_args()
    print(json.dumps(build(args.base_addon, args.output), indent=2))
