// Small metric helpers shared by the evaluation scripts (unit-tested in tests/eval_metrics.test.mjs).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const EVAL_DIR = path.dirname(fileURLToPath(import.meta.url));
export const RESULTS = path.join(EVAL_DIR, 'results.json');

export const round = (x, d = 3) => Math.round(x * 10 ** d) / 10 ** d;
export const ratio = (a, b) => (b ? round(a / b) : 0);

// Binary confusion matrix: items carry `actual` and `predicted` booleans
export function confusion(items) {
  const tp = items.filter(i => i.actual && i.predicted).length;
  const fp = items.filter(i => !i.actual && i.predicted).length;
  const fn = items.filter(i => i.actual && !i.predicted).length;
  const tn = items.filter(i => !i.actual && !i.predicted).length;
  const precision = ratio(tp, tp + fp);
  const recall = ratio(tp, tp + fn);
  return {
    tp, fp, fn, tn, precision, recall,
    f1: precision + recall ? round((2 * precision * recall) / (precision + recall)) : 0,
    accuracy: ratio(tp + tn, items.length),
  };
}

// Requirement ids: right when every expected id is there and nothing outside expected + allowed is
export function idsCorrect(got, expected, allowed = []) {
  const ok = new Set([...expected, ...allowed]);
  return expected.every(id => got.includes(id)) && got.every(id => ok.has(id));
}

// Merge one section into eval/results.json, keeping the other sections from earlier runs
export function saveSection(name, data) {
  const all = fs.existsSync(RESULTS) ? JSON.parse(fs.readFileSync(RESULTS, 'utf8')) : {};
  all[name] = data;
  fs.writeFileSync(RESULTS, JSON.stringify(all, null, 2) + '\n');
}

export const pct = x => `${Math.round(x * 100)}%`;
