# check_all.ps1 - unified quality control script for Topo UA plugin
# Usage: powershell -ExecutionPolicy Bypass -File .\tools\check_all.ps1
# Interactive mode: powershell -ExecutionPolicy Bypass -File .\tools\check_all.ps1 -Fix

[CmdletBinding()]
param(
    [switch]$Fix
)

$ErrorActionPreference = 'Continue'

# Paths
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$pluginRoot = Resolve-Path (Join-Path $scriptDir '..') | Select-Object -ExpandProperty Path
$toolsDir = Join-Path $pluginRoot 'tools'
$reportsDir = Join-Path $pluginRoot 'reports'
$venvPython = Join-Path $pluginRoot '.venv\Scripts\python.exe'
$qgisPython = 'G:\Program Files\QGIS 4.2.0\bin\python.exe'
$dockerExe = 'C:\Users\Admin\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'
$dockerDesktopPath = 'C:\Users\Admin\AppData\Local\Programs\DockerDesktop'

$checkTime = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
$results = New-Object System.Collections.ArrayList
$fixedCount = 0
$skippedCount = 0

if (-not (Test-Path $reportsDir)) {
    New-Item -ItemType Directory -Path $reportsDir -Force | Out-Null
}

function Write-Result {
    param([string]$CheckName, [string]$Status, [string]$Message, [string]$ReportPath)
    $color = switch ($Status) {
        'PASS' { 'Green' }
        'FAIL' { 'Red' }
        'SKIP' { 'Yellow' }
        default { 'White' }
    }
    Write-Host ("[{0}] {1} - {2}" -f $Status, $CheckName, $Message) -ForegroundColor $color
    if ($ReportPath) {
        Write-Host ("   Report: $ReportPath") -ForegroundColor DarkGray
    }
    $entry = New-Object PSObject -Property @{
        Check = $CheckName
        Status = $Status
        Message = $Message
        Report = $ReportPath
        Time = $checkTime
    }
    $script:results.Add($entry) | Out-Null
}

function Get-PluginVersion {
    $metadata = Join-Path $pluginRoot 'metadata.txt'
    if (Test-Path $metadata) {
        $content = Get-Content -LiteralPath $metadata -Raw
        if ($content -match '(?m)^version\s*=\s*(.+)$') {
            return $Matches[1].Trim()
        }
    }
    return 'unknown'
}

function Get-PythonVersion {
    if (Test-Path $venvPython) {
        & $venvPython --version 2>&1
    } elseif (Test-Path $qgisPython) {
        & $qgisPython --version 2>&1
    } else {
        return 'Python not found'
    }
}

function Get-DockerVersion {
    if (-not (Test-Path $dockerExe)) {
        return 'Docker CLI not found'
    }
    $output = & $dockerExe version --format '{{.Server.Version}}' 2>&1
    if ($LASTEXITCODE -ne 0 -or $output -match 'Cannot connect|error') {
        return 'Docker Engine unavailable'
    }
    return $output.Trim()
}

# ─── Get Python files ────────────────────────────────────────────────────────

$pyFiles = @()
foreach ($f in (Get-ChildItem -LiteralPath $pluginRoot -Filter "*.py" -File)) {
    $pyFiles += $f.FullName
}

# ─── Check 1: Flake8 ─────────────────────────────────────────────────────────

Write-Host ""
Write-Host ("=" * 80)
Write-Host "Check 1: Code Style - Flake8"
Write-Host ("=" * 80)

$flake8Report = Join-Path $reportsDir 'flake8_report.md'

