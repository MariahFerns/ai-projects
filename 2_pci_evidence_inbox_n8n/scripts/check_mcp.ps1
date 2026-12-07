<#
.SYNOPSIS
  Checks that n8n can reach project 1's MCP server with PCI_MCP_TOKEN, the way workflow 30 does.
    1. the token in .env looks like a JWT (a partly copied token is the usual mistake)
    2. from inside the n8n container: initialize with the token      -> 200
    3. the same without a token                                      -> 401
    4. the tools the server offers this token, and which of them workflow 30 enables
  The token is never printed.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$line = Get-Content (Join-Path $root '.env') | Where-Object { $_ -match '^PCI_MCP_TOKEN=' } | Select-Object -First 1
$tok = "$line" -replace '^PCI_MCP_TOKEN=', ''
$tok = $tok.Trim()

if ($tok -notmatch '^eyJ[\w-]+\.[\w-]+\.[\w-]+$') {
    Write-Host "FAIL  PCI_MCP_TOKEN is not a whole JWT (expected 3 dot-separated parts starting with eyJ; got $($tok.Split('.').Count) part(s), $($tok.Length) chars)." -ForegroundColor Red
    Write-Host '      Re-issue it (cd ..\1_pci_precheck_agent\scripts ; py -m mcp_tokens issue n8n-evidence-inbox --days 90) and copy only the last line.'
    exit 1
}
$p = $tok.Split('.')[1].Replace('-', '+').Replace('_', '/')
while ($p.Length % 4) { $p += '=' }
$claims = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($p)) | ConvertFrom-Json
$exp = [DateTimeOffset]::FromUnixTimeSeconds($claims.exp).LocalDateTime
$color = 'Green'; if ($exp -lt (Get-Date)) { $color = 'Red' }
Write-Host ("ok    token for '{0}', scope '{1}', expires {2:yyyy-MM-dd HH:mm}" -f $claims.sub, $claims.scope, $exp) -ForegroundColor $color

# Runs inside the n8n container, so it uses the same network name (mcp) and host header as workflow 30.
$js = @'
const URL = "http://mcp:8765/mcp";
const base = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"};
const init = JSON.stringify({jsonrpc: "2.0", id: 1, method: "initialize",
  params: {protocolVersion: "2025-03-26", capabilities: {}, clientInfo: {name: "check_mcp", version: "1"}}});
const data = t => JSON.parse(t.split("\n").find(l => l.startsWith("data:")).slice(5));
let failed = 0;
const report = (name, got, want) => { const ok = got === want; if (!ok) failed++; console.log(`${ok ? "ok  " : "FAIL"}  ${name.padEnd(28)} got ${got}, expected ${want}`); };
try {
  const auth = {...base, Authorization: "Bearer " + process.env.T};
  let r = await fetch(URL, {method: "POST", headers: auth, body: init});
  report("initialize with token", r.status, 200);
  const sid = r.headers.get("mcp-session-id"); await r.text();
  r = await fetch(URL, {method: "POST", headers: base, body: init});
  report("initialize without token", r.status, 401); await r.text();
  const s = {...auth, ...(sid ? {"mcp-session-id": sid} : {})};
  await fetch(URL, {method: "POST", headers: s, body: JSON.stringify({jsonrpc: "2.0", method: "notifications/initialized"})});
  r = await fetch(URL, {method: "POST", headers: s, body: JSON.stringify({jsonrpc: "2.0", id: 2, method: "tools/list"})});
  const names = data(await r.text()).result.tools.map(t => t.name);
  const enabled = ["search_pci_standard", "search_remediation_playbook"];
  for (const n of names) console.log(`      tool ${n.padEnd(30)} ${enabled.includes(n) ? "enabled in workflow 30" : "not offered to the agent"}`);
  for (const n of enabled) if (!names.includes(n)) { failed++; console.log(`FAIL  workflow 30 enables ${n}, but the server doesn't offer it`); }
} catch (e) {
  failed++; console.log("FAIL  cannot reach http://mcp:8765 from n8n: " + (e.cause?.code || e.message));
  console.log("      Is project 1's MCP container running, and is n8n on its network? (docker compose --profile mcp up -d in project 1)");
}
process.exit(failed ? 1 : 0);
'@
$js | docker exec -i -e "T=$tok" pci_inbox_n8n node --input-type=module -
if ($LASTEXITCODE) { exit 1 }
Write-Host "`nAll good: workflow 30 can use the MCP server." -ForegroundColor Green
