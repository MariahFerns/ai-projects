# Runs the LoRA training in its own window and appends the output to models\nomic-pci-lora\train.log.
# Start it with:  Start-Process powershell -ArgumentList '-NoExit','-ExecutionPolicy','Bypass','-File','finetune\run_training.ps1'
# If it stops (laptop shut down, window closed), run it again: train_lora resumes from the newest checkpoint.
# Extra arguments go to train_lora, e.g. -File finetune\run_training.ps1 --fresh

Set-Location (Split-Path $PSScriptRoot -Parent)
$Host.UI.RawUI.WindowTitle = "Nomic LoRA training (close = pause; run again to resume)"
$env:PYTHONIOENCODING = "utf-8"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
$log = "models\nomic-pci-lora\train.log"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
Add-Content -Path $log -Encoding utf8 -Value "`n===== started $(Get-Date -Format 'yyyy-MM-dd HH:mm') ====="

# 2>&1 turns Python's stderr (progress bars, warnings) into PowerShell error records: "$_" makes them plain text again
.venv\Scripts\python -u -m finetune.train_lora @args 2>&1 |
    ForEach-Object { "$_" } |
    Where-Object { $_ -ne "System.Management.Automation.RemoteException" } |
    ForEach-Object { $_; Add-Content -Path $log -Encoding utf8 -Value $_ }

Add-Content -Path $log -Encoding utf8 -Value "===== stopped $(Get-Date -Format 'yyyy-MM-dd HH:mm') (exit code $LASTEXITCODE) ====="
