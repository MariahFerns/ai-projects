// The receipt sent to the client. Built from database rows, not written by the LLM, so it can only
// state facts: which files arrived, where they were logged, and what is still outstanding.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const DOC_TYPES = {
  policy: 'Policy', procedure: 'Procedure', standard: 'Standard', incident_response_plan: 'Incident response plan',
  network_diagram: 'Network diagram', data_flow_diagram: 'Data-flow diagram', asv_scan_report: 'ASV scan report',
  internal_scan_report: 'Internal vulnerability scan', penetration_test_report: 'Penetration test report',
  segmentation_test_report: 'Segmentation test', training_records: 'Training records',
  configuration_evidence: 'Configuration evidence', log_review_evidence: 'Log review evidence',
  patch_records: 'Patch records', vendor_list: 'Service provider list', other: 'Other', unknown: 'Not identified',
};
const start = $('Start').first().json;
const files = $('Match to request list').all().map(i => i.json);
const requests = $input.all().map(i => i.json).filter(r => r.requirement_id);

const cell = 'style="border:1px solid #d0d7de;padding:6px 8px;text-align:left;vertical-align:top"';
const rows = files.map(f => `<tr>
  <td ${cell}>${esc(f.file_name)}</td>
  <td ${cell}>${esc(DOC_TYPES[f.doc_type] || f.doc_type)}${f.title ? `<br><small>${esc(f.title)}</small>` : ''}</td>
  <td ${cell}>${f.status === 'mapped'
      ? `Logged against ${f.requirement_ids.map(esc).join(', ')}`
      : 'Your assessor will review where this belongs'}</td>
</tr>`).join('');

const outstanding = requests.filter(r => r.status === 'outstanding');
const review = requests.filter(r => r.status === 'needs_review');
const li = r => `<li>${esc(r.requirement_id)} ${esc(r.item)} <span style="color:#57606a">(due ${esc(String(r.due_date).slice(0, 10))})</span></li>`;

const html = `<p>Dear ${esc(start.from_name)},</p>
<p>Thank you. We received ${files.length} file${files.length === 1 ? '' : 's'} for <b>${esc(start.client_name)}</b>:</p>
<table style="border-collapse:collapse;font-size:14px">
  <tr><th ${cell}>File</th><th ${cell}>Identified as</th><th ${cell}>Status</th></tr>
  ${rows}
</table>
${outstanding.length
    ? `<p><b>Still outstanding (${outstanding.length} of ${requests.length}):</b></p><ul>${outstanding.map(li).join('')}</ul>`
    : '<p><b>Every item on your evidence request list has now been received.</b></p>'}
${review.length ? `<p>Received and waiting for your assessor to confirm: ${review.map(r => esc(r.requirement_id)).join(', ')}.</p>` : ''}
<p style="color:#57606a;font-size:12px">This is an automated receipt. It confirms that files arrived; it is not an assessment of the evidence.
Please never send cardholder data (full card numbers, card verification codes or magnetic-stripe data) by email.</p>
<p>Kind regards,<br>PCI DSS Assessment Team</p>`;

return [{ json: { html } }];
