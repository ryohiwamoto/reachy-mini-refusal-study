"""Safe research entry point. Robot execution is deliberately not implemented."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
PARAMETERS = ['x', 'y', 'z', 'Roll', 'Pitch', 'Yaw', 'body_yaw', 'right_antenna', 'left_antenna']
SCRIPTS = ('S1', 'S2', 'S3')


def read_json(path):
    return Path(path).read_text(encoding='utf-8')


def data_sha256(path):
    data = json.loads(read_json(path))
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def validate_design(root=ROOT):
    root = Path(root)
    config = json.loads(read_json(root / 'config/study_config.json'))
    motions = json.loads(read_json(root / 'data/motions.json'))
    stimuli = json.loads(read_json(root / 'data/stimuli.json'))
    if len(motions) != 952 or len(stimuli) != 1008:
        raise ValueError('Expected 952 motions and 1008 stimuli')
    ids = {m['motion_id'] for m in motions}
    vectors = {tuple(m['scales'][p] for p in PARAMETERS) for m in motions}
    if len(ids) != 952 or len(vectors) != 952:
        raise ValueError('Duplicate motion IDs or multiplier vectors')
    for m in motions:
        if set(m['scales']) != set(PARAMETERS):
            raise ValueError('Incorrect parameter fields')
        if any(m['scales'][p] not in config['levels'][p] for p in PARAMETERS):
            raise ValueError('Multiplier outside the allowed levels')
        expected = list(SCRIPTS) if m['motion_id'].startswith('C') else [m['motion_id'][:2]]
        if m['scripts'] != expected or any(s not in SCRIPTS for s in m['scripts']):
            raise ValueError('Unexpected script assignment')
    common = [m for m in motions if len(m['scripts']) == 3]
    if {m['motion_id'] for m in common} != {f'C{i:02}' for i in range(1, 29)}:
        raise ValueError('Common-motion identifiers differ')
    for script in SCRIPTS:
        local = [m for m in motions if m['scripts'] == [script]]
        if {m['motion_id'] for m in local} != {f'{script}U{i:03}' for i in range(1, 309)}:
            raise ValueError('Unique-motion identifiers differ')
        for rows in (common, local, common + local):
            for p in PARAMETERS:
                counts = Counter(m['scales'][p] for m in rows)
                if any(counts[level] != len(rows) // len(config['levels'][p]) for level in config['levels'][p]):
                    raise ValueError('Marginal distribution is not exactly balanced')
    expected = {(s, m['motion_id']) for m in motions for s in m['scripts']}
    if {(s['script_id'], s['motion_id']) for s in stimuli} != expected:
        raise ValueError('Stimulus-to-motion assignment differs')
    if len({s['stimulus_id'] for s in stimuli}) != 1008 or len({s['file'] for s in stimuli}) != 1008:
        raise ValueError('Duplicate stimulus ID or filename')
    for name in ('motions.json', 'stimuli.json'):
        actual = data_sha256(root / 'data' / name)
        if actual != config['data_sha256'][name]:
            raise ValueError(f'Frozen data hash differs: {name}')
    contract = json.loads(read_json(root / 'config/recording_contract.json'))
    if contract['actual_data_collected'] or len(contract['layers']) != 4:
        raise ValueError('Recording specification status differs')
    return {'valid': True, 'motions': 952, 'stimuli': 1008, 'common': 28,
            'unique_per_script': 308, 'videos_per_script': 336,
            'physical_verification': 'pending', 'actual_recording': 'not_implemented'}


def export_csv(motions, stimuli, output):
    with (output / 'motions.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['motion_id', 'scripts', *PARAMETERS, 'status', 'split'])
        writer.writeheader()
        for m in motions:
            writer.writerow(dict(motion_id=m['motion_id'], scripts=';'.join(m['scripts']),
                                 **m['scales'], status=m['status'], split=m['split']))
    with (output / 'stimuli.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['stimulus_id', 'script_id', 'motion_id', 'file', 'status', 'split'])
        writer.writeheader()
        writer.writerows(stimuli)


def regenerate(output):
    output = Path(output).resolve()
    if output.exists():
        raise ValueError('Output already exists; refusing to overwrite')
    sys.path.insert(0, str(ROOT / 'src'))
    from balanced_motion_plan_b import generate
    motions, stimuli, audit = generate()
    output.mkdir(parents=True, exist_ok=False)
    for name, value in [('motions.json', motions), ('stimuli.json', stimuli), ('balance_audit.json', audit)]:
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    export_csv(motions, stimuli, output)
    return {'generated': True, 'output': str(output), 'motions': len(motions), 'stimuli': len(stimuli),
            'original_data_changed': False, 'robot_connected': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command')
    sub.add_parser('status')
    sub.add_parser('validate')
    sub.add_parser('run', help='Not implemented. Does not connect to a robot.')
    regenerate_parser = sub.add_parser('regenerate')
    regenerate_parser.add_argument('--output-dir', required=True)
    survey_parser = sub.add_parser('survey', help='Offline allocation and draft survey; never robot control.')
    survey_sub = survey_parser.add_subparsers(dest='survey_command', required=True)
    survey_sub.add_parser('build', help='Validate the existing draft and build its static preview assets.')
    survey_sub.add_parser('validate', help='Verify the dynamic draft video catalog without collecting responses.')
    package_parser = survey_sub.add_parser('package', help='Build a survey-only desktop ZIP without videos.')
    package_parser.add_argument('--output', required=True, type=Path)
    serve_parser = survey_sub.add_parser('serve', help='Run a local draft server; not approved for collection.')
    serve_parser.add_argument('--host', default='127.0.0.1')
    serve_parser.add_argument('--port', type=int, default=8765)
    serve_parser.add_argument('--media-dir', type=Path)
    desktop_parser = survey_sub.add_parser('desktop', help='Choose desktop videos and open the local draft admin.')
    desktop_parser.add_argument('--media-dir', type=Path)
    desktop_parser.add_argument('--choose-folder', action='store_true')
    desktop_parser.add_argument('--no-browser', action='store_true')
    desktop_parser.add_argument('--port', type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == 'survey':
            if args.survey_command == 'package':
                from src.survey_bundle import build_bundle
                print(json.dumps(build_bundle(ROOT, args.output), ensure_ascii=False, indent=2))
                return 0
            if args.survey_command == 'desktop':
                from src.survey_desktop import launch
                return launch(ROOT, media_dir=args.media_dir, choose_folder=args.choose_folder,
                              open_browser=not args.no_browser, port=args.port)
            if args.survey_command == 'validate':
                from src.survey_assets import catalog
                result = {'valid': True, 'motions': len(catalog(ROOT)), 'assignment_mode': 'dynamic',
                          'fixed_session_limit': None, 'collection_ready': False}
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
            from src.survey_assets import build
            result = build(ROOT)
            if args.survey_command == 'build':
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
            from src.survey_server import make_server
            server = make_server(ROOT, host=args.host, port=args.port, media_dir=args.media_dir)
            host, port = server.server_address[:2]
            print('DRAFT ONLY: not approved for research collection.', flush=True)
            print(f'Local admin: http://{host}:{port}/#/admin/{server.admin_token}', flush=True)
            print('Tokens and draft responses stay in ignored local/survey/. Ctrl+C stops the server.', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            return 0
        if args.command == 'run':
            print('Robot execution and telemetry recording are NOT IMPLEMENTED. No connection or motion was attempted.', file=sys.stderr)
            return 2
        if args.command == 'regenerate':
            result = regenerate(args.output_dir)
        else:
            result = validate_design()
            if args.command != 'validate':
                result.update(status='PREPARATION_ONLY', robot_connected=False, models_trained=False)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, OSError) as error:
        print(f'Validation/preparation failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
