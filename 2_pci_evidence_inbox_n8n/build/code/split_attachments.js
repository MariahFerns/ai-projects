// One item per attachment, each with its file as binary "data" and a "kind" that picks the text extractor.
// An email without attachments still yields one item (kind "none"), so the body is scanned too.
const item = $input.first();
const ctx = { ...item.json };
delete ctx.attachment_keys;

const KINDS = {
  pdf: ['pdf'],
  text: ['txt', 'csv', 'tsv', 'log', 'json', 'xml', 'md', 'html', 'htm', 'yaml', 'yml', 'conf', 'cfg', 'ini'],
  office: ['docx', 'docm', 'xlsx', 'xlsm', 'pptx'],  // zip + XML: read by "Read Office files"
};
const kindOf = ext => Object.keys(KINDS).find(k => KINDS[k].includes(ext)) || 'other';

// "15.2 kB" -> bytes (binary metadata gives a human-readable size)
function sizeInBytes(b) {
  if (typeof b.bytes === 'number') return b.bytes;
  const m = String(b.fileSize || '').match(/([\d.]+)\s*(b|kb|mb|gb)?/i);
  if (!m) return Infinity;
  const mult = { b: 1, kb: 1e3, mb: 1e6, gb: 1e9 }[(m[2] || 'b').toLowerCase()];
  return Number(m[1]) * mult;
}

const out = [];
for (const key of item.json.attachment_keys || []) {
  const b = item.binary[key];
  const fileName = b.fileName || key;
  const ext = (fileName.split('.').pop() || '').toLowerCase();
  let kind = kindOf(ext);
  // Small inline images are e-mail signature logos; a screenshot of card data is far larger than 15 kB
  if (kind === 'other' && /^image\//.test(b.mimeType || '') && sizeInBytes(b) < 15000) kind = 'skipped';
  out.push({ json: { ...ctx, att: { index: out.length, fileName, mimeType: b.mimeType, ext, kind } }, binary: { data: b } });
}
if (!out.length) out.push({ json: { ...ctx, att: { kind: 'none' } } });
return out;
