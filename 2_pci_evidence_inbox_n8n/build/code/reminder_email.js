// Weekly reminder to each client's contacts: what is still outstanding, from the "Reminder data" query.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

return $input.all().filter(i => i.json.contacts && (i.json.items || []).length).map(({ json: c }) => {
  const overdue = c.items.filter(r => r.overdue);
  const li = r => `<li>${esc(r.requirement_id)} ${esc(r.item)} <span style="color:${r.overdue ? '#cf222e' : '#57606a'}">(due ${esc(r.due_date)}${r.overdue ? ', overdue' : ''})</span></li>`;
  const html = `<p>Hello,</p>
<p>A reminder for <b>${esc(c.client_name)}</b>: these items on your PCI DSS evidence request list are still outstanding
(assessment due ${esc(c.assessment_due)}):</p>
<ul>${c.items.map(li).join('')}</ul>
<p>Reply to this email with the documents attached. PDF and Office files are logged automatically within a minute.</p>
<p style="color:#57606a;font-size:12px">Please never send cardholder data (full card numbers, card verification codes or magnetic-stripe data) by email.</p>
<p>Kind regards,<br>PCI DSS Assessment Team</p>`;
  return {
    json: {
      to: c.contacts,
      subject: `PCI DSS evidence: ${c.items.length} item${c.items.length === 1 ? '' : 's'} outstanding${overdue.length ? ` (${overdue.length} overdue)` : ''}`,
      html,
    },
  };
});
