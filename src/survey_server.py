"""Local DRAFT ONLY rehearsal server. No recruitment, real collection, or robot I/O.

Run explicitly with ``python -m src.survey_server serve --media-dir PATH``.
Tokens and answers live only in local/survey/dynamic.sqlite3 by default. The
caller receives admin_token; it is never printed, embedded in HTML, or logged.
video_a_completed/video_b_completed are client attestations, not verified playback.
"""

import argparse
import base64
from contextlib import closing, contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qs, unquote, urlsplit

from src.choice_encoding import OPTIONS, encode_response
from src import dynamic_allocation


MOTION_IDS = frozenset([f'C{i:02d}' for i in range(1, 29)]
                       + [f'S1U{i:03d}' for i in range(1, 309)])
MOTION_PATTERN = re.compile(r'(?<![A-Za-z0-9])(C\d{2}|S1U\d{3})(?![A-Za-z0-9])', re.IGNORECASE)
MAX_BODY = 16 * 1024
MEDIA_GRANT_TTL = 60 * 60
LOG = logging.getLogger(__name__)


class RequestError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode('utf-8')).hexdigest()


def _load_catalog(root):
    motions = json.loads((root / 'data/motions.json').read_text(encoding='utf-8'))
    stimuli = json.loads((root / 'data/stimuli.json').read_text(encoding='utf-8'))
    try:
        selected = [m for m in motions if 'S1' in m['scripts']]
        clips = [s for s in stimuli if s['script_id'] == 'S1']
        mapping = {s['motion_id']: s['stimulus_id'] for s in clips}
        ids = {m['motion_id'] for m in selected}
        if (len(selected) < 12 or len(ids) != len(selected) or not ids <= MOTION_IDS
                or len(clips) != len(mapping) or set(mapping) != ids
                or len({s['stimulus_id'] for s in clips}) != len(clips)
                or any(not isinstance(s['stimulus_id'], str) or not s['stimulus_id'] for s in clips)):
            raise ValueError('Expected unique S1 motions and one S1 stimulus per motion')
        return [dict(motion_id=m['motion_id'], stimulus_id=mapping[m['motion_id']],
                     script_id='S1', scales=m.get('scales', {}))
                for m in sorted(selected, key=lambda row: row['motion_id'])]
    except (KeyError, TypeError) as error:
        raise ValueError('Invalid source catalog schema') from error