if (-not (Test-Path $venvPython)) {
    Write-Result 'Flake8' 'SKIP' 'Venv not created, cannot run Flake8' $flake8Report
} elseif ($pyFiles.Count -eq 0) {
    Write-Result 'Flake8' 'SKIP' 'Python files not found' $flake8Report
} else {
    $excludeList = '__pycache__,venv,.kilo,data,.git'
    $flake8FormatStr = '%(code)s: %(path)s:%(row)d %(text)s'

    $argList = New-Object System.Collections.ArrayList
    foreach ($pf in $pyFiles) { $argList.Add($pf) | Out-Null }
    $argList.Add('--max-line-length=120') | Out-Null
    $argList.Add("--format=$flake8FormatStr") | Out-Null
    $argList.Add("--exclude=$excludeList") | Out-Null

    Write-Host ("Command: flake8 [files] --max-line-length=120 --format='" + $flake8FormatStr + "' --exclude=" + $excludeList) -ForegroundColor DarkGray

    $flake8Output = & $venvPython -m flake8 $argList.ToArray() 2>&1
    $flake8Exit = $LASTEXITCODE

    $reportLines = New-Object System.Collections.ArrayList
    $reportLines.Add("# Flake8 Report - Code Style") | Out-Null
    $reportLines.Add("") | Out-Null
    $reportLines.Add("Check date: $checkTime") | Out-Null
    $reportLines.Add("Command: flake8 . --max-line-length=120 --format='%(code)s: %(path)s:%(row)d %(text)s'") | Out-Null
    $reportLines.Add("Excluded dirs: $excludeList") | Out-Null
    $reportLines.Add("") | Out-Null

    if ($flake8Exit -eq 0) {
        $reportLines.Add("## Result: PASS") | Out-Null
        $reportLines.Add("No code style issues found.") | Out-Null
        $reportLines | Out-File -FilePath $flake8Report -Encoding UTF8
        Write-Result 'Flake8' 'PASS' 'No code style issues found' $flake8Report
    } else {
        $issueCount = ($flake8Output | Where-Object { $_ -match '^\w+' }).Count
        $reportLines.Add("## Result: FAIL") | Out-Null
        $reportLines.Add("Issues found: $issueCount") | Out-Null
        $reportLines.Add("") | Out-Null
        $reportLines.Add("### Details") | Out-Null
        $reportLines.Add('```') | Out-Null
        $reportLines.AddRange($flake8Output) | Out-Null
        $reportLines.Add('```') | Out-Null
        $reportLines | Out-File -FilePath $flake8Report -Encoding UTF8
        Write-Result 'Flake8' 'FAIL' "Issues found: $issueCount" $flake8Report

        if ($Fix) {
            $flake8Regex = '^(\w+):\s+(.+?):(\d+)\s+(.+)$'
            foreach ($line in $flake8Output) {
                if ($line -match $flake8Regex) {
                    $issueCode = $Matches[1]
                    $issueFile = $Matches[2]
                    $issueLineNum = [int]$Matches[3]
                    $issueText = $Matches[4]

$filePath = $issueFile
    if (-not (Test-Path $filePath)) {
        $filePath = Join-Path $pluginRoot $issueFile
    }
    if (-not (Test-Path $filePath)) {
                        Write-Host "File not found: $filePath" -ForegroundColor Yellow
                        continue
                    }

                    $lines = Get-Content -LiteralPath $filePath
                    $codeLine = if ($issueLineNum -le $lines.Count) { $lines[$issueLineNum - 1] } else { '' }

                    Write-Host ""
                    Write-Host ("Issue: $issueCode") -ForegroundColor Yellow
                    Write-Host ("File: $issueFile, line $issueLineNum")
                    Write-Host ("Description: $issueText")
                    Write-Host ("Current code: $codeLine") -ForegroundColor Gray

                    $suggest = $null
                    $suggestAction = $null
                    switch ($issueCode) {
                        'F401' { $suggest = 'Remove unused import'; $suggestAction = 'remove_line' }
                        'E302' { $suggest = 'Add blank line before definition (2 blank lines expected)'; $suggestAction = 'manual' }
                        'E501' { $suggest = 'Line exceeds 120 characters. Split manually.'; $suggestAction = 'manual' }
                        'F541' { $suggest = 'f-string without placeholders. Use regular string or add variables.'; $suggestAction = 'manual' }
                        'F841' { $suggest = 'Local variable assigned but never used.'; $suggestAction = 'manual' }
                        'E731' { $suggest = 'Do not assign lambda expression to variable. Use def instead of lambda.'; $suggestAction = 'manual' }
                        'E741' { $suggest = 'Ambiguous variable name "l". Rename to something more descriptive.'; $suggestAction = 'manual' }
                    }

                    if ($suggest) {
                        Write-Host ("Suggested fix: $suggest") -ForegroundColor Cyan
                        $choice = Read-Host "Apply this fix? (Y/n/s - Yes/No/Skip)"
                        switch ($choice) {
                            'Y' {
                                if ($suggestAction -eq 'remove_line') {
                                    $fileLines = Get-Content -LiteralPath $filePath
                                    if ($issueLineNum -le $fileLines.Count) {
                                        $removedLine = $fileLines[$issueLineNum - 1]
                                        $fileLines = $fileLines | Where-Object { $_.Trim() -ne $removedLine.Trim() }
                                        $fileLines | Set-Content -LiteralPath $filePath -Encoding UTF8
                                        Write-Host ("Removed line ${issueLineNum}: ${removedLine}") -ForegroundColor Green
                                    }
                                } else {
                                    Write-Host "Fix requires manual code changes." -ForegroundColor Yellow
                                }
                                $script:fixedCount++
                            }
                            'n' { Write-Host "Left unchanged." -ForegroundColor Gray }
                            's' { $script:skippedCount++; Write-Host "Skipped." -ForegroundColor Gray }
                            default { Write-Host "Invalid choice, skipped." -ForegroundColor Gray; $script:skippedCount++ }
                        }
                    } else {
                        Write-Host "No automated fix suggested. Check manually." -ForegroundColor Yellow
                        $script:skippedCount++
                    }
                }
            }
        }
    }
}

