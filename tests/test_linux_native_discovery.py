"""Regression: Linux build output must be discoverable even without legacy symlinks."""
import ast
import importlib.util
import platform
import sys
from typing import Optional
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "rigging_workflow" / "bone_physics"

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def discovery():
    # Only the filename policy is stdlib-only. Test its actual source on CI without
    # importing bpy; full package import and native loading require Blender.
    src = ROOT / "native_bridge.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    (func,) = (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_candidate_lib_path")
    env = dict(Path=Path, Optional=Optional, platform=platform, sys=sys, __file__=str(src))
    exec(compile(ast.Module(body=[func], type_ignores=[]), str(src), "exec"), env)
    return env

class NativeDiscovery(unittest.TestCase):
    def test_linux_builder_output_and_legacy_binary(self):
        env = discovery()
        candidates = env['_candidate_lib_path']
        builder = load("build_native", ROOT / "_native" / "build_native.py")
        with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "platform", "linux"), patch.object(platform, "machine", return_value="x86_64"), patch.object(builder.platform, "system", return_value="Linux"), patch.dict(env, __file__=str(Path(tmp) / "native_bridge.py")):
            # Match the bridge's resolved parent even if the runner TEMP uses an alias.
            native = Path(tmp).resolve(strict=True) / "_native"
            native.mkdir()
            self.assertIsNone(candidates())
            old = native / "libbp_kernel_linux64.so"
            old.touch()
            self.assertEqual(candidates(), old)
            output = native / builder.default_output_and_target()[0].name
            output.touch()
            self.assertEqual(candidates(), output)

    def test_windows_lookup_unchanged(self):
        env = discovery()
        with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "platform", "win32"), patch.object(platform, "machine", return_value="AMD64"), patch.dict(env, __file__=str(Path(tmp) / "native_bridge.py")):
            # Match the bridge's resolved parent even if the runner TEMP uses an alias.
            native = Path(tmp).resolve(strict=True) / "_native"
            native.mkdir()
            (native / "bp_kernel_linux64.so").touch()
            self.assertIsNone(env["_candidate_lib_path"]())
            dll = native / "bp_kernel_win64.dll"
            dll.touch()
            self.assertEqual(env["_candidate_lib_path"](), dll)

if __name__ == "__main__":
    unittest.main()
