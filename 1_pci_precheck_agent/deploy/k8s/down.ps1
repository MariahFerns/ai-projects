<#
Deletes the local kind cluster pci-precheck and everything in it: the pods, the Secrets and every volume
(the cluster's database copy too; the local docker compose database is not touched).
    .\deploy\k8s\down.ps1
#>
$ErrorActionPreference = "Stop"
kind delete cluster --name pci-precheck
if ($LASTEXITCODE -ne 0) { throw "kind delete cluster failed" }
