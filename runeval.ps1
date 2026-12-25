<#
.SYNOPSIS
Play new rated Islets 1 Minute games with one model.
.DESCRIPTION
The runner picks an opponent near the model's current Elo before each game.
It checks your Bitbath runner token before using the model and publishes each
verified result. Use -NoPublish for local play or -WhatIf for a preview.
Carbon and Neon use Antigravity in Docker and share your Google sign-in.
The first run opens Google sign-in if needed.
OpenRouter model IDs use OpenCode in Docker. -MaxCost defaults to 5 US dollars
for the whole run. Set OPENROUTER_API_KEY or enter it at the first prompt.
.EXAMPLE
.\runeval.ps1 -Model 'deepseek/deepseek-v4.1-flash' 4 -MaxCost 5
.EXAMPLE
.\runeval.ps1 -Model 'opus-5.6' 4
.EXAMPLE
.\runeval.ps1 -Model 'neon' 4
.EXAMPLE
.\runeval.ps1 -Model 'carbon' 2
.EXAMPLE
.\runeval.ps1 -Model 'luna' 2 -Against naval,brigantine -NoPublish
#>
[CmdletBinding(SupportsShouldProcess, PositionalBinding = $false)]
param(
    [Parameter(Mandatory, Position = 0)]
    [ValidatePattern('^(?:(?:openrouter/)?[a-zA-Z0-9][a-zA-Z0-9_.-]*/)?[a-zA-Z0-9][a-zA-Z0-9_.-]*(?::[a-zA-Z0-9_-]+)?$')]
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

    [decimal] $MaxCost = 5,

    [switch] $StopAtMaxPlan,
    [switch] $NoPublish,
    [switch] $NewToken
)

$ErrorActionPreference = 'Stop'
if ($NewToken -and $NoPublish) { throw 'Use -NewToken only when publishing.' }
$router = $Model.Contains('/')
if ($router) {
    if ($PSBoundParameters.ContainsKey('MaxPlan') -or $StopAtMaxPlan) {
        throw 'OpenRouter uses -MaxCost in dollars. Omit -MaxPlan and -StopAtMaxPlan.'
    }
    if ($MaxCost -le 0) { throw '-MaxCost must be positive.' }
    if ($Model -notmatch '^openrouter/') { $Model = "openrouter/$Model" }
    $Model = $Model.ToLowerInvariant()
}
elseif ($PSBoundParameters.ContainsKey('MaxCost')) { throw 'Use -MaxCost with an OpenRouter model ID.' }
elseif ($Model.Contains(':')) { throw 'Give the full OpenRouter model ID including the vendor.' }
elseif ($Model -match '^(?:claude-)?(opus|sonnet|haiku|fable)-(\d+)[.-](\d+)$') {
    $Model = "claude-$($Matches[1].ToLowerInvariant())-$($Matches[2])-$($Matches[3])"
}
elseif ($Model -eq 'luna') {
    $Model = 'gpt-6-luna'
}
elseif ($Model -match '^(?:gemini-4-)?(?<name>neon|carbon)(?:-(?<level>low|medium|high|xhigh|max))?$') {
    $Model = "gemini-4-$($Matches['name'].ToLowerInvariant())"
    if ($Matches['level']) {
        if ($PSBoundParameters.ContainsKey('Effort') -and $Effort -ne $Matches['level']) {
            throw 'Give the same effort in the model name and -Effort, or leave one out.'
        }
        $Effort = $Matches['level']
    }
    elseif ($Model -eq 'gemini-4-neon' -and -not $PSBoundParameters.ContainsKey('Effort')) {
        $Effort = 'medium'
    }
}

$runnerArgs = @(
    '-u', 'benchmark.py', 'play', '--league', 'minute', '--rated',
    '--model', $Model, '--effort', $Effort.ToLowerInvariant(), '--matchmake',
    '--max-games', $Games, '--at-once', '1'
)
if ($router) {
    $runnerArgs += @('--provider', 'openrouter', '--max-cost', $MaxCost.ToString([Globalization.CultureInfo]::InvariantCulture))
}
else { $runnerArgs += @('--account', '--max-plan', $MaxPlan) }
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
