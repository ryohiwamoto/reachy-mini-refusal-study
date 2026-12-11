"""Offline invariant tests, synthetic histories only; no server or generated data."""

from collections import Counter, defaultdict
from copy import deepcopy
from functools import lru_cache
from itertools import combinations
import json
from pathlib import Path
import random
import shutil
import subprocess
import unittest

from src.dynamic_allocation import ExhaustedAllocation, allocate, audit


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')
JS_PATH = ROOT / 'survey_site/allocator.js'
NODE_RUNNER = r"""
const fs = require('fs'), assert = require('assert'), vm = require('vm');
const path = process.argv[1], api = require(path);
function run(q) {
  try {
    let value;
    if (q.op === 'exports') {
      const sandbox = {window:{}, module:{exports:{}}};
      vm.runInNewContext(fs.readFileSync(path, 'utf8'), sandbox);
      value = ['allocate','audit','ExhaustedAllocation'].every(k =>
        typeof sandbox.window.ReachyAllocation[k] === 'function' &&
        sandbox.window.ReachyAllocation[k] === sandbox.module.exports[k]);
    } else if (q.op === 'audit') value = api.audit(q.catalog, q.history);
    else if (q.op === 'simulate') {
      const history = [], seen = new Map(), first = new Map();
      for (const [pid, index, status] of q.requests) {
        const before = JSON.stringify(history);
        const batch = api.allocate(q.catalog, history, pid, index, q.seed);
        assert.equal(JSON.stringify(history), before);
        assert.equal(batch.length, 6);
        assert.equal(batch.filter(t => t.objective === 'H').length, 3);
        assert.equal(new Set(batch.flatMap(t => [t.motion_a,t.motion_b])).size, 12);
        if (first.has(pid)) assert.notEqual(first.get(pid), batch[0].objective);
        first.set(pid, batch[0].objective);
        const pairs = seen.get(pid) || new Set(); seen.set(pid, pairs);
        for (const t of batch) {
          assert.equal(t.pair_id, JSON.stringify([t.motion_a,t.motion_b].sort()));
          assert(!pairs.has(t.pair_id)); pairs.add(t.pair_id);
          assert.equal(q.catalog.find(m => m.motion_id === t.motion_a).stimulus_id, t.stimulus_a);
          history.push({...t, participant_id:pid, status});
        }
      }
      value = {audit:api.audit(q.catalog, history), trials:history.length};
    } else {
      const before = JSON.stringify([q.catalog,q.history]);
      value = api.allocate(q.catalog, q.history, q.pid, q.index, q.seed);
      assert.equal(JSON.stringify([q.catalog,q.history]), before);
    }
    return {ok:true, value};
  } catch (e) { return {ok:false, name:e.name, message:e.message}; }
}
const request = JSON.parse(fs.readFileSync(0, 'utf8'));
console.log(JSON.stringify(Array.isArray(request) ? request.map(run) : run(request)));
"""


def pair(trial):
    return tuple(sorted((trial['motion_a'], trial['motion_b'])))


def record(a, b, pid='other', objective='H', status='assigned'):
    return dict(participant_id=pid, objective=objective, motion_a=a, motion_b=b, status=status)


def restrict(catalog, allowed, pid='person'):
    """Release every edge except an explicit graph: releases still ban pairs."""
    allowed = {tuple(sorted(edge)) for edge in allowed}
    return [record(a, b, pid, status='released')
            for a, b in combinations(sorted(m['motion_id'] for m in catalog), 2)
            if (a, b) not in allowed]


class DynamicAllocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stimuli = json.loads((ROOT / 'data/stimuli.json').read_text(encoding='utf-8'))
        cls.catalog = sorted([dict(motion_id=s['motion_id'], stimulus_id=s['stimulus_id'])
                              for s in stimuli if s['script_id'] == 'S1'], key=lambda m: m['motion_id'])
        assert len(cls.catalog) == 336

    def js_raw(self, value):
        if NODE is None:
            self.skipTest('Node.js unavailable; JS conformance tests require Node')
        result = subprocess.run([NODE, '-e', NODE_RUNNER, str(JS_PATH)],
                                input=json.dumps(value), capture_output=True, text=True,
                                encoding='utf-8', timeout=180)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def js(self, value):
        result = self.js_raw(value)
        self.assertTrue(result['ok'], result)
        return result['value']

    def request(self, catalog=None, history=None, pid='person', index=1, seed=20261211, op='allocate'):
        return dict(op=op, catalog=self.catalog if catalog is None else catalog,
                    history=[] if history is None else history, pid=pid, index=index, seed=seed)

    def assert_batch(self, batch, catalog, history, pid):
        self.assertEqual(len(batch), 6)
        self.assertEqual(Counter(t['objective'] for t in batch), Counter(H=3, E=3))
        self.assertEqual(len({m for t in batch for m in pair(t)}), 12)
        self.assertIn([t['objective'] for t in batch], [['H'] * 3 + ['E'] * 3, ['E'] * 3 + ['H'] * 3])
        forbidden = {pair(t) for t in history if t['participant_id'] == pid}
        mapping = {r['motion_id']: r['stimulus_id'] for r in catalog}
        for trial in batch:
            self.assertNotIn(pair(trial), forbidden)
            self.assertEqual(json.loads(trial['pair_id']), list(pair(trial)))
            self.assertEqual(trial['stimulus_a'], mapping[trial['motion_a']])
            self.assertEqual(trial['stimulus_b'], mapping[trial['motion_b']])
            self.assertEqual(set(trial), {'objective', 'pair_id', 'motion_a', 'motion_b', 'stimulus_a', 'stimulus_b'})

    def test_next_six_no_fixed_cohort_or_session_limit(self):
        for pid in ('P001', 'new-person-1001'):
            previous = None
            for index in (30, 31, 32):
                batches = {'python': allocate(self.catalog, [], pid, index),
                           'js': self.js(self.request(pid=pid, index=index))}
                for label, batch in batches.items():
                    with self.subTest(pid=pid, index=index, implementation=label):
                        self.assert_batch(batch, self.catalog, [], pid)
                        if previous is not None:
                            self.assertNotEqual(previous[label], batch[0]['objective'])
                previous = {label: batch[0]['objective'] for label, batch in batches.items()}

    def test_determinism_input_purity_and_feedback_independence(self):
        catalog = self.catalog[:16]
        history = [record(catalog[0]['motion_id'], catalog[1]['motion_id'])]
        original = deepcopy((catalog, history))
        expected = allocate(catalog, history, 'person', 40, seed=11)
        changed = deepcopy(history)
        changed[0].update(winner='arbitrary', raw_choice='B_strong', rating=1e9, model_score=-999)
        self.assertEqual(expected, allocate(catalog[::-1], changed, 'person', 40, seed=11))
        self.assertEqual((catalog, history), original)
        q = self.request(catalog, history, index=40, seed=11)
        first = self.js(q)
        self.assertEqual(first, self.js(q))
        q.update(catalog=catalog[::-1], history=changed)
        self.assertEqual(first, self.js(q))
        self.assertNotEqual(first, self.js(dict(q, seed=12)))

    def test_audit_reservations_completions_releases_and_zeros(self):
        catalog = self.catalog[:16]
        a, b, c, d = [m['motion_id'] for m in catalog[:4]]
        history = [record(a, b), record(b, c, objective='E', status='completed'),
                   record(a, d, status='released'), record(c, a, objective='E')]
        del history[-1]['status']
        result = audit(catalog, history)
        self.assertEqual(result, self.js(self.request(catalog, history, op='audit')))
        rows = {r['id']: r for r in result['rows']}
        self.assertEqual(result['trial_counts'], dict(assigned=2, completed=1, released=1))
        self.assertEqual(result['effective_trials'], 3)
        self.assertEqual(rows[a]['H_assigned'], 1)
        self.assertEqual(rows[a]['E_assigned'], 1)
        self.assertEqual(rows[b]['E_completed'], 1)
        self.assertEqual(rows[d]['A'] + rows[d]['B'], 0)
        self.assertEqual(rows[a]['opponents'], 2)
        self.assertEqual((result['effective_gap_E'], result['completed_gap_E']), (2, 1))
        self.assertNotIn('participant_id', json.dumps(result))
        self.assertFalse(result['collection_enabled'])
        empty = audit(catalog, [])
        self.assertTrue(all(empty[k] == 0 for k in ('effective_gap_H', 'effective_gap_E', 'completed_gap_H', 'completed_gap_E')))

    def test_completed_and_assigned_have_equal_effective_allocation_weight(self):
        catalog = self.catalog[:16]
        a, b = [m['motion_id'] for m in catalog[:2]]
        reserved = [record(a, b, status='assigned')]
        completed = [record(a, b, status='completed')]
        self.assertEqual(allocate(catalog, reserved, 'person', 1), allocate(catalog, completed, 'person', 1))
        self.assertEqual(self.js(self.request(catalog, reserved)), self.js(self.request(catalog, completed)))
        for history in (reserved, completed):
            self.assertEqual(audit(catalog, history)['effective_gap_H'], 1)

    def test_all_statuses_ban_reversed_pair_across_objectives_forever(self):
        catalog = self.catalog[:16]
        ids = [r['motion_id'] for r in catalog]
        history = [record(ids[i + 1], ids[i], pid='person', objective='E', status=status)
                   for i, status in enumerate(('assigned', 'completed', 'released'))]
        for batch in (allocate(catalog, history, 'person', 5000), self.js(self.request(catalog, history, index=5000))):
            self.assert_batch(batch, catalog, history, 'person')

    def test_effective_endpoint_exposure_is_primary_over_other_preferences(self):
        catalog = self.catalog[:24]
        ids = [r['motion_id'] for r in catalog]
        history = [record(ids[i], ids[i + 1], pid='person' if i % 3 else 'other',
                          objective='H' if i % 2 else 'E', status='completed') for i in range(0, 18, 2)]
        counts = {row['id']: row for row in audit(catalog, history)['rows']}
        forbidden = {pair(t) for t in history if t['participant_id'] == 'person'}
        uses = Counter(pair(t) for t in history)
        person_clips = Counter(m for t in history if t['participant_id'] == 'person' for m in pair(t))
        for batch in (allocate(catalog, history, 'person', 1), self.js(self.request(catalog, history))):
            available = set(ids)
            for trial in batch:
                o = trial['objective']
                def primary(edge):
                    values = [counts[m][o + '_effective'] for m in edge]
                    return sum(values), max(values)
                def score(edge):
                    a, b = edge
                    da, db = (counts[m][o + '_A'] - counts[m][o + '_B'] for m in edge)
                    return (*primary(edge), 2 - 2 * abs(da - db), int(uses[edge] > 0), uses[edge],
                            person_clips[a] + person_clips[b])
                candidates = [edge for edge in combinations(sorted(available), 2) if edge not in forbidden]
                self.assertEqual(primary(pair(trial)), min(map(primary, candidates)))
                self.assertEqual(score(pair(trial)), min(map(score, candidates)))
                a, b = trial['motion_a'], trial['motion_b']
                da, db = (counts[m][o + '_A'] - counts[m][o + '_B'] for m in (a, b))
                self.assertLessEqual(2 * (da - db) + 2, 2 * (db - da) + 2)
                available.difference_update(pair(trial))

    def test_exact_fallback_escapes_exposure_greedy_dead_end(self):
        catalog = self.catalog[:12]
        ids = [r['motion_id'] for r in catalog]
        allowed = [(ids[0], ids[1]), (ids[1], ids[2]), (ids[2], ids[3])]
        allowed += [(ids[i], ids[i + 1]) for i in range(4, 12, 2)]
        history = restrict(catalog, allowed)
        history += [record(ids[0], ids[3], objective=o) for o in ('H', 'E')]
        expected = {tuple(ids[i:i + 2]) for i in range(0, 12, 2)}
        for batch in (allocate(catalog, history, 'person', 1), self.js(self.request(catalog, history))):
            self.assert_batch(batch, catalog, history, 'person')
            self.assertEqual({pair(t) for t in batch}, expected)

    def test_exhaustion_is_informative_and_never_repeats(self):
        catalog = self.catalog[:14]
        ids = [r['motion_id'] for r in catalog]
        allowed = list((a, b) for a in ids[:5] for b in ids[5:])  # K5,9: at most five edges in a matching.
        for history in (restrict(catalog, []), restrict(catalog, allowed)):
            before = deepcopy(history)
            with self.assertRaisesRegex(ExhaustedAllocation, 'twelve distinct clips.*permanently used'):
                allocate(catalog, history, 'person', 1)
            error = self.js_raw(self.request(catalog, history))
            self.assertFalse(error['ok'])
            self.assertEqual(error['name'], 'ExhaustedAllocation')
            self.assertIn('permanently used', error['message'])
            self.assertEqual(before, history)
        with self.assertRaises(ExhaustedAllocation):
            allocate(catalog[:11], [], 'person', 1)

    def test_pair_repeats_across_people_are_allowed(self):
        catalog = self.catalog[:12]
        ids = [r['motion_id'] for r in catalog]
        allowed = [tuple(ids[i:i + 2]) for i in range(0, 12, 2)]
        history = restrict(catalog, allowed, 'person') + restrict(catalog, allowed, 'other')
        history += [record(a, b, pid='other', status='completed') for a, b in allowed]
        for batch in (allocate(catalog, history, 'person', 1), self.js(self.request(catalog, history))):
            self.assertEqual({pair(t) for t in batch}, set(allowed))

    def test_small_graph_feasibility_matches_independent_bruteforce(self):
        catalog = self.catalog[:12]
        ids = [r['motion_id'] for r in catalog]
        rng, cases, expectations = random.Random(514), [], []
        for _ in range(16):
            allowed = {edge for edge in combinations(ids, 2) if rng.random() < .22}
            @lru_cache(None)
            def maximum(remaining):
                if not remaining:
                    return 0
                a, rest = remaining[0], remaining[1:]
                return max([maximum(rest)] + [1 + maximum(tuple(m for m in rest if m != b))
                           for b in rest if (a, b) in allowed])
            feasible = maximum(tuple(ids)) >= 6
            history = restrict(catalog, allowed)
            try:
                batch = allocate(catalog, history, 'person', 1)
                self.assertTrue(feasible)
                self.assert_batch(batch, catalog, history, 'person')
            except ExhaustedAllocation:
                self.assertFalse(feasible)
            cases.append(self.request(catalog, history))
            expectations.append(feasible)
        results = self.js_raw(cases)
        for result, feasible in zip(results, expectations):
            self.assertEqual(result['ok'], feasible, result)

    def test_invalid_inputs_fail_closed_in_both_languages(self):
        cases = [self.request(catalog=[]), self.request(catalog=self.catalog[:1] * 2),
                 self.request(index=0), self.request(index=True), self.request(pid=''),
                 self.request(history=[record('UNKNOWN', 'C01')]),
                 self.request(history=[record('C01', 'C02', status='bad')]),
                 self.request(history=[record('C01', 'C01')])]
        for q in cases:
            with self.assertRaises(ValueError):
                allocate(q['catalog'], q['history'], q['pid'], q['index'], q['seed'])
        self.assertTrue(all(not r['ok'] for r in self.js_raw(cases)))

    def test_umd_and_commonjs_exports(self):
        self.assertTrue(self.js(dict(op='exports')))

    def test_caller_preserves_reserved_session_on_resume(self):
        # This tiny caller models the required transaction/session cache contract;
        # the allocator itself deliberately neither stores sessions nor resumes.
        catalog, history, sessions = self.catalog[:24], [], {}
        def get_session(pid, index):
            key = (pid, index)
            if key not in sessions:
                sessions[key] = allocate(catalog, history, pid, index)
                history.extend(dict(t, participant_id=pid, status='assigned') for t in sessions[key])
            return deepcopy(sessions[key])
        initial = get_session('person', 1)
        self.assertEqual(audit(catalog, history)['trial_counts']['assigned'], 6)
        get_session('other', 1)
        before = deepcopy(history)
        self.assertEqual(initial, get_session('person', 1))
        self.assertEqual(before, history)
        for row in history[:6]:
            row['status'] = 'completed'
        result = audit(catalog, history)
        self.assertEqual(result['trial_counts'], dict(assigned=6, completed=6, released=0))

    def test_many_sessions_and_variable_participation_measured_gaps(self):
        scenarios = {
            'twenty_people_five_rounds': [(f'P{p:03d}', r, 'completed') for r in range(1, 6) for p in range(20)],
            'single_person_thirty_rounds': [('solo', r, 'completed') for r in range(1, 31)],
            'variable_participation': [(f'V{p:03d}', r, 'released' if r % 5 == 0 else
                                      'assigned' if r % 3 == 0 else 'completed')
                                     for r in range(1, 9) for p in range(8) if r <= p + 1],
        }
        for label, requests in scenarios.items():
            history, seen = [], defaultdict(set)
            for pid, index, status in requests:
                batch = allocate(self.catalog, history, pid, index)
                self.assert_batch(batch, self.catalog, history, pid)
                for t in batch:
                    self.assertNotIn(pair(t), seen[pid])
                    seen[pid].add(pair(t))
                    history.append(dict(t, participant_id=pid, status=status))
            py = audit(self.catalog, history)
            js = self.js(dict(op='simulate', catalog=self.catalog, requests=requests, seed=20261211))['audit']
            for implementation, result in [('python', py), ('js', js)]:
                gaps = {k: result[k] for k in ('effective_gap_H', 'effective_gap_E', 'completed_gap_H', 'completed_gap_E')}
                print(f'{label}/{implementation} measured gaps: {gaps}', flush=True)
                # A loose regression guard for these fixtures, NOT a universal
                # range<=1 promise. Completion gaps may exceed effective gaps.
                self.assertLessEqual(max(result['effective_gap_H'], result['effective_gap_E']), 4, gaps)
                self.assertEqual(result['effective_trials'], sum(s != 'released' for _, _, s in requests) * 6)


if __name__ == '__main__':
    unittest.main()
