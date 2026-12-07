// Check the LLM's classification against the client's real request list before anything is saved.
// Only requirement ids that exist on the list are kept; low confidence or no match -> "needs_review",
// so a person decides. The LLM labels files; it can't invent requirement ids or mark items "accepted".
const MIN_CONFIDENCE = 0.7;
const prompts = $('Extraction prompts').all();
const known = new Set($('Request list').all().map(i => i.json.requirement_id).filter(Boolean));

return $input.all().map((item, i) => {
  const o = item.json.output || {};
  const proposed = (Array.isArray(o.requirement_ids) ? o.requirement_ids : []).map(s => String(s).trim());
  const ids = [...new Set(proposed.filter(id => known.has(id)))];
  let confidence = Number(o.confidence);
  if (!Number.isFinite(confidence)) confidence = 0;
  confidence = Math.min(1, Math.max(0, confidence));
  const failed = Boolean(item.json.error) || !item.json.output;
  return {
    json: {
      file_name: prompts[i]?.json.fileName || `attachment ${i + 1}`,
      doc_type: failed ? 'unknown' : String(o.doc_type || 'other'),
      title: String(o.title || '').slice(0, 200),
      doc_date: /^\d{4}-\d{2}-\d{2}$/.test(o.document_date || '') ? o.document_date : '',
      requirement_ids: ids,
      ignored_ids: proposed.filter(id => !known.has(id)),
      confidence,
      reason: String(o.reason || (failed ? 'classification failed' : '')).slice(0, 300),
      status: !failed && ids.length && confidence >= MIN_CONFIDENCE ? 'mapped' : 'needs_review',
    },
  };
});
