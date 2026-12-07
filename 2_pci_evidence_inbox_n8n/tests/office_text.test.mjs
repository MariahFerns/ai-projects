// The Office-file reader must see card numbers inside .docx and .xlsx, including a number that Word
// split across several text runs. Uses zip files built in memory, plus project 1's real sample .docx files.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { loadFunctions, makeDocx, makeXlsx, makeZip, ROOT } from './helpers.mjs';

const { unzipXml, xmlToText } = loadFunctions('read_office_files.js', ['unzipXml', 'xmlToText']);
const { scanText } = loadFunctions('pan_scan.js', ['scanText']);
const textOf = buf => unzipXml(buf).map(f => xmlToText(f.xml)).join('\n');

test('docx: paragraphs become lines', () => {
  const text = textOf(makeDocx([['Incident Response Plan'], ['Version 2.1']]));
  assert.match(text, /Incident Response Plan\nVersion 2\.1/);
});

test('docx: a card number split across runs is found', () => {
  const text = textOf(makeDocx([['Refund to card ', '4111 1111 ', '1111 1111', ' processed']]));
  assert.equal(scanText(text).pan, 1);
});

test('docx: XML entities are decoded', () => {
  assert.match(textOf(makeDocx([['Terms &amp; conditions &lt;draft&gt;']])), /Terms & conditions <draft>/);
});

test('xlsx: shared-string cells are read', () => {
  const text = textOf(makeXlsx([['txn_id', 'card_number', 'amount'], ['T-1001', '5555555555554444', '49.90']]));
  assert.match(text, /card_number/);
  assert.equal(scanText(text).pan, 1);
});

test('not a zip -> throws (the caller marks the file unscannable)', () => {
  assert.throws(() => unzipXml(Buffer.from('%PDF-1.7 not a zip at all, just some bytes here')), /not a zip/);
});

test('styles and metadata parts are skipped', () => {
  const zip = makeZip({ 'word/document.xml': '<w:p><w:t>body</w:t></w:p>', 'word/styles.xml': '<x>STYLE</x>', 'docProps/core.xml': '<x>META</x>' });
  assert.deepEqual(unzipXml(zip).map(f => f.name), ['word/document.xml']);
});

const p5 = path.join(ROOT, '..', '1_pci_precheck_agent', 'samples');
test('project 1 sample .docx files read cleanly', { skip: !fs.existsSync(p5) && 'project 1 samples not found' }, () => {
  for (const f of ['isp_clean.docx', 'sat_records.docx']) {
    const text = textOf(fs.readFileSync(path.join(p5, f)));
    assert.ok(text.length > 200, `${f}: text extracted`);
    assert.equal(scanText(text).pan, 0, `${f}: no card numbers`);
  }
});
