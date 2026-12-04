import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const file = (await readFile(new URL('../src/pages/tally/TallyShared.jsx', import.meta.url), 'utf8')).replace(/\r\n/g, '\n');
const start = file.indexOf('export function useAllRows');
const source = file.slice(start, file.indexOf('\n}\n', start) + 2).replace('export function', 'function');
const load = new Function('useState', 'useEffect', 'useRef', 'REPORT_CHUNK', 'REPORT_MAX_ROWS', `${source}; return useAllRows;`);

/** Just enough of React to drive one hook: state, one ref, one effect that re-runs when its dependencies change. */
function harness() {
  let state; let ref; let deps; let cleanup; let pending;
  const seen = [];
  const useState = (initial) => {
    state ??= initial;
    return [state, (next) => { state = typeof next === 'function' ? next(state) : next; seen.push(state); }];
  };
  const useRef = (initial) => (ref ??= { current: initial });
  const useEffect = (effect, next) => { if (!deps || next.some((d, i) => d !== deps[i])) { deps = next; pending = effect; } };
  const hook = load(useState, useEffect, useRef, 100, 5000);
  const render = async (...args) => {
    hook(...args);
    if (pending) { cleanup?.(); cleanup = pending(); pending = null; }
    await new Promise((resolve) => setImmediate(resolve));
    return state;
  };
  return { render, seen };
}

const page = (...names) => async () => ({ results: names, total: names.length });

test('a quiet refresh swaps in the new rows without ever blanking the list', async () => {
  const h = harness();
  await h.render(page('Not Activated'), ['MOTHYS'], true, 0);
  h.seen.length = 0;
  const state = await h.render(page('Active'), ['MOTHYS'], true, 1);
  assert.deepEqual(state.rows, ['Active']);
  assert.ok(h.seen.every((s) => s.rows.length === 1 && !s.loading));
});

test('a failed quiet refresh keeps the rows on screen', async () => {
  const h = harness();
  await h.render(page('Active'), ['MOTHYS'], true, 0);
  const state = await h.render(async () => { throw new Error('offline'); }, ['MOTHYS'], true, 1);
  assert.deepEqual([state.rows, state.error, state.loading], [['Active'], '', false]);
});

test('a new filter or manual reload still clears and reports errors as before', async () => {
  const h = harness();
  await h.render(page('A'), ['MOTHYS', 0], true);
  h.seen.length = 0;
  const state = await h.render(async () => { throw new Error('offline'); }, ['MOTHYS', 1], true);
  assert.deepEqual([h.seen[0].rows, h.seen[0].loading, state.error], [[], true, 'offline']);
});