class DraftServer(ThreadingHTTPServer):
    # server_close waits for request handlers, which own short-lived DB connections.
    daemon_threads = False
    allow_reuse_address = True

    def __init__(self, root, host, port, media_dir, state_dir):
        self.root = Path(root).resolve()
        self.catalog = _load_catalog(self.root)
        self.stimuli = {row['motion_id']: row['stimulus_id'] for row in self.catalog}
        self.catalog_hash = _digest(self.catalog)
        self.policy_version = str(getattr(dynamic_allocation, 'POLICY_VERSION', 'dynamic-next-six-v1'))
        self.policy_hash = _digest({
            'allocator': hashlib.sha256(Path(dynamic_allocation.__file__).read_text(
                encoding='utf-8').encode('utf-8')).hexdigest(),
            'policy': getattr(dynamic_allocation, 'POLICY', None),
            'policy_version': self.policy_version,
            'contract': 'dynamic-draft-v1-H3-E3-12-distinct-no-participant-pair-repeat',
        })
        self.media_dir = Path(media_dir).resolve() if media_dir is not None else None
        self.media, self.media_diagnostics = {}, []
        self._register_media()
        self.state_dir = Path(state_dir) if state_dir is not None else self.root / 'local/survey'
        if self.state_dir.is_symlink():
            raise ValueError('State directory must not be a symlink')
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state_dir = self.state_dir.resolve()
        os.chmod(self.state_dir, 0o700)
        self.db_path = self.state_dir / 'dynamic.sqlite3'
        if self.db_path.is_symlink():
            raise ValueError('State database must not be a symlink')
        fd = os.open(self.db_path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        os.close(fd)
        os.chmod(self.db_path, 0o600)
        self._initialize_state()
        super().__init__((host, port), DraftHandler)
        bound_port = self.server_address[1]
        names = {host} if host not in ('0.0.0.0', '::') else set()
        names.update(('127.0.0.1', 'localhost'))
        self.allowed_origins = {f'http://{name}:{bound_port}' for name in names}

    @contextmanager
    def database(self, write=False):
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            try:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def _initialize_state(self):
        with self.database(write=True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS participants '
                       '(participant_id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, '
                       'next_session_index INTEGER NOT NULL DEFAULT 1)')
            db.execute('CREATE TABLE IF NOT EXISTS sessions ('
                       'session_id TEXT PRIMARY KEY, participant_id TEXT NOT NULL REFERENCES participants, '
                       'session_index INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN '
                       "('assigned','completed')), allocation_seed INTEGER NOT NULL, "
                       'policy_version TEXT NOT NULL, allocated_at TEXT NOT NULL, '
                       'completed_at TEXT, draft INTEGER NOT NULL CHECK(draft=1), '
                       'UNIQUE(participant_id, session_index))')
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_active_session ON sessions(participant_id) "
                       "WHERE status='assigned'")
            db.execute('CREATE TABLE IF NOT EXISTS trials ('
                       'trial_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions, '
                       'trial_index INTEGER UNIQUE NOT NULL, position INTEGER NOT NULL, '
                       "objective TEXT NOT NULL CHECK(objective IN ('H','E')), pair_id TEXT NOT NULL, "
                       'motion_a TEXT NOT NULL, motion_b TEXT NOT NULL, stimulus_a TEXT NOT NULL, '
                       "stimulus_b TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('assigned','completed')), "
                       'draft INTEGER NOT NULL CHECK(draft=1), UNIQUE(session_id, position))')
            db.execute('CREATE TABLE IF NOT EXISTS answers ('
                       'trial_id TEXT PRIMARY KEY REFERENCES trials, payload TEXT NOT NULL)')
            for key, value in (('catalog_sha256', self.catalog_hash), ('policy_sha256', self.policy_hash)):
                stored = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
                if stored and stored[0] != value:
                    raise ValueError('Source catalog or allocation policy changed; use separate draft state')
                db.execute('INSERT OR IGNORE INTO settings VALUES (?, ?)', (key, value))
            for key, value in (('next_trial_index', '1'), ('admin_token', secrets.token_urlsafe(32)),
                               ('media_secret', secrets.token_urlsafe(32))):
                db.execute('INSERT OR IGNORE INTO settings VALUES (?, ?)', (key, value))
            for index in range(1, 21):
                db.execute('INSERT OR IGNORE INTO participants(participant_id, token) VALUES (?, ?)',
                           (f'P{index:03d}', secrets.token_urlsafe(32)))
            self.admin_token = db.execute("SELECT value FROM settings WHERE key='admin_token'").fetchone()[0]
            self._media_secret = db.execute("SELECT value FROM settings WHERE key='media_secret'").fetchone()[0].encode('ascii')

    def media_url(self, pid, sid, tid, motion, expires_at):
        claims = dict(motion_id=motion, participant_id=pid, session_id=sid,
                      trial_id=tid, expires_at=expires_at)
        payload = base64.urlsafe_b64encode(json.dumps(claims, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).rstrip(b'=')
        signature = base64.urlsafe_b64encode(hmac.digest(self._media_secret, payload, 'sha256')).rstrip(b'=')
        return f'/api/media/{motion}?grant={payload.decode("ascii")}.{signature.decode("ascii")}'

    def authorize_media(self, motion, grant):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,2048}\.[A-Za-z0-9_-]{43}', grant):
            raise RequestError(403, 'Invalid or expired media grant')
        payload, signature = grant.split('.')
        expected = base64.urlsafe_b64encode(hmac.digest(self._media_secret, payload.encode('ascii'),
                                                      'sha256')).rstrip(b'=').decode('ascii')
        if not hmac.compare_digest(signature, expected):
            raise RequestError(403, 'Invalid or expired media grant')
        try:
            claims = json.loads(base64.b64decode(payload + '=' * (-len(payload) % 4),
                                                altchars=b'-_', validate=True).decode('utf-8'))
            now = int(time.time())
            if (not isinstance(claims, dict)
                    or set(claims) != {'motion_id', 'participant_id', 'session_id', 'trial_id', 'expires_at'}
                    or any(not isinstance(claims[k], str) or not claims[k]
                           for k in ('motion_id', 'participant_id', 'session_id', 'trial_id'))
                    or claims['motion_id'] != motion or motion not in self.stimuli
                    or type(claims['expires_at']) is not int
                    or not now < claims['expires_at'] <= now + MEDIA_GRANT_TTL):
                raise ValueError('Invalid claims')
        except (UnicodeError, ValueError, TypeError, RecursionError):
            raise RequestError(403, 'Invalid or expired media grant')
        with self.database() as db:
            entitled = db.execute(
                'SELECT 1 FROM trials t JOIN sessions s USING(session_id) '
                "WHERE s.participant_id=? AND s.session_id=? AND s.status='assigned' "
                'AND t.trial_id=? AND (t.motion_a=? OR t.motion_b=?)',
                (claims['participant_id'], claims['session_id'], claims['trial_id'], motion, motion)).fetchone()
        if entitled is None:
            raise RequestError(403, 'Media grant is not entitled to an active trial')

    def _register_media(self):
        if self.media_dir is None or not self.media_dir.is_dir():
            return
        candidates = {motion: [] for motion in MOTION_IDS}
        ambiguous = set()
        for path in sorted(self.media_dir.rglob('*')):
            if path.suffix.lower() not in ('.mp4', '.webm'):
                continue
            resolved = path.resolve()
            if (path.is_symlink() or not resolved.is_relative_to(self.media_dir)
                    or not path.is_file() or path.stat().st_size == 0):
                continue
            relative = path.relative_to(self.media_dir)
            matches = {match.upper() for part in (*relative.parts[:-1], path.stem)
                       for match in MOTION_PATTERN.findall(part)} & MOTION_IDS
            if len(matches) > 1:
                ambiguous.update(matches)
                self.media_diagnostics.append(f'Ambiguous motion IDs in relative path: {relative}')
            elif matches:
                candidates[next(iter(matches))].append(path)
        for motion, paths in sorted(candidates.items()):
            if len(paths) == 1 and motion not in ambiguous:
                self.media[motion] = paths[0]
            elif paths or motion in ambiguous:
                self.media_diagnostics.append(f'{motion}: ambiguous media; left unregistered')
        for diagnostic in self.media_diagnostics:
            LOG.warning('%s', diagnostic)

    def media_path(self, motion):
        path = self.media.get(motion)
        if path is None:
            return None
        try:
            resolved = path.resolve(strict=True)
            if (path.is_symlink() or not resolved.is_relative_to(self.media_dir)
                    or not resolved.is_file() or resolved.stat().st_size == 0):
                return None
            return resolved
        except OSError:
            return None

    def completed(self, db, pid):
        return {row[0] for row in db.execute(
            "SELECT session_id FROM sessions WHERE participant_id=? AND status='completed'", (pid,))}

    def current_session(self, db, pid):
        return db.execute("SELECT * FROM sessions WHERE participant_id=? AND status='assigned'",
                          (pid,)).fetchone()

    def history(self, db):
        # Deliberately omit answers/winners: allocation uses exposure, not feedback.
        return [dict(row, draft=True) for row in db.execute(
            'SELECT t.*, s.participant_id, s.session_index, s.allocated_at, s.completed_at, '
            's.allocation_seed, s.policy_version '
            'FROM trials t JOIN sessions s USING(session_id) ORDER BY t.trial_index')]

    def context(self, db):
        return dict(mode='server-draft', storage='server', assignmentMode='dynamic',
                    participants=db.execute('SELECT COUNT(*) FROM participants').fetchone()[0],
                    sessionsPerParticipant=None, motionCount=len(self.catalog),
                    mediaRegistered=sum(self.media_path(m) is not None for m in self.media),
                    draft=True, collectionEnabled=False)

    def session_payload(self, db, pid):
        session = self.current_session(db, pid)
        trials, answers = [], {}
        if session:
            trials = [dict(row, draft=True) for row in db.execute(
                'SELECT trial_id, position, objective, pair_id, motion_a, motion_b, stimulus_a, stimulus_b '
                'FROM trials WHERE session_id=? ORDER BY position', (session['session_id'],))]
            expires_at = int(time.time()) + MEDIA_GRANT_TTL
            for trial in trials:
                for side in ('a', 'b'):
                    trial[f'media_{side}_url'] = self.media_url(
                        pid, session['session_id'], trial['trial_id'], trial[f'motion_{side}'], expires_at)
            answers = {row['trial_id']: json.loads(row['payload']) for row in db.execute(
                'SELECT a.* FROM answers a JOIN trials t USING(trial_id) WHERE t.session_id=?',
                (session['session_id'],))}
        return dict(participant_id=pid, needs_start=session is None,
                    session_id=session['session_id'] if session else None,
                    session_index=session['session_index'] if session else None,
                    trials=trials, answers=answers, completed_sessions=len(self.completed(db, pid)),
                    allocation_seed=session['allocation_seed'] if session else None,
                    policy_version=session['policy_version'] if session else None,
                    allocated_at=session['allocated_at'] if session else None,
                    total_sessions=None, finished=False)

    def start_session(self, db, pid):
        if self.current_session(db, pid) is not None:
            return self.session_payload(db, pid)
        index = db.execute('SELECT next_session_index FROM participants WHERE participant_id=?', (pid,)).fetchone()[0]
        history = self.history(db)
        seed = secrets.randbits(53)
        try:
            allocation = dynamic_allocation.allocate(self.catalog, history, pid, index, seed=seed)
        except (ValueError, RuntimeError) as error:
            raise RequestError(409, 'No legal draft allocation is currently available') from error
        trials = allocation['trials'] if isinstance(allocation, dict) else allocation
        seen_pairs = {tuple(sorted((row['motion_a'], row['motion_b'])))
                      for row in history if row['participant_id'] == pid}
        clips, objectives = set(), []
        if not isinstance(trials, list) or len(trials) != 6:
            raise RequestError(503, 'Allocator did not return six draft trials')
        for trial in trials:
            if not isinstance(trial, dict):
                raise RequestError(503, 'Allocator must return trial objects')
            a, b, objective = trial.get('motion_a'), trial.get('motion_b'), trial.get('objective')
            if (a not in self.stimuli or b not in self.stimuli or a == b
                    or a in clips or b in clips or objective not in ('H', 'E')
                    or not isinstance(trial.get('pair_id'), str) or not trial['pair_id']
                    or tuple(sorted((a, b))) in seen_pairs):
                raise RequestError(503, 'Allocator returned an invalid or repeated assignment')
            clips.update((a, b))
            objectives.append(objective)
        if objectives.count('H') != 3 or objectives.count('E') != 3:
            raise RequestError(503, 'Allocator must return H3 and E3')
        sid, now = f'{pid}-S{index:04d}', datetime.now(timezone.utc).isoformat()
        counter = int(db.execute("SELECT value FROM settings WHERE key='next_trial_index'").fetchone()[0])
        db.execute('INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                   (sid, pid, index, 'assigned', seed, self.policy_version, now, None, 1))
        for position, trial in enumerate(trials, 1):
            a, b = trial['motion_a'], trial['motion_b']
            db.execute('INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (f'{sid}-T{position:02d}', sid, counter + position - 1, position,
                        trial['objective'], trial['pair_id'], a, b,
                        self.stimuli[a], self.stimuli[b], 'assigned', 1))
        db.execute('UPDATE participants SET next_session_index=? WHERE participant_id=?', (index + 1, pid))
        db.execute("UPDATE settings SET value=? WHERE key='next_trial_index'", (str(counter + 6),))
        return self.session_payload(db, pid)


