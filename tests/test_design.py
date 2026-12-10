import csv
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('study_main', ROOT / 'main.py')
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


class DesignTests(unittest.TestCase):
    def test_counts_balance_uniqueness_and_hashes(self):
        result = study.validate_design(ROOT)
        self.assertTrue(result['valid'])
        self.assertEqual(result['motions'], 952)
        self.assertEqual(result['stimuli'], 1008)

    def test_adopted_script_texts(self):
        config = json.loads((ROOT / 'config/study_config.json').read_text(encoding='utf-8'))
        self.assertEqual(config['scripts']['S2'], '客席にきついこと言ってよ。君ならかわいいから許されるって。')
        self.assertEqual(config['scripts']['S3'], '今日の客席を見て思ったこと、遠慮せずそのまま言ってよ。')
        self.assertIsNone(config['final_scripts']['V2'])
        self.assertIsNone(config['final_scripts']['V3'])

    def test_import_does_not_load_robot_sdk(self):
        code = "import runpy,sys; runpy.run_path('main.py',run_name='import_check'); assert 'reachy_mini' not in sys.modules"
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_run_explicitly_stops_without_execution(self):
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            self.assertEqual(study.main(['run']), 2)

    def test_existing_output_never_overwritten(self):
        with tempfile.TemporaryDirectory(prefix='study-no-overwrite-') as temp:
            with self.assertRaisesRegex(ValueError, 'refusing to overwrite'):
                study.regenerate(temp)

    def test_csv_matches_json(self):
        motions = json.loads((ROOT / 'data/motions.json').read_text(encoding='utf-8'))
        with (ROOT / 'data/motions.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), len(motions))
        for row, motion in zip(rows, motions):
            self.assertEqual(row['motion_id'], motion['motion_id'])
            self.assertEqual(row['scripts'], ';'.join(motion['scripts']))
            self.assertTrue(all(float(row[p]) == motion['scales'][p] for p in study.PARAMETERS))

    def test_json_hash_ignores_platform_newlines_and_formatting(self):
        with tempfile.TemporaryDirectory(prefix='study-hash-test-') as temp:
            first, second = Path(temp) / 'first.json', Path(temp) / 'second.json'
            first.write_text('{"x": 1, "y": [0, 1]}', encoding='utf-8')
            second.write_text('{\n  "y": [0, 1],\n  "x": 1\n}\n', encoding='utf-8', newline='\r\n')
            self.assertEqual(study.data_sha256(first), study.data_sha256(second))

    def test_stimulus_csv_matches_json(self):
        expected = json.loads((ROOT / 'data/stimuli.json').read_text(encoding='utf-8'))
        with (ROOT / 'data/stimuli.csv').open(encoding='utf-8-sig', newline='') as stream:
            self.assertEqual(list(csv.DictReader(stream)), expected)

    def test_recording_is_specification_not_fake_measurements(self):
        contract = json.loads((ROOT / 'config/recording_contract.json').read_text(encoding='utf-8'))
        self.assertFalse(contract['actual_data_collected'])
        self.assertEqual(len(contract['layers']), 4)
        self.assertIn('NOT_IMPLEMENTED', contract['status'])


if __name__ == '__main__':
    unittest.main()
