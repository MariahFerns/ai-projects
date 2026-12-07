// Fixed-template emails for an email that contained cardholder data. No LLM is involved, and neither
// message repeats any card data: only the kind of data, where it was, and how many matches.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const TYPE_NAMES = { pan: 'full card numbers (PAN)', track_data: 'magnetic-stripe (track) data', cvv: 'card verification codes' };
const s = $('Start').first().json;
const types = s.chd.types.map(t => TYPE_NAMES[t] || t);
const where = s.chd.locations.map(esc).join(', ');

const alert_html = `<p><b>Cardholder data was received by the evidence inbox and quarantined.</b></p>
<table style="font-size:14px">
<tr><td><b>Client</b></td><td>${esc(s.client_name)}</td></tr>
<tr><td><b>From</b></td><td>${esc(s.from_name)} &lt;${esc(s.from_address)}&gt;</td></tr>
<tr><td><b>Subject</b></td><td>${esc(s.subject)}</td></tr>
<tr><td><b>Found</b></td><td>${esc(types.join(', '))} (${s.chd.count} match${s.chd.count === 1 ? '' : 'es'})</td></tr>
<tr><td><b>Where</b></td><td>${where}</td></tr>
</table>
<p>What the automation did: labelled the email <b>PCI/Quarantine</b>, removed it from the inbox, sent nothing to any AI model,
saved no execution data, and asked the sender to redact and resend.</p>
<p><b>Your next steps:</b> follow the team's procedure for cardholder data received in error: delete the email from the
mailbox (including Trash) once it is recorded, and make sure the client knows the data left their environment.</p>`;

const reply_html = `<p>Dear ${esc(s.from_name)},</p>
<p>We received your email "${esc(s.subject)}", but it appears to contain payment card data
(${esc(types.join(', '))}) in: ${where}.</p>
<p>To protect that data we have <b>not processed</b> the email, and it has been set aside for secure handling by your assessor.</p>
<p>Please:</p>
<ol>
  <li>Do not forward the original email or resend it as it is.</li>
  <li>Remove the card data (full card numbers may be truncated to at most the first six and last four digits), then send the evidence again.</li>
  <li>Follow your organisation's procedure for cardholder data sent outside the cardholder data environment.</li>
</ol>
<p>Your assessor will be in touch if anything else is needed.</p>
<p>Kind regards,<br>PCI DSS Assessment Team</p>`;

return [{ json: { alert_html, reply_html } }];
