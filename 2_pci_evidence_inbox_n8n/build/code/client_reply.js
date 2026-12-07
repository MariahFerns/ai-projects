// The approved (or draft) answer as an email body.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const s = $('Start').first().json;
const draft = $('Approval message').first().json.draft;
const approved = $('Ask assessor').first().json.data?.approved === true;

const html = `<p>Dear ${esc(s.from_name)},</p>
<div style="white-space:pre-wrap">${esc(draft)}</div>
<p>Kind regards,<br>PCI DSS Assessment Team</p>
<p style="color:#57606a;font-size:12px">This guidance explains what the PCI DSS standard says. Whether your controls meet a
requirement is determined during the assessment.</p>`;

return [{ json: { html, approved, decision: approved ? 'approved' : 'declined' } }];
