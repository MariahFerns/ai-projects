<#
.SYNOPSIS
  Sets up (or updates) the PCI DSS Evidence Inbox: .env, containers, demo contacts, n8n credentials, workflows.

.DESCRIPTION
  Safe to re-run. Run it again after editing workflows (node build\build_workflows.mjs) to re-import them.

  Stage 1:  .\scripts\setup.ps1
            Everything except the triggers that need Gmail. Then connect Gmail in n8n and run workflow 50 once.
  Stage 2:  .\scripts\setup.ps1 -Activate
            Also publishes the Gmail push receiver (00), the daily digest (40) and the watch renewal (50).

  -ResetGmail  Rewrites the "Evidence inbox Gmail" credential from GOOGLE_OAUTH_CLIENT_ID / _SECRET in .env,
               e.g. after switching to another Google Cloud project's OAuth client. Its login is cleared:
               click "Sign in with Google" in n8n again afterwards.
#>
param(
    [switch]$Activate,
    [switch]$ResetGmail
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$OutputEncoding = New-Object System.Text.UTF8Encoding $false

function Write-Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

# ------------------------------------------------------------------ .env
function Read-EnvFile {
    $values = @{}
    foreach ($line in Get-Content .env) {
        if ($line -match '^\s*([A-Z0-9_]+)\s*=(.*)$') {
            $v = ($Matches[2] -replace '\s+#.*$', '').Trim().Trim('"').Trim("'")
            $values[$Matches[1]] = $v
        }
    }
    return $values
}
function Set-EnvValue($key, $value) {
    $lines = Get-Content .env
    $out = foreach ($line in $lines) {
        if ($line -match "^\s*$key\s*=(.*)$") {
            $comment = ''
            if ($Matches[1] -match '(\s+#.*)$') { $comment = $Matches[1] }
            "$key=$value$comment"
        } else { $line }
    }
    [System.IO.File]::WriteAllLines((Join-Path $root '.env'), [string[]]$out, (New-Object System.Text.UTF8Encoding $false))
}
function New-Secret([int]$bytes = 32) {
    $buf = New-Object byte[] $bytes
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buf)
    return -join ($buf | ForEach-Object { $_.ToString('x2') })
}

Write-Step 'Settings (.env)'
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
    Write-Host 'Created .env from .env.example'
}
$envv = Read-EnvFile
foreach ($k in 'POSTGRES_PASSWORD', 'N8N_ENCRYPTION_KEY', 'PUBSUB_VERIFICATION_TOKEN') {
    if (-not $envv[$k]) { Set-EnvValue $k (New-Secret); Write-Host "Generated $k" }
}
$envv = Read-EnvFile

$required = [ordered]@{
    NGROK_AUTHTOKEN = 'ngrok tunnel'; NGROK_DOMAIN = 'ngrok tunnel'
    GOOGLE_OAUTH_CLIENT_ID = 'Gmail login'; GOOGLE_OAUTH_CLIENT_SECRET = 'Gmail login'
    GCP_PUBSUB_TOPIC = 'Gmail push'; INBOX_ADDRESS = 'Gmail push'; ADMIN_EMAIL = 'error alerts'
    DEMO_ASSESSOR_EMAIL = 'approvals and alerts'; DEMO_CLIENT_EMAIL_BLUEPEAK = 'a test sender'
    GROQ_API_KEY = 'LLM'; PCI_MCP_TOKEN = 'client questions (project 1 MCP)'
}
$missing = @($required.Keys | Where-Object { -not $envv[$_] })
foreach ($k in $missing) { Write-Host ("  not set: {0,-28} needed for: {1}" -f $k, $required[$k]) -ForegroundColor Yellow }
if ($Activate -and $missing.Count) { throw 'Fill in the values above in .env before -Activate.' }

# ------------------------------------------------------------------ containers
Write-Step 'Containers'
$net = docker network ls --filter name=^pci_precheck_agent_default$ --format '{{.Name}}'
if (-not $net) {
    Write-Host "Project 1's Docker network is missing. Start its MCP server first:" -ForegroundColor Yellow
    Write-Host '  cd ..\1_pci_precheck_agent ; docker compose --profile mcp up -d'
    throw 'Network pci_precheck_agent_default not found.'
}
$services = @('postgres', 'n8n')
if ($envv['NGROK_AUTHTOKEN'] -and $envv['NGROK_DOMAIN']) { $services += 'ngrok' }
else { Write-Host 'ngrok not started (NGROK_AUTHTOKEN / NGROK_DOMAIN empty): webhooks and approvals stay offline.' -ForegroundColor Yellow }
docker compose up -d @services
if ($LASTEXITCODE) { throw 'docker compose up failed' }

