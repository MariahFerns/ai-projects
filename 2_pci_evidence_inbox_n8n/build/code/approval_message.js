// The assessor's approval email: the client's question, the AI draft, and which sources the agent used.
// The Approve / Decline buttons n8n adds are links through the ngrok URL back to this execution.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const s = $('Start').first().json;
const agent = $('Draft answer').first().json;
const draft = String(agent.output || '').trim();

const sources = (agent.intermediateSteps || []).map(st => {
  const tool = st.action?.tool || 'tool';
  let input = st.action?.toolInput;
  if (input && typeof input === 'object') input = Object.values(input).filter(v => typeof v === 'string').join(' / ');
  return `${esc(tool)}${input ? `: <i>${esc(String(input).slice(0, 120))}</i>` : ''}`;
});

const box = 'style="border-left:3px solid #d0d7de;padding:4px 12px;margin:8px 0;white-space:pre-wrap"';
const html = `<p><b>${esc(s.client_name)}</b> asked a question. Review the AI draft below.</p>
<p><b>From:</b> ${esc(s.from_name)} &lt;${esc(s.from_address)}&gt;<br><b>Subject:</b> ${esc(s.subject)}</p>
<p><b>Question</b></p><div ${box}>${esc(String(s.body_text).slice(0, 3000))}</div>
<p><b>Draft answer</b></p><div ${box}>${esc(draft)}</div>
<p><b>Sources the agent consulted:</b> ${sources.length ? sources.join('; ') : '<b>none</b> (check the answer carefully)'}</p>
<p style="color:#57606a">"Send to client" replies in the client's thread exactly as above.
"Don't send" saves it as a Gmail draft in the thread for you to edit. No answer within 24 hours = saved as a draft.</p>`;

return [{ json: { html, draft } }];
