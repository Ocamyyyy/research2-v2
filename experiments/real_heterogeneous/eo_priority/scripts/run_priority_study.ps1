param(
    [ValidateSet('DryRun','Run','Resume','Report')][string]$Mode = 'DryRun',
    [string]$Config = 'experiments/real_heterogeneous/eo_priority/configs/natural_eo15_formal.json',
    [string]$Output = 'experiments/real_heterogeneous/output/eo15_natural_formal',
    [string]$Python = '.\.venv\Scripts\python.exe'
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..\..')).Path
Push-Location -LiteralPath $repo
try {
    if ($Mode -eq 'Report') {
        & $Python -u -m experiments.real_heterogeneous.eo_priority.postprocess --input $Output
    } else {
        $studyArguments = @('--suite', $Config, '--output', $Output)
        if ($Mode -eq 'DryRun') { $studyArguments += '--dry-run' }
        if ($Mode -eq 'Resume') { $studyArguments += '--resume' }
        & $Python -u -m experiments.real_heterogeneous.eo_priority.runner @studyArguments
    }
    if ($LASTEXITCODE -ne 0) { throw "Priority study exited with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
