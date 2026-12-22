<#
.SYNOPSIS
Play new rated Islets 1 Minute games with one model on your account.
.DESCRIPTION
The runner picks an opponent near the model's current Elo before each game.
It checks your Bitbath runner token before using the model and publishes each
verified result. Use -NoPublish for local play or -WhatIf for a preview.
Neon uses Antigravity in Docker. Its first run opens Google sign-in if needed.
.EXAMPLE
.\runeval.ps1 -Model 'opus-5.6' 4
.EXAMPLE
.\runeval.ps1 -Model 'neon' 4
.EXAMPLE
.\runeval.ps1 -Model 'luna' 2 -Against naval,brigantine -NoPublish
#>
[CmdletBinding(SupportsShouldProcess, PositionalBinding = $false)]
param(
    [Parameter(Mandatory, Position = 0)]
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.-]*$')]
    [string] $Model,

    [Parameter(Mandatory, Position = 1)]
    [ValidateRange(1, 2147483647)]
    [int] $Games,

    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.-]*$')]
    [string] $Effort = 'high',

    [ValidatePattern('^[a-zA-Z0-9_-]+$')]
    [string[]] $Against,

    [ValidateRange(1, 100)]
    [int] $MaxPlan = 50,

    [switch] $StopAtMaxPlan,
    [switch] $NoPublish,
    [switch] $NewToken
)

$ErrorActionPreference = 'Stop'
if ($NewToken -and $NoPublish) { throw 'Use -NewToken only when publishing.' }
if ($Model -match '^(?:claude-)?(opus|sonnet|haiku|fable)-(\d+)[.-](\d+)$') {
    $Model = "claude-$($Matches[1].ToLowerInvariant())-$($Matches[2])-$($Matches[3])"
}
elseif ($Model -eq 'luna') {
    $Model = 'gpt-6-luna'
}
elseif ($Model -match '^(?:gemini-4-)?neon(?:-(low|medium|high|xhigh|max))?$') {
    $Model = 'gemini-4-neon'
    if ($Matches[1]) {
        if ($PSBoundParameters.ContainsKey('Effort') -and $Effort -ne $Matches[1]) {
            throw 'Give the same effort in the model name and -Effort, or leave one out.'
        }
        $Effort = $Matches[1]
    }
}

$runnerArgs = @(
    '-u', 'benchmark.py', 'play', '--league', 'minute', '--rated', '--account',
    '--model', $Model, '--effort', $Effort.ToLowerInvariant(), '--matchmake',
    '--max-games', $Games, '--at-once', '1', '--max-plan', $MaxPlan
)
if ($Against) { $runnerArgs += @('--against', ($Against -join ',')) }
if ($StopAtMaxPlan) { $runnerArgs += '--stop-at-max-plan' }
if (-not $NoPublish) { $runnerArgs += '--publish-each' }
if ($NewToken) { $runnerArgs += '--new-token' }

if ($PSCmdlet.ShouldProcess($Model, "python $($runnerArgs -join ' ')")) {
    Push-Location -LiteralPath $PSScriptRoot
    try {
        python @runnerArgs
        if ($LASTEXITCODE -ne 0) { throw "Benchmark failed for $Model (exit $LASTEXITCODE)." }
    }
    finally {
        Pop-Location
    }
}
