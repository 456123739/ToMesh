import copy
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tomesh.geometry import (bake_mesh, compact_float, cross, cube_faces,
                             f32, protected_bones, subtract, triangulate, validate_mesh)
from tomesh.jsonio import ConversionError, loads
from tomesh.model import convert_geometry, parse_geometry


def simple_doc():
    return {
        'format_version': '1.12.0',
        'minecraft:geometry': [{
            'description': {'texture_width': 16, 'texture_height': 16,
                            'visible_bounds_width': 2, 'visible_bounds_height': 2,
                            'visible_bounds_offset': [0, 0, 0]},
            'bones': [
                {'name': 'root', 'pivot': [0, 0, 0], 'cubes': [
                    {'origin': [0, 0, 0], 'size': [1, 1, 1], 'uv': [0, 0]}]},
                {'name': 'righthand_pos', 'parent': 'root', 'pivot': [0, 0, 0],
                 'cubes': [{'origin': [0, 0, 0], 'size': [1, 1, 1], 'uv': [0, 8]}]},
            ],
        }],
    }


class JsoncTests(unittest.TestCase):
    def test_comments_trailing_commas(self):
        doc = loads('{ // hi\n "a": 1, /* x */ "b": [1,2,], }')
        self.assertEqual(doc, {'a': 1, 'b': [1, 2]})

    def test_duplicate_key_rejected_by_default(self):
        with self.assertRaises(ConversionError):
            loads('{"a":1,"a":2}')

    def test_duplicate_key_can_match_tacz_gson_last_wins(self):
        seen = []
        self.assertEqual(loads('{"a":1,"a":2}', allow_duplicate_keys=True,
                               on_duplicate=seen.append), {'a': 2})
        self.assertEqual(seen, ['a'])


class FloatTests(unittest.TestCase):
    def test_shortest_roundtrip(self):
        for x in (0.1, 1/3, -123.456, f32(6.88987)):
            v = compact_float(x)
            self.assertEqual(f32(v), f32(x))

    def test_binary32(self):
        self.assertEqual(f32(0.1), 0.10000000149011612)


class CubeTests(unittest.TestCase):
    def test_simple_box(self):
        doc = simple_doc()
        info = parse_geometry(doc)
        bone = info['by_name']['root']
        faces = cube_faces(bone['cubes'][0], bone, 16, 16)
        self.assertEqual(len(faces), 6)
        self.assertEqual({f['face'] for f in faces},
                         {'east','west','down','up','north','south'})
        for face in faces:
            self.assertEqual(len(face['local']), 4)
            self.assertEqual(len(face['uvs']), 4)
            # Every corner is on the unit cube in TaCZ's Y-up local space.
            for p in face['local']:
                self.assertAlmostEqual(abs(p[0]) in (0, 1), True)
                self.assertIn(round(p[1], 6), (-1, 0))
                self.assertIn(round(p[2], 6), (0, 1))

    def test_bake_matches_local(self):
        doc = simple_doc()
        info = parse_geometry(doc)
        bone = info['by_name']['root']
        mesh = {'normalized_uvs': True, 'positions': [], 'normals': [],
                'uvs': [], 'polys': []}
        # Build through the converter so the encoded native positions are used.
        new_doc, stats = convert_geometry(info, only_bones=['root'])
        out = parse_geometry(new_doc)
        baked = bake_mesh(out['by_name']['root']['poly_mesh'], bone['pivot'], 16, 16)
        self.assertEqual(len(baked), 24)
        for v in baked:
            self.assertLess(max(abs(x) for x in v['pos']), 0.07)

    def test_per_face_uv_swap(self):
        doc = simple_doc()
        cube = doc['minecraft:geometry'][0]['bones'][0]['cubes'][0]
        cube['uv'] = {
            'east': {'uv': [0, 0], 'uv_size': [2, 2]},
            'west': {'uv': [8, 0], 'uv_size': [2, 2]},
            'up': {'uv': [0, 4], 'uv_size': [2, 2]},
            'down': {'uv': [8, 8], 'uv_size': [2, 2]},
            'north': {'uv': [4, 0], 'uv_size': [2, 2]},
            'south': {'uv': [4, 4], 'uv_size': [2, 2]},
        }
        info = parse_geometry(doc)
        faces = {f['face']: f for f in cube_faces(cube, info['by_name']['root'], 16, 16)}
        # TaCZ's FaceUVsItem.getFace returns west for the east polygon.
        # Polygon corner 0 is the u2/v1 corner of the selected rectangle.
        self.assertAlmostEqual(faces['east']['uvs'][0][0], 10/16)
        self.assertAlmostEqual(faces['west']['uvs'][0][0], 2/16)
        self.assertAlmostEqual(faces['up']['uvs'][0][1], 8/16)
        self.assertAlmostEqual(faces['down']['uvs'][0][1], 4/16)

    def test_mirror_flips_x(self):
        doc = simple_doc()
        cube = doc['minecraft:geometry'][0]['bones'][0]['cubes'][0]
        cube['mirror'] = True
        info = parse_geometry(doc)
        faces = cube_faces(cube, info['by_name']['root'], 16, 16)
        xs = [p[0] for f in faces for p in f['local']]
        self.assertAlmostEqual(min(xs), 0.0)
        self.assertAlmostEqual(max(xs), 1.0)
        east = next(f for f in faces if f['face'] == 'east')
        # Mirror swaps x and xEnd, so the east polygon starts at x=0 and its
        # declared normal points to -X.
        self.assertAlmostEqual(east['local'][0][0], 0.0)
        self.assertAlmostEqual(east['normal'][0], -1.0)

    def test_rotation_preserves_length(self):
        doc = simple_doc()
        cube = doc['minecraft:geometry'][0]['bones'][0]['cubes'][0]
        cube['rotation'] = [30, 40, 50]
        cube['pivot'] = [0.5, 0.5, 0.5]
        info = parse_geometry(doc)
        faces = cube_faces(cube, info['by_name']['root'], 16, 16)
        for f in faces:
            for i in range(4):
                a = f['local'][i]; b = f['local'][(i+1) % 4]
                self.assertGreater(math.dist(a, b), 0.5)


