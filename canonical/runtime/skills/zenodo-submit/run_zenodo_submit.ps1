param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Arguments = @()
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

if ($env:AAS_RUNTIME_REQUIRE_TRUSTED -ne "1" -or -not $env:AAS_RUNTIME_ROOT) {
    [Console]::Error.WriteLine("Use the managed run_skill.ps1 launcher for Zenodo.")
    exit 127
}

$runner = Join-Path $env:AAS_RUNTIME_ROOT "run_python.ps1"
$script = Join-Path $PSScriptRoot "zenodo_submit.py"
$guards = @()
try {
    $guards += Open-AasGuardedRuntimeFile -Path $runner
    foreach ($name in @("zenodo_submit.py", "zenodo_package.py", "zenodo_api.py")) {
        $guards += Open-AasGuardedRuntimeFile -Path (Join-Path $PSScriptRoot $name)
    }
    $env:AAS_RUNTIME_PYTHON_ISOLATED = "1"
    $env:AAS_RUNTIME_SCRIPT = $script
    & $runner @Arguments
    $code = $LASTEXITCODE
} finally {
    foreach ($guard in $guards) { $guard.Stream.Dispose() }
}
exit $code
