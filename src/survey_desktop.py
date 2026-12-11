"""Interactive local video startup. Does not import the robot SDK or upload media."""

import csv
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import webbrowser

from src.survey_assets import build
from src.survey_server import make_server


def choose_video_folder(root, initial=None):
    if sys.platform != 'win32':
        raise ValueError('Use --media-dir PATH on non-Windows systems.')
    helper = Path(root) / 'scripts/choose_video_folder.ps1'
    command = ['powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass',
               '-File', str(helper)]
    if initial:
        command.extend(['-InitialDirectory', str(initial)])
    result = subprocess.run(command, capture_output=True, encoding='utf-8-sig', errors='strict',
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode == 2:
        return None
    if result.returncode != 0:
        raise ValueError('Video folder selection failed. Use --media-dir PATH instead. '
                         + result.stderr.strip())
    selected = result.stdout.strip()
    if not selected:
        raise ValueError('Folder selection did not return a path.')
    return Path(selected)


def write_media_report(server):
    rows = []
    for item in server.catalog:
        motion = item['motion_id']
        path = server.media_path(motion)
        rows.append(dict(motion_id=motion, stimulus_id=item['stimulus_id'],
                         status='registered' if path else 'missing_or_ambiguous',
                         source_path=str(path) if path else ''))
    report = server.state_dir / 'video_mapping.csv'
    with report.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    diagnostics = server.state_dir / 'video_diagnostics.json'
    diagnostics.write_text(json.dumps(dict(
        media_directory=str(server.media_dir), registered=sum(r['status'] == 'registered' for r in rows),
        expected=len(rows), missing_ids=[r['motion_id'] for r in rows if r['status'] != 'registered'],
        diagnostics=server.media_diagnostics,
        verification='Path matching only; playback and research eligibility not verified.'),
        ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def bind_server(root, media_dir, port):
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('Port must be between 0 and 65535.')
    try:
        return make_server(root, host='127.0.0.1', port=port, media_dir=media_dir)
    except OSError as error:
        if port == 0 or (error.errno != errno.EADDRINUSE and getattr(error, 'winerror', None) != 10048):
            raise
    print(f'Port {port} is occupied; choosing another local port.', flush=True)
    return make_server(root, host='127.0.0.1', port=0, media_dir=media_dir)


def launch(root, media_dir=None, choose_folder=False, open_browser=True, port=None):
    root = Path(root).resolve()
    settings_path = root / 'local/survey/desktop_settings.json'
    settings = {}
    if settings_path.is_file():
        try:
            settings = json.loads(settings_path.read_text(encoding='utf-8'))
            if not isinstance(settings, dict):
                settings = {}
        except (ValueError, OSError):
            print('Saved desktop settings are unreadable; select the video folder again.', flush=True)
    saved = settings.get('media_dir')
    if media_dir is None and not choose_folder and isinstance(saved, str) and Path(saved).is_dir():
        media_dir = Path(saved)
    if media_dir is None or choose_folder:
        media_dir = choose_video_folder(root, initial=media_dir or saved)
        if media_dir is None:
            print('Cancelled. No server was started.', flush=True)
            return 0
    media_dir = Path(media_dir).expanduser().resolve()
    if not media_dir.is_dir():
        raise ValueError(f'Video directory does not exist: {media_dir}')
    build(root)
    preferred_port = port if port is not None else settings.get('port', 8765)
    server = bind_server(root, media_dir, preferred_port)
    thread = None
    try:
        report = write_media_report(server)
        actual_port = server.server_address[1]
        settings_path.write_text(json.dumps(dict(media_dir=str(media_dir), port=actual_port),
                                            ensure_ascii=False, indent=2), encoding='utf-8')
        os.chmod(settings_path, 0o600)
        registered = sum(server.media_path(item['motion_id']) is not None for item in server.catalog)
        url = f'http://127.0.0.1:{actual_port}/#/admin/{server.admin_token}'
        print(f'Video directory: {media_dir}', flush=True)
        print(f'Registered videos: {registered}/{len(server.catalog)}', flush=True)
        print(f'Local mapping report: {report}', flush=True)
        if registered != len(server.catalog):
            print('Some IDs are missing or ambiguous. Check video_mapping.csv and video_diagnostics.json.', flush=True)
        print('DRAFT ONLY: not approved for research collection. No videos are uploaded.', flush=True)
        print(f'Local admin (keep private): {url}', flush=True)
        print('Keep this window open. Ctrl+C stops the server. This address works on this PC only.', flush=True)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .1}, daemon=True)
        thread.start()
        if open_browser:
            try:
                if not webbrowser.open(url, new=2):
                    print('Browser did not open automatically. Open the local admin URL above.', flush=True)
            except (OSError, webbrowser.Error):
                print('Browser did not open automatically. Open the local admin URL above.', flush=True)
        while thread.is_alive():
            thread.join(.3)
    except KeyboardInterrupt:
        print('\nSurvey stopped.', flush=True)
    finally:
        if thread is not None and thread.is_alive():
            server.shutdown()
            thread.join()
        server.server_close()
    return 0
