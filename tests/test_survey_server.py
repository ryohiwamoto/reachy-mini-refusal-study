"""Synthetic draft-only catalog/HTTP fixtures, never actual recordings or ratings."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
import base64
import csv
import hmac
import http.client
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from src import dynamic_allocation
from src.survey_server import MAX_BODY, MOTION_IDS, make_server


FAKE_MP4 = b'test-only-not-a-recording-0123456789'


def without_media_urls(value):
    if isinstance(value, dict):
        return {k: without_media_urls(v) for k, v in value.items() if k not in ('media_a_url', 'media_b_url')}
    if isinstance(value, list):
        return [without_media_urls(v) for v in value]
    return value


class SurveyServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'data').mkdir()
        (self.root / 'survey_site/vendor').mkdir(parents=True)
        for name, content in (('index.html', '<h1>DRAFT TEST FIXTURE</h1>'),
                              ('app.js', '/* fixture */'), ('allocator.js', '/* fixture */'),
                              ('styles.css', 'body {}'), ('vendor/lucide.min.js', '/* fixture */')):
            (self.root / 'survey_site' / name).write_text(content, encoding='utf-8')
        (self.root / 'survey_site/study.json').write_text(json.dumps({'script': 'TEST SCRIPT ONLY',
            'questions': {'H': 'Test H?', 'E': 'Test E?'}, 'draft': True}), encoding='utf-8')
        self.media = self.root / 'clips'
        self.media.mkdir()
        self.server = self.thread = None
        ids = sorted(MOTION_IDS) if self._testMethodName == 'test_sessions_continue_past_fourteen_without_pair_repeats' else [
            f'S1U{i:03d}' for i in range(1, 13)]
        motions = [dict(motion_id=motion, scripts=['S1'], scales={}, draft=True,
                        status='SYNTHETIC_TEST_FIXTURE_ONLY') for motion in ids]
        stimuli = [dict(motion_id=motion, stimulus_id=f'S1_{motion}', script_id='S1',
                        draft=True, status='SYNTHETIC_TEST_FIXTURE_ONLY') for motion in ids]
        for name, rows in (('motions.json', motions), ('stimuli.json', stimuli)):
            (self.root / 'data' / name).write_text(json.dumps(rows), encoding='utf-8')
        for motion in ids:
            (self.media / f'{motion}.mp4').write_bytes(FAKE_MP4)
        self.start()
        self.addCleanup(self.stop)

    @property
    def db_path(self):
        return self.root / 'local/survey/dynamic.sqlite3'

    def start(self, media=True):
        self.server = make_server(self.root, port=0, media_dir=self.media if media else None)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={'poll_interval': .01})
        self.thread.start()
        self.port = self.server.server_port
        self.admin_token = self.server.admin_token
        _, _, admin = self.request('/api/admin', token=self.admin_token)
        self.tokens = {p['participant_id']: p['token'] for p in admin['participants']}

    def stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
            self.assertFalse(self.thread.is_alive())
            self.server = self.thread = None

    def request(self, path, method='GET', value=None, token=None, headers=None, raw=None):
        headers = dict(headers or {})
        if token is not None:
            headers['Authorization'] = 'Bearer ' + token
        if value is not None:
            raw = json.dumps(value).encode()
            headers.setdefault('Content-Type', 'application/json')
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            connection.request(method, path, body=raw, headers=headers)
            response = connection.getresponse()
            body = response.read()
            response_headers = dict(response.getheaders())
            self.assertEqual(response_headers['X-Survey-Draft'], 'true')
            self.assertEqual(response_headers['Cache-Control'], 'no-store')
            self.assertEqual(response_headers['Referrer-Policy'], 'no-referrer')
            self.assertNotIn('Set-Cookie', response_headers)
            self.assertNotIn('Access-Control-Allow-Origin', response_headers)
            if body and response_headers.get('Content-Type', '').startswith('application/json'):
                body = json.loads(body)
                for record in body if isinstance(body, list) else [body]:
                    self.assertIs(record['draft'], True)
                    self.assertIs(record['collectionEnabled'], False)
            return response.status, response_headers, body
        finally:
            connection.close()

    def session(self, pid='P001'):
        status, _, body = self.request('/api/session', token=self.tokens[pid])
        self.assertEqual(status, 200)
        return body

    def begin(self, pid='P001'):
        status, _, body = self.request('/api/session/start', 'POST', {}, self.tokens[pid])
        self.assertEqual(status, 200)
        return body

    def media_url_for(self, motion, session=None):
        for trial in (session or self.session())['trials']:
            for side in ('a', 'b'):
                if trial[f'motion_{side}'] == motion:
                    return trial[f'media_{side}_url']
        self.fail('Test media must belong to a reserved trial')

    def grant_claims(self, url):
        payload = parse_qs(urlsplit(url).query)['grant'][0].split('.')[0]
        return json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))

    def signed_test_url(self, claims, motion='S1U001', key=None):
        if key is None:
            with closing(sqlite3.connect(self.db_path)) as db:
                key = db.execute("SELECT value FROM settings WHERE key='media_secret'").fetchone()[0]
        payload = base64.urlsafe_b64encode(json.dumps(claims, sort_keys=True,
            separators=(',', ':')).encode()).rstrip(b'=')
        signature = base64.urlsafe_b64encode(hmac.digest(key.encode(), payload, 'sha256')).rstrip(b'=')
        return f'/api/media/{motion}?grant={payload.decode()}.{signature.decode()}'

    def payload(self, trial=None, pid='P001', **overrides):
        session = self.session(pid)
        trial = trial or session['trials'][0]
        value = dict(session_id=session['session_id'], trial_id=trial['trial_id'],
                     raw_choice='A_strong', video_a_completed=True, video_b_completed=True)
        value.update(overrides)
        return value

    def answer(self, trial=None, pid='P001', **overrides):
        return self.request('/api/answer', 'POST', self.payload(trial, pid, **overrides), self.tokens[pid])

    def complete(self, sid=None, pid='P001'):
        sid = sid or self.session(pid)['session_id']
        return self.request('/api/session/complete', 'POST', {'session_id': sid}, self.tokens[pid])

    def fill(self, pid='P001'):
        for trial in self.session(pid)['trials']:
            self.assertEqual(self.answer(trial, pid=pid)[0], 200)

    def csv_rows(self, path='/api/allocation.csv'):
        status, _, body = self.request(path, token=self.admin_token)
        self.assertEqual(status, 200)
        return list(csv.DictReader(io.StringIO(body.decode('utf-8'))))

    def db_counts(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            return tuple(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                         for table in ('participants', 'sessions', 'trials', 'answers'))

    def test_public_context_and_role_separation(self):
        status, _, body = self.request('/api/context')
        self.assertEqual(status, 200)
        self.assertEqual(body, dict(mode='server-draft', storage='server', assignmentMode='dynamic',
            collectionEnabled=False, mediaRegistered=12, motionCount=12, participants=20,
            sessionsPerParticipant=None, draft=True))
        for path in ('/api/admin', '/api/export.csv', '/api/allocation.csv', '/api/session', '/api/participant'):
            for token in (None, 'wrong', 'demo-P001'):
                self.assertEqual(self.request(path, token=token)[0], 401)
            self.assertEqual(self.request(path + '?token=' + self.admin_token)[0], 401)
        for path in ('/api/admin', '/api/export.csv', '/api/allocation.csv'):
            self.assertEqual(self.request(path, token=self.tokens['P001'])[0], 401)
        self.assertEqual(self.request('/api/session', token=self.admin_token)[0], 401)
        for path in ('/api/answer', '/api/session/complete', '/api/session/start', '/api/participants'):
            self.assertEqual(self.request(path, 'POST', {})[0], 401)
        admin = self.request('/api/admin', token=self.admin_token)[2]
        self.assertNotIn('schedule', admin)
        self.assertEqual(admin['context']['assignmentMode'], 'dynamic')
        self.assertEqual(len(admin['participants']), 20)
        self.assertTrue(all(p['completed_sessions'] == 0 for p in admin['participants']))
        self.assertGreaterEqual(len(self.admin_token), 40)
        self.assertEqual(len(set(self.tokens.values())), 20)
        self.assertNotIn(self.admin_token, self.tokens.values())

    def test_gets_and_participant_metadata_never_allocate(self):
        with patch.object(dynamic_allocation, 'allocate', side_effect=AssertionError('GET allocated')):
            for _ in range(3):
                metadata = self.request('/api/participant', token=self.tokens['P001'])[2]
                self.assertEqual(metadata['participant_id'], 'P001')
                self.assertFalse(metadata['has_active_session'])
                session = self.session()
                self.assertTrue(session['needs_start'])
                self.assertIsNone(session['total_sessions'])
                self.assertFalse(session['finished'])
                self.assertEqual(session['trials'], [])
                self.request('/api/admin', token=self.admin_token)
                self.request('/api/context')
        self.assertEqual(self.db_counts(), (20, 0, 0, 0))
        self.assertEqual(self.csv_rows(), [])

    def test_explicit_start_persists_six_and_refresh_resumes(self):
        session = self.begin()
        self.assertFalse(session['needs_start'])
        self.assertEqual(session['session_index'], 1)
        self.assertEqual(session['session_id'], 'P001-S0001')
        self.assertEqual([t['position'] for t in session['trials']], list(range(1, 7)))
        self.assertEqual(sorted(t['objective'] for t in session['trials']), ['E'] * 3 + ['H'] * 3)
        clips = [t[k] for t in session['trials'] for k in ('motion_a', 'motion_b')]
        self.assertEqual(len(set(clips)), 12)
        self.assertTrue(all(t['draft'] is True for t in session['trials']))
        self.assertEqual(self.db_counts(), (20, 1, 6, 0))
        self.assertEqual(without_media_urls(self.session()), without_media_urls(session))
        self.assertEqual(without_media_urls(self.begin()), without_media_urls(session))
        self.assertTrue(self.request('/api/participant', token=self.tokens['P001'])[2]['has_active_session'])
        rows = self.csv_rows()
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(r['draft'] == 'true' and r['status'] == 'assigned' for r in rows))
        self.assertTrue(all(r['allocated_at'] == session['allocated_at'] and
                            r['policy_version'] == session['policy_version'] and
                            int(r['allocation_seed']) == session['allocation_seed'] for r in rows))
        self.assertTrue(all(r['catalog_sha256'] == self.server.catalog_hash and
                            r['policy_sha256'] == self.server.policy_hash for r in rows))
        self.assertTrue(0 <= session['allocation_seed'] <= 2**53 - 1)
        replayed = dynamic_allocation.allocate(self.server.catalog, [], 'P001', 1,
                                              seed=session['allocation_seed'])
        self.assertEqual(replayed, [{key: t[key] for key in replayed[0]} for t in session['trials']])
        self.assertEqual(self.csv_rows('/api/export.csv'), [])

    def test_concurrent_same_participant_starts_allocate_only_once(self):
        with patch.object(dynamic_allocation, 'allocate', wraps=dynamic_allocation.allocate) as allocator:
            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(lambda _: self.begin(), range(12)))
        self.assertEqual(allocator.call_count, 1)
        self.assertTrue(all(without_media_urls(result) == without_media_urls(results[0]) for result in results))
        self.assertEqual(self.db_counts(), (20, 1, 6, 0))

    def test_concurrent_people_see_prior_reservations_without_winner_feedback(self):
        observed = []
        allocate = dynamic_allocation.allocate
        def record(catalog, history, pid, index, seed):
            observed.append((pid, list(history), seed))
            return allocate(catalog, history, pid, index, seed=seed)
        with patch.object(dynamic_allocation, 'allocate', side_effect=record):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(self.begin, ('P001', 'P002')))
        self.assertEqual([len(item[1]) for item in observed], [0, 6])
        self.assertNotEqual(observed[0][2], observed[1][2])
        self.assertTrue(all(r['status'] == 'assigned' and r['draft'] is True for r in observed[1][1]))
        self.assertEqual(len({s['session_id'] for s in results}), 2)
        self.answer(results[0]['trials'][0], pid=results[0]['participant_id'])
        with patch.object(dynamic_allocation, 'audit', wraps=dynamic_allocation.audit) as audit:
            admin = self.request('/api/admin', token=self.admin_token)[2]
        history = audit.call_args.args[1]
        self.assertEqual(sum(r['status'] == 'completed' for r in history), 1)
        self.assertEqual(sum(r['status'] == 'assigned' for r in history), 11)
        self.assertEqual(admin['audit']['trial_counts'], {'assigned': 11, 'completed': 1, 'released': 0})
        self.assertTrue(all(r['H_effective'] == r['H_assigned'] + r['H_completed'] and
                            r['E_effective'] == r['E_assigned'] + r['E_completed'] for r in admin['audit']['rows']))
        self.assertTrue(all(not {'winner', 'winner_motion_id', 'raw_choice', 'binary_choice'} & r.keys() for r in history))

    def test_failed_start_rolls_back_assignments_and_counters(self):
        with patch.object(self.server, 'session_payload', side_effect=sqlite3.OperationalError('test rollback')):
            self.assertEqual(self.request('/api/session/start', 'POST', {}, self.tokens['P001'])[0], 503)
        self.assertEqual(self.db_counts(), (20, 0, 0, 0))
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='next_trial_index'").fetchone()[0], '1')
            self.assertEqual(db.execute("SELECT next_session_index FROM participants WHERE participant_id='P001'").fetchone()[0], 1)
        self.assertEqual(self.begin()['session_index'], 1)

    def test_complete_idempotence_immutability_resume_and_persistence(self):
        initial = self.begin()
        sid, trial = initial['session_id'], initial['trials'][0]
        payload = self.payload(trial, raw_choice='B_slight', replay_count_a=2, replay_count_b=3, response_ms=15023)
        self.assertEqual(self.complete(sid)[0], 409)
        self.assertEqual(self.request('/api/answer', 'POST', payload, self.tokens['P001'])[0], 200)
        tokens, admin_token = dict(self.tokens), self.admin_token
        self.stop()
        self.start()
        self.assertEqual((self.tokens, self.admin_token), (tokens, admin_token))
        resumed = self.session()
        self.assertEqual(without_media_urls(resumed['trials']), without_media_urls(initial['trials']))
        self.assertEqual(resumed['allocation_seed'], initial['allocation_seed'])
        self.assertEqual(resumed['allocated_at'], initial['allocated_at'])
        saved = resumed['answers'][trial['trial_id']]
        for key in ('video_a_completed', 'video_b_completed', 'replay_count_a', 'replay_count_b', 'response_ms'):
            self.assertEqual(saved[key], payload[key])
        for t in initial['trials'][1:]:
            self.assertEqual(self.answer(t)[0], 200)
        self.assertEqual(self.complete(sid)[0], 200)
        exported = self.request('/api/export.csv', token=self.admin_token)[2]
        self.assertEqual(self.complete(sid)[0], 200)
        self.assertEqual(exported, self.request('/api/export.csv', token=self.admin_token)[2])
        self.assertTrue(self.session()['needs_start'])
        self.assertFalse(self.session()['finished'])
        self.assertEqual(self.session()['completed_sessions'], 1)
        self.assertEqual(self.request('/api/answer', 'POST', payload, self.tokens['P001'])[0], 409)
        rows = list(csv.DictReader(io.StringIO(exported.decode())))
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]['winner'], trial['motion_b'])
        self.assertEqual(rows[0]['loser'], trial['motion_a'])
        self.assertEqual(rows[0]['binary_choice'], 'B')
        self.assertEqual(rows[0]['replay_count_a'], '2')
        self.assertEqual(int(rows[0]['allocation_seed']), initial['allocation_seed'])
        self.assertTrue(all(r['draft'] == 'true' and r['answered_at'] and r['completed_at'] for r in rows))
        self.assertNotIn(tokens['P001'], exported.decode())
        self.stop()
        self.start()
        self.assertTrue(self.session()['needs_start'])
        self.assertEqual(self.db_counts(), (20, 1, 6, 6))
        next_session = self.begin()
        self.assertEqual(next_session['session_index'], 2)
        old_pairs = {frozenset((t['motion_a'], t['motion_b'])) for t in initial['trials']}
        self.assertFalse(old_pairs & {frozenset((t['motion_a'], t['motion_b'])) for t in next_session['trials']})
        self.assertEqual(self.complete(sid)[0], 200)
        self.assertEqual(self.session()['session_id'], next_session['session_id'])

    def test_sessions_continue_past_fourteen_without_pair_repeats(self):
        seen = set()
        for index in range(1, 16):
            session = self.begin()
            self.assertEqual(session['session_index'], index)
            self.assertIsNone(session['total_sessions'])
            clips = []
            for trial in session['trials']:
                pair = frozenset((trial['motion_a'], trial['motion_b']))
                self.assertNotIn(pair, seen)
                seen.add(pair)
                clips.extend(pair)
            self.assertEqual(len(set(clips)), 12)
            self.fill()
            self.assertEqual(self.complete(session['session_id'])[0], 200)
        self.assertEqual(self.session()['completed_sessions'], 15)
        self.assertEqual(self.begin()['session_index'], 16)
        self.assertEqual(len(self.csv_rows()), 96)

    def test_admin_creates_more_participants_with_atomic_unique_ids(self):
        self.assertEqual(self.request('/api/participants', 'POST', {'count': 1}, self.tokens['P001'])[0], 401)
        for value in ({}, {'count': 0}, {'count': 101}, {'count': True}, {'count': '1'}, {'count': 1, 'name': 'NO PII'}):
            self.assertEqual(self.request('/api/participants', 'POST', value, self.admin_token)[0], 400)
        self.assertEqual(self.request('/api/participants', 'POST', {'count': 100}, self.admin_token)[0], 200)
        def create(_):
            return self.request('/api/participants', 'POST', {'count': 2}, self.admin_token)[2]['participants']
        with ThreadPoolExecutor(max_workers=2) as pool:
            added = [p for batch in pool.map(create, range(2)) for p in batch]
        self.assertEqual({p['participant_id'] for p in added}, {'P121', 'P122', 'P123', 'P124'})
        self.assertEqual(len({p['token'] for p in added}), 4)
        for p in added:
            self.assertFalse(self.request('/api/participant', token=p['token'])[2]['has_active_session'])
        self.assertEqual(self.request('/api/context')[2]['participants'], 124)
        self.assertEqual(self.db_counts(), (124, 0, 0, 0))
        self.stop()
        self.start()
        self.assertEqual(len(self.tokens), 124)
        self.assertTrue(all(self.tokens[p['participant_id']] == p['token'] for p in added))

    def test_auth_id_tampering_and_participant_isolation(self):
        current, other = self.begin(), self.begin('P002')
        self.assertEqual(self.answer(session_id=other['session_id'], trial_id=other['trials'][0]['trial_id'])[0], 403)
        self.assertEqual(self.answer(trial_id=other['trials'][0]['trial_id'])[0], 403)
        self.assertEqual(self.answer(trial_id='not-assigned')[0], 403)
        self.assertEqual(self.answer(session_id='P001-S0002')[0], 403)
        self.assertEqual(self.complete(other['session_id'])[0], 403)
        self.assertEqual(self.answer()[0], 200)
        self.assertEqual(self.session('P002')['answers'], {})
        self.assertEqual(self.request('/api/session?participant_id=P002', token=self.tokens['P001'])[2]['session_id'], current['session_id'])

    def test_static_whitelist_fallback_catalog_and_no_file_exposure(self):
        for path in ('/', '/index.html', '/participant/P001', '/app.js', '/allocator.js', '/styles.css',
                     '/vendor/lucide.min.js', '/study.json', '/catalog.json'):
            self.assertEqual(self.request(path)[0], 200, path)
        catalog = self.request('/catalog.json')[2]
        self.assertEqual([r['motion_id'] for r in catalog], [r['motion_id'] for r in self.server.catalog])
        self.assertNotIn(self.tokens['P001'], json.dumps(catalog))
        for path in ('/schedule.json', '/audit.json'):
            self.assertEqual(self.request(path)[0], 410)
            self.assertEqual(self.request(path, token=self.admin_token)[0], 410)
        for path in ('/../data/motions.json', '/%2e%2e/data/motions.json',
                     '/%252e%252e/local/survey/dynamic.sqlite3', '/%2e%2e%5clocal',
                     '/local/survey/dynamic.sqlite3', '/data/motions.json', '/src/choice_encoding.py',
                     '/.git/config', '/survey_site/app.js', '/extra.js', '/api/unknown',
                     '/api/media/../local/survey/dynamic.sqlite3',
                     '/%00', '/vendor/other.js', '/vendor/../study.json'):
            self.assertEqual(self.request(path)[0], 404, path)
        (self.root / 'survey_site/index.html').unlink()
        self.assertEqual(self.request('/')[0], 404)

    def test_media_bytes_mime_head_and_ranges(self):
        url = self.media_url_for('S1U001', self.begin())
        status, headers, body = self.request(url)
        self.assertEqual((status, body), (200, FAKE_MP4))
        self.assertEqual(headers['Content-Type'], 'video/mp4')
        for value, expected in (('bytes=2-6', FAKE_MP4[2:7]), ('bytes=4-', FAKE_MP4[4:]),
                                ('bytes=-5', FAKE_MP4[-5:]), ('bytes=0-9999', FAKE_MP4)):
            status, headers, body = self.request(url, headers={'Range': value})
            self.assertEqual((status, body), (206, expected))
            self.assertEqual(int(headers['Content-Length']), len(expected))
            self.assertTrue(headers['Content-Range'].startswith('bytes '))
        for value in ('bytes=999-', 'bytes=7-2', 'bytes=-0', 'bytes=-', 'bytes=0-1,3-4', 'items=1-2'):
            status, headers, _ = self.request(url, headers={'Range': value})
            self.assertEqual(status, 416)
            self.assertEqual(headers['Content-Range'], f'bytes */{len(FAKE_MP4)}')
        status, headers, body = self.request(url, 'HEAD', headers={'Range': 'bytes=0-2'})
        self.assertEqual((status, body, headers['Content-Length']), (206, b'', '3'))
        self.assertEqual(self.request('/api/media/C28')[0], 401)

    def test_media_requires_grant_even_with_valid_bearer_and_never_logs_it(self):
        trial = self.begin()['trials'][0]
        bare = '/api/media/' + trial['motion_a']
        for method in ('GET', 'HEAD'):
            for token in (None, self.tokens['P001'], self.admin_token):
                self.assertEqual(self.request(bare, method, token=token, headers={'Range': 'bytes=0-2'})[0], 401)
        for path in ('/api/media/S1U999', '/api/media/%2fetc%2fpasswd'):
            self.assertEqual(self.request(path)[0], 401)
        grant = parse_qs(urlsplit(trial['media_a_url']).query)['grant'][0]
        for path in ('/api/admin', '/api/session'):
            self.assertEqual(self.request(path, token=grant)[0], 401)
        for query, expected in (('', 401), ('grant=', 401), ('grant=null', 403), ('grant=None', 403),
                                ('grant=.', 403), ('grant', 403), ('grant=bogus', 403),
                                (f'grant={grant}&grant={grant}', 403), (f'grant={grant}&other=1', 403)):
            self.assertEqual(self.request(bare + '?' + query)[0], expected, query)
        log = io.StringIO()
        with redirect_stderr(log):
            self.assertEqual(self.request(trial['media_a_url'])[0], 200)
            self.assertEqual(self.request(bare + '?grant=invalid-secret-test')[0], 403)
        self.assertEqual(log.getvalue(), '')

    def test_media_grant_tampering_cross_motion_bad_ids_and_independent_key(self):
        session = self.begin()
        trial, other = session['trials'][:2]
        url = trial['media_a_url']
        claims = self.grant_claims(url)
        self.assertEqual(claims['participant_id'], session['participant_id'])
        self.assertEqual(claims['session_id'], session['session_id'])
        self.assertEqual(claims['trial_id'], trial['trial_id'])
        self.assertEqual(claims['motion_id'], trial['motion_a'])
        payload, signature = parse_qs(urlsplit(url).query)['grant'][0].split('.')
        changed_signature = ('A' if signature[0] != 'A' else 'B') + signature[1:]
        bare = '/api/media/' + trial['motion_a']
        self.assertEqual(self.request(f'{bare}?grant={payload}.{changed_signature}')[0], 403)
        changed_payload = base64.urlsafe_b64encode(json.dumps(dict(claims, participant_id='P002')).encode()).rstrip(b'=').decode()
        self.assertEqual(self.request(f'{bare}?grant={changed_payload}.{signature}')[0], 403)
        query = '?' + urlsplit(url).query
        for motion in (other['motion_a'], 'S1U999', 'UNKNOWN', 'C01.mp4'):
            self.assertEqual(self.request('/api/media/' + motion + query)[0], 403)
        for key in (self.admin_token, self.tokens['P001']):
            self.assertEqual(self.request(self.signed_test_url(claims, trial['motion_a'], key))[0], 403)

    def test_media_grant_rejects_unassigned_or_mismatched_claims(self):
        session, other_session = self.begin(), self.begin('P002')
        trial, other_trial = session['trials'][:2]
        motion = trial['motion_a']
        claims = self.grant_claims(trial['media_a_url'])
        changes = [dict(participant_id='P002'), dict(session_id=other_session['session_id']),
                   dict(trial_id=other_trial['trial_id']), dict(trial_id='not-assigned'),
                   dict(session_id='P001-S9999'), dict(participant_id=None),
                   dict(expires_at=None), dict(expires_at=True)]
        for change in changes:
            self.assertEqual(self.request(self.signed_test_url(dict(claims, **change), motion))[0], 403, change)
        # A correctly signed motion still has to belong to the claimed trial.
        unassigned = other_trial['motion_a']
        self.assertEqual(self.request(self.signed_test_url(dict(claims, motion_id=unassigned), unassigned))[0], 403)
        for invalid_claims in (None, [], {}, dict(claims, extra='not-part-of-contract')):
            self.assertEqual(self.request(self.signed_test_url(invalid_claims, motion))[0], 403)
        with closing(sqlite3.connect(self.db_path)) as db:
            secret = db.execute("SELECT value FROM settings WHERE key='media_secret'").fetchone()[0].encode()
        for malformed in (b'a', base64.urlsafe_b64encode(b'not-json').rstrip(b'=')):
            signature = base64.urlsafe_b64encode(hmac.digest(secret, malformed, 'sha256')).rstrip(b'=')
            self.assertEqual(self.request(f'/api/media/{motion}?grant={malformed.decode()}.{signature.decode()}')[0], 403)

    def test_media_grant_expires_and_refresh_renews_without_new_assignment(self):
        now = int(time.time())
        with patch('src.survey_server.time.time', return_value=now):
            first = self.begin()
            url = first['trials'][0]['media_a_url']
            claims = self.grant_claims(url)
            self.assertEqual(claims['expires_at'], now + 3600)
            self.assertEqual(self.request(url)[0], 200)
            for expiry in (now - 1, now, now + 7200):
                invalid = self.signed_test_url(dict(claims, expires_at=expiry), claims['motion_id'])
                self.assertEqual(self.request(invalid)[0], 403)
        with patch('src.survey_server.time.time', return_value=now + 3601):
            for method in ('GET', 'HEAD'):
                self.assertEqual(self.request(url, method, headers={'Range': 'bytes=0-2'})[0], 403)
            refreshed = self.session()
            self.assertEqual(without_media_urls(refreshed), without_media_urls(first))
            fresh_url = refreshed['trials'][0]['media_a_url']
            self.assertNotEqual(fresh_url, url)
            self.assertEqual(self.request(fresh_url)[0], 200)
        self.assertEqual(self.db_counts(), (20, 1, 6, 0))

    def test_media_secret_persists_independently_and_urls_never_enter_storage_or_exports(self):
        session = self.begin()
        url = session['trials'][0]['media_a_url']
        with closing(sqlite3.connect(self.db_path)) as db:
            secret = db.execute("SELECT value FROM settings WHERE key='media_secret'").fetchone()[0]
        self.assertGreaterEqual(len(secret), 40)
        self.assertNotIn(secret, [self.admin_token, *self.tokens.values()])
        for trial in session['trials']:
            for side in ('a', 'b'):
                for sensitive in (secret, self.admin_token, *self.tokens.values()):
                    self.assertNotIn(sensitive, trial[f'media_{side}_url'])
        self.answer()
        with closing(sqlite3.connect(self.db_path)) as db:
            dump = '\n'.join(db.iterdump())
        self.assertNotIn('?grant=', dump)
        self.assertNotIn('media_a_url', dump)
        self.assertNotIn('media_b_url', dump)
        for path in ('/api/allocation.csv', '/api/export.csv', '/api/admin'):
            exported = self.request(path, token=self.admin_token)[2]
            text = exported.decode() if isinstance(exported, bytes) else json.dumps(exported)
            self.assertNotIn('?grant=', text)
            self.assertNotIn('media_a_url', text)
            self.assertNotIn(secret, text)
        self.stop()
        self.start()
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='media_secret'").fetchone()[0], secret)
        self.assertEqual(self.request(url)[0], 200)

    def test_media_grants_are_revoked_when_session_is_finalized(self):
        session = self.begin()
        url = session['trials'][0]['media_a_url']
        self.fill()
        self.assertEqual(self.request(url)[0], 200)
        self.assertEqual(self.complete(session['session_id'])[0], 200)
        for method in ('GET', 'HEAD'):
            self.assertEqual(self.request(url, method, headers={'Range': 'bytes=0-2'})[0], 403)

    def test_filename_boundaries_webm_and_ambiguity(self):
        self.stop()
        for name in ('C01.mp4', 'S1_C02.webm', 'S1U020_take02.mp4', 'XC03.mp4',
                     'C040.mp4', 'C05x.mp4', 'C06.txt', 'C07.mp4'):
            (self.media / name).write_bytes(FAKE_MP4)
        (self.media / 'C07.mp4').write_bytes(b'')
        (self.media / 'S1_C01_take02.webm').write_bytes(FAKE_MP4)
        (self.media / 'C08_C09.mp4').write_bytes(FAKE_MP4)
        (self.media / 'S1U002_take02.webm').write_bytes(FAKE_MP4)
        (self.media / 'S1U001.mp4').rename(self.media / 'S1U001.webm')
        with self.assertLogs('src.survey_server', level='WARNING'):
            self.start()
        self.assertTrue(self.request('/api/admin', token=self.admin_token)[2]['media_diagnostics'])
        session = self.begin()
        self.assertEqual(self.request(self.media_url_for('S1U001', session))[1]['Content-Type'], 'video/webm')
        self.assertEqual(self.request(self.media_url_for('S1U002', session))[0], 404)
        self.assertIsNotNone(self.server.media_path('C02'))
        self.assertIsNotNone(self.server.media_path('S1U020'))
        for motion in ('C01', 'C03', 'C04', 'C05', 'C06', 'C07', 'C08', 'C09'):
            self.assertIsNone(self.server.media_path(motion))
            self.assertEqual(self.request('/api/media/' + motion)[0], 401)

    def test_relative_folder_ids_case_and_conflicts(self):
        self.stop()
        for motion in ('S1U001', 'S1U002', 'S1U003'):
            (self.media / f'{motion}.mp4').unlink()
        for folder, name in (('s1u001/run_01', 'video.mp4'),
                             ('S1U002', 'S1U003.webm'), ('S1U004', 'other.mp4')):
            directory = self.media / folder
            directory.mkdir(parents=True)
            (directory / name).write_bytes(FAKE_MP4)
        with self.assertLogs('src.survey_server', level='WARNING'):
            self.start()
        self.assertIsNotNone(self.server.media_path('S1U001'))
        for motion in ('S1U002', 'S1U003', 'S1U004'):
            self.assertIsNone(self.server.media_path(motion))

    def test_missing_or_removed_media_never_accepts_answers(self):
        trial = self.begin()['trials'][0]
        (self.media / f'{trial["motion_b"]}.mp4').unlink()
        self.assertEqual(self.answer(trial)[0], 409)
        self.assertEqual(self.session()['answers'], {})
        self.assertEqual(self.request(trial['media_b_url'])[0], 404)
        self.stop()
        self.start(media=False)
        self.assertEqual(self.request('/api/context')[2]['mediaRegistered'], 0)
        self.assertEqual(self.answer()[0], 409)

    def test_removed_media_prevents_completion_even_after_six_answers(self):
        trial = self.begin()['trials'][0]
        self.fill()
        (self.media / f'{trial["motion_a"]}.mp4').unlink()
        self.assertEqual(self.complete()[0], 409)
        self.assertEqual(self.session()['completed_sessions'], 0)
        self.assertEqual(len(self.session()['answers']), 6)

    def test_media_registry_cannot_point_outside_configured_directory(self):
        trial = self.begin()['trials'][0]
        outside = self.root / 'private.mp4'
        outside.write_bytes(b'PRIVATE TEST DATA')
        self.server.media[trial['motion_a']] = outside
        self.assertEqual(self.request(trial['media_a_url'])[0], 404)
        self.assertEqual(self.answer()[0], 409)

    def test_client_flags_options_replays_and_untrusted_fields_are_strict(self):
        trial = self.begin()['trials'][0]
        for change in ({'video_a_completed': False}, {'video_b_completed': 1}, {'watched_a': False},
                       {'video_b_completed': 'true'}, {'raw_choice': None}, {'raw_choice': 'tie'},
                       {'raw_choice': ['A_strong']}, {'winner_motion_id': 'spoof'}, {'participant_id': 'P002'},
                       {'replay_count_a': -1}, {'replay_count_b': True}, {'response_ms': '200'}, {'response_ms': 1.5}):
            self.assertEqual(self.answer(**change)[0], 400, change)
        self.assertEqual(self.session()['answers'], {})
        for choice, binary in (('A_strong', 'A'), ('A_slight', 'A'), ('B_slight', 'B'), ('B_strong', 'B')):
            status, _, result = self.answer(raw_choice=choice)
            self.assertEqual(status, 200)
            self.assertEqual(result['answer']['binary_choice'], binary)
            self.assertEqual(result['answer']['winner_motion_id'], trial['motion_a'] if binary == 'A' else trial['motion_b'])
            self.assertEqual(result['answer']['teacher_updates'], 1)
        self.assertEqual(len(self.session()['answers']), 1)

    def test_post_origin_json_size_and_malformed_requests(self):
        for origin in ('https://example.com', 'null', f'http://evil.local:{self.port}'):
            self.assertEqual(self.request('/api/session/start', 'POST', {}, self.tokens['P001'],
                                         headers={'Origin': origin})[0], 403)
        self.assertEqual(self.request('/api/session/start', 'POST', {}, self.tokens['P001'],
            headers={'Host': f'evil.local:{self.port}', 'Origin': f'http://evil.local:{self.port}'})[0], 403)
        self.assertEqual(self.request('/api/session/start', 'POST', {}, self.tokens['P001'],
            headers={'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request('/api/session/start', 'POST', {}, self.tokens['P001'],
            headers={'Content-Type': 'application/json; charset=iso-8859-1'})[0], 415)
        for body in (b'{', b'[]', b'null', b'\xff'):
            self.assertEqual(self.request('/api/session/start', 'POST', token=self.tokens['P001'],
                raw=body, headers={'Content-Type': 'application/json'})[0], 400)
        self.assertEqual(self.request('/api/session/start', 'POST', token=self.tokens['P001'],
            raw=b'x' * (MAX_BODY + 1), headers={'Content-Type': 'application/json'})[0], 413)
        self.assertEqual(self.request('/api/session/start', 'POST', {'participant_id': 'P002'}, self.tokens['P001'])[0], 400)
        self.assertEqual(self.db_counts(), (20, 0, 0, 0))
        self.assertEqual(self.request('/api/session/start', 'POST', {}, self.tokens['P001'],
            headers={'Origin': f'http://127.0.0.1:{self.port}'})[0], 200)

    def test_concurrent_upserts_and_completions_are_atomic(self):
        trial = self.begin()['trials'][0]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda i: self.answer(trial, raw_choice='A_strong' if i % 2 else 'B_slight')[0], range(12)))
        self.assertEqual(results, [200] * 12)
        self.assertEqual(len(self.session()['answers']), 1)
        self.fill()
        sid = self.session()['session_id']
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(list(pool.map(lambda _: self.complete(sid)[0], range(12))), [200] * 12)
        self.assertEqual(self.session()['completed_sessions'], 1)
        self.assertEqual(self.db_counts(), (20, 1, 6, 6))

    def test_answer_completion_race_never_changes_finalized_rows(self):
        self.begin()
        self.fill()
        sid = self.session()['session_id']
        payload = self.payload(raw_choice='B_strong')
        def race(index):
            return self.complete(sid)[0] if index % 2 else self.request('/api/answer', 'POST', payload, self.tokens['P001'])[0]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(race, range(12)))
        self.assertTrue(all(code in (200, 409) for code in results))
        self.assertEqual(results[1::2], [200] * 6)
        exported = self.request('/api/export.csv', token=self.admin_token)[2]
        self.assertEqual(self.request('/api/answer', 'POST', payload, self.tokens['P001'])[0], 409)
        self.assertEqual(exported, self.request('/api/export.csv', token=self.admin_token)[2])

    def test_old_fixed_database_untouched_and_catalog_policy_pinned(self):
        self.stop()
        old_db = self.root / 'local/survey/survey.sqlite3'
        old_db.write_bytes(b'OLD FIXED DRAFT SENTINEL')
        self.start()
        self.assertEqual(old_db.read_bytes(), b'OLD FIXED DRAFT SENTINEL')
        self.stop()
        with patch.object(dynamic_allocation, 'POLICY', {'test': 'different policy'}, create=True):
            with self.assertRaisesRegex(ValueError, 'catalog or allocation policy changed'):
                make_server(self.root, port=0)
        self.start()
        self.stop()
        path = self.root / 'data/stimuli.json'
        rows = json.loads(path.read_text(encoding='utf-8'))
        rows[0]['stimulus_id'] = 'CHANGED_SYNTHETIC_TEST_STIMULUS'
        path.write_text(json.dumps(rows), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'catalog or allocation policy changed'):
            make_server(self.root, port=0)
        self.assertEqual(old_db.read_bytes(), b'OLD FIXED DRAFT SENTINEL')

    def test_symlinks_cannot_expose_outside_media_or_static(self):
        outside = self.root / 'private.txt'
        outside.write_text('PRIVATE TEST SECRET', encoding='utf-8')
        link = self.media / 'C28.mp4'
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest('Creating symlinks requires OS privileges')
        self.stop()
        self.start()
        self.assertIsNone(self.server.media_path('C28'))
        self.assertEqual(self.request('/api/media/C28')[0], 401)
        js = self.root / 'survey_site/app.js'
        js.unlink()
        js.symlink_to(outside)
        self.assertEqual(self.request('/app.js')[0], 404)
        trial = self.begin()['trials'][0]
        registered = self.media / f'{trial["motion_a"]}.mp4'
        registered.unlink()
        registered.symlink_to(outside)
        self.assertEqual(self.request(trial['media_a_url'])[0], 404)
        self.assertEqual(self.answer()[0], 409)


if __name__ == '__main__':
    unittest.main()
