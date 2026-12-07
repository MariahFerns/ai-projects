<#
Deploys the remote MCP server to Azure Container Apps, the cheapest way to run it with HTTPS.

    .\deploy\azure\deploy.ps1                 create or update everything, print the MCP URL
    .\deploy\azure\deploy.ps1 -Teardown       delete everything (the whole resource group)

Before the first run: Docker Desktop running with the local stack up (docker compose up -d), `az login`,
and the signing keys from `scripts\mcp_tokens.py keys`. Running it again redeploys with a fresh snapshot.

What it creates (resource group rg-pci-precheck-mcp, East US):
    Container registry (Basic, ~$5/month: the only fixed cost). The admin user stays disabled: the app pulls
        images with a managed identity that may only pull (AcrPull), so there is no registry password.
    Container Apps environment (Consumption plan, no Log Analytics workspace: console logs still stream with
        `az containerapp logs show`).
    Container app pci-precheck-mcp: one replica holding two containers that share localhost:
        mcp  the server (Dockerfile.mcp), the only container with ingress: HTTPS on a free
             *.azurecontainerapps.io name, certificate managed by Azure. TLS ends at Azure's ingress,
             which forwards plain HTTP to port 8765, the setup http_app.py expects.
        db   Postgres + pgvector loaded with a snapshot of the local database (Dockerfile.db). No ingress:
             only the mcp container can reach it.
        Scales to zero after a few idle minutes (no charge while idle; the monthly free grant covers
        ~50 active hours). The first request after that waits ~30-60 s while the replica starts.

The same roles as an AWS deployment, on Azure:
    Azure Container Registry (ACR)          = Amazon ECR (the image registry)
    Azure Container Apps                    = Amazon ECS on Fargate (serverless containers), plus scale to zero
    Container Apps secrets / Key Vault      = AWS SSM Parameter Store / Secrets Manager (secrets as env vars)
    Managed identity with AcrPull           = an ECS task execution role allowed to pull from ECR
#>
param(
    [string]$ResourceGroup = "rg-pci-precheck-mcp",
    [string]$Location = "eastus",
    [string]$AcrName = "",          # globally unique; default: reuse the group's registry or make a new name
    [string]$AppName = "pci-precheck-mcp",
    [string]$EnvName = "pci-precheck-env",
    [switch]$Teardown
)

$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$Here = $PSScriptRoot

# az and docker are native programs: PowerShell doesn't stop on their errors, so check every exit code.
function Invoke-Native {
    & $args[0] $args[1..($args.Count - 1)]
    if ($LASTEXITCODE -ne 0) { throw "Failed ($LASTEXITCODE): $($args -join ' ')" }
}
function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

if ($Teardown) {
    Step "Deleting resource group $ResourceGroup (everything in it)"
    Invoke-Native az group delete --name $ResourceGroup --yes
    exit 0
}

$PublicKey = Join-Path $Root "secrets\mcp\public_key.pem"
if (-not (Test-Path $PublicKey)) { throw "No $PublicKey. Run: .venv\Scripts\python scripts\mcp_tokens.py keys" }

Step "Azure providers and resource group"
az extension add --name containerapp --upgrade --only-show-errors 2>$null
foreach ($p in "Microsoft.App", "Microsoft.ContainerRegistry", "Microsoft.ManagedIdentity", "Microsoft.OperationalInsights") {
    Invoke-Native az provider register --namespace $p --wait --only-show-errors
}
Invoke-Native az group create --name $ResourceGroup --location $Location --output none

Step "Container registry (Basic)"
if (-not $AcrName) {
    $AcrName = az acr list --resource-group $ResourceGroup --query "[0].name" --output tsv
    if (-not $AcrName) { $AcrName = "pciprecheck" + -join ((97..122) + (48..57) | Get-Random -Count 6 | ForEach-Object { [char]$_ }) }
}
if (-not (az acr show --name $AcrName --resource-group $ResourceGroup --query id --output tsv 2>$null)) {
    Invoke-Native az acr create --name $AcrName --resource-group $ResourceGroup --sku Basic --admin-enabled false --output none
}
$AcrId = az acr show --name $AcrName --query id --output tsv
$Registry = "$AcrName.azurecr.io"

