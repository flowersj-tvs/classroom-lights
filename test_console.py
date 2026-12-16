"""Exercise the console against a disposable show without opening a serial port."""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name in ('lights.py', 'console.html'):
            src = Path(__file__).with_name(name)
            if src.exists():
                shutil.copy(src, root)
        spec = importlib.util.spec_from_file_location('isolated', root / 'lights.py')
        assert spec is not None and spec.loader is not None
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.app = self.mod.App(self.mod.DmxPort(None, True))
        self.post = self.app.handle

    def test_console(self):
        for label in ('Run Show', 'colorDot', 'data-light', 'post("go",', 'removeCue'):
            self.assertIn(label, self.mod.PAGE, msg='Missing '+label)
        self.assertNotIn('The Attic', self.mod.PAGE)

    def test_picker(self):
        self.post('/api/light', {'light': 1, 'key': 'dim', 'value': 137})
        s = self.post('/api/color', {'light': 1, 'rgb': [148, 0, 255]})
        self.assertEqual(s['lights'][1], dict(dim=137, r=148, g=0, b=255, w=0))
        self.assertEqual(s['lights'][0]['r'], 0)

    def test_undo(self):
        c = self.post('/api/cue/add', {'label': 'One'})['added']
        self.post('/api/cue/delete', {'id': c})
        s = self.post('/api/cue/undo', {})
        self.assertEqual(s['show']['next'], c)
        self.assertEqual(self.mod.App(self.mod.DmxPort(None, True)).cues[0]['id'], c)
        self.post('/api/show/new', {'name': 'Other'})
        self.assertFalse(self.app.state()['can_undo'])
        with self.assertRaises(ValueError):
            self.post('/api/cue/undo', {})

    def test_sound_only(self):
        c = self.post('/api/cue/add', {'from': 'none'})['added']
        self.post('/api/blackout', {'on': True})
        self.assertTrue(self.post('/api/go', {'id': c})['blackout'])


if __name__ == '__main__':
    unittest.main()
