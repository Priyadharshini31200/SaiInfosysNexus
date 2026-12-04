import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const source = await readFile(new URL('./session-conflict.js', import.meta.url), 'utf8');
const kit = await import(`data:text/javascript,${encodeURIComponent(source)}`);

const TOKEN = { ok: false, error: { code: 'TRANSFER_CONFIRMATION_REQUIRED', transfer_token: 'nxx_1' } };
const FLAG = { ok: false, error: { code: 'TRANSFER_CONFIRMATION_REQUIRED', previous_device: 'Office PC' } };
const TALLY = { code: 'device_conflict', message: 'x', errors: {} };

async function run(first, answer) {
  const calls = [];
  const result = await kit.resolveSessionConflict({
    send: async (extra) => { calls.push(['send', extra]); return calls.length === 1 ? first : { ok: true }; },
    confirmTransfer: async (body) => { calls.push(['transfer', body]); return { ok: true }; },
    confirm: async () => answer,
  });
  return { result, calls: calls.slice(1) };
}

test('recognises each Nexus conflict shape, also when a backend passes it on, and nothing else', () => {
  assert.deepEqual(kit.findConflict(TOKEN), { type: 'token', transferToken: 'nxx_1' });
  assert.deepEqual(kit.findConflict({ detail: TOKEN.error }), { type: 'token', transferToken: 'nxx_1' });
  assert.deepEqual(kit.findConflict(FLAG), { type: 'flag' });
  assert.deepEqual(kit.findConflict(TALLY), { type: 'tally' });
  assert.deepEqual(kit.findConflict({ code: 'confirmation_required' }), { type: 'tally' });
  for (const other of [null, {}, { ok: true }, { error: { code: 'TRANSFER_DISABLED' } }, { error: { code: 'INVALID_CREDENTIALS' } }]) assert.equal(kit.findConflict(other), null);
});

test('sends the answer the way each flow expects', async () => {
  assert.deepEqual((await run(TOKEN, true)).calls, [['transfer', { transfer_token: 'nxx_1', confirm: true }]]);
  assert.deepEqual((await run(TOKEN, false)).calls, [['transfer', { transfer_token: 'nxx_1', confirm: false }]]);
  assert.deepEqual((await run(FLAG, true)).calls, [['send', { confirm_transfer: true }]]);
  assert.deepEqual((await run(FLAG, false)).calls, [['send', { confirm_transfer: false }]]);
  assert.deepEqual((await run(TALLY, true)).calls, [['send', { confirm_transfer: true }]]);
  const cancelled = await run(TALLY, false);
  assert.deepEqual([cancelled.calls, cancelled.result.confirmed], [[], false]);
});

test('no conflict means no popup and no second call', async () => {
  const { result, calls } = await run({ ok: true, data: 1 }, true);
  assert.deepEqual([result.conflict, calls], [false, []]);
});

/** The few DOM features the popup uses. */
function fakeDocument() {
  const listeners = {};
  const doc = { activeElement: null, addEventListener: (type, fn) => { listeners[type] = fn; }, removeEventListener: (type) => { delete listeners[type]; } };
  doc.createElement = (tag) => ({
    tag, style: {}, children: [], on: {}, attrs: {},
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(type, fn) { this.on[type] = fn; },
    append(...nodes) { nodes.forEach((n) => { n.parent = this; this.children.push(n); }); },
    remove() { this.parent.children = this.parent.children.filter((n) => n !== this); },
    focus() { doc.activeElement = this; },
  });
  doc.body = doc.createElement('body');
  const find = (node, tag) => [...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => find(c, tag))];
  return { doc, listeners, find: (tag) => find(doc.body, tag) };
}

test('popup shows the standard wording with Cancel focused; OK, Cancel and Escape answer it', async () => {
  for (const [action, expected] of [['OK', true], ['Cancel', false], ['Escape', false]]) {
    const { doc, listeners, find } = fakeDocument();
    const answer = kit.confirmSessionConflict({ document: doc });
    assert.equal(kit.confirmSessionConflict({ document: doc }), answer); // never two popups
    assert.equal(find('p')[0].textContent, 'Another system is already active. Do you want to terminate the previous session and continue?');
    assert.deepEqual(find('button').map((b) => b.textContent), ['Cancel', 'OK']);
    assert.equal(doc.activeElement.textContent, 'Cancel');
    if (action === 'Escape') listeners.keydown({ key: 'Escape', preventDefault() {} });
    else find('button').find((b) => b.textContent === action).on.click();
    assert.equal(await answer, expected);
    assert.equal(doc.body.children.length, 0);
  }
});