Write-Host -NoNewline 'Waiting for n8n'
for ($i = 0; $i -lt 90; $i++) {
    $state = docker inspect -f '{{.State.Health.Status}}' pci_inbox_n8n
    if ($state -eq 'healthy') { break }
    Write-Host -NoNewline '.'; Start-Sleep -Seconds 2
}
Write-Host ''
if ($state -ne 'healthy') { throw 'n8n did not become healthy: docker compose logs n8n' }

function Invoke-Psql($database, $sql, [hashtable]$vars = @{}) {
    $dockerArgs = @('exec', '-i', 'pci_inbox_postgres', 'psql', '-v', 'ON_ERROR_STOP=1', '-q', '-t', '-A', '-U', $envv['POSTGRES_USER'], '-d', $database)
    foreach ($k in $vars.Keys) { $dockerArgs += @('-v', "$k=$($vars[$k])") }
    $result = $sql | docker @dockerArgs
    if ($LASTEXITCODE) { throw "psql failed: $sql" }
    return $result
}

# ------------------------------------------------------------------ demo contacts
Write-Step 'Demo contacts (fictional clients, your test mailboxes)'
Invoke-Psql 'evidence_inbox' @"
UPDATE clients SET assessor_email = nullif(:'assessor', '');
INSERT INTO client_contacts (email, client_id, name)
SELECT lower(:'bluepeak'), 'bluepeak', 'Bluepeak test sender' WHERE :'bluepeak' <> ''
ON CONFLICT (email) DO UPDATE SET client_id = EXCLUDED.client_id;
INSERT INTO client_contacts (email, client_id, name)
SELECT lower(:'harbourline'), 'harbourline', 'Harbourline test sender' WHERE :'harbourline' <> ''
ON CONFLICT (email) DO UPDATE SET client_id = EXCLUDED.client_id;
"@ @{ assessor = $envv['DEMO_ASSESSOR_EMAIL']; bluepeak = $envv['DEMO_CLIENT_EMAIL_BLUEPEAK']; harbourline = $envv['DEMO_CLIENT_EMAIL_HARBOURLINE'] } | Out-Null
Invoke-Psql 'evidence_inbox' 'SELECT client_id || '': '' || email FROM client_contacts ORDER BY 1;' | ForEach-Object { Write-Host "  $_" }

# ------------------------------------------------------------------ credentials
Write-Step 'n8n credentials'
$creds = @(
    @{ id = 'pciInboxPgCred01'; name = 'Evidence Inbox DB'; type = 'postgres'
       data = @{ host = 'postgres'; port = 5432; database = 'evidence_inbox'; user = $envv['POSTGRES_USER']; password = $envv['POSTGRES_PASSWORD']; ssl = 'disable' } },
    @{ id = 'pciInboxGroqCr01'; name = 'Groq account'; type = 'groqApi'; data = @{ apiKey = $envv['GROQ_API_KEY'] } },
    @{ id = 'pciInboxMcpCred1'; name = 'PCI precheck MCP (read-only token)'; type = 'httpBearerAuth'; data = @{ token = $envv['PCI_MCP_TOKEN'] } }
)
# Gmail: import only once. Re-importing would wipe the OAuth tokens you got by clicking "Connect".
$gmailExists = Invoke-Psql 'n8n' "SELECT count(*) FROM credentials_entity WHERE id = 'pciInboxGmailCr1';"
if (-not $envv['GOOGLE_OAUTH_CLIENT_ID']) {
    Write-Host '  Gmail credential not created yet: set GOOGLE_OAUTH_CLIENT_ID / _SECRET and re-run' -ForegroundColor Yellow
} elseif ($ResetGmail -or [int]"$gmailExists".Trim() -eq 0) {
    if ($ResetGmail) { Write-Host '  Gmail credential rewritten from .env: sign in with Google again in n8n' -ForegroundColor Yellow }
    $creds += @{ id = 'pciInboxGmailCr1'; name = 'Evidence inbox Gmail'; type = 'gmailOAuth2'
                 data = @{ clientId = $envv['GOOGLE_OAUTH_CLIENT_ID']; clientSecret = $envv['GOOGLE_OAUTH_CLIENT_SECRET'] } }
} else { Write-Host '  Gmail credential exists: kept (with its login)' }
# Handed to the import inside the container and deleted straight after, so the secrets never sit in a file on
# this PC. Passed base64-encoded in an environment variable of this one `docker exec` (not stored in the
# container's config): piping text from Windows PowerShell can add a byte-order mark that breaks the JSON.
# (stderr is redirected inside the container: in Windows PowerShell 5.1, 2>&1 on a native command throws)
$json = ConvertTo-Json -InputObject @($creds) -Depth 5 -Compress
$b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json))
docker exec -e "CREDS_B64=$b64" pci_inbox_n8n sh -c 'umask 077; echo $CREDS_B64 | base64 -d > /tmp/creds.json; n8n import:credentials --input=/tmp/creds.json 2>&1; rc=$?; rm -f /tmp/creds.json; exit $rc' |
    Where-Object { $_ -cmatch 'Successfully|Error' } | ForEach-Object { Write-Host "  $_" }