class PolygonTests(unittest.TestCase):
    def test_ngon_area(self):
        pts = [[0,0,0], [2,0,0], [3,1,0], [1,2,0], [-1,1,0]]
        tris = triangulate(pts)
        self.assertEqual(len(tris), 3)
        area = 0.0
        for tri in tris:
            a,b,c = [pts[i] for i in tri]
            area += abs((b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]))/2
        # Shoelace area of the polygon.
        poly = 0.0
        for a,b in zip(pts, pts[1:]+pts[:1]):
            poly += a[0]*b[1]-b[0]*a[1]
        self.assertAlmostEqual(area, abs(poly)/2)

    def test_output_rejects_ngon(self):
        mesh = {'normalized_uvs': True,
                'positions': [[0,0,0],[1,0,0],[1,1,0],[0,1,0],[-1,0.5,0]],
                'normals': [[0,0,1]], 'uvs': [[0,0]],
                'polys': [[[0,0,0],[1,0,0],[2,0,0],[3,0,0],[4,0,0]]]}
        with self.assertRaises(ConversionError):
            validate_mesh(mesh, output=True)


class NegativeAndQuirkTests(unittest.TestCase):
    def test_negative_size_keeps_signed_normal_outward(self):
        doc = simple_doc()
        cube = doc['minecraft:geometry'][0]['bones'][0]['cubes'][0]
        cube['size'] = [-1, 1, 1]
        cube['origin'] = [0, 0, 0]
        cube['pivot'] = [0, 0, 0]
        cube['rotation'] = [0, 0, 0]
        info = parse_geometry(doc)
        new_doc, stats = convert_geometry(info, strategy='all')
        out = parse_geometry(new_doc)
        mesh = out['by_name']['root']['poly_mesh']
        baked = bake_mesh(mesh, [0, 0, 0], 16, 16)
        ref = cube_faces(cube, info['by_name']['root'], 16, 16)
        self.assertTrue(ref)
        for face, verts in zip(ref, baked[::4]):
            dot = sum(face['normal'][i]*verts['normal'][i] for i in range(3))
            self.assertGreater(dot, 0.999)

    def test_uv_rotation_is_ignored_like_tacz(self):
        doc = simple_doc()
        cube = doc['minecraft:geometry'][0]['bones'][0]['cubes'][0]
        cube['uv'] = {'east': {'uv': [0, 0], 'uv_size': [2, 2], 'uv_rotation': 90}}
        info = parse_geometry(doc)
        faces = cube_faces(cube, info['by_name']['root'], 16, 16)
        # TaCZ's FaceUVsItem.getFace swaps east -> west.
        self.assertEqual([f['face'] for f in faces], ['west'])


class ExistingMeshTests(unittest.TestCase):
    def test_ngon_is_triangulated_and_merged(self):
        doc = simple_doc()
        bone = doc['minecraft:geometry'][0]['bones'][0]
        bone['poly_mesh'] = {
            'normalized_uvs': True,
            'positions': [[0,0,0],[1,0,0],[1.5,0.5,0],[0.5,1,0],[-0.5,0.5,0]],
            'normals': [[0,0,1]],
            'uvs': [[0.1,0.1],[0.2,0.1],[0.3,0.2],[0.2,0.3],[0.1,0.2]],
            'polys': [[[0,0,0],[1,0,1],[2,0,2],[3,0,3],[4,0,4]]],
        }
        info = parse_geometry(doc)
        new_doc, stats = convert_geometry(info, strategy='all', only_bones=['root'])
        out = parse_geometry(new_doc)
        mesh = out['by_name']['root']['poly_mesh']
        self.assertTrue(all(len(p) in (3,4) for p in mesh['polys']))
        self.assertEqual(len(mesh['polys']), 3 + 6)  # 3 ears + 6 cube quads
        self.assertEqual(stats['converted_bones'], ['root'])


