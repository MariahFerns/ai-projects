// The assessor's morning digest, one email per assessor, from the "Digest data" query.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const cell = 'style="border:1px solid #d0d7de;padding:6px 8px;text-align:left;vertical-align:top"';

return $input.all().filter(i => i.json.assessor_email).map(({ json: a }) => {
  const clients = a.clients || [];
  const rows = clients.map(c => {
    const recv = (c.received_24h || []).map(f =>
      `${esc(f.file)}${f.reqs?.length ? ` &rarr; ${f.reqs.map(esc).join(', ')}` : ''}${f.status === 'needs_review' ? ' <b>(review)</b>' : ''}`).join('<br>');
    return `<tr>
      <td ${cell}><b>${esc(c.client)}</b><br><small>assessment due ${esc(c.due)}</small></td>
      <td ${cell}>${recv || '-'}</td>
      <td ${cell}>${c.outstanding}${c.overdue ? ` <b style="color:#cf222e">(${c.overdue} overdue)</b>` : ''}</td>
      <td ${cell}>${c.needs_review}</td>
      <td ${cell}>${c.pending_questions}</td>
      <td ${cell}>${c.quarantined_24h ? `<b style="color:#cf222e">${c.quarantined_24h}</b>` : 0}</td>
    </tr>`;
  }).join('');
  const html = `<p>Good morning. Evidence inbox, last 24 hours:</p>
<table style="border-collapse:collapse;font-size:14px">
<tr><th ${cell}>Client</th><th ${cell}>Received</th><th ${cell}>Outstanding</th><th ${cell}>Files to review</th><th ${cell}>Questions awaiting you</th><th ${cell}>Card data quarantined</th></tr>
${rows}
</table>
${Number(a.stuck) ? `<p style="color:#cf222e"><b>${a.stuck} email(s) started processing over an hour ago and never finished.</b> Check the n8n executions list.</p>` : ''}`;
  const subjectBits = clients.filter(c => c.quarantined_24h).length ? ' - card data quarantined' : '';
  return { json: { to: a.assessor_email, subject: `[PCI inbox] Daily digest${subjectBits}`, html } };
});