# ─── Check 2: Bandit ─────────────────────────────────────────────────────────

Write-Host ""
Write-Host ("=" * 80)
Write-Host "Check 2: Security - Bandit"
Write-Host ("=" * 80)

$banditReport = Join-Path $reportsDir 'bandit_report.md'

if (-not (Test-Path $venvPython)) {
    Write-Result 'Bandit' 'SKIP' 'Venv not created, cannot run Bandit' $banditReport
} else {
    $securityScript = Join-Path $toolsDir 'check_security.ps1'
    if (-not (Test-Path $securityScript)) {
        Write-Result 'Bandit' 'SKIP' 'Script check_security.ps1 not found' $banditReport
    } else {
        $securityOutput = & $securityScript -Fix:$Fix 2>&1
        $securityExit = $LASTEXITCODE

        if ($securityExit -eq 0) {
            Write-Result 'Bandit' 'PASS' 'No security issues found' $banditReport
        } else {
            Write-Result 'Bandit' 'FAIL' "Security issues found (exit code $securityExit)" $banditReport
        }
    }
}

function RunDockerQt6Check {
    $imageName = 'ghcr.io/qgis/pyqgis4-checker:main-ubuntu'
    $dockerReportPath = Join-Path (Join-Path $pluginRoot 'reports') 'pyqt6_checker.log'

    $containerCmd = @(
        'run', '--rm',
        '-v', """${pluginRoot}:/workspace:rw""",
        $imageName,
        'pyqt5_to_pyqt6.py', '--qgis3-incompatible-changes', '--dry_run', '--logfile', '/workspace/pyqt6_checker.log', '.'
    )

    Write-Host "Running Docker container for Qt6 compatibility check..." -ForegroundColor Cyan
    $dockerRunOutput = & $dockerExe @containerCmd 2>&1
    $dockerExit = $LASTEXITCODE

    $pluginLog = Join-Path $pluginRoot 'pyqt6_checker.log'
    if (Test-Path $pluginLog) {
        Copy-Item -LiteralPath $pluginLog -Destination $dockerReportPath -Force
        Remove-Item -LiteralPath $pluginLog -Force
    }

    if ($dockerExit -eq 0) {
        $reportLines = New-Object System.Collections.ArrayList
        $reportLines.Add("# QGIS 4 / Qt6 Compatibility Checker Report") | Out-Null
        $reportLines.Add("") | Out-Null
        $reportLines.Add("Check date: $checkTime") | Out-Null
        $reportLines.Add("Image: $imageName") | Out-Null
        $reportLines.Add("Command: pyqt5_to_pyqt6.py --qgis3-incompatible-changes --dry_run --logfile /workspace/pyqt6_checker.log .") | Out-Null
        $reportLines.Add("") | Out-Null
        $reportLines.Add("## Result: PASS") | Out-Null
        $reportLines.Add("No Qt6 incompatibilities found (--dry_run mode, auto-edit disabled).") | Out-Null
        $reportLines | Out-File -FilePath $dockerReportPath -Encoding UTF8
        Write-Result 'Docker Qt6' 'PASS' 'No Qt6 incompatibilities found' $dockerReportPath
    } else {
        $reportLines = New-Object System.Collections.ArrayList
        $reportLines.Add("# QGIS 4 / Qt6 Compatibility Checker Report") | Out-Null
        $reportLines.Add("") | Out-Null
        $reportLines.Add("Check date: $checkTime") | Out-Null
        $reportLines.Add("Image: $imageName") | Out-Null
        $reportLines.Add("") | Out-Null
        $reportLines.Add("## Result: FAIL") | Out-Null
        $reportLines.Add("Qt6 incompatibilities found or check execution error.") | Out-Null
        $reportLines.Add("") | Out-Null
        $reportLines.Add("### Container output") | Out-Null
        $reportLines.Add('```') | Out-Null
        $reportLines.AddRange($dockerRunOutput) | Out-Null
        $reportLines.Add('```') | Out-Null
        $reportLines | Out-File -FilePath $dockerReportPath -Encoding UTF8
        Write-Result 'Docker Qt6' 'FAIL' "Qt6 incompatibilities found (exit code $dockerExit)" $dockerReportPath
    }
}

