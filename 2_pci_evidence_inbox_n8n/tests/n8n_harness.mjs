// Integration test: runs workflow 10's real text-extraction and card-data nodes inside n8n (the pinned
// Docker image), on the files in samples/. Gmail is replaced by "read files from disk".
//   node tests/n8n_harness.mjs          (needs Docker; takes a few minutes: n8n boots once per scenario)
// It checks the parts unit tests can't: the PDF extractor, the Merge of the four branches, keepSource, and
// that the Code nodes run in n8n's task runner with zlib.
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import assert from 'node:assert/strict';
import { ROOT } from './helpers.mjs';

const IMAGE = 'n8nio/n8n:2.48.7';
const router = JSON.parse(fs.readFileSync(path.join(ROOT, 'workflows', '10_email_router.json'), 'utf8'));
const KEEP = ['Split attachments', 'By file type', 'Extract PDF text', 'Extract text file', 'Read Office files', 'All files', 'Scan for card data'];

const SCENARIOS = [
  { id: 'harness00clean01', files: ['irp_clean.pdf', 'pentest_report.pdf', 'tpsp_list.xlsx', 'isp_clean.docx'],
    expect: r => { assert.equal(r.route, 'intake'); assert.equal(r.attachments.length, 4); assert.ok(r.attachments.every(a => a.chars > 100), JSON.stringify(r.attachments.map(a => [a.fileName, a.chars]))); assert.ok(r.attachments.every(a => a.excerpt.length > 0)); } },
  { id: 'harness01csvchd1', files: ['test_transactions.csv', 'irp_clean.pdf'],
    expect: r => { assert.equal(r.route, 'quarantine'); assert.deepEqual(r.chd.locations, ['test_transactions.csv']); assert.equal(r.chd.count, 3); assert.ok(!JSON.stringify(r).includes('4111111111111111'), 'card number leaked into output'); } },
  { id: 'harness02docxchd', files: ['chargeback_notes.docx'],
    expect: r => { assert.equal(r.route, 'quarantine'); assert.deepEqual(r.chd.types.sort(), ['cvv', 'pan']); assert.equal(r.body_text, ''); } },
  { id: 'harness03imghold', files: ['firewall_rules_screenshot.png', 'isp_clean.docx'],
    expect: r => { assert.equal(r.route, 'hold'); assert.deepEqual(r.unscannable, ['firewall_rules_screenshot.png']); } },
  { id: 'harness04scanpdf', files: ['scanned_policy_page.pdf'],
    expect: r => { assert.equal(r.route, 'hold'); assert.deepEqual(r.unscannable, ['scanned_policy_page.pdf']); } },
  { id: 'harness05bodychd', files: [], body: 'Hi, the refund went to card 4111 1111 1111 1111, can you confirm?',
    expect: r => { assert.equal(r.route, 'quarantine'); assert.deepEqual(r.chd.locations, ['email body']); } },
  { id: 'harness06question', files: [], body: 'What exactly do you need from us for requirement 11.3.2?',
    expect: r => { assert.equal(r.route, 'classify'); assert.equal(r.attachments.length, 0); } },
];

