param(
  [string]$Config = 'experiments\real_heterogeneous\configs\chapter4_test.json',
  [string]$Output = 'experiments\real_heterogeneous\output\chapter4_001',
  [int]$Seed = 91001,
  [int]$Candidates = 384,
  [int]$ExactBoundaries = 2000,
  [int]$RuntimeTicks = 0,
  [switch]$DryRun,
  [switch]$AllowTestParameters,
  [switch]$Resume
)
Set-Location (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$arguments = @('-m','experiments.real_heterogeneous.chapter4_runner','--config',$Config,
  '--output',$Output,'--seed',"$Seed",'--candidates',"$Candidates",
  '--exact-boundaries',"$ExactBoundaries",'--runtime-ticks',"$RuntimeTicks")
if ($DryRun) { $arguments += '--dry-run' }
if ($AllowTestParameters) { $arguments += '--allow-test-parameters' }
if ($Resume) { $arguments += '--resume' }
& '.\.venv\Scripts\python.exe' @arguments
exit $LASTEXITCODE
