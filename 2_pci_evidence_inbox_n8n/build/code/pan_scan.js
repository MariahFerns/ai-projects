// Card-data (CHD) scanner. Deterministic: no LLM ever sees text before this has passed it.
// The part above the "n8n glue" line is plain functions, unit-tested in tests/pan_scan.test.mjs.
// Output never contains a card number: only what kind of data was found, where, and how many matches.

// Luhn (mod 10) checksum, which every payment card number satisfies
function luhnValid(digits) {
  let sum = 0;
  let double = false;
  for (let i = digits.length - 1; i >= 0; i--) {
    let d = digits.charCodeAt(i) - 48;
    if (double) { d *= 2; if (d > 9) d -= 9; }
    sum += d;
    double = !double;
  }
  return sum % 10 === 0;
}

// Issuer prefixes (IIN ranges) and lengths of the major brands. Cuts false positives from
// order numbers and ids that happen to pass Luhn (1 in 10 random numbers do).
function brandOf(pan) {
  const n = pan.length;
  const p2 = Number(pan.slice(0, 2));
  const p3 = Number(pan.slice(0, 3));
  const p4 = Number(pan.slice(0, 4));
  if (pan[0] === '4' && [13, 16, 19].includes(n)) return 'visa';
  if (((p2 >= 51 && p2 <= 55) || (p4 >= 2221 && p4 <= 2720)) && n === 16) return 'mastercard';
  if ((p2 === 34 || p2 === 37) && n === 15) return 'amex';
  if ((p4 === 6011 || p2 === 65 || (p3 >= 644 && p3 <= 649)) && n >= 16 && n <= 19) return 'discover';
  if (p4 >= 3528 && p4 <= 3589 && n >= 16 && n <= 19) return 'jcb';
  if (((p3 >= 300 && p3 <= 305) || p2 === 36 || p2 === 38 || p2 === 39) && n >= 14 && n <= 19) return 'diners';
  if (p2 === 62 && n >= 16 && n <= 19) return 'unionpay';
  if ((p2 === 60 || p2 === 81 || p2 === 82 || p3 === 508) && n === 16) return 'rupay';
  return null;
}

