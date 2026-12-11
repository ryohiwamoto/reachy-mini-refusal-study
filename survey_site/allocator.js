/* Pure DRAFT allocation. No DOM/storage/network, ratings, collection or split.
 * History is a current snapshot, not an event log: update a trial's status in
 * place. The caller must atomically reserve each batch and persist/reuse it on
 * resume. Calling allocate again is a new allocation, not a resume operation.
 */
(function (root, factory) {
  'use strict';
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.ReachyAllocation = api;
  else if (root) root.ReachyAllocation = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  const DEFAULT_SEED = 20261211;
  const OBJECTIVES = ['H', 'E'], STATUSES = ['assigned', 'completed', 'released'];
  class ExhaustedAllocation extends Error {
    constructor(message) { super(message); this.name = 'ExhaustedAllocation'; }
  }
  const text = v => typeof v === 'string' && v.trim().length > 0;
  const edgeKey = (a, b) => a < b ? a + ':' + b : b + ':' + a;
  const zeros = n => [Array(n).fill(0), Array(n).fill(0)];
  function prepare(catalog, history, participantId = null) {
    if (!Array.isArray(catalog) || !catalog.length) throw new TypeError('catalog must be a nonempty list');
    const stimuli = new Map(), stimulusIds = new Set();
    for (const row of catalog) {
      if (!row || !text(row.motion_id) || !text(row.stimulus_id)) throw new TypeError('catalog needs nonempty motion_id and stimulus_id strings');
      if (stimuli.has(row.motion_id) || stimulusIds.has(row.stimulus_id)) throw new TypeError('Duplicate catalog motion_id or stimulus_id');
      stimuli.set(row.motion_id, row.stimulus_id); stimulusIds.add(row.stimulus_id);
    }
    const ids = [...stimuli.keys()].sort(), n = ids.length, lookup = new Map(ids.map((id, i) => [id, i]));
    const s = {ids, stimuli, assigned:zeros(n), completed:zeros(n), effective:zeros(n), sideA:zeros(n), sideB:zeros(n),
      opponents:ids.map(() => new Set()), personClips:Array(n).fill(0), pairUses:new Map(), forbidden:new Set(),
      totals:{assigned:0, completed:0, released:0}};
    if (!Array.isArray(history)) throw new TypeError('history must be a flat list of current trial records');
    for (const row of history) {
      if (!row || typeof row !== 'object' || Array.isArray(row)) throw new TypeError('history entries must be objects');
      const status = row.status === undefined ? 'assigned' : row.status, o = OBJECTIVES.indexOf(row.objective);
      if (!text(row.participant_id) || o < 0 || !STATUSES.includes(status) || !lookup.has(row.motion_a)
          || !lookup.has(row.motion_b) || row.motion_a === row.motion_b) throw new TypeError('Invalid history participant, objective, status, or catalog endpoints');
      const a = lookup.get(row.motion_a), b = lookup.get(row.motion_b), key = edgeKey(a, b);
      s.totals[status]++;
      if (row.participant_id === participantId) s.forbidden.add(key);
      if (status === 'released') continue;
      const counts = status === 'assigned' ? s.assigned : s.completed;
      for (const v of [a, b]) {
        counts[o][v]++; s.effective[o][v]++;
        if (row.participant_id === participantId) s.personClips[v]++;
      }
      s.sideA[o][a]++; s.sideB[o][b]++;
      s.opponents[a].add(b); s.opponents[b].add(a);
      s.pairUses.set(key, (s.pairUses.get(key) || 0) + 1);
    }
    return s;
  }
  function random(seed, pid, index) {
    let h = 2166136261;
    for (const char of JSON.stringify([seed, pid, index])) h = Math.imul(h ^ char.codePointAt(0), 16777619) >>> 0;
    // Mulberry32: intentionally independent of Python's PRNG.
    return () => {
      h = (h + 0x6D2B79F5) >>> 0;
      let t = Math.imul(h ^ (h >>> 15), 1 | h);
      t ^= t + Math.imul(t ^ (t >>> 7), 61 | t);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function compare(a, b) {
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    return 0;
  }
  function bestEdge(s, o, available, rng) {
    const e = s.effective[o], ordered = [...available].sort((a, b) => e[a] - e[b] || a - b);
    let best = null, score = null, ties = 0;
    for (let i = 0; i < ordered.length; i++) {
      const a = ordered[i];
      for (let j = i + 1; j < ordered.length; j++) {
        const b = ordered[j], sum = e[a] + e[b], maximum = Math.max(e[a], e[b]);
        if (score && sum > score[0]) break;
        if (s.forbidden.has(edgeKey(a, b)) || (score && compare([sum, maximum], score.slice(0, 2)) > 0)) continue;
        const da = s.sideA[o][a] - s.sideB[o][a], db = s.sideA[o][b] - s.sideB[o][b];
        const uses = s.pairUses.get(edgeKey(a, b)) || 0;
        // Primary endpoint sum/max; secondary A/B cost, opponent novelty, person clips.
        const candidate = [sum, maximum, 2 - 2 * Math.abs(da - db), Number(uses > 0), uses, s.personClips[a] + s.personClips[b]];
        const order = score ? compare(candidate, score) : -1;
        if (order < 0) { best = [a, b]; score = candidate; ties = 1; }
        else if (order === 0 && rng() < 1 / ++ties) best = [a, b];
      }
    }
    return best;
  }
  function matchingSix(s, rng) {
    // Exact fallback: match a vertex or skip it. Equal-neighborhood neighbors
    // are interchangeable. No retry limit can falsely report greedy exhaustion.
    const n = s.ids.length, bits = s.ids.map((_, i) => 1n << BigInt(i)), adjacency = Array(n).fill(0n);
    for (let a = 0; a < n; a++) for (let b = a + 1; b < n; b++) {
      if (!s.forbidden.has(edgeKey(a, b))) { adjacency[a] |= bits[b]; adjacency[b] |= bits[a]; }
    }
    const ranks = s.ids.map(() => rng()), failed = new Set();
    const nodes = mask => {
      const result = [];
      for (let i = 0; i < n; i++) if (mask & bits[i]) result.push(i);
      return result;
    };
    const count = mask => { let c = 0; while (mask) { mask &= mask - 1n; c++; } return c; };
    function search(mask, needed) {
      if (!needed) return [];
      const active = nodes(mask).filter(v => (adjacency[v] & mask) !== 0n);
      if (active.length < needed * 2) return null;
      mask = active.reduce((m, v) => m | bits[v], 0n);
      const key = mask.toString() + '/' + needed;
      if (failed.has(key)) return null;
      const v = active.sort((a, b) => count(adjacency[b] & mask) - count(adjacency[a] & mask) || ranks[a] - ranks[b])[0];
      const rest = mask & ~bits[v], tried = new Set();
      const neighbors = nodes(adjacency[v] & rest).sort((a, b) =>
        s.effective[0][a] + s.effective[1][a] - s.effective[0][b] - s.effective[1][b] || ranks[a] - ranks[b]);
      for (const neighbor of neighbors) {
        const signature = (adjacency[neighbor] & mask).toString();
        if (tried.has(signature)) continue;
        tried.add(signature);
        const result = search(rest & ~bits[neighbor], needed - 1);
        if (result !== null) return [[v, neighbor], ...result];
      }
      const result = search(rest, needed);
      if (result === null) failed.add(key);
      return result;
    }
    return search((1n << BigInt(n)) - 1n, 6);
  }
  function allocate(catalog, history, participantId, sessionIndex, seed = DEFAULT_SEED) {
    if (!text(participantId) || !Number.isSafeInteger(sessionIndex) || sessionIndex < 1 || !Number.isSafeInteger(seed))
      throw new TypeError('Need participant_id, positive safe integer session_index, and safe integer seed');
    const s = prepare(catalog, history, participantId), rng = random(seed, participantId, sessionIndex);
    const first = (Array.from(participantId).reduce((sum, c) => (sum + c.codePointAt(0)) % 2, 0) + (sessionIndex - 1) % 2) % 2;
    const objectives = [first, first, first, 1 - first, 1 - first, 1 - first];
    const available = new Set(s.ids.map((_, i) => i));
    let selected = [];
    for (const o of objectives) {
      const edge = bestEdge(s, o, available, rng);
      if (!edge) {
        selected = matchingSix(s, rng);
        if (selected === null) throw new ExhaustedAllocation(
          `No admissible six-pair batch for ${JSON.stringify(participantId)}: need twelve distinct clips; ` +
          `${s.forbidden.size} of ${s.ids.length * (s.ids.length - 1) / 2} unordered pairs permanently used. ` +
          'Released pairs remain forbidden; remaining edges may lack a six-edge matching.');
        break;
      }
      selected.push(edge); available.delete(edge[0]); available.delete(edge[1]);
    }
    return selected.map(([a, b], i) => {
      const o = objectives[i], da = s.sideA[o][a] - s.sideB[o][a], db = s.sideA[o][b] - s.sideB[o][b];
      if (da > db || (da === db && rng() < 0.5)) [a, b] = [b, a];
      const ma = s.ids[a], mb = s.ids[b];
      return {objective:OBJECTIVES[o], motion_a:ma, motion_b:mb, stimulus_a:s.stimuli.get(ma),
        stimulus_b:s.stimuli.get(mb), pair_id:JSON.stringify([ma, mb].sort())};
    });
  }
  function audit(catalog, history) {
    // Assigned = active reservations ONLY. A/B/opponents use assigned+completed.
    const s = prepare(catalog, history);
    const rows = s.ids.map((id, i) => {
      const row = {id, A:s.sideA[0][i] + s.sideA[1][i], B:s.sideB[0][i] + s.sideB[1][i], opponents:s.opponents[i].size};
      OBJECTIVES.forEach((o, j) => Object.assign(row, {[o+'_assigned']:s.assigned[j][i], [o+'_completed']:s.completed[j][i],
        [o+'_effective']:s.effective[j][i], [o+'_A']:s.sideA[j][i], [o+'_B']:s.sideB[j][i]}));
      return row;
    });
    const result = {motion_ids:[...s.ids], rows, trial_counts:{...s.totals},
      effective_trials:s.totals.assigned + s.totals.completed, distinct_effective_pairs:s.pairUses.size,
      status:'DRAFT_NOT_COLLECTION_READY', collection_enabled:false};
    OBJECTIVES.forEach((o, j) => {
      for (const [label, counts] of [['effective', s.effective], ['completed', s.completed]]) {
        result[label+'_gap_'+o] = counts[j].reduce((m, x) => Math.max(m, x), 0) - counts[j].reduce((m, x) => Math.min(m, x), Infinity);
      }
    });
    return result;
  }
  return {allocate, audit, ExhaustedAllocation, DEFAULT_SEED};
});
