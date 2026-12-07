// Decide whether this email is something the inbox should handle at all, and build the context
// every later step uses. Runs before any LLM: unknown senders and automated mail never reach one.
const msg = $('Get message').first();
const m = msg.json;
const client = $input.first().json;  // from "Find client" (empty when the sender isn't a known contact)

const fromAddress = String(m.from?.value?.[0]?.address || '').toLowerCase();
const fromName = m.from?.value?.[0]?.name || fromAddress;
const inbox = String($env.INBOX_ADDRESS || '').toLowerCase();
const headerText = JSON.stringify(m.headers || {}).toLowerCase();

// RFC 3834 auto-replies, bulk/list mail, delivery failures: replying to these causes mail loops
const automated =
  /auto-submitted: auto-(replied|generated)/.test(headerText) ||
  /precedence: (bulk|list|junk|auto_reply)/.test(headerText) ||
  /"list-id"/.test(headerText) ||
  /x-autoreply|x-autorespond/.test(headerText) ||
  /^(mailer-daemon|postmaster|no-?reply)/.test(fromAddress);

let ignoreReason = null;
if (!fromAddress) ignoreReason = 'no sender address';
else if (fromAddress === inbox) ignoreReason = 'sent by the inbox itself';
else if (automated) ignoreReason = 'automated message';
else if (!client.client_id) ignoreReason = 'sender is not a registered client contact';

const attachmentKeys = Object.keys(msg.binary || {}).filter(k => k.startsWith('attachment_'));

return [{
  json: {
    gmail_message_id: m.id,
    thread_id: m.threadId,
    subject: m.subject || '(no subject)',
    from_address: fromAddress,
    from_name: fromName,
    body_text: String(m.text || '').slice(0, 20000),
    received_at: m.date,
    client_id: client.client_id || null,
    client_name: client.client_name || null,
    assessor_email: client.assessor_email || $env.ADMIN_EMAIL,
    attachment_keys: attachmentKeys,
    ignore: ignoreReason !== null,
    ignore_reason: ignoreReason,
  },
  binary: msg.binary || {},
}];