class DraftHandler(BaseHTTPRequestHandler):
    server_version = 'DraftSurvey'
    sys_version = ''

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, format, *args):
        # Do not log URLs, submitted bodies, credentials, or participant answers.
        pass

    def end_headers(self):
        self.send_header('X-Survey-Draft', 'true')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        self._json(code, {'error': 'Request rejected'})

    def _bytes(self, status, body, content_type, headers=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, status, payload):
        value = ([dict(row, draft=True, collectionEnabled=False) for row in payload]
                 if isinstance(payload, list) else dict(payload, draft=True, collectionEnabled=False))
        self._bytes(status, json.dumps(value, ensure_ascii=False).encode('utf-8'),
                    'application/json; charset=utf-8')

    def _path(self):
        try:
            path = unquote(urlsplit(self.path).path, errors='strict')
        except (UnicodeError, ValueError):
            raise RequestError(400, 'Invalid path')
        if (not path.startswith('/') or path.startswith('//') or '\\' in path
                or '%' in path or any(ord(c) < 32 for c in path)
                or any(part in ('.', '..') for part in path.split('/'))):
            raise RequestError(404, 'Not found')
        return path

    def _auth(self, admin=False):
        values = self.headers.get_all('Authorization', [])
        if len(values) != 1 or not values[0].startswith('Bearer '):
            raise RequestError(401, 'Bearer authorization required')
        token = values[0][7:]
        if not token.isascii() or len(token) > 256:
            raise RequestError(401, 'Invalid bearer token')
        if admin:
            if secrets.compare_digest(token, self.server.admin_token):
                return None
        else:
            with self.server.database() as db:
                row = db.execute('SELECT participant_id, token FROM participants WHERE token=?', (token,)).fetchone()
            if row and secrets.compare_digest(token, row['token']):
                return row['participant_id']
        raise RequestError(401, 'Invalid bearer token')

    def _body(self):
        origins = self.headers.get_all('Origin', [])
        expected = 'http://' + self.headers.get('Host', '')
        if origins and (len(origins) != 1 or origins[0] not in self.server.allowed_origins
                        or origins[0] != expected):
            raise RequestError(403, 'Cross-origin POST is not allowed')
        if self.headers.get('Transfer-Encoding'):
            raise RequestError(400, 'Transfer encoding is not supported')
        if (self.headers.get_content_type() != 'application/json'
                or self.headers.get_content_charset('utf-8').lower() != 'utf-8'):
            raise RequestError(415, 'Use application/json with UTF-8')
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,10}', lengths[0]):
            raise RequestError(400, 'A single Content-Length is required')
        length = int(lengths[0])
        if length > MAX_BODY:
            raise RequestError(413, 'Request body too large')
        try:
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError('Short request')
            value = json.loads(data.decode('utf-8'))
            if not isinstance(value, dict):
                raise ValueError('Expected object')
            return value
        except (UnicodeError, ValueError, RecursionError):
            raise RequestError(400, 'Invalid JSON object')

    def do_GET(self):
        self._dispatch(False)

    def do_HEAD(self):
        self._dispatch(False)

    def do_POST(self):
        self._dispatch(True)

    def _dispatch(self, post):
        try:
            path = self._path()
            if post:
                if path not in ('/api/answer', '/api/session/complete', '/api/session/start', '/api/participants'):
                    raise RequestError(404, 'Not found')
                pid = self._auth(admin=path == '/api/participants')
                value = self._body()
                if path == '/api/participants':
                    return self._add_participants(value)
                if path == '/api/session/start':
                    if value:
                        raise RequestError(400, 'Session start expects an empty JSON object')
                    with self.server.database(write=True) as db:
                        result = self.server.start_session(db, pid)
                    return self._json(200, result)
                return self._post(path, pid, value)
            if path == '/api/context':
                with self.server.database() as db:
                    result = self.server.context(db)
                return self._json(200, result)
            if path == '/api/admin':
                self._auth(admin=True)
                return self._admin()
            if path in ('/schedule.json', '/audit.json'):
                raise RequestError(410, 'Fixed preallocation is not active; use the dynamic admin API')
            if path in ('/api/export.csv', '/api/allocation.csv'):
                self._auth(admin=True)
                return self._export(allocation=path == '/api/allocation.csv')
            if path == '/api/participant':
                pid = self._auth()
                with self.server.database() as db:
                    result = dict(participant_id=pid, has_active_session=self.server.current_session(db, pid) is not None,
                                  completed_sessions=len(self.server.completed(db, pid)))
                return self._json(200, result)
            if path == '/api/session':
                return self._session(self._auth())
            if path.startswith('/api/media/'):
                return self._media(path[len('/api/media/'):])
            if path.startswith('/api/') or path == '/api':
                raise RequestError(404, 'Not found')
            return self._static(path)
        except RequestError as error:
            self._json(error.status, {'error': error.message})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except (OSError, sqlite3.Error):
            self._json(503, {'error': 'Local draft storage or media unavailable'})

    def _session(self, pid):
        with self.server.database() as db:
            result = self.server.session_payload(db, pid)
        self._json(200, result)

    def _admin(self):
        with self.server.database() as db:
            participants = [dict(participant_id=row['participant_id'], token=row['token'],
                                 completed_sessions=len(self.server.completed(db, row['participant_id'])),
                                 has_active_session=self.server.current_session(db, row['participant_id']) is not None)
                            for row in db.execute('SELECT * FROM participants ORDER BY length(participant_id), participant_id')]
            history, context = self.server.history(db), self.server.context(db)
        audit = dict(dynamic_allocation.audit(self.server.catalog, history), draft=True)
        self._json(200, dict(mode='server-draft', storage='server', assignmentMode='dynamic',
                            participants=participants, audit=audit, context=context,
                            catalog_sha256=self.server.catalog_hash, policy_sha256=self.server.policy_hash,
                            policy_version=self.server.policy_version,
                            mediaRegistered=context['mediaRegistered'], media_diagnostics=self.server.media_diagnostics))

    def _add_participants(self, value):
        if set(value) != {'count'} or type(value['count']) is not int or not 1 <= value['count'] <= 100:
            raise RequestError(400, 'count must be an integer from 1 to 100')
        with self.server.database(write=True) as db:
            last = db.execute('SELECT MAX(CAST(substr(participant_id, 2) AS INTEGER)) FROM participants').fetchone()[0] or 0
            participants = []
            for index in range(last + 1, last + value['count'] + 1):
                pid, token = f'P{index:03d}', secrets.token_urlsafe(32)
                db.execute('INSERT INTO participants(participant_id, token) VALUES (?, ?)', (pid, token))
                participants.append(dict(participant_id=pid, token=token, completed_sessions=0,
                                         has_active_session=False))
        self._json(200, {'participants': participants})

    def _post(self, path, pid, value):
        is_answer = path == '/api/answer'
        allowed = {'session_id', 'trial_id', 'raw_choice', 'video_a_completed', 'video_b_completed',
                   'replay_count_a', 'replay_count_b', 'response_ms', 'watched_a', 'watched_b'} if is_answer else {'session_id'}
        if set(value) - allowed or not isinstance(value.get('session_id'), str):
            raise RequestError(400, 'Unexpected fields or missing session_id')
        now = datetime.now(timezone.utc).isoformat()
        with self.server.database(write=True) as db:
            assigned = db.execute('SELECT * FROM sessions WHERE session_id=? AND participant_id=?',
                                  (value['session_id'], pid)).fetchone()
            if assigned is None:
                raise RequestError(403, 'Session is not assigned to this participant')
            completed = self.server.completed(db, pid)
            current = self.server.current_session(db, pid)
            if not is_answer and assigned['session_id'] in completed:
                result = {'session_id': assigned['session_id'], 'completed': True,
                          'completed_sessions': len(completed)}
            elif current is None or current['session_id'] != assigned['session_id']:
                raise RequestError(409, 'Only the current unfinished draft session may be changed')
            elif is_answer:
                if not isinstance(value.get('trial_id'), str):
                    raise RequestError(400, 'trial_id must be a string')
                trial = db.execute('SELECT * FROM trials WHERE session_id=? AND trial_id=?',
                                   (current['session_id'], value['trial_id'])).fetchone()
                if trial is None:
                    raise RequestError(403, 'Trial is not assigned to this session')
                # Accept legacy watched_* aliases, but never conflicting attestations.
                watched = all(value.get(f'video_{side}_completed', value.get(f'watched_{side}')) is True
                              and (f'watched_{side}' not in value or value[f'watched_{side}'] is True)
                              for side in ('a', 'b'))
                if (not isinstance(value.get('raw_choice'), str) or value['raw_choice'] not in OPTIONS
                        or not watched):
                    raise RequestError(400, 'A four-option choice and both watched flags are required')
                for key in ('replay_count_a', 'replay_count_b', 'response_ms'):
                    number = value.get(key, 0)
                    if type(number) is not int or not 0 <= number <= 2**53 - 1:
                        raise RequestError(400, 'Replay counts and response_ms must be nonnegative integers')
                if any(self.server.media_path(trial[k]) is None for k in ('motion_a', 'motion_b')):
                    raise RequestError(409, 'Both assigned media must be registered and present')
                answer = dict(encode_response(value['raw_choice'], trial['motion_a'], trial['motion_b'],
                                              trial['objective']), watched_a=True, watched_b=True,
                              video_a_completed=True, video_b_completed=True,
                              replay_count_a=value.get('replay_count_a', 0),
                              replay_count_b=value.get('replay_count_b', 0),
                              response_ms=value.get('response_ms'),
                              draft=True, answered_at=now)
                db.execute('INSERT INTO answers VALUES (?, ?) '
                           'ON CONFLICT(trial_id) '
                           'DO UPDATE SET payload=excluded.payload',
                           (trial['trial_id'], json.dumps(answer)))
                db.execute("UPDATE trials SET status='completed' WHERE trial_id=?", (trial['trial_id'],))
                result = {'session_id': current['session_id'], 'trial_id': trial['trial_id'], 'answer': answer}
            else:
                rows = {row['trial_id']: json.loads(row['payload']) for row in db.execute(
                    'SELECT a.* FROM answers a JOIN trials t USING(trial_id) WHERE t.session_id=?',
                    (current['session_id'],))}
                trials = list(db.execute('SELECT * FROM trials WHERE session_id=?', (current['session_id'],)))
                if len(rows) != 6 or any(not self._valid_answer(t, rows.get(t['trial_id']))
                                         for t in trials) or len(trials) != 6:
                    raise RequestError(409, 'Six valid draft answers are required')
                db.execute("UPDATE sessions SET status='completed', completed_at=? WHERE session_id=?",
                           (now, current['session_id']))
                result = {'session_id': current['session_id'], 'completed': True,
                          'completed_sessions': len(completed) + 1}
        self._json(200, result)

    def _valid_answer(self, trial, answer):
        if (not answer or answer.get('watched_a') is not True or answer.get('watched_b') is not True
                or answer.get('draft') is not True
                or any(self.server.media_path(trial[k]) is None for k in ('motion_a', 'motion_b'))):
            return False
        try:
            encoded = encode_response(answer.get('raw_choice'), trial['motion_a'], trial['motion_b'],
                                      trial['objective'])
            return all(answer.get(key) == value for key, value in encoded.items())
        except (ValueError, TypeError):
            return False

    def _export(self, allocation=False):
        base = ['participant_id', 'session_index', 'session_id', 'trial_id', 'position', 'objective',
                'pair_id', 'motion_a', 'motion_b', 'stimulus_a', 'stimulus_b',
                'allocation_seed', 'policy_version', 'allocated_at']
        fields = base + ['catalog_sha256', 'policy_sha256'] + (['status', 'session_status', 'completed_at', 'draft'] if allocation else [
                  'raw_choice', 'binary_choice', 'winner', 'loser',
                  'draft', 'answered_at', 'completed_at', 'video_a_completed', 'video_b_completed',
                  'replay_count_a', 'replay_count_b', 'response_ms'])
        output = io.StringIO(newline='')
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        with self.server.database() as db:
            rows = list(db.execute('SELECT t.*, s.participant_id, s.session_index, '
                's.status AS session_status, s.allocated_at, s.allocation_seed, s.policy_version, s.completed_at, a.payload '
                'FROM trials t JOIN sessions s USING(session_id) LEFT JOIN answers a USING(trial_id) '
                'ORDER BY t.trial_index'))
        for row in rows:
            result = {key: row[key] for key in base}
            result.update(catalog_sha256=self.server.catalog_hash, policy_sha256=self.server.policy_hash)
            if allocation:
                result.update({key: row[key] for key in ('status', 'session_status', 'completed_at')})
            elif row['payload']:
                answer = json.loads(row['payload'])
                result.update({key: answer.get(key) for key in ('raw_choice', 'binary_choice', 'answered_at',
                    'replay_count_a', 'replay_count_b', 'response_ms')})
                result.update(winner=answer['winner_motion_id'], loser=answer['loser_motion_id'],
                              completed_at=row['completed_at'], video_a_completed='true', video_b_completed='true')
            else:
                continue
            writer.writerow(dict(result, draft='true'))
        self._bytes(200, output.getvalue().encode('utf-8'), 'text/csv; charset=utf-8',
                    {'Content-Disposition': 'attachment; filename="draft-allocation.csv"' if allocation
                     else 'attachment; filename="draft-answers.csv"'})

    def _static(self, path):
        assets = {'/': ('index.html', 'text/html; charset=utf-8'),
                  '/index.html': ('index.html', 'text/html; charset=utf-8'),
                  '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                  '/allocator.js': ('allocator.js', 'text/javascript; charset=utf-8'),
                  '/styles.css': ('styles.css', 'text/css; charset=utf-8'),
                  '/vendor/lucide.min.js': ('vendor/lucide.min.js', 'text/javascript; charset=utf-8'),
                  '/study.json': ('study.json', 'application/json; charset=utf-8')}
        if path == '/catalog.json':
            return self._json(200, self.server.catalog)
        if path not in assets and re.fullmatch(r'/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?', path):
            path = '/'
        asset = assets.get(path)
        if asset is None:
            raise RequestError(404, 'Not found')
        site = self.server.root / 'survey_site'
        target = site / asset[0]
        if (site.is_symlink() or target.is_symlink() or not target.is_file()
                or not target.resolve().is_relative_to(site.resolve())):
            raise RequestError(404, 'Draft UI asset not found')
        if path == '/study.json':
            try:
                payload = json.loads(target.read_text(encoding='utf-8'))
            except (UnicodeError, ValueError):
                raise RequestError(503, 'Draft study metadata is invalid')
            if not isinstance(payload, dict):
                raise RequestError(503, 'Draft study metadata must be an object')
            return self._json(200, payload)
        self._bytes(200, target.read_bytes(), asset[1])

    def _media(self, motion):
        try:
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True,
                             strict_parsing=True, max_num_fields=4)
        except ValueError:
            raise RequestError(403, 'Invalid media grant query')
        grants = query.get('grant', [])
        if not grants or grants == ['']:
            raise RequestError(401, 'A signed media grant is required')
        if set(query) != {'grant'} or len(grants) != 1:
            raise RequestError(403, 'A single signed media grant is required')
        self.server.authorize_media(motion, grants[0])
        path = self.server.media_path(motion)
        if path is None:
            raise RequestError(404, 'Media not registered')
        with path.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            start, end, status = 0, size - 1, 200
            ranges = self.headers.get_all('Range', [])
            if ranges:
                match = re.fullmatch(r'bytes=(\d*)-(\d*)', ranges[0]) if len(ranges) == 1 else None
                try:
                    if not match or not any(match.groups()):
                        raise ValueError('Invalid range')
                    left, right = match.groups()
                    if left:
                        start = int(left)
                        end = min(int(right), size - 1) if right else size - 1
                    else:
                        suffix = int(right)
                        if suffix <= 0:
                            raise ValueError('Invalid suffix')
                        start = max(0, size - suffix)
                    if start >= size or start > end:
                        raise ValueError('Unsatisfiable range')
                except ValueError:
                    return self._bytes(416, b'', 'application/octet-stream',
                                       {'Content-Range': f'bytes */{size}', 'Accept-Ranges': 'bytes'})
                status = 206
            self.send_response(status)
            self.send_header('Content-Type', 'video/mp4' if path.suffix.lower() == '.mp4' else 'video/webm')
            self.send_header('Content-Length', str(end - start + 1))
            self.send_header('Accept-Ranges', 'bytes')
            if status == 206:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            if self.command == 'HEAD':
                return
            stream.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = stream.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def make_server(root, host='127.0.0.1', port=8765, media_dir=None, state_dir=None):
    """Construct without starting; caller owns serve_forever/shutdown/server_close.

    All state is private to the local OS account (POSIX modes 0700/0600; on
    Windows use an account-private directory with its inherited user ACL).
    Every response has X-Survey-Draft: true; JSON also has draft=true and
    collectionEnabled=false. No API enables real collection.
    """
    return DraftServer(root, host, port, media_dir, state_dir)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['serve'])
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--media-dir', type=Path)
    parser.add_argument('--state-dir', type=Path)
    args = parser.parse_args(argv)
    server = make_server(args.root, args.host, args.port, args.media_dir, args.state_dir)
    print(f'DRAFT ONLY; collection disabled. http://{args.host}:{server.server_port}')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
