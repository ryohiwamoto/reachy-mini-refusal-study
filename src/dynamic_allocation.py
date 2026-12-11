"""Pure next-six DRAFT sampling; no files, ratings, collection, or frozen split.

History is a snapshot with ONE row per assigned trial, not an event log. Change
its status in place on completion/release. Assigned reservations and completions
count toward effective exposure; releases do not. All three statuses permanently
ban that participant's unordered pair, across objectives and session indices.

The caller must atomically read history, allocate and reserve the whole batch.
Persist that batch under a session ID and return it verbatim on resume: calling
allocate again is NOT a resume operation. There is no participant/session limit.
The finite pair set and the twelve-distinct-clips requirement can exhaust it.
"""

from functools import lru_cache
import json
import random


DEFAULT_SEED = 20261211
OBJECTIVES = ('H', 'E')
STATUSES = ('assigned', 'completed', 'released')


class ExhaustedAllocation(ValueError):
    """No matching of six unused participant pairs with twelve distinct clips."""


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _prepare(catalog, history, participant_id=None):
    if not isinstance(catalog, list) or not catalog:
        raise ValueError('catalog must be a nonempty list')
    stimuli = {}
    for row in catalog:
        if (not isinstance(row, dict) or not _text(row.get('motion_id'))
                or not _text(row.get('stimulus_id'))):
            raise ValueError('catalog needs nonempty motion_id and stimulus_id strings')
        if row['motion_id'] in stimuli or row['stimulus_id'] in stimuli.values():
            raise ValueError('Duplicate catalog motion_id or stimulus_id')
        stimuli[row['motion_id']] = row['stimulus_id']
    ids = sorted(stimuli)
    lookup = {motion: i for i, motion in enumerate(ids)}
    n = len(ids)
    assigned = [[0] * n for _ in OBJECTIVES]
    completed = [[0] * n for _ in OBJECTIVES]
    side_a, side_b = [[0] * n for _ in OBJECTIVES], [[0] * n for _ in OBJECTIVES]
    effective = [[0] * n for _ in OBJECTIVES]
    opponents, person_clips, pair_uses, forbidden = [set() for _ in ids], [0] * n, {}, set()
    totals = dict.fromkeys(STATUSES, 0)
    if not isinstance(history, list):
        raise ValueError('history must be a flat list of current trial records')
    for row in history:
        if not isinstance(row, dict):
            raise ValueError('history entries must be objects')
        pid, objective, status = row.get('participant_id'), row.get('objective'), row.get('status', 'assigned')
        a, b = row.get('motion_a'), row.get('motion_b')
        if (not _text(pid) or objective not in OBJECTIVES or status not in STATUSES
                or not isinstance(a, str) or not isinstance(b, str)
                or a not in lookup or b not in lookup or a == b):
            raise ValueError('Invalid history participant, objective, status, or catalog endpoints')
        a, b = lookup[a], lookup[b]
        edge = tuple(sorted((a, b)))
        totals[status] += 1
        if pid == participant_id:
            forbidden.add(edge)
        if status == 'released':
            continue
        o = OBJECTIVES.index(objective)
        counts = assigned if status == 'assigned' else completed
        for node in (a, b):
            counts[o][node] += 1
            effective[o][node] += 1
            if pid == participant_id:
                person_clips[node] += 1
        side_a[o][a] += 1
        side_b[o][b] += 1
        opponents[a].add(b)
        opponents[b].add(a)
        pair_uses[edge] = pair_uses.get(edge, 0) + 1
    return dict(ids=ids, stimuli=stimuli, assigned=assigned, completed=completed,
                effective=effective, side_a=side_a, side_b=side_b, opponents=opponents,
                person_clips=person_clips, pair_uses=pair_uses, forbidden=forbidden, totals=totals)


def _orientation(state, o, a, b, rng):
    da = state['side_a'][o][a] - state['side_b'][o][a]
    db = state['side_a'][o][b] - state['side_b'][o][b]
    # Marginal sum of squared per-motion A-minus-B imbalances.
    forward, reverse = 2 * (da - db) + 2, 2 * (db - da) + 2
    if forward > reverse or (forward == reverse and rng.randrange(2)):
        a, b = b, a
    return a, b


def _best_edge(state, o, available, rng):
    effective = state['effective'][o]
    imbalance = [a - b for a, b in zip(state['side_a'][o], state['side_b'][o])]
    forbidden, pair_uses, person_clips = state['forbidden'], state['pair_uses'], state['person_clips']
    ordered = sorted(available, key=lambda i: (effective[i], i))
    best, best_score, ties = None, None, 0
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            primary = (effective[a] + effective[b], max(effective[a], effective[b]))
            if best_score is not None and primary[0] > best_score[0]:
                break
            edge = (a, b) if a < b else (b, a)
            if edge in forbidden:
                continue
            if best_score is not None and primary > best_score[:2]:
                continue
            uses = pair_uses.get(edge, 0)
            score = (*primary, 2 - 2 * abs(imbalance[a] - imbalance[b]), int(uses > 0), uses,
                     person_clips[a] + person_clips[b])
            if best_score is None or score < best_score:
                best, best_score, ties = edge, score, 1
            elif score == best_score:
                ties += 1
                if rng.randrange(ties) == 0:
                    best = edge
    return best


