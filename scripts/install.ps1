[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $false)]
    [string]$TargetDir = (Join-Path -Path $HOME -ChildPath '.gemini\config\skills\v-pdf-ocr'),

    [Parameter(Mandatory = $false)]
    [switch]$Clean,

    [Parameter(Mandatory = $false)]
    [switch]$WarmupModels,

    [Parameter(Mandatory = $false)]
    [ValidateSet('balanced', 'accurate')]
    [string]$Profile = 'balanced',

    [Parameter(Mandatory = $false)]
    [switch]$Help
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

if ($Help) {
    $Usage = @(
        'V-PDF OCR Skill Installer (install.ps1)',
        'Usage:',
        '  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 [-TargetDir <dir>] [-Clean] [-WhatIf] [-WarmupModels] [-Profile balanced|accurate] [-Help]',
        '',
        'Options:',
        '  -TargetDir <dir>   Destination skill directory (default: ~/.gemini/config/skills/v-pdf-ocr).',
        '  -Clean             Remove existing TargetDir before copying files.',
        '  -WhatIf            Preview deployment actions without writing files.',
        '  -WarmupModels      Explicit opt-in: pre-warm isolated uv Python 3.12 OCR worker & VietOCR weights.',
        '  -Profile <name>    Profile to pre-warm with -WarmupModels (balanced | accurate).',
        '  -Help              Display this help message and exit 0.'
    )
    Write-Output ($Usage -join "`n")
    exit 0
}

# Resolve source skill root strictly via literal paths (survives [Skill] brackets & Vietnamese Unicode)
$ScriptDir = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($ScriptDir)) {
    $ScriptDir = [System.IO.Path]::GetDirectoryName($MyInvocation.MyCommand.Path)
}
$SourceRoot = [System.IO.Path]::GetDirectoryName($ScriptDir)

$RequiredSourceFiles = @(
    (Join-Path -Path $SourceRoot -ChildPath 'SKILL.md'),
    (Join-Path -Path $SourceRoot -ChildPath 'agents\openai.yaml'),
    (Join-Path -Path $SourceRoot -ChildPath 'scripts\vpdf_ocr.py'),
    (Join-Path -Path $SourceRoot -ChildPath 'scripts\ocr_engine_worker.py'),
    (Join-Path -Path $SourceRoot -ChildPath 'references\schemas.json'),
    (Join-Path -Path $SourceRoot -ChildPath 'references\cli-and-exit-codes.md'),
    (Join-Path -Path $SourceRoot -ChildPath 'references\pdf-ocr-edge-cases.md')
)

foreach ($req in $RequiredSourceFiles) {
    if (-not (Test-Path -LiteralPath $req -PathType Leaf)) {
        $errObj = [ordered]@{
            status  = 'ERROR'
            message = "Missing required source file: $req"
        }
        Write-Output ($errObj | ConvertTo-Json -Compress)
        exit 2
    }
}

if (-not $PSCmdlet.ShouldProcess($TargetDir, 'Install V-PDF OCR skill files')) {
    $preview = [ordered]@{
        status     = 'WHATIF'
        source_dir = $SourceRoot
        target_dir = $TargetDir
    }
    Write-Output ($preview | ConvertTo-Json -Compress)
    exit 0
}

# Optional clean reset of target directory
if ($Clean -and (Test-Path -LiteralPath $TargetDir)) {
    Remove-Item -LiteralPath $TargetDir -Recurse -Force
}

# Create target directory tree via .NET API (100% immune to PowerShell wildcard brackets)
[void][System.IO.Directory]::CreateDirectory($TargetDir)
$TargetAgentsDir = Join-Path -Path $TargetDir -ChildPath 'agents'
$TargetScriptsDir = Join-Path -Path $TargetDir -ChildPath 'scripts'
$TargetRefsDir = Join-Path -Path $TargetDir -ChildPath 'references'
[void][System.IO.Directory]::CreateDirectory($TargetAgentsDir)
[void][System.IO.Directory]::CreateDirectory($TargetScriptsDir)
[void][System.IO.Directory]::CreateDirectory($TargetRefsDir)

$FilesCopied = 0

# 1. Copy SKILL.md
$SrcSkillMd = Join-Path -Path $SourceRoot -ChildPath 'SKILL.md'
$DstSkillMd = Join-Path -Path $TargetDir -ChildPath 'SKILL.md'
Copy-Item -LiteralPath $SrcSkillMd -Destination $DstSkillMd -Force
$FilesCopied++

# 2. Copy agents/openai.yaml (cross-agent discovery manifest)
$SrcOpenAiYaml = Join-Path -Path $SourceRoot -ChildPath 'agents\openai.yaml'
$DstOpenAiYaml = Join-Path -Path $TargetAgentsDir -ChildPath 'openai.yaml'
Copy-Item -LiteralPath $SrcOpenAiYaml -Destination $DstOpenAiYaml -Force
$FilesCopied++