// 13-19 digits, optionally grouped with single spaces or dashes ("4111 1111 1111 1111", "4111-1111-..."),
// not part of a longer digit run. Masked numbers ("411111XXXXXX1111", "**** 1111") never match.
const PAN_RE = /(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d])/g;
// Grouped numbers with looser separators, as exports and PDF tables write them: dots, two spaces, or a line break
// between groups ("4111.1111.1111.1111", "4111  1111  1111  1111", "4111 1111\n1111 1111"). Only 4-digit groups
// (or Amex 4-6-5) are joined across these separators, so separate numbers on separate lines stay separate.
const SEP = '(?:[ .\\-]{1,2}|[ \\t]*\\r?\\n[ \\t]*)';
const GROUPED_RE = new RegExp(`(?<![\\d.])(?:\\d{4}(?:${SEP}\\d{4}){3}(?:${SEP}\\d{3})?|\\d{4}${SEP}\\d{6}${SEP}\\d{5})(?![\\d])`, 'g');
// Magnetic-stripe track data: track 1 "%B<pan>^NAME^YYMM..." and track 2 ";<pan>=YYMM..."
const TRACK1_RE = /%?B\d{13,19}\^[^^\n]{2,26}\^\d{4}/g;
const TRACK2_RE = /;?\d{13,19}=\d{4}\d*/g;
// A card verification code next to its label ("CVV: 123", "CVC2 4567"). Text ABOUT CVVs
// ("CVV must not be stored") doesn't match: only punctuation/space may sit between label and digits.
// "The CVV is 555" counts too: one linking word (is, was, number, no., code, value) may come before the digits.
const CVV_RE = /\b(?:cvv2?|cvc2?|cid|cav2|card verification (?:value|code)|security code)\b(?:\s+(?:is|was|number|no\.?|code|value))?[\s:=#.\-]{0,5}\d{3,4}\b/gi;

function scanText(text) {
  const out = { pan: 0, track_data: 0, cvv: 0 };
  if (!text) return out;
  const isPan = d => d.length >= 13 && d.length <= 19 && luhnValid(d) && brandOf(d);
  const counted = [];  // [start, end) of each PAN already counted
  for (const m of text.matchAll(PAN_RE)) {
    if (isPan(m[0].replace(/[ -]/g, ''))) { out.pan++; counted.push([m.index, m.index + m[0].length]); }
  }
  for (const m of text.matchAll(GROUPED_RE)) {
    const start = m.index, end = m.index + m[0].length;
    if (counted.some(([s, e]) => start < e && s < end)) continue;  // same number, found by PAN_RE
    if (isPan(m[0].replace(/\D/g, ''))) out.pan++;
  }
  out.track_data = (text.match(TRACK1_RE) || []).length + (text.match(TRACK2_RE) || []).length;
  out.cvv = (text.match(CVV_RE) || []).length;
  return out;
}

// Scan several named texts; return a summary safe to log and email (no card data in it)
function scanAll(parts) {
  const types = new Set();
  const locations = [];
  let count = 0;
  for (const { location, text } of parts) {
    const r = scanText(text);
    const n = r.pan + r.track_data + r.cvv;
    if (n > 0) {
      locations.push(location);
      count += n;
      for (const t of ['pan', 'track_data', 'cvv']) if (r[t] > 0) types.add(t);
    }
  }
  return { found: count > 0, types: [...types], locations, count };
}

// ---- n8n glue ----
// Input: one item per attachment (after text extraction), all from the same email, each carrying the
// email context from "Screen message". Output: ONE item with the routing decision.
// Context and the list of files we EXPECT come from "Split attachments", not from the extractors' output:
// an extractor that fails (encrypted PDF, corrupt file) must not make a file silently disappear.
const split = $('Split attachments').all();
const ctx = { ...split[0].json };
delete ctx.att;
const expected = split.map(i => i.json.att).filter(a => a.kind !== 'none' && a.kind !== 'skipped');

const parts = [{ location: 'email body', text: `${ctx.subject || ''}\n${ctx.body_text || ''}` }];
const attachments = [];
const unscannable = [];
const read = new Map();  // attachment index -> extracted text
for (const it of $input.all()) {
  const att = it.json.att;
  if (!att || att.kind === 'other' || att.error || typeof it.json.text !== 'string') continue;
  // A scanned PDF has (almost) no text layer: without OCR we can't see card numbers in it, so don't call it clean
  if (att.kind === 'pdf' && it.json.text.replace(/\s/g, '').length < 30 * Math.max(1, Number(it.json.numpages) || 1)) continue;
  read.set(att.index, it.json.text);
}
for (const att of expected) {
  if (!read.has(att.index)) { unscannable.push(att.fileName); continue; }
  const text = read.get(att.index);
  parts.push({ location: att.fileName, text });
  attachments.push({ fileName: att.fileName, kind: att.kind, chars: text.length, text });
}

const chd = scanAll(parts);
let route;
if (chd.found) route = 'quarantine';        // card data: nothing else happens to this email
else if (unscannable.length) route = 'hold'; // can't prove it's clean (image, zip, legacy .doc): a person looks
else if (attachments.length) route = 'intake';
else route = 'classify';                     // no attachments: question or nothing to do

return [{
  json: {
    ...ctx,
    route,
    chd,
    unscannable,
    // Text goes onward ONLY when the whole email is clean; capped for the LLM prompt
    attachments: route === 'intake'
      ? attachments.map(a => ({ fileName: a.fileName, kind: a.kind, chars: a.chars, excerpt: a.text.slice(0, 6000) }))
      : attachments.map(a => ({ fileName: a.fileName, kind: a.kind })),
    body_text: chd.found ? '' : ctx.body_text,
  },
}];
