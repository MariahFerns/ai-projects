// Attachments that can't be checked for card data automatically (images, archives, legacy .doc/.xls,
// unreadable files). Fail closed: nothing is classified or logged until a person has looked.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const s = $('Start').first().json;
const held = s.unscannable.map(esc);
const all = [...s.attachments.map(a => esc(a.fileName)), ...held];

const alert_html = `<p><b>Evidence held for manual review</b> (it could not be checked for card data automatically).</p>
<table style="font-size:14px">
<tr><td><b>Client</b></td><td>${esc(s.client_name)}</td></tr>
<tr><td><b>From</b></td><td>${esc(s.from_name)} &lt;${esc(s.from_address)}&gt;</td></tr>
<tr><td><b>Subject</b></td><td>${esc(s.subject)}</td></tr>
<tr><td><b>Not scannable</b></td><td>${held.join(', ')}</td></tr>
<tr><td><b>All files</b></td><td>${all.join(', ')}</td></tr>
</table>
<p>The email is labelled <b>PCI/Needs-Review</b>. Check the files for cardholder data before saving them anywhere,
then update the client's evidence request list.</p>`;

const reply_html = `<p>Dear ${esc(s.from_name)},</p>
<p>Thank you, we received your email "${esc(s.subject)}" with ${all.length} file${all.length === 1 ? '' : 's'}.</p>
<p>Some files (${held.join(', ')}) are in a format we can't check automatically, such as images or archives,
so your assessor will review them before they are logged. There is nothing you need to do.</p>
<p style="color:#57606a;font-size:12px">Tip: PDF and Office documents are logged within a minute.</p>
<p>Kind regards,<br>PCI DSS Assessment Team</p>`;

return [{ json: { alert_html, reply_html } }];
