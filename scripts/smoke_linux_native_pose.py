# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise Linux's native FK write path with a disposable two-bone fixture."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def fixture(work):
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)
    armature = bpy.data.armatures.new('Fixture Armature')
    rig = bpy.data.objects.new('Fixture Rig', armature)
    bpy.context.scene.collection.objects.link(rig)
    rig.select_set(True)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    a = armature.edit_bones.new('Root')
    a.head, a.tail = (0, 0, 0), (0, 0, 1)
    b = armature.edit_bones.new('Forearm')
    b.head, b.tail, b.parent, b.use_connect = (0, 0, 1), (0, 0, 2), a, True
    bpy.ops.object.mode_set(mode='OBJECT')
    rig.pose.bones['Forearm'].rotation_mode = 'XYZ'
    rig.pose.bones['Forearm'].lock_rotation = (False, True, False)

    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 1.5))
    part = bpy.context.object
    part.name = 'Fixture Mesh'
    arm = part.modifiers.new('Existing Binding', 'ARMATURE')
    arm.object = rig
    for name, factor in [('Root', .25), ('Forearm', .75)]:
        part.vertex_groups.new(name=name).add(list(range(8)), factor, 'REPLACE')
    bpy.context.scene.frame_set(7)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(work / 'fixture.blend'))
    image = bpy.data.images.new('External test dependency', width=2, height=2)
    image.use_fake_user, image.source, image.filepath = True, 'FILE', '//external.png'
    bpy.ops.wm.save_as_mainfile(filepath=str(work / 'external.blend'))


def exercise(blender, work):
    fixture_profile = work / 'fixture profile'
    fixture_profile.mkdir()
    env = dict(os.environ, BLENDER_USER_RESOURCES=str(fixture_profile))
    subprocess.run([str(blender), '--background', '--threads', '2', '--factory-startup', '--disable-autoexec',
                    '--offline-mode', '--python-exit-code', '1', '--python', str(Path(__file__).resolve()),
                    '--', str(work)], env=env, check=True)
    src = work / 'fixture.blend'
    baseline = src.read_bytes()

    def call(name, *, source=src, sha=None, rotation=('0.45', '0', '0')):
        run = work / name
        result = subprocess.run([sys.executable, '-B', str(HERE / 'linux_native_pose.py'),
                                 '--source', str(source), '--source-sha256',
                                 sha or hashlib.sha256(source.read_bytes()).hexdigest(),
                                 '--blender', str(blender), '--run-dir', str(run),
                                 '--scene', 'Scene', '--view-layer', 'ViewLayer',
                                 '--rig', 'Fixture Rig', '--mesh', 'Fixture Mesh', '--bone', 'Forearm',
                                 '--label', '独立 pose', '--rotation', *rotation],
                                text=True, capture_output=True)
        return result, run

    proc, run = call('成功 cold pose')
    if proc.returncode:
        for log in sorted(run.glob('*.log')):
            print(log.read_text(encoding='utf-8'))
        raise RuntimeError(proc.stderr)
    outcome = json.loads(proc.stdout)
    assert outcome['ok'] and outcome['source_unchanged'] and outcome['cold_reopen']
    assert outcome['facts']['frame'] == 7 and outcome['facts']['bone'] == 'Forearm'
    assert abs(outcome['facts']['rotation'][0] - .45) < 1e-6
    assert outcome['facts']['max_mesh_displacement'] > .25
    output = run / 'candidate.blend'
    assert hashlib.sha256(output.read_bytes()).hexdigest() == outcome['candidate_sha256']
    assert not (run / 'candidate.pending.blend').exists()
    assert not (run / 'source-snapshot.blend').exists()
    print('PASS native FK Action, remapped Armature, unchanged weights and independent cold readback:', outcome['facts'])

    for name, options, expected in [
        ('locked-channel', {'rotation': ('0', '0.5', '0')}, 'locked original control component'),
        ('wrong-sha', {'sha': '0' * 64}, 'source SHA-256 mismatch'),
        ('external-dependency', {'source': work / 'external.blend'}, 'self-contained source'),
    ]:
        proc, failed = call(name, **options)
        assert proc.returncode != 0 and not (failed / 'candidate.blend').exists(), proc
        log = failed / 'build.log'
        assert expected in proc.stderr or (log.is_file() and expected in log.read_text(encoding='utf-8')), proc
        print('PASS refuses', name)
    with src.open('r+b'):
        proc, failed = call('active-writer')
        assert proc.returncode != 0 and not failed.exists(), proc
    print('PASS refuses source with active writer')
    old_output = output.read_bytes()
    proc, _ = call(run.name)
    assert proc.returncode != 0 and output.read_bytes() == old_output
    print('PASS refuses existing completed run')
    assert src.read_bytes() == baseline, 'source bytes changed'


if __name__ == '__main__':
    if '--' in sys.argv:
        fixture(Path(sys.argv[sys.argv.index('--') + 1]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--blender', type=Path, required=True)
        parser.add_argument('--work-parent', type=Path)
        args = parser.parse_args()
        with tempfile.TemporaryDirectory(prefix='rigging-linux-native-pose-', dir=args.work_parent) as directory:
            exercise(args.blender.resolve(strict=True), Path(directory).resolve())