# 3. Copy scripts/ (runtime .py and .ps1 files only; excludes __pycache__, *.pyc, temp files)
$SrcScriptsDir = Join-Path -Path $SourceRoot -ChildPath 'scripts'
$ScriptFiles = Get-ChildItem -LiteralPath $SrcScriptsDir -File | Where-Object {
    ($_.Extension -eq '.py' -or $_.Extension -eq '.ps1') -and ($_.Name -notlike '*.tmp*')
}
foreach ($file in $ScriptFiles) {
    $dst = Join-Path -Path $TargetScriptsDir -ChildPath $file.Name
    Copy-Item -LiteralPath $file.FullName -Destination $dst -Force
    $FilesCopied++
}

# 4. Copy references/ (runtime schema & runbook reference files)
$SrcRefsDir = Join-Path -Path $SourceRoot -ChildPath 'references'
$RefFiles = Get-ChildItem -LiteralPath $SrcRefsDir -File | Where-Object {
    $_.Extension -eq '.json' -or $_.Extension -eq '.md'
}
foreach ($file in $RefFiles) {
    $dst = Join-Path -Path $TargetRefsDir -ChildPath $file.Name
    Copy-Item -LiteralPath $file.FullName -Destination $dst -Force
    $FilesCopied++
}

# Post-copy verification
$VerifyTargets = @(
    (Join-Path -Path $TargetDir -ChildPath 'SKILL.md'),
    (Join-Path -Path $TargetDir -ChildPath 'agents\openai.yaml'),
    (Join-Path -Path $TargetDir -ChildPath 'scripts\vpdf_ocr.py'),
    (Join-Path -Path $TargetDir -ChildPath 'scripts\ocr_engine_worker.py'),
    (Join-Path -Path $TargetDir -ChildPath 'references\schemas.json')
)
foreach ($vt in $VerifyTargets) {
    if (-not (Test-Path -LiteralPath $vt -PathType Leaf)) {
        $errObj = [ordered]@{
            status  = 'ERROR'
            message = "Post-copy verification failed for: $vt"
        }
        Write-Output ($errObj | ConvertTo-Json -Compress)
        exit 6
    }
}

$WarmupStatus = 'skipped'
if ($WarmupModels) {
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $WorkerPath = Join-Path -Path $TargetDir -ChildPath 'scripts\ocr_engine_worker.py'
    $UseMock = (-not [string]::IsNullOrWhiteSpace($env:VPDF_OCR_MOCK_BACKEND)) -and ($env:VPDF_OCR_MOCK_BACKEND -ne '0')
    if ($UseMock) {
        $PyExe = $env:VPDF_PYTHON_EXE
        if ([string]::IsNullOrWhiteSpace($PyExe)) {
            $PyCmd = Get-Command python -ErrorAction SilentlyContinue
            $PyExe = if ($PyCmd) { $PyCmd.Source } else { '' }
        }
        if ([string]::IsNullOrWhiteSpace($PyExe) -or -not (Test-Path -LiteralPath $PyExe -PathType Leaf)) {
            $errObj = [ordered]@{
                status  = 'ERROR'
                message = 'python binary not found for offline mock -WarmupModels.'
            }
            Write-Output ($errObj | ConvertTo-Json -Compress)
            exit 2
        }
        $WarmupRaw = & $PyExe $WorkerPath --warmup-only --profile $Profile
    }
    else {
        $UvCmd = Get-Command uv -ErrorAction SilentlyContinue
        $UvPath = if ($UvCmd) { $UvCmd.Source } else { Join-Path -Path $HOME -ChildPath '.local\bin\uv.exe' }
        if (-not (Test-Path -LiteralPath $UvPath -PathType Leaf)) {
            $errObj = [ordered]@{
                status  = 'ERROR'
                message = 'uv binary not found for -WarmupModels.'
            }
            Write-Output ($errObj | ConvertTo-Json -Compress)
            exit 2
        }
        $WarmupRaw = & $UvPath run --python 3.12 $WorkerPath --warmup-only --profile $Profile
    }
    if ($LASTEXITCODE -ne 0) {
        $errObj = [ordered]@{
            status  = 'ERROR'
            message = "Isolated OCR worker warmup failed with exit code $LASTEXITCODE"
        }
        Write-Output ($errObj | ConvertTo-Json -Compress)
        exit $LASTEXITCODE
    }
    try {
        $WarmupJson = ($WarmupRaw -join "`n") | ConvertFrom-Json
        if ($WarmupJson.status -ne 'OK' -or $WarmupJson.mode -ne 'warmup_only' -or $WarmupJson.profile -ne $Profile) {
            throw "Unexpected warmup payload"
        }
    }
    catch {
        $errObj = [ordered]@{
            status  = 'ERROR'
            message = "OCR worker warmup returned invalid JSON summary for profile '$Profile'."
        }
        Write-Output ($errObj | ConvertTo-Json -Compress)
        exit 6
    }
    $WarmupStatus = "ready:$Profile"
}

$ResolvedTarget = (Resolve-Path -LiteralPath $TargetDir).ProviderPath
$Summary = [ordered]@{
    status        = 'OK'
    target_dir    = $ResolvedTarget
    files_copied  = $FilesCopied
    warmup_status = $WarmupStatus
}
Write-Output ($Summary | ConvertTo-Json -Compress)
exit 0