Step "Identity allowed only to pull images (AcrPull)"
$IdentityName = "$AppName-pull"
Invoke-Native az identity create --name $IdentityName --resource-group $ResourceGroup --output none
$IdentityId = az identity show --name $IdentityName --resource-group $ResourceGroup --query id --output tsv
$PrincipalId = az identity show --name $IdentityName --resource-group $ResourceGroup --query principalId --output tsv
if (-not (az role assignment list --assignee $PrincipalId --scope $AcrId --role AcrPull --query "[0].id" --output tsv)) {
    Invoke-Native az role assignment create --assignee-object-id $PrincipalId --assignee-principal-type ServicePrincipal `
        --role AcrPull --scope $AcrId --output none
    Write-Host "Waiting 60 s for the role assignment to take effect..."
    Start-Sleep -Seconds 60
}

Step "Snapshot of the local database"
# pg_dump inside the Postgres container; gzip there too, then copy the file out (a PowerShell pipe would
# corrupt binary output). --no-owner/--no-privileges: the cloud database has its own user and no roles.
Invoke-Native docker exec pci_precheck_postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges | gzip -9 > /tmp/snapshot.sql.gz'
Invoke-Native docker cp pci_precheck_postgres:/tmp/snapshot.sql.gz (Join-Path $Here "snapshot.sql.gz")
docker exec pci_precheck_postgres rm -f /tmp/snapshot.sql.gz | Out-Null

Step "Build and push both images"
$Tag = Get-Date -Format "yyyyMMdd-HHmmss"   # a new tag per deploy, so the app gets a new revision
$McpImage = "$Registry/pci-precheck-mcp:$Tag"
$DbImage = "$Registry/pci-precheck-db:$Tag"
Invoke-Native docker build --file (Join-Path $Root "Dockerfile.mcp") --tag $McpImage $Root
Invoke-Native docker build --file (Join-Path $Here "Dockerfile.db") --tag $DbImage $Here
Invoke-Native az acr login --name $AcrName
Invoke-Native docker push $McpImage
Invoke-Native docker push $DbImage

Step "Container Apps environment (Consumption)"
if (-not (az containerapp env show --name $EnvName --resource-group $ResourceGroup --query id --output tsv 2>$null)) {
    Invoke-Native az containerapp env create --name $EnvName --resource-group $ResourceGroup --location $Location `
        --logs-destination none --output none
}
$EnvId = az containerapp env show --name $EnvName --resource-group $ResourceGroup --query id --output tsv
$Fqdn = "$AppName." + (az containerapp env show --name $EnvName --resource-group $ResourceGroup --query properties.defaultDomain --output tsv)

