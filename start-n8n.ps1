$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

# Load .env or fallback to .env.example cleanly
$envFile = if (Test-Path "$Root\.env") { "$Root\.env" } else { "$Root\.env.example" }
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $parts = $line.Split("=", 2)
            $k = $parts[0].Trim()
            $v = $parts[1].Trim().Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($k, $v, "Process")
        }
    }
}

# Critical self-hosted overrides enabling Execute Command & Local File nodes (blocked on n8n Cloud)
$env:N8N_USER_FOLDER = "$Root"
$env:NODES_EXCLUDE = "[]"
$env:NODE_FUNCTION_ALLOW_BUILTIN = "*"
$env:NODE_FUNCTION_ALLOW_EXTERNAL = "*"
$env:GENERIC_TIMEZONE = "Asia/Kolkata"
if (-not $env:N8N_PORT) { $env:N8N_PORT = "5678" }

New-Item -ItemType Directory -Force -Path "$Root\dropzone\processed" | Out-Null
New-Item -ItemType Directory -Force -Path "$Root\clients" | Out-Null

Write-Output "[1/2] Importing self-hosted AutoOnboard Pro workflows into n8n..."
foreach ($wf in (Get-ChildItem "$Root\workflows\*.json")) {
    n8n import:workflow --input="$($wf.FullName)"
}

Write-Output "[2/2] Starting Self-Hosted n8n on http://localhost:$($env:N8N_PORT) (Ctrl+C to stop)..."
n8n start
