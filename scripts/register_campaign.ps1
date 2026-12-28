param(
    [Parameter(Mandatory=$true)][string]$RuntimeConfig,
    [Parameter(Mandatory=$true)][string]$Control,
    [string]$Authorization = 'authorized-ijcai-trajectory-campaign.json',
    [switch]$QueueOnly
)

$ErrorActionPreference = 'Stop'
$runtimePath = (Resolve-Path -LiteralPath $RuntimeConfig).Path
$controlPath = (Resolve-Path -LiteralPath $Control).Path
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$runtime = Get-Content -LiteralPath $runtimePath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($Authorization -cnotmatch '^authorized-[a-z0-9-]+\.json$') {
    throw 'Select a server-owned campaign authorization filename'
}
$policy = Get-Content -LiteralPath (Join-Path $project ('config/' + $Authorization)) -Raw -Encoding UTF8 | ConvertFrom-Json
if (
    $runtime.schema -ne 'benchmark-runtime-1' -or $runtime.enabled -ne $true -or
    $policy.id -notmatch '^ijcai-(trajectory-study|unified-route-calibration)-[0-9]{8}(-(cf[0-9]+|ga([1-9][0-9]*)?))?$' -or
    (Split-Path -Leaf $controlPath) -ne $policy.id
) {
    throw 'Invalid campaign ownership'
}
$privateRoot = (Resolve-Path -LiteralPath $runtime.private_root).Path.TrimEnd('\')
if (-not $controlPath.StartsWith($privateRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Campaign escaped the managed private root'
}
$python = (Resolve-Path -LiteralPath $runtime.python).Path
$common = '-B -X utf8 -m memorybenchmark.experiments.campaign --runtime-config "' + $runtimePath + '" --control "' + $controlPath + '"'
if ($Authorization -ne 'authorized-ijcai-trajectory-campaign.json') {
    $common += ' --authorization ' + $Authorization
}
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$folder = $scheduler.GetFolder('\')
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name

function Register-CampaignTask {
    param([string]$Name, [string]$TaskArguments, [int]$Minutes, [bool]$AfterBoot)

    $interval = 'PT' + $Minutes + 'M'
    $existing = $null
    try { $existing = $folder.GetTask($Name) } catch {}
    if ($null -ne $existing) {
        $action = $existing.Definition.Actions.Item(1)
        if ($action.Path -ne $python -or $action.Arguments -ne $TaskArguments -or
            $action.WorkingDirectory -ne $project -or -not $existing.Enabled) {
            throw 'The existing campaign task has a different action or state'
        }
        return $existing
    }

    $definition = $scheduler.NewTask(0)
    $definition.RegistrationInfo.Description = 'Managed benchmark campaign scheduling and progress records.'
    $definition.Principal.UserId = $user
    $definition.Principal.LogonType = 2
    $definition.Settings.ExecutionTimeLimit = 'PT0S'
    $definition.Settings.MultipleInstances = 2
    $definition.Settings.Hidden = $true
    $definition.Settings.StartWhenAvailable = $true
    $definition.Settings.DisallowStartIfOnBatteries = $false
    $definition.Settings.StopIfGoingOnBatteries = $false
    if ($AfterBoot) {
        $boot = $definition.Triggers.Create(8)
        $boot.Enabled = $true
        $boot.Delay = 'PT1M'
    }
    $trigger = $definition.Triggers.Create(1)
    $trigger.Enabled = $true
    $trigger.StartBoundary = [DateTime]::Now.AddMinutes($Minutes).ToString('yyyy-MM-ddTHH:mm:ss')
    $trigger.Repetition.Interval = $interval
    $action = $definition.Actions.Create(0)
    $action.Path = $python
    $action.Arguments = $TaskArguments
    $action.WorkingDirectory = $project
    return $folder.RegisterTaskDefinition($Name, $definition, 2, $user, $null, 2, $null)
}

$suffix = $policy.id -replace '^ijcai-(trajectory-study|unified-route-calibration)-',''
$queue = Register-CampaignTask -Name ('MemorybenchmarkIJCAIQueue_' + $suffix) -TaskArguments $common -Minutes $runtime.recovery_interval_minutes -AfterBoot $true
$hourly = $null
if (-not $QueueOnly) {
    $hourly = Register-CampaignTask -Name ('MemorybenchmarkIJCAIHourly_' + $suffix) -TaskArguments ($common + ' --observe') -Minutes 60 -AfterBoot $false
    $null = $hourly.Run($null)
}
$null = $queue.Run($null)
@{
    queue = $queue.Name
    hourly = $hourly.Name
    queue_interval_minutes = $runtime.recovery_interval_minutes
    hourly_interval_minutes = 60
} | ConvertTo-Json -Compress
