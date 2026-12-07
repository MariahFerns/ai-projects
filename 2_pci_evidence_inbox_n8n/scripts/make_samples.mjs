// Creates the demo attachments in samples/:  node scripts/make_samples.mjs
// Card numbers are the card brands' public TEST numbers. Nothing here is real data.
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import crypto from 'node:crypto';
import { makeDocx, makeXlsx, ROOT } from '../tests/helpers.mjs';

const out = path.join(ROOT, 'samples');
fs.mkdirSync(out, { recursive: true });
const write = (name, data) => { fs.writeFileSync(path.join(out, name), data); console.log(`samples/${name}`); };

// 1. Quarantine demo: a transaction export with full card numbers (what a client "helpfully" sends as log evidence)
write('test_transactions.csv', [
  'txn_id,timestamp,card_number,amount,currency,result',
  'T-10041,2026-11-02T10:14:07Z,4111111111111111,49.90,GBP,approved',
  'T-10042,2026-11-02T10:16:51Z,5555555555554444,12.00,GBP,approved',
  'T-10043,2026-11-02T10:21:33Z,378282246310005,230.15,GBP,declined',
].join('\n') + '\n');

// 2. Quarantine demo, Office path: chargeback notes with a card number split over Word runs, and a CVV
write('chargeback_notes.docx', makeDocx([
  ['Harbourline Retail Group - chargeback notes, November'],
  ['Customer disputed order 88213. Card ', '4111 1111 ', '1111 1111', ', CVV: 737, refunded on 4 Nov.'],
  ['Escalated to the acquirer.'],
]));

// 3. Clean Office file: a third-party service provider list (Requirement 12.8.1)
write('tpsp_list.xlsx', makeXlsx([
  ['Service provider', 'Service', 'PCI DSS responsibility', 'AOC date'],
  ['NorthGate Hosting', 'Managed hosting of the payment API', 'Shared', '2026-06-30'],
  ['PayCore Gateway', 'Payment gateway and tokenisation', 'Service provider', '2026-03-15'],
  ['LogVault', 'Central log storage', 'Shared', '2026-08-01'],
]));

// 4. Hold demo: a "screenshot" (noise PNG, ~190 kB) that can't be checked for card data without OCR
function png(width, height) {
  const crcTable = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
  const crc = buf => { let c = 0xffffffff; for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32LE(0); len.writeUInt32BE(data.length);
    const td = Buffer.concat([Buffer.from(type), data]);
    const c = Buffer.alloc(4); c.writeUInt32BE(crc(td));
    return Buffer.concat([len, td, c]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0); ihdr.writeUInt32BE(height, 4); ihdr[8] = 8; ihdr[9] = 2;
  const raw = crypto.randomBytes((width * 3 + 1) * height);  // noise doesn't compress: a realistic file size
  for (let y = 0; y < height; y++) raw[y * (width * 3 + 1)] = 0;  // filter byte "none" at the start of each row
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}
write('firewall_rules_screenshot.png', png(320, 200));

// 5. Clean evidence: copies of project 1's synthetic documents (same fictional companies)
const p5 = path.join(ROOT, '..', '1_pci_precheck_agent', 'samples');
for (const f of ['irp_clean.pdf', 'pentest_report.pdf', 'isp_clean.docx', 'sat_records.docx', 'scanned_policy_page.pdf']) {
  const src = path.join(p5, f);
  if (fs.existsSync(src)) write(f, fs.readFileSync(src));
  else console.warn(`skipped ${f}: ${src} not found`);
}
