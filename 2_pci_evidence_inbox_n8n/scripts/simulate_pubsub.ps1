<#
.SYNOPSIS
  Checks the public side of the ngrok tunnel, the way Google and the internet see it.
    1. a Pub/Sub push with the right token   -> 204 (and workflow 00 runs: see n8n's Executions list)
    2. the same push with a wrong token      -> 403
    3. the n8n editor through the tunnel     -> 404 (the traffic policy keeps it private)
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$envv = @{}
foreach ($line in Get-Content (Join-Path $root '.env')) {
    if ($line -match '^\s*([A-Z0-9_]+)\s*=(.*)$') { $envv[$Matches[1]] = ($Matches[2] -replace '\s+#.*$', '').Trim() }
}
if (-not $envv['NGROK_DOMAIN']) { throw 'NGROK_DOMAIN is not set in .env' }
$base = "https://$($envv['NGROK_DOMAIN'])"

# PowerShell's user agent looks like a browser, so ngrok's free plan would answer with its "You are about to visit"
# warning page (200). Pub/Sub never sees that page; this header skips it so we get the real answer.
$skipWarning = @{ 'ngrok-skip-browser-warning' = '1' }

function Get-Status($method, $url, $body) {
    try {
        $r = Invoke-WebRequest -Method $method -Uri $url -Body $body -ContentType 'application/json' -Headers $skipWarning -UserAgent 'pci-inbox-check' -UseBasicParsing -TimeoutSec 30
        return [int]$r.StatusCode
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        throw
    }
}

# What Pub/Sub sends: the Gmail notification, base64-encoded, inside a "message" envelope
$notification = @{ emailAddress = $envv['INBOX_ADDRESS']; historyId = '1' } | ConvertTo-Json -Compress
$push = @{
    message = @{ data = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($notification)); messageId = 'simulated-1'; publishTime = (Get-Date).ToUniversalTime().ToString('o') }
    subscription = 'projects/demo/subscriptions/simulated'
} | ConvertTo-Json -Compress

$checks = @(
    @{ name = 'Push with the right token'; expect = 204; method = 'POST'; url = "$base/webhook/gmail-push?token=$($envv['PUBSUB_VERIFICATION_TOKEN'])"; body = $push },
    @{ name = 'Push with a wrong token';   expect = 403; method = 'POST'; url = "$base/webhook/gmail-push?token=wrong"; body = $push },
    @{ name = 'n8n editor via the tunnel'; expect = 404; method = 'GET';  url = "$base/"; body = $null },
    @{ name = 'n8n REST API via the tunnel'; expect = 404; method = 'GET'; url = "$base/rest/settings"; body = $null }
)
$failed = 0
foreach ($c in $checks) {
    $status = Get-Status $c.method $c.url $c.body
    $ok = $status -eq $c.expect
    if (-not $ok) { $failed++ }
    $mark = 'FAIL'; $color = 'Red'
    if ($ok) { $mark = 'ok  '; $color = 'Green' }
    Write-Host ("{0}  {1,-30} got {2}, expected {3}" -f $mark, $c.name, $status, $c.expect) -ForegroundColor $color
}
if ($failed) { exit 1 }
Write-Host "`nAll good. Workflow 00 ran once for the first check: n8n -> Executions." -ForegroundColor Green
