"""Scoped desktop tests; run with unittest discovery rooted at packaging/.

These tests cover safe defaults and paths without pretending to be GUI smoke.
The separate --smoke-test command must map an actual native Tk window.
"""
import importlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tomesh import gui


class DesktopContractTests(unittest.TestCase):
    def test_gui_import_does_not_import_conversion_service(self):
        subprocess.run([sys.executable, '-c',
                        'import sys; import tomesh.gui; assert "tomesh.service" not in sys.modules; '
                        'assert "tomesh.model" not in sys.modules; assert "numpy" not in sys.modules'],
                       cwd=ROOT, check=True)

    def test_entry_and_frozen_roots_do_not_use_current_working_directory(self):
        with mock.patch.object(sys, 'frozen', False, create=True):
            self.assertEqual(gui.application_root(ROOT / 'ToMeshDesktop.py'), ROOT)
        with mock.patch.object(sys, 'frozen', True, create=True), mock.patch.object(sys, 'executable', '/example/tacz/ToMesh.exe'):
            self.assertEqual(gui.application_root('ignored.py'), Path('/example/tacz').resolve())

    def test_only_known_supported_verdicts_are_selectable(self):
        self.assertTrue(gui.gun_is_supported({'id': 'probe', 'verdict': 'READY'}))
        self.assertTrue(gui.gun_is_supported({'id': 'probe', 'verdict': 'CAUTION'}))
        for gun in ({'id': 'blocked', 'verdict': 'BLOCKED'}, {'id': 'unknown'}, {'verdict': 'READY'}):
            self.assertFalse(gui.gun_is_supported(gun))

    def test_outputs_are_reserved_unique_children_without_touching_source(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            source = base / 'A pack.zip'
            source.write_bytes(b'source')
            first = gui.make_output_directory(base, source)
            second = gui.make_output_directory(base, source)
            self.assertTrue(first.parent.samefile(base / 'ToMesh-output'))
            self.assertNotEqual(first, second)
            self.assertTrue(first.is_dir())
            self.assertTrue(first.name.startswith('A pack-'))
            self.assertEqual(source.read_bytes(), b'source')

    def test_output_inside_a_source_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            with self.assertRaisesRegex(ValueError, '源枪包内部'):
                gui.make_output_directory(source, source)
            self.assertFalse((source / 'ToMesh-output').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
