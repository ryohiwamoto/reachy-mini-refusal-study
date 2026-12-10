"""Reproducible geometric draft only; no robot I/O or participant data."""
import itertools
import numpy as np

SEED = 20261211
COMMON_COUNT = 28
UNIQUE_PER_SCRIPT = 308
SCRIPT_COUNT = COMMON_COUNT + UNIQUE_PER_SCRIPT
MOTION_COUNT = COMMON_COUNT + 3 * UNIQUE_PER_SCRIPT
VIDEO_COUNT = 3 * SCRIPT_COUNT
PARAMETERS = ['x', 'y', 'z', 'Roll', 'Pitch', 'Yaw', 'body_yaw',
              'right_antenna', 'left_antenna']
LEVELS = {p: ([0, .5, 1, 1.5] if p in ('x', 'y') else
              [0, .25, .5, .75, 1, 1.25, 1.5]) for p in PARAMETERS}
SIZE = np.array([len(LEVELS[p]) for p in PARAMETERS])
PAIRS = list(itertools.combinations(range(9), 2))


def improve(a, fixed, rng, steps=18000):
    """Column swaps preserve exact margins and reduce two-way cell imbalance."""
    n = len(a)
    counts = {(j, k): np.bincount(a[:, j] * SIZE[k] + a[:, k],
                                 minlength=int(SIZE[j] * SIZE[k])).astype(float)
              for j, k in PAIRS}
    targets = {(j, k): np.outer(np.bincount(a[:, j], minlength=int(SIZE[j])),
                               np.bincount(a[:, k], minlength=int(SIZE[k]))).ravel() / n
               for j, k in PAIRS}
    for _ in range(steps):
        c = int(rng.integers(9))
        r, s = rng.choice(np.arange(fixed, n), 2, replace=False)
        u, v = a[r, c], a[s, c]
        if u == v:
            continue
        changes = []
        delta = 0.
        for d in range(9):
            if c == d:
                continue
            j, k = sorted((c, d))
            if c == j:
                old = [int(u * SIZE[k] + a[r, d]), int(v * SIZE[k] + a[s, d])]
                new = [int(v * SIZE[k] + a[r, d]), int(u * SIZE[k] + a[s, d])]
            else:
                old = [int(a[r, d] * SIZE[k] + u), int(a[s, d] * SIZE[k] + v)]
                new = [int(a[r, d] * SIZE[k] + v), int(a[s, d] * SIZE[k] + u)]
            indices, amounts = np.unique(old + new, return_inverse=True)
            change = np.bincount(amounts, weights=[-1, -1, 1, 1])
            current = counts[j, k][indices] - targets[j, k][indices]
            delta += float(np.sum((2 * current * change + change**2) /
                                  targets[j, k][indices]))
            changes.append(((j, k), indices, change))
        if delta < -1e-10:
            a[r, c], a[s, c] = v, u
            for key, indices, change in changes:
                counts[key][indices] += change
    return a


def metrics(a):
    x = np.column_stack([[LEVELS[p][int(i)] for i in a[:, j]]
                         for j, p in enumerate(PARAMETERS)])
    z = (x - .75) / .75
    basis = np.column_stack([np.ones(len(x)), z, z**2,
                             *[z[:, j] * z[:, k] for j, k in PAIRS]])
    sv = np.linalg.svd(basis, compute_uv=False)
    corr = np.corrcoef(x, rowvar=False)
    pair_cells = []
    for j, k in PAIRS:
        cells = np.bincount(a[:, j] * SIZE[k] + a[:, k],
                            minlength=int(SIZE[j] * SIZE[k]))
        pair_cells.append(dict(parameters=[PARAMETERS[j], PARAMETERS[k]],
                               shape=[int(SIZE[j]), int(SIZE[k])],
                               counts=cells.reshape(SIZE[j], SIZE[k]).tolist(),
                               minimum=int(cells.min()), maximum=int(cells.max()),
                               zero_cells=int(sum(cells == 0))))
    return dict(n=len(a), marginals={p: np.bincount(a[:, j], minlength=int(SIZE[j])).tolist()
                                    for j, p in enumerate(PARAMETERS)},
                correlation_matrix=corr.tolist(),
                maximum_absolute_off_diagonal_correlation=float(np.max(np.abs(corr - np.eye(9)))),
                quadratic_columns=55, quadratic_rank=int(np.linalg.matrix_rank(basis)),
                quadratic_condition_number=float(sv[0] / sv[-1]), pair_cells=pair_cells)


