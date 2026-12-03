# check_security.ps1 — Python code security check via Bandit and detect-secrets
# Usage: powershell -ExecutionPolicy Bypass -File .\tools\check_security.ps1 [-Fix]

[CmdletBinding()]
param(
    [switch]$Fix
)

$ErrorActionPreference = 'Continue'
$script:PLUGIN_ROOT = (Get-Item $PSScriptRoot).Parent.FullName
$script:REPORTS_DIR = Join-Path $script:PLUGIN_ROOT 'reports'
$script:VENV_PYTHON = Join-Path $script:PLUGIN_ROOT '.venv\Scripts\python.exe'
$script:CHECK_TIME = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

if (-not (Test-Path $script:REPORTS_DIR)) {
    New-Item -ItemType Directory -Path $script:REPORTS_DIR -Force | Out-Null
}

function Write-Result {
    param([string]$Tool, [string]$Status, [string]$Message, [string]$ReportPath)
    $color = switch ($Status) {
        'PASS' { 'Green' }
        'FAIL' { 'Red' }
        'SKIP' { 'Yellow' }
        default { 'White' }
    }
    Write-Host ("[{0}] {1} - {2}" -f $Status, $Tool, $Message) -ForegroundColor $color
}

$banditReport = Join-Path $script:REPORTS_DIR 'bandit_report.md'

# Check venv exists
if (-not (Test-Path $script:VENV_PYTHON)) {
    Write-Result 'Bandit' 'SKIP' 'Venv not created' $banditReport
    exit 0
}

# Exclude directories for Bandit
$excludeDirs = @('__pycache__', '.venv', '.kilo', 'data', '.git')

# Run Bandit
$banditArgs = @(
    '.'
    '-f', 'txt'
    '-o', $banditReport
    '-ll'  # only show high/medium confidence
)
foreach ($d in $excludeDirs) {
    $banditArgs += "--skip=$d"
}

Write-Host "Running Bandit..." -ForegroundColor Cyan
$banditOutput = & $script:VENV_PYTHON -m bandit @banditArgs 2>&1
$banditExit = $LASTEXITCODE

# Bandit returns:
# 0 - no issues
# 1 - issues found
# 2+ - error

if ($banditExit -eq 0) {
    if (-not (Test-Path $banditReport)) {
        "## Result: PASS`n`nNo security issues found." | Out-File -FilePath $banditReport -Encoding UTF8
    }
    Write-Result 'Bandit' 'PASS' 'No security issues found' $banditReport
    $exitCode = 0
} elseif ($banditExit -eq 1) {
    Write-Result 'Bandit' 'FAIL' "Security issues found (details in $banditReport)" $banditReport
    $exitCode = 1
} else {
    Write-Result 'Bandit' 'FAIL' "Bandit execution error (code $banditExit)" $banditReport
    $exitCode = $banditExit
}

# detect-secrets (optional, supplementary)
$secretsReport = Join-Path $script:REPORTS_DIR 'detect_secrets_report.md'
Write-Host "Running detect-secrets (supplementary)..." -ForegroundColor Cyan
$secretsOutput = & $script:VENV_PYTHON -m detect_secrets scan . 2>&1
$secretsExit = $LASTEXITCODE

if ($secretsExit -eq 0) {
    $secretsOutput | Out-File -FilePath $secretsReport -Encoding UTF8
    Write-Result 'detect-secrets' 'PASS' 'No secrets detected' $secretsReport
} else {
    $secretsOutput | Out-File -FilePath $secretsReport -Encoding UTF8
    Write-Result 'detect-secrets' 'FAIL' "Potential secrets detected (details in $secretsReport)" $secretsReport
    # detect-secrets is advisory, don't fail the overall check
}

exit $exitCode