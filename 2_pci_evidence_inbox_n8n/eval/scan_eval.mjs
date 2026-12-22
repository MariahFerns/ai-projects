// Evaluate the card-data scanner (build/code/pan_scan.js) on eval/card_data_cases.json.
//   node eval/scan_eval.mjs
// No key, no network, no Docker: CI runs it on every push. Writes the "card_data_scanner" section of eval/results.json.
// Recall matters most here: a missed card number means card data can reach the LLM and the database.
import fs from 'node:fs';
import path from 'node:path';
import { loadFunctions } from '../tests/helpers.mjs';
import { EVAL_DIR, confusion, pct, saveSection } from './metrics.mjs';

const { scanText } = loadFunctions('pan_scan.js', ['scanText']);
const { cases } = JSON.parse(fs.readFileSync(path.join(EVAL_DIR, 'card_data_cases.json'), 'utf8'));

const rows = cases.map(c => {
  const r = scanText(c.text);
  return { id: c.id, kind: c.kind, actual: c.has_card_data, predicted: r.pan + r.track_data + r.cvv > 0 };
});

const byKind = {};
for (const r of rows) {
  const k = (byKind[r.kind] ??= { cases: 0, right: 0 });
  k.cases++;
  k.right += r.actual === r.predicted;
}

const result = {
  cases: rows.length,
  with_card_data: rows.filter(r => r.actual).length,
  without_card_data: rows.filter(r => !r.actual).length,
  ...confusion(rows),
  by_kind: byKind,
  missed: rows.filter(r => r.actual && !r.predicted).map(r => r.id),
  false_alarms: rows.filter(r => !r.actual && r.predicted).map(r => r.id),
};
saveSection('card_data_scanner', result);

console.log(`card-data scanner: ${result.cases} cases (${result.with_card_data} with card data, ${result.without_card_data} without)`);
console.log(`  recall ${pct(result.recall)} (missed ${result.fn}: ${result.missed.join(', ') || 'none'})`);
console.log(`  precision ${pct(result.precision)} (false alarms ${result.fp}: ${result.false_alarms.join(', ') || 'none'})`);
for (const [k, v] of Object.entries(byKind)) console.log(`  ${k.padEnd(11)} ${v.right}/${v.cases} right`);
