# SPDX-License-Identifier: GPL-3.0-or-later
"""Clone an existing local rig and record one explicitly mapped FK pose on Linux."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
BUILD = '02f0899d78e3'


def need(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def canonical(raw):
    path = Path(raw)
    need(path.is_absolute() and path == path.resolve(), 'expected a canonical absolute local path')
    return path


def save_json(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write('\n')


def parse_request(req):
    names = ('scene', 'view_layer', 'rig', 'mesh', 'bone', 'label')
    need(all(isinstance(req[n], str) and req[n].strip() for n in names), 'explicit scene, layer, rig, mesh, bone and label required')
    need(all(math.isfinite(x) and abs(x) <= math.tau for x in req['rotation']),
         'Euler values must be finite radians in [-2*pi, 2*pi]')


def open_scene(bpy, path, req):
    need(bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False) == {'FINISHED'},
         'cannot open Blender file')
    need(not bpy.data.libraries and not bpy.utils.blend_paths(packed=False),
         'expected a self-contained source with no linked or unpacked dependencies')
    need((bpy.context.scene.name, bpy.context.view_layer.name) == (req['scene'], req['view_layer']),
         'stored scene or view layer does not match the request')
    return bpy.context.view_layer.objects


def native_snapshot(bpy, native, rig, mesh):
    signature = fingerprint(native.inspect(rig, [mesh]))
    evaluated = mesh.evaluated_get(bpy.context.evaluated_depsgraph_get())
    coords = [tuple(v.co) for v in evaluated.data.vertices]
    return signature, coords


def source_objects(objects, req):
    rig, mesh = (objects.get(req[k]) for k in ('rig', 'mesh'))
    need(rig and mesh and rig.type == 'ARMATURE' and mesh.type == 'MESH', 'source rig or mesh missing')
    mods = [m.object for m in mesh.modifiers if m.type == 'ARMATURE' and m.show_viewport]
    need(mods == [rig], 'source mesh requires exactly one active Armature modifier pointing to the selected rig')
    need(req['bone'] in rig.pose.bones, 'the explicit source pose bone is absent')
    return rig, mesh


def result_facts(bpy, native, rig, mesh, req, expected_rotation, original):
    pose = rig.pose.bones[req['bone']]
    need(all(abs(a - b) <= 1e-6 for a, b in zip(pose.rotation_euler, expected_rotation)),
         'the candidate Action did not evaluate to the requested pose')
    state = rig.animation_data
    need(state and state.action and state.action_slot, 'native Action or slot missing')
    report_hash, points = native_snapshot(bpy, native, rig, mesh)
    need(len(points) == len(original), 'candidate evaluated topology changed')
    displacement = max((math.dist(a, b) for a, b in zip(points, original)), default=0)
    need(displacement > 1e-6, 'the posed candidate did not move the bound mesh')
    return {'rig': rig.name, 'mesh': mesh.name, 'action': state.action.name, 'slot': state.action_slot.identifier,
            'frame': bpy.context.scene.frame_current_final, 'bone': pose.name, 'rotation': list(pose.rotation_euler),
            'max_mesh_displacement': displacement, 'native_state_sha256': report_hash,
            'evaluated_mesh_sha256': fingerprint(points)}


def worker(stage, run):
    import bpy
    need(bpy.app.background and not bpy.app.online_access and bpy.app.version == (5, 3, 0)
         and bpy.app.build_hash.decode() == BUILD, 'expected offline Blender 5.3.0 ' + BUILD)
    sys.path.insert(0, str(ROOT))
    from rigging_workflow import native_maintenance as native
    need(Path(native.__file__).resolve() == ROOT / 'rigging_workflow/native_maintenance.py',
         'native maintenance loaded from another package')

    req = json.loads((run / 'request.json').read_text(encoding='utf-8'))
    parse_request(req)
    source = run / 'source-snapshot.blend'
    need(digest(source) == req['source_sha256'], 'private source snapshot hash changed')
    pending = run / 'candidate.pending.blend'
    objects = open_scene(bpy, source if stage == 'build' else pending, req)
    rig, mesh = source_objects(objects, req)
    original, coords = native_snapshot(bpy, native, rig, mesh)
    if stage == 'build':
        mapping = {'controls': [{'id': 'fk', 'label': req['bone'], 'group': 'FK', 'bone': req['bone']}]}
        pack = native.clone(rig, [mesh], label=req['label'], mapping=mapping)
        copy, (part,) = pack['rig'], pack['objects']
        change = native.set_control(copy, 'fk', 'rotation_euler', req['rotation'])
        action = native.record_controls(copy, ['fk'])
        facts = result_facts(bpy, native, copy, part, req, change['after'], coords)
        eligible_copy(native, rig, mesh, copy, part)
        need(native_snapshot(bpy, native, rig, mesh) == (original, coords), 'source rig or mesh changed in memory')
        need(not pending.exists(), 'private candidate path already exists')
        need(bpy.ops.wm.save_as_mainfile(filepath=str(pending), copy=True, relative_remap=False) == {'FINISHED'},
             'Blender did not save the candidate')
        save_json(run / 'build.json', {'facts': facts, 'original_sha256': original, 'change': change, 'action': action})
    else:
        built = json.loads((run / 'build.json').read_text(encoding='utf-8'))
        facts = built['facts']
        copy, part = objects.get(facts['rig']), objects.get(facts['mesh'])
        need(copy and part, 'candidate objects did not survive cold reopen')
        bpy.context.scene.frame_set(bpy.context.scene.frame_current, subframe=bpy.context.scene.frame_subframe)
        eligible_copy(native, rig, mesh, copy, part)
        need(original == built['original_sha256']
             and result_facts(bpy, native, copy, part, req, req['rotation'], coords) == facts,
             'independent cold readback differs')
        save_json(run / 'cold.json', {'candidate_sha256': digest(pending), 'facts': facts})


def eligible_copy(native, rig, mesh, copy, part):
    need(rig != copy and rig.data != copy.data and mesh != part and mesh.data != part.data,
         'candidate and source must own distinct armature and mesh data')
    need([m.object for m in part.modifiers if m.type == 'ARMATURE' and m.show_viewport] == [copy],
         'candidate skin modifier not remapped to candidate rig')
    need(native.get_layout(copy)['controls'][0]['id'] == 'fk' and native._weights(part) == native._weights(mesh),
         'mapping or original weights were not preserved')


def launch(args):
    need(sys.platform == 'linux' and os.uname().machine == 'x86_64', 'Linux x86_64 required')
    sys.path.insert(0, str(ROOT / 'cli-v003/cli'))
    from linux_readonly import BLENDER_LINUX_SHA256, _guard_types
    source, run, blender = (canonical(getattr(args, k)) for k in ('source', 'run_dir', 'blender'))
    need(source.suffix.lower() == '.blend', 'source must be a .blend')
    need(re.fullmatch('[0-9a-f]{64}', args.source_sha256), 'source SHA-256 must be lowercase hexadecimal')
    need(run.parent.is_dir() and not run.exists(), 'run directory must be new, under an existing local directory')
    req = {k: getattr(args, k) for k in ('source_sha256', 'scene', 'view_layer', 'rig', 'mesh', 'bone', 'label', 'rotation')}
    parse_request(req)

    Monitor, Guard = _guard_types()
    with Monitor() as monitor, Guard(blender, monitor=monitor) as exe, Guard(source, monitor=monitor) as original:
        need(os.access(blender, os.X_OK) and exe.sha256() == BLENDER_LINUX_SHA256,
             'expected the SHA-256-pinned Blender 5.3.0 executable')
        need(original.sha256() == req['source_sha256'], 'source SHA-256 mismatch')
        run.mkdir(mode=0o700)
        env = {'LANG': 'C.UTF-8', 'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'}
        for name, sub in {'HOME': 'home', 'BLENDER_USER_RESOURCES': 'profile', 'XDG_CONFIG_HOME': 'config',
                          'XDG_CACHE_HOME': 'cache', 'XDG_DATA_HOME': 'data', 'XDG_RUNTIME_DIR': 'runtime',
                          'TMPDIR': 'tmp'}.items():
            path = run / sub
            path.mkdir(mode=0o700)
            env[name] = str(path)
        save_json(run / 'request.json', req)
        copied = hashlib.sha256()
        with (run / 'source-snapshot.blend').open('xb') as stream:
            for chunk in original.chunks():
                stream.write(chunk)
                copied.update(chunk)
        need(copied.hexdigest() == req['source_sha256'], 'source SHA-256 mismatch')
        for stage in ('build', 'cold'):
            original.check()
            exe.check()
            command = [str(blender), '--background', '--factory-startup', '--disable-autoexec', '--offline-mode',
                       '--threads', '2', '--python-exit-code', '1', '--python', str(SCRIPT),
                       '--', '_worker', stage, str(run)]
            with (run / (stage + '.log')).open('xb') as log:
                outcome = subprocess.run(command, cwd=run, env=env, stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=subprocess.STDOUT, timeout=180, check=False)
            need(outcome.returncode == 0, f'{stage} failed; inspect {stage}.log')
        need(original.sha256() == req['source_sha256'], 'source bytes changed')
        cold = json.loads((run / 'cold.json').read_text(encoding='utf-8'))
    pending = run / 'candidate.pending.blend'
    need(digest(pending) == cold['candidate_sha256'], 'candidate bytes changed since the independent cold reopen')
    candidate = run / 'candidate.blend'
    os.link(pending, candidate)
    pending.unlink()
    (run / 'source-snapshot.blend').unlink()
    result = {'ok': True, 'candidate': str(candidate), 'source_unchanged': True, 'build': BUILD,
              'cold_reopen': True, **cold}
    save_json(run / 'result.json', result)
    print(json.dumps(result, ensure_ascii=False))


def main():
    if '--' in sys.argv:
        tag, stage, path = sys.argv[sys.argv.index('--') + 1:]
        need(tag == '_worker' and stage in {'build', 'cold'}, 'invalid worker stage')
        worker(stage, Path(path))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ('blender', 'source', 'source-sha256', 'run-dir', 'scene', 'view-layer', 'rig', 'mesh', 'bone', 'label'):
        parser.add_argument('--' + k, required=True)
    parser.add_argument('--rotation', required=True, nargs=3, type=float, metavar=('X', 'Y', 'Z'),
                        help='Euler radians in the existing native bone rotation order')
    try:
        launch(parser.parse_args())
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}), file=sys.stderr)
        sys.exit(2)


if __name__ == '__main__':
    main()