def _matching_six(state, rng):
    """Exact feasibility fallback, not a claim of optimal exposure/information.

    Branch on matching a vertex to each neighbor, or leaving it unmatched.
    Isolates and insufficient vertex counts prune immediately. Neighbors with
    identical remaining neighborhoods are interchangeable, so only one is tried;
    this avoids enumerating every leaf of a large deficient star/bipartite graph.
    Memoized failed subproblems ensure failure means no admissible batch, not a
    greedy dead end. This rare near-exhaustion path can be slower than sampling.
    """
    n = len(state['ids'])
    adjacency = [0] * n
    for a in range(n):
        for b in range(a + 1, n):
            if (a, b) not in state['forbidden']:
                adjacency[a] |= 1 << b
                adjacency[b] |= 1 << a
    ranks = [rng.random() for _ in range(n)]

    def nodes(mask):
        while mask:
            bit = mask & -mask
            yield bit.bit_length() - 1
            mask ^= bit

    @lru_cache(maxsize=None)
    def search(mask, needed):
        if needed == 0:
            return ()
        active = [v for v in nodes(mask) if adjacency[v] & mask]
        if len(active) < 2 * needed:
            return None
        mask = sum(1 << v for v in active)
        v = min(active, key=lambda x: (-(adjacency[x] & mask).bit_count(), ranks[x]))
        rest = mask & ~(1 << v)
        neighbors = sorted(nodes(adjacency[v] & rest), key=lambda x: (
            sum(state['effective'][o][x] for o in range(2)), ranks[x]))
        tried = set()
        for neighbor in neighbors:
            signature = adjacency[neighbor] & mask
            if signature in tried:
                continue
            tried.add(signature)
            result = search(rest & ~(1 << neighbor), needed - 1)
            if result is not None:
                return (tuple(sorted((v, neighbor))),) + result
        return search(rest, needed)

    return search((1 << n) - 1, 6)


def allocate(catalog, history, participant_id, session_index, seed=DEFAULT_SEED):
    """Return six unstamped trial dicts, H3/E3, using all catalog candidates.

    Greedy lexicographic score: effective endpoint sum, maximum endpoint count,
    A/B imbalance cost, global pair novelty/use count, participant clip exposure.
    Ties use a local seeded PRNG. No score uses choices, winners or fitted models.
    Every chosen clip is removed for the entire batch. If greedy gets stuck, an
    exact six-edge matching search retries feasibility on the original graph.
    Balance is approximate, not range<=1, and not globally optimal. Block order
    alternates by session with a stable participant parity; no fixed cohort size.
    """
    if (not _text(participant_id) or type(session_index) is not int or session_index < 1
            or type(seed) is not int or abs(seed) > 2**53 - 1 or session_index > 2**53 - 1):
        raise ValueError('Need participant_id, positive safe integer session_index, and safe integer seed')
    state = _prepare(catalog, history, participant_id)
    rng = random.Random(json.dumps([seed, participant_id, session_index], ensure_ascii=False))
    first = (sum(map(ord, participant_id)) + session_index - 1) % 2
    objectives = [first] * 3 + [1 - first] * 3
    available, selected = set(range(len(state['ids']))), []
    for o in objectives:
        edge = _best_edge(state, o, available, rng)
        if edge is None:
            selected = _matching_six(state, rng)
            if selected is None:
                total = len(catalog) * (len(catalog) - 1) // 2
                raise ExhaustedAllocation(
                    f'No admissible six-pair batch for {participant_id!r}: need twelve distinct clips; '
                    f'{len(state["forbidden"])} of {total} unordered pairs permanently used. '
                    'Released pairs remain forbidden; remaining edges may lack a six-edge matching.')
            break
        selected.append(edge)
        available.difference_update(edge)
    result = []
    for o, (a, b) in zip(objectives, selected):
        a, b = _orientation(state, o, a, b, rng)
        ma, mb = state['ids'][a], state['ids'][b]
        result.append(dict(objective=OBJECTIVES[o], motion_a=ma, motion_b=mb,
                           stimulus_a=state['stimuli'][ma], stimulus_b=state['stimuli'][mb],
                           pair_id=json.dumps(sorted((ma, mb)), ensure_ascii=False, separators=(',', ':'))))
    return result


def audit(catalog, history):
    """Aggregate only: assigned means active reservations, separate from completed.

    A/B and distinct opponents include assigned+completed, never released. Gaps
    include zero-exposure catalog entries. No participant identifiers are emitted.
    """
    state = _prepare(catalog, history)
    rows = []
    for i, motion in enumerate(state['ids']):
        row = dict(id=motion, A=sum(state['side_a'][o][i] for o in range(2)),
                   B=sum(state['side_b'][o][i] for o in range(2)), opponents=len(state['opponents'][i]))
        for o, name in enumerate(OBJECTIVES):
            row.update({name + '_assigned': state['assigned'][o][i],
                        name + '_completed': state['completed'][o][i],
                        name + '_effective': state['effective'][o][i],
                        name + '_A': state['side_a'][o][i], name + '_B': state['side_b'][o][i]})
        rows.append(row)
    result = dict(motion_ids=list(state['ids']), rows=rows, trial_counts=dict(state['totals']),
                  effective_trials=state['totals']['assigned'] + state['totals']['completed'],
                  distinct_effective_pairs=len(state['pair_uses']),
                  status='DRAFT_NOT_COLLECTION_READY', collection_enabled=False)
    for o, name in enumerate(OBJECTIVES):
        for label, counts in (('effective', state['effective']), ('completed', state['completed'])):
            result[f'{label}_gap_{name}'] = max(counts[o]) - min(counts[o])
    return result