class ProtectionTests(unittest.TestCase):
    def test_hand_boundaries(self):
        bones = [{'name': n} for n in
                 ['righthand_pos','lefthand_pos','thirdperson_hand',
                  'gun_and_hand','416d','handguard','armature','rear_steel']]
        bones.append({'name': 'rightHand', 'cubes': [{'dummy': 1}]})
        bones.append({'name': 'gun_and_hand', 'cubes': []})
        p = protected_bones(bones)
        self.assertIn('righthand_pos', p)
        self.assertIn('lefthand_pos', p)
        self.assertIn('rightHand', p)  # body bone with hand cubes
        self.assertNotIn('gun_and_hand', p)
        self.assertNotIn('416d', p)
        self.assertNotIn('handguard', p)
        self.assertNotIn('armature', p)

    def test_conversion_keeps_hand_cube(self):
        doc = simple_doc()
        info = parse_geometry(doc)
        new_doc, stats = convert_geometry(info, strategy='all')
        out = parse_geometry(new_doc)
        hand = out['by_name']['righthand_pos']
        self.assertTrue(hand.get('cubes'))
        self.assertIsNone(hand.get('poly_mesh'))
        self.assertTrue(out['by_name']['root'].get('poly_mesh'))
        self.assertEqual(stats['converted_bones'], ['root'])


if __name__ == '__main__':
    unittest.main(verbosity=2)

class PerformancePathTests(unittest.TestCase):
    def test_estimate_matches_conversion_for_signed_and_per_face_cubes(self):
        from tomesh.model import estimate_geometry
        doc = simple_doc()
        cube = doc['minecraft:geometry'][0]['bones'][0]['cubes'][0]
        cube['size'] = [-1, -2, -3]
        cube['uv'] = {'east': {'uv': [0, 0], 'uv_size': [2, 2]},
                      'west': {'uv': [2, 0], 'uv_size': [2, 2]},
                      'up': {'uv': [4, 0], 'uv_size': [2, 2]},
                      'down': {'uv': [6, 0], 'uv_size': [2, 2]},
                      'north': {'uv': [8, 0], 'uv_size': [2, 2]},
                      'south': {'uv': [10, 0], 'uv_size': [2, 2]}}
        info = parse_geometry(doc)
        estimate = estimate_geometry(info, strategy='all')
        _, converted = convert_geometry(info, strategy='all')
        self.assertEqual(estimate['converted'], converted['converted'])
        self.assertEqual(estimate['faces'], converted['faces'])
        self.assertEqual(estimate['mesh_vertices'], converted['mesh_vertices'])


    def test_no_reverse_winding_is_explicitly_supported(self):
        from tomesh.verify import compare_bone
        info = parse_geometry(simple_doc())
        output, stats = convert_geometry(info, strategy='all', reverse_winding=False)
        bone_name = stats['converted_bones'][0]
        source_bone = info['by_name'][bone_name]
        output_bone = next(b for b in output['minecraft:geometry'][0]['bones']
                           if b['name'] == bone_name)
        result = compare_bone(info, source_bone, output_bone['poly_mesh'],
                              normal_sign=-1)
        self.assertTrue(result['ok'])
        self.assertLess(result['min_normal_signed_dot'], -0.999)

    def test_estimate_matches_existing_ngon_triangulation(self):
        from tomesh.model import estimate_geometry
        doc = simple_doc()
        bone = doc['minecraft:geometry'][0]['bones'][0]
        bone['poly_mesh'] = {
            'normalized_uvs': True,
            'positions': [[0,0,0], [1,0,0], [1.5,0.5,0], [0.5,1,0], [-0.5,0.5,0]],
            'normals': [[0,0,1]],
            'uvs': [[0,0], [0.2,0], [0.3,0.2], [0.2,0.3], [0,0.2]],
            'polys': [[[0,0,0], [1,0,1], [2,0,2], [3,0,3], [4,0,4]]],
        }
        info = parse_geometry(doc)
        estimate = estimate_geometry(info, strategy='all', only_bones=['root'])
        _, actual = convert_geometry(info, strategy='all', only_bones=['root'])
        self.assertEqual(estimate['faces'], actual['faces'])
        self.assertEqual(estimate['mesh_vertices'], actual['mesh_vertices'])
        self.assertEqual(estimate['faces'], 9)  # 3 ear triangles + 6 cube quads
        self.assertEqual(estimate['mesh_vertices'], 36)

    def test_estimate_respects_skip_bones(self):
        from tomesh.model import estimate_geometry
        info = parse_geometry(simple_doc())
        estimate = estimate_geometry(info, strategy='all', skip_bones=['root', 'righthand_pos'])
        self.assertEqual(estimate['converted'], 0)