def generate():
    rng = np.random.default_rng(SEED)
    common = np.empty((COMMON_COUNT, 9), dtype=int)
    targets = []
    for j, p in enumerate(PARAMETERS):
        k = int(SIZE[j])
        assert COMMON_COUNT % k == UNIQUE_PER_SCRIPT % k == SCRIPT_COUNT % k == 0
        target = np.full(k, SCRIPT_COUNT // k)
        counts = np.full(k, COMMON_COUNT // k)
        common[0, j] = 0
        common[1, j] = LEVELS[p].index(1)
        counts[0] -= 1
        counts[LEVELS[p].index(1)] -= 1
        common[2:, j] = rng.permutation(np.repeat(np.arange(k), counts))
        targets.append(target)
    common = improve(common, 2, rng, steps=6000)
    blocks = []
    occupied = {tuple(row) for row in common}
    for script in ('S1', 'S2', 'S3'):
        for attempt in range(10):
            local = np.empty((UNIQUE_PER_SCRIPT, 9), dtype=int)
            for j in range(9):
                counts = targets[j] - np.bincount(common[:, j], minlength=int(SIZE[j]))
                local[:, j] = rng.permutation(np.repeat(np.arange(SIZE[j]), counts))
            block = improve(np.vstack([common, local]), COMMON_COUNT, rng)
            new = [tuple(row) for row in block[COMMON_COUNT:]]
            if len(set(new)) == UNIQUE_PER_SCRIPT and not occupied.intersection(new):
                break
        else:
            raise RuntimeError('Could not produce unique rows without weakening balance')
        blocks.append(block)
        occupied.update(new)
    motions, videos = [], []
    for i, row in enumerate(common, 1):
        motions.append(dict(motion_id=f'C{i:02}', scripts=['S1', 'S2', 'S3'],
                            scales={p: LEVELS[p][int(row[j])] for j, p in enumerate(PARAMETERS)}))
    for script, block in zip(('S1', 'S2', 'S3'), blocks):
        for i, row in enumerate(block[COMMON_COUNT:], 1):
            motions.append(dict(motion_id=f'{script}U{i:03}', scripts=[script],
                                scales={p: LEVELS[p][int(row[j])] for j, p in enumerate(PARAMETERS)}))
    for m in motions:
        m.update(status='GEOMETRIC_DRAFT_NOT_PHYSICALLY_VERIFIED', split='UNASSIGNED_NOT_APPROVED')
        for s in m['scripts']:
            videos.append(dict(stimulus_id=f'{s}_{m["motion_id"]}', script_id=s,
                               motion_id=m['motion_id'], file=f'{s}_{m["motion_id"]}_v01.mp4',
                               status='planned_not_recorded', split=m['split']))
    audit = dict(seed=SEED, algorithm='exact balanced margins plus greedy column-swap two-way balancing',
                 optimality_guarantee=False, physical_feasibility_verified=False,
                 sample_size_adequacy_verified=False, shared=metrics(common),
                 scripts={s: metrics(b) for s, b in zip(('S1', 'S2', 'S3'), blocks)},
                 counts=dict(common=COMMON_COUNT, unique_per_script=UNIQUE_PER_SCRIPT,
                             per_script=SCRIPT_COUNT, distinct=MOTION_COUNT, videos=VIDEO_COUNT),
                 distinct=metrics(np.vstack([common, *[b[COMMON_COUNT:] for b in blocks]])),
                 limitations=['Only one- and two-dimensional projections balanced; not all 9D cells covered.',
                              'Physical exclusions require redesign and repeated balance audit.',
                              'No participant comparisons, graph connectivity, or split is generated.'])
    assert len(motions) == MOTION_COUNT and len(videos) == VIDEO_COUNT and len(occupied) == MOTION_COUNT
    assert all(audit['scripts'][s]['quadratic_rank'] == 55 for s in audit['scripts'])
    assert all(max(v)-min(v) == 0 for s in audit['scripts']
               for v in audit['scripts'][s]['marginals'].values())
    assert all(max(v)-min(v) == 0 for v in audit['shared']['marginals'].values())
    for block in blocks:
        unique = metrics(block[COMMON_COUNT:])
        assert all(max(v)-min(v) == 0 for v in unique['marginals'].values())
    return motions, videos, audit
