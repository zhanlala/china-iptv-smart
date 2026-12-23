param(
    [string]$Province = "",
    [string]$Isp = "",
    [int]$Serve = 0,
    [switch]$SameIspOnly,
    [switch]$ExportProfile,
    [switch]$SubmitProfile,
    [switch]$NoMigu,
    [switch]$SkipProbe,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir

$pyArgs = @("$rootDir\local_tune.py")
if ($Province) { $pyArgs += @("--province", $Province) }
if ($Isp) { $pyArgs += @("--isp", $Isp) }
if ($SameIspOnly) { $pyArgs += "--same-isp-only" }
if ($ExportProfile) { $pyArgs += "--export-profile" }
if ($SubmitProfile) { $pyArgs += "--submit-profile" }
if ($NoMigu) { $pyArgs += "--no-migu" }
if ($SkipProbe) { $pyArgs += "--skip-probe" }
if ($Serve -gt 0) { $pyArgs += @("--serve", "$Serve") }

if ($DryRun) {
    Write-Output ("[DryRun] python " + ($pyArgs -join " "))
    exit 0
}

Set-Location $rootDir
python @pyArgs
if ($LASTEXITCODE -ne 0) {
    throw "local_tune.py 执行失败 (exit=$LASTEXITCODE)"
}
