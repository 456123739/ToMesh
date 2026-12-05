import json
import os
import sys
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest import mock
import zlib

from tomesh.install import install_converted_pack
from tomesh.jsonio import ConversionError, write_json
from tomesh.service import convert_batch, convert_pack
from tomesh.trash import trash_path


def _png():
    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data +
                struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff))
    row = b'\x00' + bytes((80, 120, 180, 255)) * 2
    return (b'\x89PNG\r\n\x1a\n' +
            chunk(b'IHDR', struct.pack('>IIBBBBB', 2, 2, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(row * 2)) + chunk(b'IEND', b''))


def make_pack(root: Path):
    ns = 'installtest'
    (root / 'assets' / ns / 'geo_models' / 'gun').mkdir(parents=True)
    (root / 'assets' / ns / 'display' / 'guns').mkdir(parents=True)
    (root / 'assets' / ns / 'textures' / 'gun').mkdir(parents=True)
    (root / 'data' / ns / 'index' / 'guns').mkdir(parents=True)
    write_json(root / 'gunpack.meta.json', {'namespace': ns})
    write_json(root / 'assets' / ns / 'geo_models' / 'gun' / 'test.json', {
        'format_version': '1.12.0',
        'minecraft:geometry': [{
            'description': {'texture_width': 64, 'texture_height': 64},
            'bones': [{'name': 'body', 'pivot': [0, 24, 0], 'cubes': [
                {'origin': [0, 20, 0], 'size': [4, 4, 8], 'uv': [0, 0]}]}],
        }],
    })
    write_json(root / 'assets' / ns / 'display' / 'guns' / 'test.json', {
        'model': f'{ns}:gun/test', 'texture': f'{ns}:gun/test'})
    write_json(root / 'data' / ns / 'index' / 'guns' / 'test.json', {
        'name': 'installtest.gun', 'display': f'{ns}:test',
        'data': f'{ns}:test_data', 'type': 'pistol'})
    (root / 'assets' / ns / 'textures' / 'gun' / 'test.png').write_bytes(_png())


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.game = self.tmp / 'tacz'
        self.game.mkdir()
        self.source = self.game / 'MyPack.zip'
        self.source.write_bytes(b'original-pack')
        self.staged = self.tmp / 'work' / 'MyPack-mesh.zip'
        self.staged.parent.mkdir()
        self.staged.write_bytes(b'mesh-pack')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_archive_source_and_install_output(self):
        result = install_converted_pack(self.source, self.staged, self.game)
        self.assertEqual(result['installed_name'], 'MyPack-mesh.zip')
        self.assertEqual(Path(result['installed_zip']).read_bytes(), b'mesh-pack')
        self.assertFalse(self.source.exists())
        self.assertEqual(Path(result['original_backup']).read_bytes(), b'original-pack')
        self.assertEqual(result['original_action'], 'archived')

    def test_trash_failure_falls_back_to_archive(self):
        with mock.patch('tomesh.install.trash_path', side_effect=RuntimeError('no bin')):
            result = install_converted_pack(self.source, self.staged, self.game, trash_original=True)
        self.assertEqual(result['original_action'], 'archived_fallback')
        self.assertTrue(Path(result['original_backup']).is_file())
        self.assertTrue(result['warnings'])

    def test_archive_failure_rolls_back_install(self):
        real_move = shutil.move
        def move(src, dst):
            try:
                same = Path(src).resolve() == self.source.resolve()
            except OSError:
                same = False
            if same:
                raise OSError('disk full')
            return real_move(src, dst)
        with mock.patch('tomesh.install.shutil.move', side_effect=move):
            with self.assertRaises(ConversionError):
                install_converted_pack(self.source, self.staged, self.game)
        self.assertTrue(self.source.exists())
        self.assertTrue(self.staged.exists())
        self.assertFalse((self.game / 'MyPack-mesh.zip').exists())

    def test_old_originals_are_recycled(self):
        old = self.game / 'ToMesh-originals' / 'Old.zip'
        old.parent.mkdir()
        old.write_bytes(b'old')
        called = []
        def fake_trash(path):
            called.append(Path(path).name)
            Path(path).unlink()
            return str(path)
        with mock.patch('tomesh.install.trash_path', side_effect=fake_trash):
            result = install_converted_pack(self.source, self.staged, self.game,
                                            trash_original=True, trash_archived=True)
        self.assertEqual(result['original_action'], 'trashed')
        self.assertIn('Old.zip', called)


@unittest.skipUnless(sys.platform.startswith('linux'), 'XDG trash implementation is Linux-only')
class LinuxTrashTests(unittest.TestCase):
    def test_xdg_trash_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'gone.txt'
            target.write_text('x', encoding='utf-8')
            env = dict(os.environ, XDG_DATA_HOME=str(Path(tmp) / 'data'))
            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch('tomesh.trash.shutil.which', return_value=None):
                trash_path(target)
            self.assertFalse(target.exists())
            trash = Path(tmp) / 'data' / 'Trash'
            self.assertTrue(any((trash / 'files').iterdir()))
            self.assertTrue(any((trash / 'info').iterdir()))


@unittest.skipUnless(sys.platform == 'win32', 'Windows Recycle Bin implementation is Windows-only')
class WindowsTrashTests(unittest.TestCase):
    def test_recycle_bin_moves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'recycle-me.txt'
            target.write_text('x', encoding='utf-8')
            trash_path(target)
            self.assertFalse(target.exists())


class ServiceInstallTests(unittest.TestCase):
    def test_batch_continues_after_a_bad_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / 'tacz'
            game.mkdir()
            good = game / 'GoodPack'
            good.mkdir()
            make_pack(good)
            bad = game / 'BadPack'
            bad.mkdir()
            (bad / 'gunpack.meta.json').write_text('{"namespace": "bad"}', encoding='utf-8')
            result = convert_batch([good, bad], root / 'batch', base_dir=game, workers=1)
            self.assertFalse(result['ok'])
            self.assertEqual(result['total_packs'], 2)
            self.assertEqual(result['failed_packs'], 1)
            self.assertEqual(result['converted_guns'], 1)
            self.assertTrue((game / 'GoodPack-mesh.zip').is_file())
            self.assertTrue(bad.exists())
            self.assertTrue(Path(result['report_html']).is_file())

    def test_missing_animation_is_not_a_verification_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / 'AnimPack'
            pack.mkdir()
            make_pack(pack)
            display_path = pack / 'assets' / 'installtest' / 'display' / 'guns' / 'test.json'
            display = json.loads(display_path.read_text(encoding='utf-8'))
            display['animation'] = 'installtest:missing_animation'
            display_path.write_text(json.dumps(display), encoding='utf-8')
            result = convert_pack(pack, root / 'work', workers=1, visual=False)
            self.assertTrue(result['ok'])
            self.assertTrue(any('animation missing' in w for w in result['warnings']))
            self.assertFalse([c for c in result['checks'] if not c['ok']])

    def test_convert_trashes_source_and_old_originals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / 'GamePack'
            pack.mkdir()
            make_pack(pack)
            old = root / 'ToMesh-originals' / 'Old.zip'
            old.parent.mkdir()
            old.write_bytes(b'old')
            removed = []
            def fake_trash(path):
                target = Path(path)
                removed.append(target.name)
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
                return str(path)
            with mock.patch('tomesh.install.trash_path', side_effect=fake_trash):
                result = convert_pack(pack, root / 'work', workers=1, visual=False,
                                      install_to=root, archive_dir=root / 'ToMesh-originals',
                                      trash_original=True, trash_archived=True)
            self.assertTrue(result['ok'])
            self.assertEqual(result['installation']['original_action'], 'trashed')
            self.assertFalse(pack.exists())
            self.assertIn('Old.zip', removed)
            self.assertFalse(old.exists())

    def test_convert_zip_source_installs_and_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / 'ZipPack'
            pack.mkdir()
            make_pack(pack)
            archive = root / 'ZipPack.zip'
            import zipfile
            with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                for item in sorted(pack.rglob('*')):
                    if item.is_file():
                        zf.write(item, item.relative_to(pack).as_posix())
            result = convert_pack(archive, root / 'work', workers=1, visual=False,
                                  install_to=root, archive_dir=root / 'ToMesh-originals')
            self.assertTrue(result['ok'])
            self.assertTrue((root / 'ZipPack-mesh.zip').is_file())
            self.assertFalse(archive.exists())
            self.assertTrue(Path(result['installation']['original_backup']).is_file())

    def test_convert_installs_and_archives_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / 'GamePack'
            pack.mkdir()
            make_pack(pack)
            work = root / 'work'
            result = convert_pack(pack, work, workers=1, visual=False,
                                  install_to=root, archive_dir=root / 'ToMesh-originals')
            self.assertTrue(result['ok'])
            installed = Path(result['installation']['installed_zip'])
            self.assertTrue(installed.parent.samefile(root))
            self.assertTrue(installed.is_file())
            self.assertFalse(pack.exists())
            backup = Path(result['installation']['original_backup'])
            self.assertTrue(backup.is_dir())
            self.assertTrue((backup / 'gunpack.meta.json').is_file())


if __name__ == '__main__':
    unittest.main(verbosity=2)