Step "Container app $AppName"
# A new random database password on each deploy: the db container starts empty and is reloaded every time.
$DbPassword = -join ((65..90) + (97..122) + (48..57) | Get-Random -Count 32 | ForEach-Object { [char]$_ })
$AnalyticsPassword = -join ((65..90) + (97..122) + (48..57) | Get-Random -Count 32 | ForEach-Object { [char]$_ })
$DbEnv = @(
    @{ name = "POSTGRES_USER"; value = "pci" },
    @{ name = "POSTGRES_DB"; value = "pci_precheck" },
    @{ name = "POSTGRES_PASSWORD"; secretRef = "postgres-password" },
    # The read-only user for run_analytics_sql: created by the db container (zz_analytics_reader.sh), used by mcp
    @{ name = "ANALYTICS_READER_PASSWORD"; secretRef = "analytics-password" }
)
# Jira (create_jira_ticket), optional: taken from .env if set there. Without them the tool is a dry run.
$Secrets = @(
    @{ name = "postgres-password"; value = $DbPassword },
    @{ name = "analytics-password"; value = $AnalyticsPassword },
    @{ name = "mcp-public-key"; value = (Get-Content $PublicKey -Raw) }
)
$JiraEnv = @()
$DotEnv = @{}
Get-Content (Join-Path $Root ".env") -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_ -match '^\s*(JIRA_[A-Z_]+)\s*=\s*(.+?)\s*$') { $DotEnv[$Matches[1]] = $Matches[2].Trim('"') }
}
foreach ($name in "JIRA_URL", "JIRA_EMAIL", "JIRA_PROJECT_KEY") {
    if ($DotEnv[$name]) { $JiraEnv += @{ name = $name; value = $DotEnv[$name] } }
}
if ($DotEnv["JIRA_API_TOKEN"]) {   # the token is a secret, not a plain setting
    $Secrets += @{ name = "jira-api-token"; value = $DotEnv["JIRA_API_TOKEN"] }
    $JiraEnv += @{ name = "JIRA_API_TOKEN"; secretRef = "jira-api-token" }
}
$Spec = @{
    location = $Location
    identity = @{ type = "UserAssigned"; userAssignedIdentities = @{ $IdentityId = @{} } }
    properties = @{
        managedEnvironmentId = $EnvId
        configuration = @{
            activeRevisionsMode = "Single"
            ingress = @{ external = $true; targetPort = 8765; transport = "http"; allowInsecure = $false }
            registries = @(@{ server = $Registry; identity = $IdentityId })
            secrets = $Secrets
        }
        template = @{
            containers = @(
                @{
                    name = "mcp"; image = $McpImage
                    resources = @{ cpu = 0.75; memory = "1.5Gi" }
                    # Same settings as the local mcp container: Postgres, the public key file, the public
                    # name. Still no Groq or Langfuse keys.
                    env = $DbEnv + @(
                        @{ name = "POSTGRES_HOST"; value = "localhost" },   # the db container, same replica
                        @{ name = "POSTGRES_PORT"; value = "5432" },
                        @{ name = "EMBED_BACKEND"; value = "fastembed" },
                        @{ name = "MCP_JWT_PUBLIC_KEY_FILE"; value = "/run/secrets/mcp_public_key" },
                        @{ name = "MCP_BASE_URL"; value = "https://$Fqdn" },
                        @{ name = "MCP_ALLOWED_HOSTS"; value = $Fqdn },
                        # Per-token rate limits (mcp_server/rate_limit.py); in memory, fine with max 1 replica
                        @{ name = "MCP_RATE_LIMIT_PER_MIN"; value = "120" },
                        @{ name = "MCP_RATE_BURST"; value = "30" },
                        @{ name = "MCP_COSTLY_RATE_LIMIT_PER_MIN"; value = "20" },
                        @{ name = "MCP_COSTLY_RATE_BURST"; value = "10" },
                        # Azure's ingress proxies have no fixed IP: trust X-Forwarded-* from any of them
                        # (nothing else can reach the container)
                        @{ name = "MCP_FORWARDED_ALLOW_IPS"; value = "*" }
                    ) + $JiraEnv
                    volumeMounts = @(@{ volumeName = "mcp-secrets"; mountPath = "/run/secrets" })
                    probes = @(
                        # Startup: up to ~2 min for Postgres to load the snapshot and the server to come up
                        @{ type = "Startup"; httpGet = @{ path = "/health"; port = 8765 }
                           initialDelaySeconds = 10; periodSeconds = 10; failureThreshold = 10; timeoutSeconds = 5 },
                        # Readiness: no requests are sent to a replica whose database isn't answering
                        @{ type = "Readiness"; httpGet = @{ path = "/health"; port = 8765 }
                           periodSeconds = 15; failureThreshold = 3; timeoutSeconds = 5 },
                        @{ type = "Liveness"; tcpSocket = @{ port = 8765 }; periodSeconds = 30; failureThreshold = 3 }
                    )
                },
                @{
                    name = "db"; image = $DbImage
                    resources = @{ cpu = 0.25; memory = "0.5Gi" }
                    env = $DbEnv
                    probes = @(
                        @{ type = "Startup"; tcpSocket = @{ port = 5432 }
                           initialDelaySeconds = 5; periodSeconds = 10; failureThreshold = 10 }
                    )
                }
            )
            # Only the public key goes in, as a file: /run/secrets/mcp_public_key
            volumes = @(@{ name = "mcp-secrets"; storageType = "Secret"
                           secrets = @(@{ secretRef = "mcp-public-key"; path = "mcp_public_key" }) })
            scale = @{ minReplicas = 0; maxReplicas = 1 }
        }
    }
}
# JSON is valid YAML. The file holds the database password, so it's written to %TEMP% and deleted right after.
$SpecFile = Join-Path $env:TEMP "pci-precheck-containerapp.json"
try {
    $Spec | ConvertTo-Json -Depth 20 | Set-Content -Path $SpecFile -Encoding ascii
    if (az containerapp show --name $AppName --resource-group $ResourceGroup --query id --output tsv 2>$null) {
        Invoke-Native az containerapp update --name $AppName --resource-group $ResourceGroup --yaml $SpecFile --output none
    } else {
        Invoke-Native az containerapp create --name $AppName --resource-group $ResourceGroup --yaml $SpecFile --output none
    }
} finally {
    Remove-Item $SpecFile -ErrorAction SilentlyContinue
}

Step "Done"
Write-Host "MCP URL:  https://$Fqdn/mcp" -ForegroundColor Green
Write-Host "Health:   https://$Fqdn/health   (the first request after idle takes ~30-60 s)"
Write-Host "Token:    .venv\Scripts\python scripts\mcp_tokens.py issue <user> --days 7"
Write-Host "Test:     .venv\Scripts\python scripts\test_mcp_server.py --url https://$Fqdn/mcp --token <token>"
Write-Host "Logs:     az containerapp logs show -n $AppName -g $ResourceGroup --container mcp --follow"