function scenarioWorkflow(s) {
  const nodes = [{ id: 'h1', name: 'Run', type: 'n8n-nodes-base.manualTrigger', typeVersion: 1, position: [0, 0], parameters: {} }];
  const connections = {};
  // What "Screen message" would output for a Gmail message with these attachments
  const fake = `const files = $input.all().filter(i => i.binary?.data);
const binary = {};
files.forEach((f, n) => { binary['attachment_' + n] = f.binary.data; });
return [{ json: { gmail_message_id: 'test-${s.id}', thread_id: 't1', subject: 'Evidence', from_address: 'it@bluepeak.example',
  from_name: 'Bluepeak IT', body_text: ${JSON.stringify(s.body || 'Please find our evidence attached.')}, client_id: 'bluepeak',
  client_name: 'Bluepeak Payments Ltd', assessor_email: 'assessor@example.com', attachment_keys: Object.keys(binary),
  ignore: false }, binary }];`;
  nodes.push({ id: 'h3', name: 'Fake message', type: 'n8n-nodes-base.code', typeVersion: 2, position: [440, 0], parameters: { jsCode: fake } });
  if (s.files.length) {
    nodes.push({ id: 'h2', name: 'Read files', type: 'n8n-nodes-base.readWriteFile', typeVersion: 1, position: [220, 0],
      parameters: { operation: 'read', fileSelector: s.files.length === 1 ? `/samples/${s.files[0]}` : `/samples/{${s.files.join(',')}}`, options: {} } });
    connections['Run'] = { main: [[{ node: 'Read files', type: 'main', index: 0 }]] };
    connections['Read files'] = { main: [[{ node: 'Fake message', type: 'main', index: 0 }]] };
  } else {
    connections['Run'] = { main: [[{ node: 'Fake message', type: 'main', index: 0 }]] };
  }
  connections['Fake message'] = { main: [[{ node: 'Split attachments', type: 'main', index: 0 }]] };
  nodes.push(...router.nodes.filter(n => KEEP.includes(n.name)));
  for (const k of KEEP) if (router.connections[k] && k !== 'Scan for card data') connections[k] = router.connections[k];
  return { id: s.id, name: `harness ${s.id}`, active: false, nodes, connections, settings: { executionOrder: 'v1' } };
}

const work = path.join(ROOT, '.tmp', 'harness');
fs.rmSync(work, { recursive: true, force: true });
fs.mkdirSync(path.join(work, 'wfs'), { recursive: true });
fs.mkdirSync(path.join(work, 'out'), { recursive: true });
// n8n runs as its own user in the container; on Linux (CI) it can only write the results if the folder allows it
fs.chmodSync(path.join(work, 'out'), 0o777);
for (const s of SCENARIOS) fs.writeFileSync(path.join(work, 'wfs', `${s.id}.json`), JSON.stringify(scenarioWorkflow(s)));

const script = `n8n import:workflow --separate --input=/harness/wfs >/dev/null 2>&1 || exit 1
for id in ${SCENARIOS.map(s => s.id).join(' ')}; do n8n execute --id=$id --rawOutput > /harness/out/$id.json 2>/harness/out/$id.err; done`;
console.log(`Running ${SCENARIOS.length} scenarios in ${IMAGE} ...`);
execFileSync('docker', ['run', '--rm',
  '-e', 'NODE_FUNCTION_ALLOW_BUILTIN=zlib', '-e', 'N8N_RESTRICT_FILE_ACCESS_TO=/samples',
  '-e', 'N8N_BLOCK_ENV_ACCESS_IN_NODE=false', '-e', 'INBOX_ADDRESS=inbox@example.com',
  '-v', `${path.join(ROOT, 'samples')}:/samples:ro`, '-v', `${work}:/harness`,
  '--entrypoint', 'sh', IMAGE, '-c', script], { stdio: 'inherit' });

let failed = 0;
for (const s of SCENARIOS) {
  try {
    const raw = fs.readFileSync(path.join(work, 'out', `${s.id}.json`), 'utf8');
    const run = JSON.parse(raw.slice(raw.indexOf('{')));
    const runData = run.data.resultData.runData;
    if (run.data.resultData.error) throw new Error(`execution error: ${run.data.resultData.error.message}`);
    const scan = runData['Scan for card data']?.[0]?.data?.main?.[0]?.[0]?.json;
    if (!scan) throw new Error(`"Scan for card data" did not run; nodes that ran: ${Object.keys(runData).join(', ')}`);
    s.expect(scan);
    console.log(`ok    ${s.id}  route=${scan.route}${scan.chd.found ? ` chd=${scan.chd.types.join('+')}@${scan.chd.locations.join(',')}` : ''}${scan.unscannable.length ? ` held=${scan.unscannable.join(',')}` : ''}`);
  } catch (e) {
    failed++;
    console.log(`FAIL  ${s.id}: ${e.message}`);
    const err = path.join(work, 'out', `${s.id}.err`);
    if (fs.existsSync(err)) console.log(fs.readFileSync(err, 'utf8').split('\n').filter(l => /error/i.test(l)).slice(0, 5).join('\n'));
  }
}
console.log(failed ? `${failed} of ${SCENARIOS.length} scenarios failed` : `all ${SCENARIOS.length} scenarios passed`);
process.exit(failed ? 1 : 0);
