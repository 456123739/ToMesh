import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from tomesh.jsonio import write_json
from tomesh.inventory import inspect_packs
from tomesh.service import convert_pack
from tests.test_install import _png, make_pack


def make_provider(root: Path):
    ns = 'provider'
    (root / 'assets' / ns / 'geo_models' / 'gun').mkdir(parents=True)
    (root / 'assets' / ns / 'textures' / 'gun').mkdir(parents=True)
    (root / 'assets' / ns / 'animations').mkdir(parents=True)
    write_json(root / 'gunpack.meta.json', {'namespace': ns})
    write_json(root / 'assets' / ns / 'geo_models' / 'gun' / 'cross_geo.json', {
        'format_version': '1.12.0',
        'minecraft:geometry': [{
            'description': {'texture_width': 64, 'texture_height': 64},
            'bones': [{'name': 'body', 'pivot': [0, 24, 0], 'cubes': [
                {'origin': [0, 20, 0], 'size': [4, 4, 8], 'uv': [0, 0]}]}],
        }],
    })
    (root / 'assets' / ns / 'textures' / 'gun' / 'cross_tex.png').write_bytes(_png())
    write_json(root / 'assets' / ns / 'animations' / 'cross_anim.animation.json',
               {'format_version': '1.8.0', 'animations': {}})


class CrossPackTests(unittest.TestCase):
    def test_consumer_resolves_provider_model_texture_animation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            consumer = base / 'Consumer'
            provider = base / 'Provider'
            consumer.mkdir(); provider.mkdir()
            make_pack(consumer)
            make_provider(provider)
            display = json.loads((consumer / 'assets' / 'installtest' / 'display' /
                                  'guns' / 'test.json').read_text(encoding='utf-8'))
            display['model'] = 'provider:gun/cross_geo'
            display['texture'] = 'provider:gun/cross_tex'
            display['animation'] = 'provider:cross_anim'
            write_json(consumer / 'assets' / 'installtest' / 'display' / 'guns' / 'test.json', display)
            result = convert_pack(consumer, base / 'work', workers=1, visual=False,
                                  resource_roots=[provider])
            self.assertTrue(result['ok'], result.get('warnings'))
            self.assertFalse([c for c in result['checks'] if not c['ok']])
            with zipfile.ZipFile(result['output_zip']) as zf:
                names = set(zf.namelist())
                out_display = json.loads(zf.read('assets/installtest/display/guns/test.json'))
                self.assertEqual(out_display['model'], 'installtest:gun/cross_geo_mesh')
                self.assertIn('assets/installtest/geo_models/gun/cross_geo_mesh.json', names)
                self.assertFalse(any(n.startswith('assets/provider/') for n in names))

    def test_inventory_reports_cross_pack_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            consumer = base / 'Consumer'
            provider = base / 'Provider'
            consumer.mkdir(); provider.mkdir()
            make_pack(consumer)
            make_provider(provider)
            display = json.loads((consumer / 'assets' / 'installtest' / 'display' /
                                  'guns' / 'test.json').read_text(encoding='utf-8'))
            display['model'] = 'provider:gun/cross_geo'
            display['texture'] = 'provider:gun/cross_tex'
            display['animation'] = 'provider:cross_anim'
            write_json(consumer / 'assets' / 'installtest' / 'display' / 'guns' / 'test.json', display)
            summary = inspect_packs([consumer, provider])
            self.assertEqual(summary['packs'], 2)
            self.assertEqual(summary['guns'], 1)
            self.assertEqual(summary['cross_pack_refs'], 3)
            self.assertEqual(summary['dependencies'][0]['from'], 'Consumer')
            self.assertEqual(summary['dependencies'][0]['to'], 'Provider')

    def test_zip_consumer_resolves_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            consumer = base / 'Consumer'
            provider = base / 'Provider'
            consumer.mkdir(); provider.mkdir()
            make_pack(consumer)
            make_provider(provider)
            display = json.loads((consumer / 'assets' / 'installtest' / 'display' /
                                  'guns' / 'test.json').read_text(encoding='utf-8'))
            display['model'] = 'provider:gun/cross_geo'
            display['texture'] = 'provider:gun/cross_tex'
            display['animation'] = 'provider:cross_anim'
            write_json(consumer / 'assets' / 'installtest' / 'display' / 'guns' / 'test.json', display)
            consumer_zip = base / 'Consumer.zip'
            with zipfile.ZipFile(consumer_zip, 'w') as zf:
                for path in consumer.rglob('*'):
                    if path.is_file():
                        zf.write(path, path.relative_to(consumer).as_posix())
            result = convert_pack(consumer_zip, base / 'work', workers=1, visual=False,
                                  resource_roots=[provider])
            self.assertTrue(result['ok'], result.get('warnings'))
            self.assertFalse([c for c in result['checks'] if not c['ok']])


if __name__ == '__main__':
    unittest.main()
