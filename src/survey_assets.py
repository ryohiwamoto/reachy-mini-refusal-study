"""Build public draft questions and the S1 catalog, never tokens or responses."""
import json
from pathlib import Path

def catalog(root):
    root = Path(root)
    rows = json.loads((root / 'data/stimuli.json').read_text(encoding='utf-8'))
    result = [{'motion_id': row['motion_id'], 'stimulus_id': row['stimulus_id']}
              for row in rows if row['script_id'] == 'S1']
    expected = {f'C{i:02}' for i in range(1, 29)} | {f'S1U{i:03}' for i in range(1, 309)}
    if len(result) != 336 or {r['motion_id'] for r in result} != expected:
        raise ValueError('Expected the 336 distinct S1 videos')
    if len({r['stimulus_id'] for r in result}) != 336:
        raise ValueError('Duplicate S1 stimulus IDs')
    return sorted(result, key=lambda r: r['motion_id'])


def build(root):
    root = Path(root)
    videos = catalog(root)
    config = json.loads((root / 'config/study_config.json').read_text(encoding='utf-8'))
    survey = json.loads((root / 'config/survey_config.json').read_text(encoding='utf-8'))
    target = root / 'survey_site'
    target.mkdir(exist_ok=True)
    assets = {'catalog.json': videos, 'study.json': {
        'status': 'DRAFT_NOT_COLLECTION_READY', 'script': config['scripts']['S1'],
        'reply': config['reply'], 'questions': survey['questions'],
        'labels': survey['labels'], 'option_order': survey['option_order'],
        'binary_mapping': survey['binary_mapping'], 'response_storage': 'browser_preview_or_local_server_draft',
    }}
    for name, value in assets.items():
        (target / name).write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n',
                                   encoding='utf-8', newline='\n')
    return {'assets_built': True, 'site_directory': str(target), 'assignment_mode': 'dynamic',
            'motions': len(videos), 'trials_per_session': 6, 'fixed_session_limit': None,
            'actual_responses': False}
