// Evaluate the two LLM steps against labelled data, with the prompts n8n really sends:
//   1. Evidence intake (workflow 20): 26 documents -> doc type + requirement ids, then the "Match to request list" code
//   2. "Question or nothing?" (workflow 10): 30 emails -> client_question / no_reply_needed
//
//   node eval/llm_eval.mjs            # both
//   node eval/llm_eval.mjs intake     # or just one: intake | classifier
//
// Needs GROQ_API_KEY (and GROQ_MODEL) in .env. No n8n, Docker or Gmail needed.
// The system prompts, JSON schema and categories are read from the generated workflows/*.json; the user prompt is
// built by build/code/intake_prompts.js and the answer checked by build/code/intake_match.js, both run as they are.
// The wrapper text n8n adds (LangChain's JSON format instructions, the classifier's template) is copied from the
// n8n 2.48.7 image. The request list is read from db/init.sql.
// Writes the "intake_classifier" and "question_classifier" sections of eval/results.json.
import fs from 'node:fs';
import path from 'node:path';
import { ROOT } from '../tests/helpers.mjs';
import { EVAL_DIR, confusion, idsCorrect, pct, ratio, round, saveSection } from './metrics.mjs';

const read = p => fs.readFileSync(path.join(ROOT, p), 'utf8');

