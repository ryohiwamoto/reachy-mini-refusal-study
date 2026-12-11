"""Desktop startup with synthetic files and mocked dialogs/browser only."""

import csv
import errno
import http.client
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from src import survey_desktop as desktop


ROOT = Path(__file__).resolve().parents[1]


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project with spaces'
        self.root.mkdir()
        for name in ('config', 'data', 'survey_site'):
            shutil.copytree(ROOT / name, self.root / name)
        self.media = Path(self.temp.name) / 'videos'
        self.media.mkdir()

    def browser_then_stop(self, url, **kwargs):
        address = urlsplit(url)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=5)
        try:
            connection.request('GET', '/api/context')
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.context = json.loads(response.read())
        finally:
            connection.close()
        self.assertTrue(address.fragment.startswith('/admin/'))
        raise KeyboardInterrupt

    def launch(self, **kwargs):
        with redirect_stdout(io.StringIO()), patch.object(
                desktop.webbrowser, 'open', side_effect=self.browser_then_stop):
            return desktop.launch(self.root, port=0, **kwargs)

    def test_picker_cancel_starts_nothing(self):
        with patch.object(desktop, 'choose_video_folder', return_value=None), patch.object(
                desktop, 'make_server') as server, redirect_stdout(io.StringIO()):
            self.assertEqual(desktop.launch(self.root), 0)
            server.assert_not_called()
        self.assertFalse((self.root / 'local').exists())

    def test_explicit_folder_registers_nested_ids_and_saves_private_mapping(self):
        nested = self.media / 'c01' / 'run_01'
        nested.mkdir(parents=True)
        (nested / 'camera.mp4').write_bytes(b'synthetic-not-a-recording')
        (self.media / 'S1U001.mp4').write_bytes(b'synthetic-not-a-recording')
        self.assertEqual(self.launch(media_dir=self.media), 0)
        self.assertEqual(self.context['mediaRegistered'], 2)
        state = self.root / 'local/survey'
        settings = json.loads((state / 'desktop_settings.json').read_text(encoding='utf-8'))
        self.assertEqual(settings['media_dir'], str(self.media.resolve()))
        self.assertGreater(settings['port'], 0)
        with (state / 'video_mapping.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = {row['motion_id']: row for row in csv.DictReader(stream)}
        self.assertEqual(len(rows), 336)
        self.assertEqual(rows['C01']['status'], 'registered')
        self.assertEqual(rows['C02']['status'], 'missing_or_ambiguous')
        self.assertEqual(Path(rows['C01']['source_path']), nested / 'camera.mp4')
        diagnostics = json.loads((state / 'video_diagnostics.json').read_text(encoding='utf-8'))
        self.assertEqual(len(diagnostics['missing_ids']), 334)
        self.assertNotIn('admin_token', settings)

    def test_remembers_folder_without_picker_and_can_choose_again(self):
        self.launch(media_dir=self.media)
        with patch.object(desktop, 'choose_video_folder') as picker:
            self.assertEqual(self.launch(), 0)
            picker.assert_not_called()
        with patch.object(desktop, 'choose_video_folder', return_value=self.media) as picker:
            self.assertEqual(self.launch(choose_folder=True), 0)
            picker.assert_called_once()

    def test_missing_explicit_folder_does_not_open_picker(self):
        with patch.object(desktop, 'choose_video_folder') as picker:
            with self.assertRaisesRegex(ValueError, 'does not exist'):
                desktop.launch(self.root, media_dir=self.media / 'missing')
            picker.assert_not_called()

    def test_folder_helper_utf8_and_cancel_contract(self):
        result = Mock(returncode=0, stdout=str(self.media), stderr='')
        with patch.object(desktop.sys, 'platform', 'win32'), patch.object(
                desktop.subprocess, 'run', return_value=result) as run:
            self.assertEqual(desktop.choose_video_folder(self.root), self.media)
            command = run.call_args.args[0]
            self.assertIn('-STA', command)
            self.assertEqual(command[command.index('-File') + 1], str(self.root / 'scripts/choose_video_folder.ps1'))
            self.assertEqual(run.call_args.kwargs['encoding'], 'utf-8-sig')
            result.returncode = 2
            self.assertIsNone(desktop.choose_video_folder(self.root))
            result.returncode = 1
            with self.assertRaisesRegex(ValueError, 'selection failed'):
                desktop.choose_video_folder(self.root)

    def test_busy_port_falls_back_but_other_errors_propagate(self):
        expected = Mock()
        with patch.object(desktop, 'make_server', side_effect=[OSError(errno.EADDRINUSE, 'busy'), expected]) as make:
            with redirect_stdout(io.StringIO()):
                self.assertIs(desktop.bind_server(self.root, self.media, 8765), expected)
            self.assertEqual(make.call_args.kwargs['port'], 0)
        with patch.object(desktop, 'make_server', side_effect=PermissionError('denied')) as make:
            with self.assertRaises(PermissionError):
                desktop.bind_server(self.root, self.media, 8765)
            self.assertEqual(make.call_count, 1)

    def test_no_browser_flag_does_not_open_browser(self):
        with patch.object(desktop.threading.Thread, 'join', side_effect=[KeyboardInterrupt, None]), patch.object(
                desktop.webbrowser, 'open') as browser, redirect_stdout(io.StringIO()):
            self.assertEqual(desktop.launch(self.root, media_dir=self.media, port=0, open_browser=False), 0)
            browser.assert_not_called()


if __name__ == '__main__':
    unittest.main()
