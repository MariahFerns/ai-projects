<#
Runs the whole stack on a local Kubernetes cluster (kind), the open-source replacement for docker compose's
profiles in production form. Run from the project folder:
    .\deploy\k8s\up.ps1                     create or update everything, print the URLs
    .\deploy\k8s\up.ps1 -SkipBuild          reuse the images already built (only reload them into kind)
    .\deploy\k8s\up.ps1 -FreshSnapshot      write a new snapshot of the local database into the db image
    .\deploy\k8s\down.ps1                   delete the cluster and everything in it
Before the first run: Docker Desktop running with the local stack up (docker compose up -d: the snapshot is
taken from it), kind and kubectl installed (winget install Kubernetes.kind; kubectl comes with Docker Desktop),
.env filled in and the signing keys made (scripts\mcp_tokens.py keys).

What it does, in order:
    1. creates the kind cluster pci-precheck (deploy/k8s/kind-config.yaml) if it doesn't exist
    2. builds the images with docker compose (the same Dockerfiles), and the database image with a snapshot
    3. loads every image into the cluster's node (kind load: the node has its own image store)
    4. installs Contour (ingress) and KEDA (worker autoscaling), pinned release manifests
    5. creates the Secrets from .env (scripts/k8s_secrets.py; values never printed or written to disk)
    6. applies deploy/k8s/overlays/local and waits until every workload is ready
Every kubectl call names the kind context, so it never touches another cluster.
#>
param(
    [switch]$SkipBuild,
    [switch]$FreshSnapshot
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root
$Cluster = "pci-precheck"
$Ctx = "kind-$Cluster"
$Ns = "pci-precheck"
$ContourManifest = "https://raw.githubusercontent.com/projectcontour/contour/v1.33.8/examples/render/contour.yaml"
$KedaManifest = "https://github.com/kedacore/keda/releases/download/v2.21.2/keda-2.21.2.yaml"
$Images = "pci_precheck_api", "pci_precheck_app", "pci_precheck_worker", "pci_precheck_mcp",
          "pci_precheck_analyzer", "pci_precheck_rq_dashboard", "pci_precheck_db"

function Invoke-Native {
    # Runs a program and stops the script if it fails (PowerShell doesn't for native programs)
    & $args[0] $args[1..($args.Count - 1)]
    if ($LASTEXITCODE -ne 0) { throw "Failed ($LASTEXITCODE): $($args -join ' ')" }
}

foreach ($tool in "docker", "kind", "kubectl") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool not found (see the header of this script)" }
}

# 1. The cluster
$created = $false
if (-not ((kind get clusters) -contains $Cluster)) {
    Write-Host "== Creating the kind cluster $Cluster"
    Invoke-Native kind create cluster --config deploy/k8s/kind-config.yaml --wait 120s
    $created = $true
}

# 2. The images
if (-not $SkipBuild) {
    Write-Host "== Building the images"
    Invoke-Native docker compose --profile api --profile worker --profile mcp --profile scheduler build api app worker mcp analyzer rq-dashboard
}
$snapshot = "deploy/k8s/db/snapshot.sql.gz"
if ($created -or $FreshSnapshot -or -not (Test-Path $snapshot)) {
    # A new cluster's database starts from this snapshot (the volume keeps its data after the first start,
    # so a later snapshot only matters for a new cluster). pg_dump runs inside the local Postgres container.
    Write-Host "== Snapshot of the local database"
    Invoke-Native docker exec pci_precheck_postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges | gzip -9 > /tmp/snapshot.sql.gz'
    Invoke-Native docker cp pci_precheck_postgres:/tmp/snapshot.sql.gz $snapshot
    docker exec pci_precheck_postgres rm -f /tmp/snapshot.sql.gz | Out-Null
}
Invoke-Native docker build -q -t pci_precheck_db:latest deploy/k8s/db

# 3. Into the node (a few minutes the first time: the worker image is ~3.7 GB)
foreach ($image in $Images) {
    Write-Host "== kind load $image"
    Invoke-Native kind load docker-image "${image}:latest" --name $Cluster
}

# 4. Ingress controller and autoscaler
Write-Host "== Contour and KEDA"
Invoke-Native kubectl --context $Ctx apply -f $ContourManifest
Invoke-Native kubectl --context $Ctx apply --server-side -f $KedaManifest  # server-side: KEDA's CRDs are too large for client-side apply
Invoke-Native kubectl --context $Ctx -n projectcontour rollout status daemonset/envoy --timeout 300s
# KEDA's three deployments (names as in its 2.21 release manifest). The admission webhook must be up before the
# ScaledObject is applied in step 6, or the apply is refused.
foreach ($d in "keda-operator", "keda-metrics-apiserver", "keda-admission") {
    Invoke-Native kubectl --context $Ctx -n keda rollout status deployment/$d --timeout 300s
}

# 5. Secrets
Write-Host "== Secrets from .env"
Invoke-Native .venv\Scripts\python scripts\k8s_secrets.py --context $Ctx

# 6. The stack
Write-Host "== Applying deploy/k8s/overlays/local"
$rendered = kubectl kustomize --load-restrictor LoadRestrictionsNone deploy/k8s/overlays/local
if ($LASTEXITCODE -ne 0) { throw "kustomize failed" }
$rendered | kubectl --context $Ctx apply -f -
if ($LASTEXITCODE -ne 0) { throw "kubectl apply failed" }

Write-Host "== Waiting for the workloads (the first start loads the snapshot and downloads models)"
Invoke-Native kubectl --context $Ctx -n $Ns rollout status statefulset/postgres --timeout 600s
foreach ($d in "redis", "api", "mcp", "app", "rq-dashboard", "grafana", "prometheus") {
    Invoke-Native kubectl --context $Ctx -n $Ns rollout status deployment/$d --timeout 600s
}
# Not the worker: KEDA keeps it at 0 pods until a review is queued. Wait for KEDA to take it over instead.
Invoke-Native kubectl --context $Ctx -n $Ns wait scaledobject/worker --for=condition=Ready --timeout 300s
kubectl --context $Ctx -n $Ns get pods

Write-Host @"

Ready:
    http://app.localtest.me          the review UI
    http://api.localtest.me/docs     the review API
    http://mcp.localtest.me/mcp      the MCP server (token required)
    http://grafana.localtest.me      dashboards (admin / GRAFANA_ADMIN_PASSWORD)
    kubectl -n $Ns port-forward svc/rq-dashboard 9181:9181     the queue
    kubectl -n $Ns port-forward svc/prometheus 9090:9090       metrics
"@