# ─── Check 3: Docker Qt6 ─────────────────────────────────────────────────────

Write-Host ""
Write-Host ("=" * 80)
Write-Host "Check 3: Qt6 Compatibility - QGIS 4 Checker (Docker)"
Write-Host ("=" * 80)

$dockerReport = Join-Path $reportsDir 'pyqt6_checker.log'

if (-not (Test-Path $dockerDesktopPath)) {
    Write-Result 'Docker Qt6' 'SKIP' "Docker Desktop not found at $dockerDesktopPath" $dockerReport
} elseif (-not (Test-Path $dockerExe)) {
    Write-Result 'Docker Qt6' 'SKIP' "Docker CLI not found at $dockerExe" $dockerReport
} else {
    $dockerVersionOutput = & $dockerExe version --format '{{.Server.Version}}' 2>&1
    if ($LASTEXITCODE -ne 0 -or $dockerVersionOutput -match 'Cannot connect|error:') {
        Write-Result 'Docker Qt6' 'SKIP' "Docker Engine not running: $dockerVersionOutput" $dockerReport
    } else {
        $imageName = 'ghcr.io/qgis/pyqgis4-checker:main-ubuntu'
        $imageCheck = & $dockerExe images -q $imageName 2>&1
        if (-not $imageCheck) {
            Write-Host "Downloading Docker image $imageName..." -ForegroundColor Cyan
            $pullOutput = & $dockerExe pull $imageName 2>&1
            if ($LASTEXITCODE -ne 0) {
                Write-Result 'Docker Qt6' 'FAIL' "Failed to download image $imageName" $dockerReport
            } else {
                RunDockerQt6Check
            }
        } else {
            RunDockerQt6Check
        }
    }
}

# ─── Summary ─────────────────────────────────────────────────────────────────

Write-Host ""
Write-Host ("=" * 80)
Write-Host "Summary Report"
Write-Host ("=" * 80)

$summaryPath = Join-Path $reportsDir 'check_summary.md'
$passCount = 0
$failCount = 0
$skipCount = 0
foreach ($r in $results) {
    if ($r.Status -eq 'PASS') { $passCount++ }
    elseif ($r.Status -eq 'FAIL') { $failCount++ }
    elseif ($r.Status -eq 'SKIP') { $skipCount++ }
}

$summaryLines = New-Object System.Collections.ArrayList
$summaryLines.Add("# Topo UA Quality Control Summary") | Out-Null
$summaryLines.Add("") | Out-Null
$summaryLines.Add("Date and time: $checkTime") | Out-Null
$summaryLines.Add("Python version: $(Get-PythonVersion)") | Out-Null
$summaryLines.Add("Docker version: $(Get-DockerVersion)") | Out-Null
$summaryLines.Add("Plugin version: $(Get-PluginVersion)") | Out-Null
$summaryLines.Add("") | Out-Null
$summaryLines.Add("## Check results") | Out-Null
$summaryLines.Add("") | Out-Null
foreach ($r in $results) {
    $summaryLines.Add("- **$($r.Check)**: $($r.Status) - $($r.Message)") | Out-Null
    if ($r.Report) { $summaryLines.Add("  (report: $($r.Report))") | Out-Null }
}
$summaryLines.Add("") | Out-Null
$summaryLines.Add("## Totals") | Out-Null
$summaryLines.Add("- Checks passed: $passCount") | Out-Null
$summaryLines.Add("- Issues found: $failCount") | Out-Null
$summaryLines.Add("- Checks skipped: $skipCount") | Out-Null
if ($Fix) {
    $summaryLines.Add("- Issues fixed: $($script:fixedCount)") | Out-Null
    $summaryLines.Add("- Skipped by user: $($script:skippedCount)") | Out-Null
}
$summaryLines.Add("") | Out-Null
$summaryLines.Add("Report links:") | Out-Null
$summaryLines.Add("- Flake8: reports/flake8_report.md") | Out-Null
$summaryLines.Add("- Bandit: reports/bandit_report.md") | Out-Null
$summaryLines.Add("- Qt6: reports/pyqt6_checker.log") | Out-Null
$summaryLines | Out-File -FilePath $summaryPath -Encoding UTF8

Write-Host ""
Write-Host ("Passed: $passCount | Issues: $failCount | Skipped: $skipCount") -ForegroundColor Cyan
if ($Fix) {
    Write-Host ("Fixed: $($script:fixedCount) | Skipped by user: $($script:skippedCount)") -ForegroundColor Cyan
}
Write-Host ("Summary report: $summaryPath") -ForegroundColor Cyan

exit $failCount