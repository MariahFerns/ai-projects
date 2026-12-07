// What the agent's "client evidence status" tool returns: this client's request list as plain text.
const rows = $input.all().map(i => i.json).filter(r => r.requirement_id);
if (!rows.length) return [{ json: { response: 'No evidence request list found for this client.' } }];
const by = st => rows.filter(r => r.status === st);
const line = r => `- ${r.requirement_id} ${r.item} (due ${String(r.due_date).slice(0, 10)})`;
const parts = [`Evidence request list for ${rows[0].client_name}: ${rows.length} items, assessment due ${String(rows[0].assessment_due).slice(0, 10)}.`];
for (const [st, title] of [['outstanding', 'Outstanding'], ['needs_review', 'Received, assessor reviewing'], ['received', 'Received'], ['accepted', 'Accepted']]) {
  const list = by(st);
  if (list.length) parts.push(`${title} (${list.length}):\n${list.map(line).join('\n')}`);
}
return [{ json: { response: parts.join('\n\n') } }];
