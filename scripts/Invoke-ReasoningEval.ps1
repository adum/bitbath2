<#
.SYNOPSIS
Run rated Islets 1 Minute games on an account, one model at a time.
.DESCRIPTION
Each model plays both seats against each opponent. The benchmark skips completed
seats on reruns. MaxPlan includes earlier account usage. By default, games in
progress finish and count. Results stay local. Use -WhatIf to preview commands.
.EXAMPLE
.\scripts\Invoke-ReasoningEval.ps1 -Model claude-opus-5-6,claude-sonnet-5-5 -WhatIf
.EXAMPLE
.\scripts\Invoke-ReasoningEval.ps1 -Model claude-opus-5-6 -Against naval,brigantine -AtOnce 2
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateNotNullOrEmpty()]
    [string[]] $Model,

    [ValidateNotNullOrEmpty()]
    [string] $Effort = 'high',

    [ValidatePattern('^[a-zA-Z0-9_-]+$')]
    [string[]] $Against = @('naval'),

    [ValidateRange(1, 100)]
    [int] $MaxPlan = 50,

    [ValidateRange(1, 2147483647)]
    [int] $AtOnce = 1,

    [switch] $StopAtMaxPlan
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    foreach ($id in $Model) {
        $runnerArgs = @(
            '-u', 'benchmark.py', 'play', '--league', 'minute', '--rated', '--account',
            '--model', $id, '--effort', $Effort, '--against', ($Against -join ','),
            '--maps', '1', '--max-games', (2 * $Against.Count), '--at-once', $AtOnce,
            '--max-plan', $MaxPlan
        )
        if ($StopAtMaxPlan) { $runnerArgs += '--stop-at-max-plan' }
        if ($PSCmdlet.ShouldProcess($id, "python $($runnerArgs -join ' ')")) {
            python @runnerArgs
            if ($LASTEXITCODE -ne 0) {
                throw "Benchmark failed for $id (exit $LASTEXITCODE). Fix the error and rerun to resume."
            }
        }
    }
}
finally {
    Pop-Location
}
