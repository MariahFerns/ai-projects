// node --test tests/
// The evaluation's own helpers (eval/metrics.mjs) and the labelled data files it reads.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { confusion, idsCorrect } from '../eval/metrics.mjs';
import { ROOT } from './helpers.mjs';

const load = f => JSON.parse(fs.readFileSync(path.join(ROOT, 'eval', f), 'utf8'));

test('confusion matrix and rates', () => {
  const c = confusion([
    { actual: true, predicted: true },
    { actual: true, predicted: false },
    { actual: false, predicted: true },
    { actual: false, predicted: false },
    { actual: false, predicted: false },
  ]);
  assert.deepEqual([c.tp, c.fp, c.fn, c.tn], [1, 1, 1, 2]);
  assert.equal(c.precision, 0.5);
  assert.equal(c.recall, 0.5);
  assert.equal(c.accuracy, 0.6);
});

test('requirement ids: expected must be there, allowed may be, nothing else', () => {
  assert.equal(idsCorrect(['11.4.3'], ['11.4.3'], ['11.4.5']), true);
  assert.equal(idsCorrect(['11.4.3', '11.4.5'], ['11.4.3'], ['11.4.5']), true);
  assert.equal(idsCorrect(['11.4.5'], ['11.4.3'], ['11.4.5']), false);   // expected one missing
  assert.equal(idsCorrect(['11.4.3', '12.1.1'], ['11.4.3']), false);    // extra id
  assert.equal(idsCorrect([], []), true);                                // nothing fits, nothing chosen
});

test('labelled data files are well formed', () => {
  const cards = load('card_data_cases.json').cases;
  assert.equal(new Set(cards.map(c => c.id)).size, cards.length);
  assert.ok(cards.every(c => typeof c.has_card_data === 'boolean' && c.text));

  const known = new Set([...fs.readFileSync(path.join(ROOT, 'db', 'init.sql'), 'utf8')
    .matchAll(/\('(\d+(?:\.\d+)+)',\s*'[^']+'\)/g)].map(m => m[1]));
  assert.equal(known.size, 15);
  for (const d of load('documents.json').documents) {
    for (const id of [...d.expected_ids, ...d.allowed_ids, ...(d.forbidden_ids || [])]) {
      assert.ok(known.has(id) || ['11.4.1', '11.4.4'].includes(id), `${d.id}: ${id} is not on the request list`);
    }
  }

  const emails = load('emails.json').emails;
  assert.ok(emails.every(e => ['client_question', 'no_reply_needed'].includes(e.label)));
});