if ($LASTEXITCODE) { throw 'Credential import failed' }

# ------------------------------------------------------------------ workflows
Write-Step 'Workflows'
docker exec pci_inbox_n8n sh -c 'n8n import:workflow --separate --input=/import/workflows 2>&1' |
    Where-Object { $_ -cmatch 'Successfully|Error' } | ForEach-Object { Write-Host "  $_" }
if ($LASTEXITCODE) { throw 'Workflow import failed' }

# n8n 2.x publishes a workflow only if every credential it uses exists, so nothing is published before Gmail's.
# Sub-workflows and the error workflow are published then; the Gmail-triggered ones only with -Activate.
$gmailExists = Invoke-Psql 'n8n' "SELECT count(*) FROM credentials_entity WHERE id = 'pciInboxGmailCr1';"
if ([int]"$gmailExists".Trim() -eq 0) {
    Write-Host '  Imported, not published: the Gmail credential is missing (see above).' -ForegroundColor Yellow
} else {
    # Order matters: n8n refuses to publish a workflow whose sub-workflows aren't published yet.
    # Calls: 00 -> 10 -> 20, 30 -> 35. The error workflow (90) goes first, since all others name it.
    $publish = @('pciInbox90ErrAlr', 'pciInbox35Status', 'pciInbox20Intake', 'pciInbox30Questn', 'pciInbox10Router')
    if ($Activate) { $publish += @('pciInbox00Pushrx', 'pciInbox40Digest', 'pciInbox50Watchr') }
    foreach ($id in $publish) {
        $out = docker exec pci_inbox_n8n sh -c "n8n publish:workflow --id=$id 2>&1"
        if ($LASTEXITCODE) { $out | Select-Object -Last 5 | ForEach-Object { Write-Host "  $_" }; throw "Publishing $id failed" }
        Write-Host "  published $id"
    }
    Write-Host 'Restarting n8n so it picks up the published workflows'
    docker compose restart n8n | Out-Null
}

# ------------------------------------------------------------------ next steps
Write-Step 'Done'
Write-Host "n8n editor:       http://localhost:5678   (first visit: create the owner account)"
Write-Host "ngrok inspector:  http://localhost:4040"
if ($envv['NGROK_DOMAIN']) {
    Write-Host "Pub/Sub push URL: https://$($envv['NGROK_DOMAIN'])/webhook/gmail-push?token=$($envv['PUBSUB_VERIFICATION_TOKEN'])"
}
if (-not $Activate) {
    Write-Host @"

Next:
  1. In n8n: Overview -> Credentials -> "Evidence inbox Gmail" -> Connect, sign in as the INBOX account.
  2. Open "50 Gmail Setup & Watch Renewal" -> Execute workflow (creates the PCI/* labels, starts Gmail push).
  3. Run:  .\scripts\setup.ps1 -Activate
"@
}