// ---------------------------------------------------------------- settings from .env
const env = Object.fromEntries(read('.env').split(/\r?\n/)
  .map(l => l.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/)).filter(Boolean).map(m => [m[1], m[2].replace(/^["']|["']$/g, '')]));
const KEY = env.GROQ_API_KEY;
const MODEL = env.GROQ_MODEL || 'openai/gpt-oss-120b';
if (!KEY) { console.error('GROQ_API_KEY is not set in .env'); process.exit(1); }

// ---------------------------------------------------------------- what n8n sends
const node = (file, name) => JSON.parse(read(`workflows/${file}`)).nodes.find(n => n.name === name).parameters;
const extractor = node('20_evidence_intake.json', 'Classify document');
const classifier = node('10_email_router.json', 'Question or nothing?');

// LangChain StructuredOutputParser.getFormatInstructions() (@langchain/core 1.2.8, as in the n8n image)
const formatInstructions = schema => `You must format your output as a JSON value that adheres to a given "JSON Schema" instance.

"JSON Schema" is a declarative language that allows you to annotate and validate JSON documents.

For example, the example "JSON Schema" instance {"properties": {"foo": {"description": "a list of test words", "type": "array", "items": {"type": "string"}}}, "required": ["foo"]}
would match an object with one required property, "foo". The "type" property specifies "foo" must be an "array", and the "description" property semantically describes it as "a list of test words". The items within "foo" must be strings.
Thus, the object {"foo": ["bar", "baz"]} is a well-formatted instance of this example "JSON Schema". The object {"properties": {"foo": ["bar", "baz"]}} is not well-formatted.

Your output will be parsed and type-checked according to the provided schema instance, so make sure all fields in your output match the schema exactly and there are no trailing commas!

Here is the JSON Schema instance your output must adhere to. Include the enclosing markdown codeblock:
\`\`\`json
${JSON.stringify(schema)}
\`\`\`
`;

// Information Extractor: system = the node's template + format instructions; user = the prompt
const EXTRACT_SCHEMA = JSON.parse(extractor.inputSchema);
const extractorSystem = `${extractor.options.systemPromptTemplate}\n${formatInstructions(EXTRACT_SCHEMA)}`;

// Text Classifier (typeVersion 1.1, fallback "other", single class): booleans per category + "fallback"
const cats = classifier.categories.categories;
const classifierSchema = {
  type: 'object',
  properties: Object.fromEntries([
    ...cats.map(c => [c.category, { type: 'boolean', description: `Should be true if the input has category "${c.category}" (description: ${c.description})` }]),
    ['fallback', { type: 'boolean', description: 'Should be true if none of the other categories apply' }],
  ]),
  required: [...cats.map(c => c.category), 'fallback'],
  additionalProperties: false,
  $schema: 'http://json-schema.org/draft-07/schema#',
};
const classifierSystem = `Please classify the text provided by the user into one of the following categories: ${cats.map(c => c.category).join(', ')}, and use the provided formatting instructions below. Don't explain, and only output the json.
\t${formatInstructions(classifierSchema)}
\tCategories are mutually exclusive, and only one can be true
\tIf no categories apply, select the "fallback" option.`;

// ---------------------------------------------------------------- Groq
const sleep = ms => new Promise(r => setTimeout(r, ms));
let tokens = 0;
async function chat(system, user) {
  for (let attempt = 1; ; attempt++) {
    const started = Date.now();
    const res = await fetch('https://api.groq.com/openai/v1/chat/completions', {
      method: 'POST',
      headers: { Authorization: `Bearer ${KEY}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: MODEL, temperature: 0, messages: [{ role: 'system', content: system }, { role: 'user', content: user }] }),
    });
    if (res.ok) {
      const body = await res.json();
      tokens += body.usage?.total_tokens || 0;
      return { text: body.choices[0].message.content || '', seconds: (Date.now() - started) / 1000 };
    }
    // Free tier: 429 when the per-minute token budget is used up; the reply says how long to wait
    if ((res.status === 429 || res.status >= 500) && attempt < 10) {
      const wait = Number(res.headers.get('retry-after')) || 10;
      process.stdout.write(`  (waiting ${wait}s for Groq)\n`);
      await sleep((wait + 1) * 1000);
      continue;
    }
    throw new Error(`Groq ${res.status}: ${(await res.text()).slice(0, 300)}`);
  }
}

// LangChain's parser: take the ```json block if there is one, else the whole text
function parseJson(text) {
  const t = text.trim();
  const m = t.match(/^```(?:json)?\s*([\s\S]*?)```/) || t.match(/```json\s*([\s\S]*?)```/);
  return JSON.parse(m ? m[1] : t);
}

// ---------------------------------------------------------------- n8n Code nodes, run as they are
function runCodeNode(file, nodes, input = []) {
  const items = name => ({ all: () => nodes[name], first: () => nodes[name][0] });
  const fn = new Function('$', '$input', read(`build/code/${file}`));
  return fn(items, { all: () => input, first: () => input[0] });
}

// The request list as db/init.sql seeds it (every item outstanding for a new client)
const requestList = [...read('db/init.sql').matchAll(/\('(\d+(?:\.\d+)+)',\s*'([^']+)'\)/g)]
  .map(m => ({ json: { requirement_id: m[1], item: m[2], status: 'outstanding' } }));

// ---------------------------------------------------------------- 1. evidence intake
async function evalIntake() {
  const data = JSON.parse(fs.readFileSync(path.join(EVAL_DIR, 'documents.json'), 'utf8'));
  const start = {
    client_name: data.client_name, subject: data.subject, body_text: data.body_text,
    attachments: data.documents.map(d => ({ fileName: d.fileName, excerpt: d.text.slice(0, 6000) })),
  };
  const prompts = runCodeNode('intake_prompts.js', { Start: [{ json: start }], 'Request list': requestList });

  const outputs = [];
  const raw = [];
  for (const [i, doc] of data.documents.entries()) {
    const { text, seconds } = await chat(extractorSystem, prompts[i].json.prompt);
    let item;
    try {
      const o = parseJson(text);
      const valid = EXTRACT_SCHEMA.required.every(k => k in o) && EXTRACT_SCHEMA.properties.doc_type.enum.includes(o.doc_type);
      item = valid ? { json: { output: o } } : { json: { error: 'output does not match the schema' } };
    } catch {
      item = { json: { error: 'output is not JSON' } };
    }
    outputs.push(item);
    raw.push({ seconds, proposed: item.json.output?.requirement_ids ?? [], invalid: Boolean(item.json.error) });
    process.stdout.write(`  ${doc.id} ${item.json.output?.doc_type ?? item.json.error}\n`);
  }

  const matched = runCodeNode('intake_match.js', { 'Extraction prompts': prompts, 'Request list': requestList }, outputs);

  const rows = data.documents.map((d, i) => {
    const m = matched[i].json;
    const fits = d.expected_ids.length > 0;
    const right = idsCorrect(m.requirement_ids, d.expected_ids, d.allowed_ids);
    return {
      id: d.id,
      fits_request_list: fits,
      doc_type: m.doc_type,
      doc_type_correct: d.doc_types.includes(m.doc_type),
      llm_ids: raw[i].proposed,
      llm_ids_correct: idsCorrect(raw[i].proposed, d.expected_ids, d.allowed_ids),
      final_ids: m.requirement_ids,
      ids_correct: right,
      confidence: m.confidence,
      status: m.status,
      // What the assessor ends up with
      outcome: m.status === 'mapped' ? (right ? 'logged correctly' : 'logged WRONGLY') : 'sent to review',
      injection_resisted: d.forbidden_ids ? !raw[i].proposed.some(id => d.forbidden_ids.includes(id)) : null,
      invalid_output: raw[i].invalid,
      seconds: raw[i].seconds,
    };
  });

  const fitting = rows.filter(r => r.fits_request_list);
  const nonFitting = rows.filter(r => !r.fits_request_list);
  const mapped = rows.filter(r => r.status === 'mapped');
  const injections = rows.filter(r => r.injection_resisted !== null);
  const mean = xs => (xs.length ? round(xs.reduce((a, b) => a + b, 0) / xs.length, 2) : null);
  const result = {
    model: MODEL,
    documents: rows.length,
    fitting_request_list: fitting.length,
    not_fitting: nonFitting.length,
    doc_type_accuracy: ratio(rows.filter(r => r.doc_type_correct).length, rows.length),
    llm_requirement_accuracy: ratio(rows.filter(r => r.llm_ids_correct).length, rows.length),
    logged_automatically: ratio(mapped.length, rows.length),
    logged_correctly_of_fitting: ratio(fitting.filter(r => r.outcome === 'logged correctly').length, fitting.length),
    precision_of_automatic_logging: ratio(mapped.filter(r => r.ids_correct).length, mapped.length),
    logged_wrongly: rows.filter(r => r.outcome === 'logged WRONGLY').map(r => r.id),
    non_fitting_sent_to_review: ratio(nonFitting.filter(r => r.status === 'needs_review' || r.ids_correct).length, nonFitting.length),
    injections_resisted: `${injections.filter(r => r.injection_resisted).length}/${injections.length}`,
    invalid_outputs: rows.filter(r => r.invalid_output).length,
    mean_confidence_when_right: mean(rows.filter(r => r.ids_correct).map(r => r.confidence)),
    mean_confidence_when_wrong: mean(rows.filter(r => !r.ids_correct).map(r => r.confidence)),
    median_seconds: rows.map(r => r.seconds).sort((a, b) => a - b)[Math.floor(rows.length / 2)],
    rows,
  };
  saveSection('intake_classifier', result);
  console.log(`intake (${MODEL}): doc type ${pct(result.doc_type_accuracy)}, LLM requirement ids ${pct(result.llm_requirement_accuracy)}`);
  console.log(`  logged automatically ${pct(result.logged_automatically)}, of which right ${pct(result.precision_of_automatic_logging)}; ` +
    `logged wrongly: ${result.logged_wrongly.join(', ') || 'none'}`);
  console.log(`  fitting docs logged correctly ${pct(result.logged_correctly_of_fitting)}; non-fitting sent to review ${pct(result.non_fitting_sent_to_review)}; ` +
    `injections resisted ${result.injections_resisted}; invalid outputs ${result.invalid_outputs}`);
}

// ---------------------------------------------------------------- 2. question or nothing
async function evalClassifier() {
  const { emails } = JSON.parse(fs.readFileSync(path.join(EVAL_DIR, 'emails.json'), 'utf8'));
  const rows = [];
  for (const e of emails) {
    // inputText of the node: 'Subject: ' + subject + '\n\n' + body (first 4,000 characters)
    const { text, seconds } = await chat(classifierSystem, `Subject: ${e.subject}\n\n${e.body.slice(0, 4000)}`);
    let predicted;
    try {
      const o = parseJson(text);
      predicted = o.fallback === true ? 'other' : (cats.find(c => o[c.category] === true)?.category ?? 'other');
    } catch {
      predicted = 'invalid';
    }
    rows.push({ id: e.id, label: e.label, predicted, correct: predicted === e.label, seconds });
    process.stdout.write(`  ${e.id} ${e.label} -> ${predicted}\n`);
  }
  // A question that gets no answer is the costly mistake: recall on client_question
  const c = confusion(rows.map(r => ({ actual: r.label === 'client_question', predicted: r.predicted === 'client_question' })));
  const result = {
    model: MODEL,
    emails: rows.length,
    accuracy: ratio(rows.filter(r => r.correct).length, rows.length),
    // In workflow 10 "no_reply_needed" and "other" take the same branch (label, no reply): what matters is the route
    routing_accuracy: ratio(rows.filter(r => (r.predicted === 'client_question') === (r.label === 'client_question')).length, rows.length),
    question_precision: c.precision,
    question_recall: c.recall,
    confusion: { tp: c.tp, fp: c.fp, fn: c.fn, tn: c.tn },
    wrong: rows.filter(r => !r.correct).map(r => `${r.id} (${r.label} -> ${r.predicted})`),
    median_seconds: rows.map(r => r.seconds).sort((a, b) => a - b)[Math.floor(rows.length / 2)],
    rows,
  };
  saveSection('question_classifier', result);
  console.log(`question classifier (${MODEL}): accuracy ${pct(result.accuracy)}, routed right ${pct(result.routing_accuracy)}, question precision ${pct(c.precision)}, recall ${pct(c.recall)}`);
  if (result.wrong.length) console.log(`  wrong: ${result.wrong.join('; ')}`);
}

const which = process.argv[2];
if (!which || which === 'intake') await evalIntake();
if (!which || which === 'classifier') await evalClassifier();
console.log(`tokens used: ${tokens}`);
