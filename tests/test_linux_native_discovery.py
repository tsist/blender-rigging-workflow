"""Regression: Linux build output must be discoverable even without legacy symlinks."""
import importlib.util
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

class NativeDiscovery(unittest.TestCase):
    def test_linux_builder_output_and_legacy_binary(self):
        from rigging_workflow.bone_physics import native_bridge as bridge
        builder = load("build_native", ROOT / "_native" / "build_native.py")
        with tempfile.TemporaryDirectory() as tmp, patch.object(bridge.sys, "platform", "linux"), patch.object(bridge.platform, "machine", return_value="x86_64"), patch.object(builder.platform, "system", return_value="Linux"), patch.object(bridge, "__file__", str(Path(tmp) / "native_bridge.py")):
            native = Path(tmp) / "_native"
            native.mkdir()
            self.assertIsNone(bridge._candidate_lib_path())
            old = native / "libbp_kernel_linux64.so"
            old.touch()
            self.assertEqual(bridge._candidate_lib_path(), old)
            output = native / builder.default_output_and_target()[0].name
            output.touch()
            self.assertEqual(bridge._candidate_lib_path(), output)

if __name__ == "__main__":
    unittest.main(argv=["test_linux_native_discovery"])
