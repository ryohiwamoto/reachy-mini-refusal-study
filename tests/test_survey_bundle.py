"""Survey-only ZIP isolation and local HTTP smoke checks with synthetic bytes."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

from src.survey_bundle import BUNDLE_NAME, build_bundle


ROOT = Path(__file__).resolve().parents[1]


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.output = self.base / 'survey.zip'

    def test_whitelist_and_hashes_exclude_private_and_research_data(self):
        result = build_bundle(ROOT, self.output)
        self.assertFalse(result['videos_included'])
        with zipfile.ZipFile(self.output) as archive:
            files = {name.removeprefix(BUNDLE_NAME + '/'): archive.read(name) for name in archive.namelist()}
        manifest = json.loads(files['bundle_manifest.json'])
        for name, digest in manifest['files'].items():
            self.assertEqual(hashlib.sha256(files[name]).hexdigest(), digest)
        self.assertEqual(set(files), set(manifest['files']) | {'bundle_manifest.json'})
        self.assertFalse(any(name.startswith(('local/', 'runs/', 'videos/')) for name in files))
        self.assertFalse(any(name.endswith(('.mp4', '.webm', '.sqlite3', '.pdf')) for name in files))
        motions = json.loads(files['data/motions.json'])
        self.assertEqual(len(motions), 336)
        self.assertTrue(all(set(row) == {'motion_id', 'scripts'} for row in motions))
        self.assertEqual(set(json.loads(files['config/study_config.json'])), {'scripts', 'reply'})
        self.assertNotIn('regenerate', files['main.py'].decode())

    def test_deterministic_and_existing_output_not_overwritten(self):
        first = build_bundle(ROOT, self.output)
        second = build_bundle(ROOT, self.base / 'other.zip')
        self.assertEqual(first['sha256'], second['sha256'])
        with self.assertRaisesRegex(ValueError, 'already exists'):
            build_bundle(ROOT, self.output)
        self.assertEqual(hashlib.sha256(self.output.read_bytes()).hexdigest(), first['sha256'])

    def test_extracted_package_runs_without_repository_or_external_libraries(self):
        build_bundle(ROOT, self.output)
        with zipfile.ZipFile(self.output) as archive:
            archive.extractall(self.base)
        root = self.base / BUNDLE_NAME
        media = self.base / 'existing desktop videos'
        media.mkdir()
        for row in json.loads((root / 'data/motions.json').read_text(encoding='utf-8')):
            (media / (row['motion_id'] + '.mp4')).write_bytes(b'SYNTHETIC TEST BYTES ONLY')
        env = dict(os.environ)
        env.pop('PYTHONPATH', None)
        command = [sys.executable, '-S', '-X', 'utf8', str(root / 'main.py'), 'survey', 'desktop',
                   '--media-dir', str(media), '--no-browser', '--port', '0']
        process = subprocess.Popen(command, cwd=self.base, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding='utf-8')
        lines = queue.Queue()
        thread = threading.Thread(target=lambda: [lines.put(line) for line in process.stdout], daemon=True)
        thread.start()
        try:
            port = token = None
            for _ in range(12):
                line = lines.get(timeout=15)
                match = re.search(r'http://127\.0\.0\.1:(\d+)/#/admin/(\S+)', line)
                if match:
                    port, token = int(match[1]), match[2]
                    break
            self.assertIsNotNone(port)
            def request(path, token=None, body=None):
                connection = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                try:
                    headers = {'Authorization': 'Bearer ' + token} if token else {}
                    if body is not None:
                        headers['Content-Type'] = 'application/json'
                    connection.request('POST' if body is not None else 'GET', path,
                                       json.dumps(body) if body is not None else None, headers)
                    response = connection.getresponse()
                    return response.status, response.read()
                finally:
                    connection.close()
            # The URL is printed just before the server thread starts.
            for attempt in range(50):
                try:
                    status, body = request('/api/context')
                    break
                except ConnectionRefusedError:
                    if attempt == 49:
                        raise
                    time.sleep(.1)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['mediaRegistered'], 336)
            status, body = request('/api/admin', token)
            self.assertEqual(status, 200)
            participant = json.loads(body)['participants'][0]['token']
            status, body = request('/api/session/start', participant, {})
            self.assertEqual(status, 200)
            trials = json.loads(body)['trials']
            self.assertEqual(len(trials), 6)
            self.assertEqual(request(trials[0]['media_a_url'])[0], 200)
            self.assertTrue((root / 'local/survey/dynamic.sqlite3').exists())
        finally:
            process.terminate()
            process.wait(timeout=10)
            thread.join(timeout=5)
            process.stdout.close()
            process.stderr.close()


if __name__ == '__main__':
    unittest.main()
