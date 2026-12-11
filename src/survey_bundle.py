"""Build a whitelisted survey-only ZIP; never include local videos or responses."""

import hashlib
import json
from pathlib import Path
import zipfile

from src.survey_assets import catalog


BUNDLE_NAME = 'reachy-survey-desktop'
SOURCE_FILES = (
    'Start-Survey.cmd', 'scripts/choose_video_folder.ps1',
    'src/survey_desktop.py', 'src/survey_server.py', 'src/survey_assets.py',
    'src/dynamic_allocation.py', 'src/choice_encoding.py',
    'survey_site/index.html', 'survey_site/app.js', 'survey_site/allocator.js',
    'survey_site/styles.css', 'survey_site/vendor/lucide.min.js',
    'survey_site/vendor/LICENSE.lucide',
)


def build_bundle(root, output):
    root, output = Path(root).resolve(), Path(output).resolve()
    videos = catalog(root)
    config = json.loads((root / 'config/study_config.json').read_text(encoding='utf-8'))
    survey = json.loads((root / 'config/survey_config.json').read_text(encoding='utf-8'))
    files = {name: (root / name).read_bytes() for name in SOURCE_FILES}
    files['main.py'] = (root / 'scripts/survey_only_main.py').read_bytes()
    files['README.txt'] = (root / 'docs/SURVEY_ONLY_README.txt').read_bytes()
    files['src/__init__.py'] = b''
    files['.gitignore'] = b'local/\n__pycache__/\n*.pyc\n*.mp4\n*.webm\n'
    metadata = {
        'config/study_config.json': {'scripts': {'S1': config['scripts']['S1']}, 'reply': config['reply']},
        'config/survey_config.json': {key: survey[key] for key in (
            'questions', 'labels', 'option_order', 'binary_mapping')},
        'data/motions.json': [dict(motion_id=row['motion_id'], scripts=['S1']) for row in videos],
        'data/stimuli.json': [dict(**row, script_id='S1') for row in videos],
    }
    for name, value in metadata.items():
        files[name] = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    manifest = dict(bundle=BUNDLE_NAME, videos_included=False, responses_included=False,
                    robot_control_included=False, training_data_included=False,
                    expected_video_ids=336, draft=True,
                    files={name: hashlib.sha256(content).hexdigest()
                           for name, content in sorted(files.items())})
    files['bundle_manifest.json'] = (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
    if output.exists():
        raise ValueError('ZIP output already exists; choose a new path or explicitly remove the old artifact.')
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            info = zipfile.ZipInfo(f'{BUNDLE_NAME}/{name}', date_time=(2026, 12, 11, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    return dict(output=str(output), files=len(files), expected_videos=336,
                videos_included=False, sha256=hashlib.sha256(output.read_bytes()).hexdigest())
