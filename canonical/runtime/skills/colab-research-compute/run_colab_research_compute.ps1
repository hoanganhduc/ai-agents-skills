param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $ArgsFromUser
)

$ErrorActionPreference = "Stop"
$Broker = Join-Path $PSScriptRoot "..\modal-research-compute\run_modal_research_compute.ps1"
& $Broker @ArgsFromUser
exit $LASTEXITCODE
