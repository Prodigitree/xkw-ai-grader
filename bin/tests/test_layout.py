"""Layout regression tests; GUI test is skipped without a display."""
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import preferences


class LayoutTests(unittest.TestCase):
    def test_geometry_validation_and_independent_heights(self):
        self.assertTrue(app.App._valid_window_geometry('430x400+10+10'))
        self.assertTrue(app.App._valid_window_geometry('400x260'))
        self.assertFalse(app.App._valid_window_geometry('400x100'))
        self.assertFalse(app.App._valid_window_geometry('not-a-size'))
        self.assertEqual(app.App._valid_section_height(20, 275), 55)
        self.assertEqual(app.App._valid_section_height('350', 275), 350)
        self.assertEqual(app.App._valid_section_height('wrong', 275), 275)

    @unittest.skipUnless(os.name == 'nt' or os.getenv('DISPLAY'), 'Requires a graphical display')
    def test_small_window_scroll_compact_mode_and_saved_layout(self):
        with tempfile.TemporaryDirectory() as td:
            project = Path(td)
            mappings = [
                (preferences, 'ROOT', project),
                (preferences, 'DATA', project / 'data'),
                (preferences, 'CONFIG', project / 'config'),
                (preferences, 'BACKUPS', project / 'backups'),
                (preferences, 'SETTINGS', project / 'config' / 'settings.json'),
                (app, 'ROOT', project),
                (app, 'DATA_DIR', project / 'data'),
                (app, 'BACKUPS', project / 'backups'),
            ]
            from api_profiles import ProfileStore
            fake_vault={}
            def fake_store(**kwargs):
                return ProfileStore(path=project / 'config' / 'api_profiles.json',
                  credential_get=lambda k:fake_vault.get(k,''),
                  credential_set=lambda k,v:fake_vault.__setitem__(k,v),
                  credential_delete=lambda k:fake_vault.pop(k,None))
            patches = [patch.object(obj, field, value) for obj, field, value in mappings]
            patches.append(patch.object(app, 'ProfileStore', fake_store))
            for p in patches:
                p.start()
            root = None
            try:
                root = tk.Tk()
                ui = app.App(root)
                root.geometry('430x400+10+10')
                root.update()
                self.assertEqual(root.winfo_height(), 400)
                self.assertLess(ui.grade_canvas.yview()[1], 1.0,
                                'Entire workbench must scroll when the outer window is small')
                ui.grade_canvas.yview_moveto(1.0)
                root.update()
                self.assertAlmostEqual(ui.grade_canvas.yview()[1], 1.0)
                ui.workbench_visible['header'] = False
                ui.workbench_visible['progress'] = False
                ui.section_heights['ocr'] = 220
                ui.section_heights['reason'] = 300
                ui._apply_workbench_layout()
                root.update()
                self.assertFalse(ui.grade_frames['header'].winfo_manager())
                self.assertEqual(ui.section_heights['ocr'], 220)
                self.assertEqual(ui.section_heights['reason'], 300)
                root.update()
                self.assertTrue(ui.reason_frame.winfo_ismapped())
                self.assertTrue(ui.ocr_frame.winfo_ismapped())
                self.assertEqual(len(ui.detail_panes.panes()),2)
                ui.tabs.select(ui.settings_tab)
                root.update()
                self.assertLess(ui.settings_canvas.yview()[1], 1.0,
                                'Settings must also be scrollable in a compact window')
                ui.close()
                root = None
                cfg = preferences.load_config()
                self.assertFalse(cfg['workbench_visible']['header'])
                self.assertEqual(cfg['ocr_height'], 220)
                self.assertEqual(cfg['reason_height'], 300)
                self.assertTrue(cfg['window_geometry'].startswith('430x400'))
            finally:
                if root is not None:
                    root.destroy()
                for p in reversed(patches):
                    p.stop()
