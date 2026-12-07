// Text of .docx / .xlsx / .pptx attachments. These are zip files of XML; we unzip with Node's zlib
// (allowed by NODE_FUNCTION_ALLOW_BUILTIN=zlib) instead of adding a library to the n8n image.
// If a file can't be read it is marked unscannable, and the email is held for a person (fail closed).
const zlib = require('zlib');

const MAX_TOTAL = 20 * 1024 * 1024;  // zip-bomb guard: stop after 20 MB of unpacked XML
// XML parts that hold no user content
const SKIP = /^(\[Content_Types\]\.xml|_rels\/|docProps\/|.*\/_rels\/|word\/(styles|settings|fontTable|webSettings|numbering|theme)|xl\/(styles|theme|calcChain)|ppt\/(theme|slideMasters|slideLayouts|presProps|viewProps|tableStyles))/;

function unzipXml(buf) {
  // End of central directory record: last 22+ bytes, signature 0x06054b50
  let eocd = -1;
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 65557); i--) {
    if (buf.readUInt32LE(i) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) throw new Error('not a zip file');
  const entries = buf.readUInt16LE(eocd + 10);
  let p = buf.readUInt32LE(eocd + 16);
  const files = [];
  let total = 0;
  for (let n = 0; n < entries; n++) {
    if (buf.readUInt32LE(p) !== 0x02014b50) throw new Error('bad central directory');
    const method = buf.readUInt16LE(p + 10);
    const csize = buf.readUInt32LE(p + 20);
    const nameLen = buf.readUInt16LE(p + 28);
    const extraLen = buf.readUInt16LE(p + 30);
    const commentLen = buf.readUInt16LE(p + 32);
    const local = buf.readUInt32LE(p + 42);
    const name = buf.toString('utf8', p + 46, p + 46 + nameLen);
    p += 46 + nameLen + extraLen + commentLen;
    if (!name.endsWith('.xml') || SKIP.test(name)) continue;
    const start = local + 30 + buf.readUInt16LE(local + 26) + buf.readUInt16LE(local + 28);
    const raw = buf.subarray(start, start + csize);
    let data;
    if (method === 0) data = raw;
    else if (method === 8) data = zlib.inflateRawSync(raw, { maxOutputLength: MAX_TOTAL - total });
    else continue;
    total += data.length;
    if (total >= MAX_TOTAL) throw new Error('unpacked size over limit');
    files.push({ name, xml: data.toString('utf8') });
  }
  return files;
}

// XML -> text: paragraph/row/cell ends become line breaks/tabs, other tags vanish (Word splits one
// number across several runs, so tags inside a paragraph must not add spaces)
function xmlToText(xml) {
  return xml
    .replace(/<\/(w:p|a:p|row|si)>|<w:br\/>/g, '\n')
    .replace(/<\/(w:tc|c)>|<w:tab\/>/g, '\t')
    .replace(/<[^>]+>/g, '')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'")
    .replace(/&#(\d+);/g, (_, d) => String.fromCharCode(Number(d)))
    .replace(/&amp;/g, '&');
}

// ---- n8n glue ----
const out = [];
for (let i = 0; i < $input.all().length; i++) {
  const item = $input.all()[i];
  const json = { ...item.json };
  try {
    const buf = await this.helpers.getBinaryDataBuffer(i, 'data');
    json.text = unzipXml(buf).map(f => xmlToText(f.xml)).join('\n');
  } catch (e) {
    json.att = { ...json.att, error: String(e.message || e) };
    json.text = '';
  }
  out.push({ json });
}
return out;
