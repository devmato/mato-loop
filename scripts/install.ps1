# Windows x64 setup and the installed matoloop-agent / matoloop commands (PowerShell 5.1).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
trap {
    # Do not echo command lines, server responses or metadata from a failed parse.
    $message = if ($_.FullyQualifiedErrorId -ceq $_.Exception.Message -and $_.InvocationInfo.ScriptName -eq $PSCommandPath) {
        $_.Exception.Message
    } elseif ($_.Exception -is [Net.WebException]) { 'Download failed. Check your connection and server address.' }
    else { 'Could not complete the command. Check the installation and try again.' }
    [Console]::Error.WriteLine("MatoLoop: $message")
    exit 1
}

# Forward native options verbatim. Do not bind or echo runtime arguments here.
$runtimeOption = '^--(config|log-level|backend-url|agent-id|pairing-token)(=|$)'
$native = $args[0] -in @('run','cache-clear','browser-install','browser-setup','browser-worker','--version') -or
    $args[0] -match $runtimeOption -or
    ($args[0] -eq 'pair' -and ($args[1] -match $runtimeOption -or $args[1] -in @('-h','--help'))) -or
    ($args[0] -in @('install','update','status','uninstall') -and $args -match '^-(Home|HomeDirectory|Revision|Source|FromPackage|VerifyOnly|Build|OutputDir)$')
$options = @{}
$sourceFlags = @{FromGitHub='github'; BuildLocal='local'; FromSource='checkout'}
for ($i = 0; -not $native -and $i -lt $args.Count; $i++) {
    $value = $args[$i]
    if ($value -match '^--?(desktop|agent|all|from-?github|build-?local|from-?source|purge|yes|help|h)$') {
        $name = $Matches[1] -replace '-',''
        if ($name -eq 'h') { $name = 'Help' }
        if ($sourceFlags.ContainsKey($name)) { $value = $sourceFlags[$name]; $name = 'Source' }
        else { $value = $true }
    } elseif ($value -match '^--?(instance-?url|command|preference)$') {
        $name = $Matches[1] -replace '-',''
        $i++
        $value = $args[$i]
        if (-not $value -or $value -like '-*') { throw 'Missing option value. See matoloop-agent --help.' }
    } else {
        $name = if ($options.ContainsKey('Command')) { 'Preference' } else { 'Command' }
    }
    if ($options.ContainsKey($name)) { throw 'Duplicate option. See matoloop-agent --help.' }
    $options[$name] = $value
}
$Command, $Preference, $InstanceUrl = $options.Command, $options.Preference, $options.InstanceUrl
$Desktop, $Agent, $All = $options.Desktop, $options.Agent, $options.All
$Purge, $Yes = $options.Purge, $options.Yes
$selectedSource = $options.Source
if (($Command -and $Command -notin @('install','update','status','uninstall','source','adopt','pair')) -or
    ($Preference -and $Preference -notin @('auto','github','local'))) { throw 'Invalid command. See matoloop-agent --help.' }
if ($options.Help) {
    Write-Host 'matoloop-agent (alias: matoloop) opens the management menu.'
    Write-Host 'matoloop-agent install|adopt|update|status|uninstall [--desktop|--agent|--all] [--yes]'
    Write-Host 'matoloop-agent source [auto|github|local] [--desktop|--agent|--all] (local: Agent only)'
    Write-Host 'matoloop-agent pair | run | cache-clear | --version'
    Write-Host 'install/update: [--instance-url URL] [--from-github|--build-local|--from-source] (build/source: Agent only)'
    Write-Host 'uninstall: [--purge] removes Agent data and pairing, never the workspace or Desktop profile.'
    return
}
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -or -not $env:LOCALAPPDATA) { throw 'Use x64 PowerShell on x64 Windows.' }
$ssh = $env:SSH_CONNECTION -or $env:SSH_TTY
$interactive = -not $Yes -and ([Environment]::UserInteractive -or $ssh) -and -not [Console]::IsInputRedirected
if (-not $interactive -and -not $args.Count) { throw 'The menu needs an interactive terminal. Use matoloop-agent status or --help.' }
$chooseAction = $interactive -and -not $Command -and -not ($Desktop -or $Agent -or $All)
if (-not $Command) { $Command = 'install' }
if ($native -or $Command -eq 'pair') { $Agent = $true }
# Keep old Agent-only automation using native PowerShell switches scoped to the Agent.
if ($Command -in @('install','update','uninstall') -and -not ($Desktop -or $Agent -or $All) -and
    $args -match '^-(BuildLocal|FromGitHub|FromSource|Purge|Yes)$' -and (Split-Path -Leaf $PSCommandPath) -eq 'matoloop-setup.ps1') {
    $Agent = $true
}
if (-not ($Desktop -or $Agent -or $All) -and $Command -notin @('status','source')) {
    if ($Yes) { throw 'Specify --agent, --desktop or --all with --yes.' }
    if ($ssh -or [Diagnostics.Process]::GetCurrentProcess().SessionId -eq 0 -or
        (Get-ItemPropertyValue 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' InstallationType -ErrorAction SilentlyContinue) -in @('Server Core','Nano Server')) {
        $Agent = $true
        Write-Host 'Headless session: Agent only.'
    }
}

function Assert-PlainPath([string] $Path) {
    try { $attributes = [IO.File]::GetAttributes($Path) }
    catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { return }
    if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing linked installation path: $Path"
    }
}
function Read-Metadata([string] $Path) {
    Assert-PlainPath $Path
    if (Test-Path -LiteralPath $Path -PathType Leaf) { Get-Content -LiteralPath $Path -Encoding UTF8 -Raw | ConvertFrom-Json }
}
function Save-Desktop($State) {
    Assert-PlainPath $desktopFile
    $temporary = "$desktopFile.$([Guid]::NewGuid().ToString('N'))"
    try {
        [IO.File]::WriteAllText($temporary, ($State | ConvertTo-Json))
        Move-Item -LiteralPath $temporary -Destination $desktopFile -Force
    } finally { [IO.File]::Delete($temporary) }
}
function Assert-InstanceUrl($Url = $InstanceUrl) {
    $uri = [Uri]$Url
    if (-not $uri.IsAbsoluteUri -or $uri.Scheme -notin @('https','http') -or -not $uri.Host -or $uri.UserInfo -or
        $uri.Query -or $uri.Fragment -or $Url -match '[\s"\\]') { throw 'Invalid instance URL.' }
}
function Get-Target([ValidateSet('agent','desktop')] $Component, $Url = $InstanceUrl, [int] $Timeout = 30) {
    Assert-InstanceUrl $Url
    $value = Invoke-RestMethod -Uri "$Url/api/execution-agents/installation-target?component=$Component" -MaximumRedirection 0 -TimeoutSec $Timeout
    if ($value.revision -isnot [string] -or $value.revision -cnotmatch '\A[0-9a-f]{40}\z' -or
        $value.version -isnot [string] -or $value.version -cnotmatch ('\A\d{4}-\d{2}-\d{2}-' + $value.revision.Substring(0,8) + '\z')) {
        throw 'Invalid backend installation target.'
    }
    return $value
}

function Read-Choice($Question, $Options) {
    $keys = @($Options.Keys)
    Write-Host "`n$Question`n"
    for ($i = 0; $i -lt $keys.Count; $i++) {
        Write-Host ('  {0}) {1}' -f ($i + 1), $Options[$keys[$i]])
    }
    Write-Host "  0) Exit`n"
    while ($true) {
        $answer = Read-Host 'Select an option [1]'
        if (-not $answer) { return $keys[0] }
        if ($answer -eq '0') { exit 0 }
        if ($answer -match '^[1-9]$' -and [int]$answer -le $keys.Count) { return $keys[([int]$answer - 1)] }
        Write-Host "Enter a number from 0 to $($keys.Count)."
    }
}

function Write-SetupLine($Text, $Color) {
    if ($Color -and -not [Console]::IsOutputRedirected -and -not $env:NO_COLOR -and $env:TERM -ne 'dumb') {
        Write-Host $Text -ForegroundColor $Color
    } else { Write-Host $Text }
}

function Show-Component($Name, $Actions, $State, $Revision) {
    $color = $null
    $label = ''
    if ($State.version -cmatch '^\d{4}-\d{2}-\d{2}-[a-f0-9]{8}$') { $label = $State.version }
    $status = if ($Actions -contains 'install') { 'Not installed' }
        elseif ($Actions -contains 'adopt') { 'Not managed' }
        elseif ($Actions -notcontains 'update') { 'Local checkout' }
        elseif ($State.instanceUrl -and $State.instanceUrl -ne $previewUrl) { 'Different server' }
        elseif ($Name -eq 'Agent' -and $agentSourceChanged) { $color = 'Yellow'; 'Source changed' }
        else {
            try {
                $preview = Get-Target ($Name.ToLowerInvariant()) $previewUrl -Timeout 4
                if ($Revision -ceq $preview.revision -or (-not $Revision -and $label -ceq $preview.version)) {
                    $Actions = 'uninstall'
                    $label = $preview.version
                    $color = 'Green'
                    'Up to date'
                } else { $color = 'Yellow'; "Server target: $($preview.version)" }
            } catch { 'Could not check the server version.' }
        }
    Write-SetupLine ('  {0,-9} {1,-20} {2}' -f $Name,$label,$status) $color
    return $Actions
}

function Show-AgentStatus {
    $service = 'Unknown'
    try {
        $task = Get-ScheduledTask -TaskPath '\' -TaskName 'MatoLoop Agent' -ErrorAction Stop
        if ($task.State -eq 'Running') { $service = 'Running' }
        elseif ($task.State -in @('Ready','Disabled','Queued')) { $service = 'Stopped' }
    } catch { } # Task Scheduler is not always accessible to the current account.
    Write-Host "Service: $service"
    if ($paired) { Write-Host 'Pairing: Paired' } else { Write-Host 'Pairing: Not paired' }
}

function Get-AgentCommand([switch] $Pair) {
    if (-not ($managedAgent -and $agentState)) { throw 'Install the Agent first: matoloop-agent install --agent.' }
    foreach ($path in @("$agentRoot\bin",$agentCli,$agentInstaller,"$agentRoot\data","$agentRoot\data\config.json","$agentRoot\data\agent-state")) {
        Assert-PlainPath $path
    }
    if ($agentState.activeVenv) {
        $active = [IO.Path]::GetFullPath($agentState.activeVenv)
        if ((Split-Path -Parent $active) -ne "$agentRoot\venvs") { throw 'Invalid installed Agent runtime.' }
        $runtime = if ($agentState.packageRevision) { "$active\bin" } else { "$active\Scripts" }
        foreach ($path in @("$agentRoot\venvs",$active,$runtime,"$runtime\matoloop-agent.exe")) { Assert-PlainPath $path }
    }
    if (Test-Path -LiteralPath $agentCli -PathType Leaf) { return $agentCli }
    if ($Pair -and (Test-Path -LiteralPath $agentInstaller -PathType Leaf)) { return $agentInstaller }
    throw 'Agent command missing. Update the Agent first.'
}

function Invoke-AgentPair {
    $entry = Get-AgentCommand -Pair
    Assert-InstanceUrl $agentState.instanceUrl
    Write-Host "Server:   $($agentState.instanceUrl)"
    do {
        & $entry pair
        if (-not $LASTEXITCODE) { return }
        if (-not $interactive) { exit $LASTEXITCODE }
    } while ((Read-Host 'Pairing failed. Retry? [y/N]') -in @('y','yes','j','ja'))
}

# NSIS can uninstall a previously registered copy even with /D. Check before any component changes.
function Get-DesktopVersion([switch] $AfterInstall) {
    # electron-builder UUIDv5 for com.devmato.matoloop.desktop, namespace 50e065bc-3134-11e6-9bab-38c9862bdaf3.
    $id = '8db5aabb-9930-596b-bcf5-090d4c85877d'
    $key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$id"
    $location = "HKCU:\Software\$id"
    Assert-PlainPath $desktopRoot
    Assert-PlainPath $desktopFile
    if (-not $AfterInstall -and -not (Test-Path -LiteralPath $key) -and -not (Test-Path -LiteralPath $location) -and
        -not (Test-Path -LiteralPath $desktopRoot)) { return } # Also covers removal through Windows Settings.
    if (-not ($AfterInstall -or $adopt -or ($owned -and $desktopState))) { throw 'Run matoloop-agent adopt --desktop first.' }
    $registration = Get-ItemProperty -LiteralPath $key
    if ($registration.UninstallString -ne ('"' + $uninstaller + '" /currentuser') -or
        (Get-ItemProperty -LiteralPath $location).InstallLocation -ne $desktopRoot -or
        -not (Test-Path -LiteralPath $app -PathType Leaf) -or -not (Test-Path -LiteralPath $uninstaller -PathType Leaf)) {
        throw 'Desktop registration or files changed. Check Windows Settings.'
    }
    if (Get-ChildItem -LiteralPath $desktopRoot -Force -Recurse -Attributes ReparsePoint | Select-Object -First 1) {
        throw 'Refusing to modify a linked Desktop tree.'
    }
    $version = [version]$registration.DisplayVersion
    if (-not ($AfterInstall -or $adopt) -and ((Get-FileHash -LiteralPath $uninstaller).Hash -ne $desktopState.uninstallerHash -or
        ($desktopState.build -and $desktopState.build -ne ($version.Minor * 10000 + $version.Build)))) {
        throw "External change (registered Desktop $version). Verify the installation in Windows Settings before removing it and running install --desktop again."
    }
    return $version
}

$base = Join-Path $env:LOCALAPPDATA 'MatoLoop'
$bin = Join-Path $base 'bin'
# PowerShell resolves a same-name .ps1 before .cmd, even when execution policy
# blocks it. Both shells should enter through the same one-line CMD launcher.
$cli = Join-Path $bin 'matoloop-agent.cmd'
$aliasCli = Join-Path $bin 'matoloop.cmd'
$controller = Join-Path $bin 'matoloop-setup.ps1'
$oldController = Join-Path $bin 'matoloop.ps1'
$helper = Join-Path $bin 'install-matoloop-agent.ps1'
$launchers = @($cli,$aliasCli)
$commandFiles = $launchers + @($controller,$oldController,$helper)
$marker = Join-Path $bin '.managed-by-matoloop'
$commandsFile = Join-Path $bin '.matoloop-commands.json'
$launcher = '@"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0matoloop-setup.ps1" %*' + "`r`n"
$desktopFile = Join-Path $base 'desktop-install.json'
$agentRoot = Join-Path $base 'agent'
$legacy = Join-Path $env:LOCALAPPDATA 'matoloop-agent'
for ($dir = [IO.DirectoryInfo]$base; $dir; $dir = $dir.Parent) { Assert-PlainPath $dir.FullName }
foreach ($path in @($bin,$marker,$commandsFile,$agentRoot,$legacy) + $commandFiles) { Assert-PlainPath $path }
if (Test-Path -LiteralPath $legacy) {
    if (Test-Path -LiteralPath $agentRoot) { throw 'Both Windows Agent directories exist. Resolve the conflict first.' }
    $agentRoot = $legacy
}
$agentFile = Join-Path $agentRoot 'install.json'
$agentMarker = Join-Path $agentRoot '.managed-by-matoloop-agent'
Assert-PlainPath $agentMarker
$managedAgent = Test-Path -LiteralPath $agentMarker -PathType Leaf
$agentState = Read-Metadata $agentFile
$agentCli = Join-Path $agentRoot 'bin\cli.ps1'
$agentInstaller = Join-Path $agentRoot 'installer.ps1'
if ($native) {
    & (Get-AgentCommand) @args
    exit $LASTEXITCODE
}
if ($managedAgent -and $agentState -and ($chooseAction -or $Command -in @('status','pair')) -and -not $Desktop) {
    $credential = Join-Path $agentRoot 'data\agent-state\credential.dat'
    foreach ($path in @("$agentRoot\data","$agentRoot\data\agent-state",$credential)) { Assert-PlainPath $path }
    $paired = Test-Path -LiteralPath $credential -PathType Leaf
}
$desktopState = Read-Metadata $desktopFile
$desktopRoots = @{managed=(Join-Path $base 'desktop'); programs=(Join-Path $env:LOCALAPPDATA 'Programs\MatoLoop');
    'programs-desktop'=(Join-Path $env:LOCALAPPDATA 'Programs\matoloop-desktop')}
$layout = if ($desktopState.layout) { $desktopState.layout } else { 'managed' }
$found = @()
if (-not $Agent) {
    Assert-PlainPath (Join-Path $env:LOCALAPPDATA 'Programs')
    $found = @($desktopRoots.Keys | Where-Object { Test-Path -LiteralPath $desktopRoots[$_] })
    if ($found.Count -gt 1) { throw 'Multiple Desktop installations. Resolve the conflict first.' }
}
$legacyDesktop = $found.Count -and -not $desktopState
$agentMode = if ($agentState.sourceMode) { $agentState.sourceMode } elseif ($agentState.buildLocal) { 'local' }
    elseif ($agentState -and $agentState.PSObject.Properties['packageRevision'] -and -not $agentState.packageRevision) { 'checkout' } else { 'auto' }
$desktopActions = if ($Agent) { @() } elseif ($legacyDesktop) { 'adopt' } elseif ($found.Count) { 'update','uninstall' } else { 'install' }
$agentActions = if (-not $agentState) { 'install' } elseif ($agentMode -eq 'checkout') { 'uninstall' }
    elseif (-not $agentState.setupManaged) { 'adopt' } else { 'update','uninstall' }
$agentSourceChanged = $agentState.installedMode -and $agentState.installedMode -ne $agentMode
if ($chooseAction) {
    Write-Host "`nMatoLoop Setup`n----------------------------------------`nPlatform: Windows (x64)"
    $previewUrl = if ($InstanceUrl) { $InstanceUrl.TrimEnd('/') } elseif ($agentState) { $agentState.instanceUrl }
        elseif (-not $Agent) { $desktopState.instanceUrl }
    if ($previewUrl) {
        Assert-InstanceUrl $previewUrl
        Write-Host "Server:   $previewUrl"
        if ($found.Count -or $agentState) { Write-Host 'Checking for updates...' }
    }
    Write-Host ''
    if (-not $Agent) { $desktopActions = Show-Component Desktop $desktopActions $desktopState $desktopState.revision }
    $agentActions = Show-Component Agent $agentActions $agentState $agentState.packageRevision
    $actions = @($desktopActions) + @($agentActions)
    $menu = [ordered]@{}
    if ($managedAgent -and $agentState) {
        Show-AgentStatus
        if ($agentState.setupManaged -and -not $paired) { $menu.pair = 'Pair agent' }
    }
    if ($actions -contains 'adopt') { $menu.adopt = 'Adopt an existing installation' }
    if ($actions -contains 'update') { $menu.update = 'Update' }
    if ($actions -contains 'install') { $menu.install = 'Install' }
    $menu.status = 'Installation details'
    if ($actions -contains 'uninstall') { $menu.uninstall = 'Uninstall' }
    while ($true) {
        $Command = Read-Choice 'What would you like to do?' $menu
        if ($Command -ne 'pair') { break }
        Invoke-AgentPair
        if (-not $LASTEXITCODE) { return }
    }
    if ($Command -in @('status','uninstall')) { $InstanceUrl = $null }
}
$setup = $Command -in @('install','update')
$adopt = $Command -eq 'adopt'
$source = $Command -eq 'source'
if ($Preference) { $Preference = $Preference.ToLowerInvariant() }
if (($Desktop -and $Agent) -or ($All -and ($Desktop -or $Agent)) -or
    ($selectedSource -and -not $setup) -or ($InstanceUrl -and -not ($setup -or $adopt)) -or
    ($Preference -and -not $source) -or ($Purge -and $Command -ne 'uninstall')) {
    throw 'Invalid options. See matoloop-agent --help.'
}
if ($Command -eq 'pair') {
    Invoke-AgentPair
    exit $LASTEXITCODE
}
if ($legacyDesktop -and ($adopt -or $Command -eq 'status')) { $layout = $found[0] }
if ($layout -isnot [string] -or -not $desktopRoots.ContainsKey($layout)) { throw 'Unsupported Desktop location.' }
$desktopRoot = $desktopRoots[$layout]
$app = Join-Path $desktopRoot 'MatoLoop.exe'
$uninstaller = Join-Path $desktopRoot 'Uninstall MatoLoop.exe'
foreach ($path in @($desktopRoot,$app,$uninstaller)) { Assert-PlainPath $path }
$owned = (Test-Path -LiteralPath $marker -PathType Leaf) -and [IO.File]::ReadAllText($marker) -ceq 'MatoLoop'
$handoff = $Command -eq 'update' -and $Desktop -and ($env:MATOLOOP_DESKTOP_PID -or $env:MATOLOOP_DESKTOP_CURRENT -or
    $env:MATOLOOP_DESKTOP_REVISION -or $env:MATOLOOP_DESKTOP_ORIGIN)
if ($handoff) {
    if (-not $Yes -or $InstanceUrl -or $selectedSource -or -not [Console]::IsInputRedirected -or -not [Console]::IsOutputRedirected -or
        $desktopState.mode -cnotin @('auto','github') -or $desktopState.build -lt 1 -or -not $env:MATOLOOP_DESKTOP_ORIGIN -or
        $env:MATOLOOP_DESKTOP_PID -cnotmatch '\A[1-9][0-9]{0,9}\z' -or
        $env:MATOLOOP_DESKTOP_CURRENT -cnotmatch '\A[0-9a-f]{40}\z' -or
        $env:MATOLOOP_DESKTOP_REVISION -cnotmatch '\A[0-9a-f]{40}\z' -or
        $desktopState.revision -cne $env:MATOLOOP_DESKTOP_CURRENT -or $desktopState.instanceUrl -cne $env:MATOLOOP_DESKTOP_ORIGIN -or
        $desktopState.revision -ceq $env:MATOLOOP_DESKTOP_REVISION) { throw 'Invalid Desktop update request.' }
    $parent = Get-Process -Id ([int]$env:MATOLOOP_DESKTOP_PID)
    if ($parent.Path -ne $app) { throw 'Unexpected Desktop process.' }
    [void]$parent.Handle # Keep the original process identity even if Windows reuses its PID.
}
if (-not ($Desktop -or $Agent -or $All)) {
    if ($interactive -and $Command -notin @('status','source')) {
        $Desktop = $desktopActions -contains $Command
        $Agent = $agentActions -contains $Command
        if (-not ($Desktop -or $Agent)) { throw 'No matching components. Check installation details.' }
        $components = [ordered]@{}
        if ($Desktop -and $Agent) { $components.all = 'Desktop + Agent' }
        if ($Desktop) { $components.desktop = 'Desktop' }
        if ($Agent) { $components.agent = 'Agent (Headless)' }
        if ($setup -and -not $selectedSource) { $components.advanced = 'Advanced options' }
        if ($components.Count -gt 1) {
            do {
                $choice = Read-Choice 'Choose components:' $components
                if ($choice -eq 'advanced') {
                    $sources = [ordered]@{auto='Automatic'; github='GitHub package'}
                    if ($Agent) { $sources.local = 'Local build (Agent only)'; $sources.checkout = 'Local checkout (Agent only)' }
                    $selectedSource = Read-Choice 'Choose a source:' $sources
                    if ($selectedSource -in @('local','checkout')) { $choice = 'agent' }
                }
            } while ($choice -eq 'advanced')
            $All = $choice -eq 'all'
            $Desktop = $choice -eq 'desktop'
            $Agent = $choice -eq 'agent'
        }
    } elseif ($Command -eq 'uninstall') { throw 'Choose --agent, --desktop or --all for removal.' }
    else { $All = $true }
}
if ($All) { $Agent = $Desktop = $true }
if ($Desktop -and $selectedSource -in @('local','checkout')) { throw 'Windows Desktop requires a GitHub package. Use --agent for local builds.' }
if ($Purge -and -not $Agent) { throw '--purge applies only to Agent data.' }
$desktopMode = if ($selectedSource -in @('github','auto')) { $selectedSource } elseif ($desktopState.mode) { $desktopState.mode } else { 'auto' }
if ($selectedSource -and $selectedSource -ne $agentMode) {
    $agentMode = $selectedSource
    $agentSourceChanged = $true
}
if ($Command -eq 'status') {
    if ($Desktop) {
        try {
            $status = if ($desktopState -and (Get-DesktopVersion)) { "$($desktopState.version) source=$desktopMode" }
                elseif ($found.Count) { 'Not managed. Verify with matoloop-agent adopt --desktop' } else { 'not installed' }
        }
        catch { $status = 'Could not verify the Desktop installation. Check Windows Settings.' }
        Write-Host "Desktop: $status ($desktopRoot)"
    }
    if ($Agent) {
        $status = if (-not ($managedAgent -and $agentState)) { 'not installed' }
            elseif ($agentState.packageRevision) { 'package' } else { 'source snapshot' }
        $version = if ($agentState.packageRevision -cmatch '\A[0-9a-f]{40}\z') { $agentState.packageRevision }
            elseif ($agentState.version -cmatch '\A\d{4}-\d{2}-\d{2}-[a-f0-9]{8}(-dirty)?\z') { $agentState.version } else { 'unknown' }
        Write-Host "Agent: $status $version ($agentRoot)"
        if ($managedAgent -and $agentState) {
            Show-AgentStatus
            Write-Host "Source: $agentMode; Workspace: $($agentState.homeDirectory)"
            if (-not $agentState.setupManaged -and $agentMode -ne 'checkout') { Write-Host 'Not adopted: matoloop-agent adopt --agent' }
        }
    }
    return
}
if ($Desktop -and $Command -eq 'install' -and $found.Count -and $found[0] -ne $layout) { throw 'Run matoloop-agent adopt --desktop first.' }
if ($Desktop -and ($adopt -or $desktopState -or $Command -eq 'install')) {
    if ((Test-Path -LiteralPath $desktopFile) -and -not ($owned -and $desktopState.uninstallerHash -match '\A[a-f0-9]{64}\z')) {
        throw 'Unmanaged Desktop metadata.'
    }
    $installedVersion = Get-DesktopVersion
}
if ($Command -ne 'install') {
    if ($All -and -not $installedVersion) { $Desktop = $false }
    if ($All -and -not $agentState -and -not ($Purge -and $managedAgent)) { $Agent = $false }
    if (-not ($Agent -or $Desktop)) { throw 'No managed components selected.' }
    if ($Desktop -and -not $installedVersion) { throw 'No setup-managed Desktop. Use Windows Settings for other installations.' }
    if ($Agent -and -not ($agentState -or ($Purge -and $managedAgent))) { throw 'No managed Agent.' }
}
if ($Agent -and $agentState -and -not $managedAgent) { throw 'Missing Agent installation marker.' }
if ($Agent -and $agentState -and -not $agentState.setupManaged -and -not $adopt -and -not ($source -and -not $Preference)) {
    throw 'Run matoloop-agent adopt --agent first.'
}
if ($Agent -and $adopt -and $agentMode -eq 'checkout') { throw 'Cannot adopt a development Agent. Use the original checkout.' }
if ($Desktop -and $desktopMode -notin @('auto','github')) { throw 'Unknown Desktop source.' }
if ($source) {
    if ($Desktop -and $Preference -eq 'local') { throw 'Windows Desktop requires auto or github. Use source local --agent.' }
    if (-not $Preference) {
        if ($Desktop) { Write-Host "Desktop: $desktopMode" }
        if ($Agent) { Write-Host "Agent: $agentMode" }
        return
    }
}
if ($agentState.homeDirectory -and ($agentState.homeDirectory -eq $base -or
    $agentState.homeDirectory.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase))) {
    throw 'Move the Agent workspace outside the installation base before continuing.'
}
if (-not $owned -and (Test-Path -LiteralPath $bin) -and (Get-ChildItem -LiteralPath $bin -Force)) { throw 'Unmanaged bin directory.' }

function Test-CommandFile($File) {
    Assert-PlainPath $File
    if (-not (Test-Path -LiteralPath $File -PathType Leaf)) { return $false }
    if ($File -in $launchers) {
        $text = [IO.File]::ReadAllText($File)
        return $text -ceq $launcher -or ($File -eq $aliasCli -and -not $commands -and
            $text -ceq $launcher.Replace('matoloop-setup.ps1','matoloop.ps1'))
    }
    if ($commands) {
        $hash = if ($File -eq $controller) { $commands.controller } elseif ($File -eq $helper) { $commands.helper }
        return $hash -is [string] -and $hash -ceq (Get-FileHash -LiteralPath $File).Hash
    }
    # Older marked installs did not record hashes. Only recognize their known files.
    if ($File -eq $oldController) {
        return (Get-Content -LiteralPath $File -TotalCount 1) -ceq '# Windows x64 setup and the installed matoloop.cmd controller (Windows PowerShell 5.1).'
    }
    return $File -eq $helper -and (Select-String -LiteralPath $File -SimpleMatch '[switch] $Unified' -Quiet) -and
        (Select-String -LiteralPath $File -SimpleMatch 'function Assert-AgentTasks' -Quiet)
}

function Update-CommandPath([switch] $Remove) {
    # Preserve the registry type and unexpanded references such as %JAVA_HOME%.
    if ($Remove -and $commands.path -cne $bin) { return }
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try {
        $value = $key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $kind = if ($null -eq $value) { [Microsoft.Win32.RegistryValueKind]::ExpandString } else { $key.GetValueKind('Path') }
        if ($kind -notin @('String','ExpandString')) { throw 'Unsupported Windows user PATH type.' }
        $entries = [Collections.Generic.List[string]]::new()
        if ($value) { $entries.AddRange([string[]]($value -split ';')) }
        if ($Remove) {
            if (-not $entries.Remove($bin)) { return }
        } else {
            $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
            foreach ($entry in @($entries) + @($machine -split ';')) {
                if ([Environment]::ExpandEnvironmentVariables($entry.Trim().Trim('"')).TrimEnd('\','/') -eq $bin) { return }
            }
            # Take precedence over a legacy standalone Agent without changing its entry.
            $entries.Insert(0, $bin)
        }
        if ($entries.Count) { $key.SetValue('Path', ($entries -join ';'), $kind) }
        else { $key.DeleteValue('Path', $false) }
        if (-not $Remove) { $commands.path = $bin }
    } finally { $key.Dispose() }
    Send-PathChange
}

# Notify Explorer so new CMD and PowerShell windows see the change.
function Send-PathChange {
    try {
        if (-not ('MatoLoopEnvironment' -as [type])) {
            Add-Type @'
public static class MatoLoopEnvironment {
[System.Runtime.InteropServices.DllImport("user32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
public static extern System.IntPtr SendMessageTimeout(System.IntPtr window, uint message, System.IntPtr wparam,
    string lparam, uint flags, uint timeout, out System.UIntPtr result);
}
'@
        }
        $result = [UIntPtr]::Zero
        [void][MatoLoopEnvironment]::SendMessageTimeout([IntPtr]0xffff, 0x1a, [IntPtr]::Zero, 'Environment', 2, 1000, [ref]$result)
    } catch { Write-Warning 'Sign out and back in to refresh your PATH.' }
}

function Assert-CommandFiles {
    if ($bin.Contains(';')) { throw 'The installation path cannot contain a semicolon.' }
    Assert-PlainPath $bin
    Assert-PlainPath $marker
    $current = Read-Metadata $commandsFile
    if ($owned -ne (Test-Path -LiteralPath $marker) -or ($owned -and [IO.File]::ReadAllText($marker) -cne 'MatoLoop') -or
        ($current | ConvertTo-Json -Compress) -cne ($commands | ConvertTo-Json -Compress)) {
        throw 'Command ownership changed during setup.'
    }
    foreach ($file in $commandFiles) {
        if ((Test-Path -LiteralPath $file) -and -not (Test-CommandFile $file)) { throw "Refusing to overwrite an unrecognized command: $file" }
    }
    foreach ($name in @('matoloop-agent','matoloop')) {
        foreach ($extension in @('com','exe','bat','ps1')) {
            $candidate = Join-Path $bin "$name.$extension"
            if ($candidate -ne $oldController -and (Test-Path -LiteralPath $candidate)) { throw "A conflicting command already exists: $candidate" }
        }
    }
}

function Install-Commands {
    Assert-CommandFiles
    [void][IO.Directory]::CreateDirectory($bin)
    if (-not $owned) { [IO.File]::WriteAllText($marker, 'MatoLoop') }
    if ($PSCommandPath -ne $controller) { Copy-Item -LiteralPath $PSCommandPath -Destination $controller -Force }
    if ($Agent -and $bootstrap -ne $helper) { Copy-Item -LiteralPath $bootstrap -Destination $helper -Force }
    foreach ($file in $launchers) {
        if (-not (Test-Path -LiteralPath $file) -or [IO.File]::ReadAllText($file) -cne $launcher) {
            [IO.File]::WriteAllText($file, $launcher, [Text.Encoding]::ASCII)
        }
    }
    if (Test-CommandFile $oldController) { [IO.File]::Delete($oldController) }
    $commands = @{owner='MatoLoop'; path=$commands.path; controller=(Get-FileHash -LiteralPath $controller).Hash}
    if (Test-Path -LiteralPath $helper) { $commands.helper = (Get-FileHash -LiteralPath $helper).Hash }
    try { Update-CommandPath }
    finally { [IO.File]::WriteAllText($commandsFile, ($commands | ConvertTo-Json)) }
    if (-not $interactive) { Write-Host "CLI: $cli" }
}

$installCommands = ($setup -or $adopt) -and -not $handoff
$commands = Read-Metadata $commandsFile
if ((Test-Path -LiteralPath $commandsFile) -and $commands.owner -cne 'MatoLoop') { throw 'Unrecognized command metadata.' }
if ($installCommands) { Assert-CommandFiles }
elseif ($Agent -and $owned -and (Test-Path -LiteralPath $helper) -and -not (Test-CommandFile $helper)) {
    throw 'The installed Agent helper has changed. Check the installation first.'
}
$agentTarget = $null
if ($setup -or $adopt) {
    if (-not $InstanceUrl -and $Agent -and $Desktop -and $agentState -and $desktopState -and
        $agentState.instanceUrl -ne $desktopState.instanceUrl) { throw 'Components use different instances. Update them separately.' }
    if (-not $InstanceUrl -and $Agent) { $InstanceUrl = $agentState.instanceUrl }
    if (-not $InstanceUrl -and $Desktop) { $InstanceUrl = $desktopState.instanceUrl }
    if (-not $InstanceUrl -and $interactive) { $InstanceUrl = Read-Host 'MatoLoop instance URL (https://host)' }
    if (-not $InstanceUrl) { throw 'Specify --instance-url URL.' }
    $InstanceUrl = $InstanceUrl.TrimEnd('/')
    Assert-InstanceUrl
    if ($Yes -and $setup -and $Agent) {
        # Older installed Agent helpers may still open an elevation or password dialog.
        foreach ($name in @('MatoLoop Agent','MatoLoop Agent Maintenance')) {
            if (-not $agentState -or -not (Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue)) {
                throw 'Agent task registration requires an interactive setup. Run without --yes first.'
            }
        }
    }
    if (-not $Yes) {
        if (-not $interactive) { throw 'Unattended setup requires --yes.' }
        Write-Host "`nMatoLoop $Command`nServer:   $InstanceUrl"
        $labels = @{auto='Automatic'; github='GitHub package'; local='Local build'; checkout='Local checkout'}
        if ($Desktop) {
            $change = if ($adopt) { 'adopt existing app' } elseif ($installedVersion) { 'update existing app' } else { 'install' }
            Write-Host "Desktop:  $change ($($labels[$desktopMode]))"
        }
        if ($Agent) {
            $change = if ($adopt) { 'adopt existing Agent' } elseif ($agentState) { 'update and restart' } else { 'install' }
            Write-Host "Agent:    $change ($($labels[$agentMode]))"
        }
        Write-Host ''
        if ((Read-Host 'Proceed? [y/N]') -notin @('y','yes','j','ja')) { return }
    }
    if ($Agent -and $setup -and $selectedSource -ne 'checkout') {
        $agentTarget = Get-Target agent
        if ($Command -eq 'update' -and -not $agentSourceChanged -and $agentState.instanceUrl -ceq $InstanceUrl -and
            $agentState.packageRevision -ceq $agentTarget.revision) {
            Write-Host 'Agent is up to date.'
            $Agent = $false
        }
    }
    if ($Desktop) {
        try {
            $desktopTarget = Get-Target desktop
            if ($handoff -and $desktopTarget.revision -cne $env:MATOLOOP_DESKTOP_REVISION) { throw 'Desktop update target changed.' }
        } catch {
            if ($handoff) { [Console]::WriteLine('error:target') }
            throw
        }
        if ($Command -eq 'update' -and $desktopState.instanceUrl -ceq $InstanceUrl -and
            $desktopState.revision -ceq $desktopTarget.revision -and $desktopState.mode -eq $desktopMode) {
            Write-Host 'Desktop is up to date.'
            $Desktop = $false
        }
    }
    if (-not ($Agent -or $Desktop)) { return }
} elseif ($Command -eq 'uninstall' -and -not $Yes) {
    if ($chooseAction -and $Agent -and -not $Purge) {
        $Purge = (Read-Host 'Remove local Agent data and pairing? [y/N]') -in @('y','yes','j','ja')
    }
    $selection = if ($Desktop -and $Agent) { 'Desktop + Agent' } elseif ($Desktop) { 'Desktop' } else { 'Agent' }
    if ($Purge) { $selection += ' including Agent data and pairing' }
    if (-not $interactive -or (Read-Host "Uninstall $selection? [y/N]") -notin @('j','ja','y','yes')) { throw 'Removal cancelled.' }
}

if ($Desktop -and -not ($source -or $handoff) -and (Get-Process -Name MatoLoop -ErrorAction SilentlyContinue)) {
    throw 'Quit MatoLoop Desktop before continuing.'
}

function Get-DesktopPackage {
    $sha = $desktopTarget.revision
    $url = "https://github.com/devmato/mato-loop/releases/download/native-$sha"
    $name = "matoloop-desktop-$sha-windows-x64.exe"
    $release = Invoke-RestMethod -Uri "$url/matoloop-desktop-$sha.json" -TimeoutSec 60
    $digest = $release.sha512.$name
    if ($release.build -isnot [int] -and $release.build -isnot [long] -or $release.build -lt 1 -or $release.build -ge 655360000 -or
        $release.revision -isnot [string] -or $release.revision -cne $sha -or $release.version -isnot [string] -or
        $release.version -cne $desktopTarget.version -or $digest -isnot [string] -or
        $digest -cnotmatch '\A[A-Za-z0-9+/]{86}==\z') { throw 'Invalid Desktop release manifest.' }
    $version = [version]::new(1, [Math]::Floor($release.build / 10000), ($release.build % 10000))
    if ($adopt -and $version -ne $installedVersion) { throw 'Adoption requires the exact Desktop build published for this instance.' }
    if (-not $adopt -and $installedVersion -and ($version -lt $installedVersion -or
        ($version -eq $installedVersion -and $desktopState.revision -cne $sha))) {
        throw 'Desktop target is not newer. Refusing to downgrade or replace an unrelated build.'
    }
    if ($interactive) { Write-Host 'Downloading the Desktop package...' }
    Invoke-WebRequest -UseBasicParsing -Uri "$url/$name" -OutFile $package -TimeoutSec 900
    return @{version=$version; digest=$digest; build=$release.build}
}
function Assert-DesktopUnchanged {
    Assert-PlainPath $marker
    if (($handoff -and [IO.File]::ReadAllText($marker) -cne 'MatoLoop') -or (Get-DesktopVersion) -ne $installedVersion -or
        ((Read-Metadata $desktopFile) | ConvertTo-Json -Compress) -cne ($desktopState | ConvertTo-Json -Compress)) {
        throw 'Desktop installation changed during setup.'
    }
}
# A registration and product name alone do not authenticate the existing uninstaller.
# Compare the entire tree to the verified NSIS payload without executing either copy.
function Confirm-DesktopPayload {
    $zip = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) '7-Zip\7z.exe'
    $expected = Join-Path $work 'expected'
    if (-not (Test-Path -LiteralPath $zip -PathType Leaf)) { throw 'Desktop adoption needs trusted 7-Zip in Program Files.' }
    if (Get-Process -Name MatoLoop -ErrorAction SilentlyContinue) { throw 'Quit Desktop before adoption.' }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $admins = @('S-1-5-18','S-1-5-32-544','S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    foreach ($path in @((Split-Path -Parent $zip),$zip,(Join-Path (Split-Path -Parent $zip) '7z.dll'),$desktopRoot)) {
        Assert-PlainPath $path
        $acl = Get-Acl -LiteralPath $path
        $owners = if ($path -eq $desktopRoot) { $sid } else { $admins }
        if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $owners -or
            ($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | Where-Object {
                $_.AccessControlType -eq 'Allow' -and $_.IdentityReference.Value -notin ($admins + $owners) -and
                -not ($_.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
                ($_.FileSystemRights -band 0xD0156) # Write, delete, change ACL or take ownership.
            })) { throw "Unsafe ownership or permissions: $path" }
    }
    & $zip e -tNSIS -r -y "-o$work" $package 'Uninstall MatoLoop.exe' 'app-64.7z' | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot verify the NSIS installer.' }
    & $zip x -y "-o$expected" "$work\app-64.7z" | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot verify the Desktop payload.' }
    [IO.File]::Move((Join-Path $work 'Uninstall MatoLoop.exe'), (Join-Path $expected 'Uninstall MatoLoop.exe'))
    $entries = @(Get-ChildItem -LiteralPath $expected -Recurse -Force)
    if ($entries.Count -ne @(Get-ChildItem -LiteralPath $desktopRoot -Recurse -Force).Count) { throw 'Unexpected Desktop files.' }
    foreach ($entry in $entries) {
        $actual = $desktopRoot + $entry.FullName.Substring($expected.Length)
        Assert-PlainPath $actual
        if ($entry.PSIsContainer) {
            if (-not (Test-Path -LiteralPath $actual -PathType Container)) { throw 'Unexpected Desktop directory.' }
        } elseif ((Get-FileHash -LiteralPath $actual).Hash -ne (Get-FileHash -LiteralPath $entry.FullName).Hash) {
            throw 'Desktop files do not match the official release. Refusing adoption.'
        }
    }
    return (Get-FileHash -LiteralPath "$expected\Uninstall MatoLoop.exe").Hash
}
function Install-Desktop {
    if ($interactive) { Write-Host 'Verifying the Desktop package...' }
    $hash = [Security.Cryptography.SHA512]::Create()
    $file = [IO.File]::Open($package, 'Open', 'Read', [IO.FileShare]::Read)
    try {
        if ([Convert]::ToBase64String($hash.ComputeHash($file)) -cne $download.digest) { throw 'Desktop checksum mismatch.' }
        if ($adopt) { return Confirm-DesktopPayload }
        if ($handoff) {
            [Console]::WriteLine('ready')
            if ([Console]::ReadLine() -cne 'restart') { throw 'Desktop update cancelled.' }
            $script:updatePhase = 'target'
            $current = Get-Target desktop
            if ($current.revision -cne $desktopTarget.revision -or $current.version -cne $desktopTarget.version -or $parent.HasExited) {
                throw 'Desktop update target changed.'
            }
            $script:updatePhase = 'verify'
            Assert-DesktopUnchanged
            $file.Position = 0
            if ([Convert]::ToBase64String($hash.ComputeHash($file)) -cne $download.digest) { throw 'Desktop checksum mismatch.' }
            $script:updatePhase = $null
            [Console]::WriteLine('verified')
            if ([Console]::ReadLine() -cne 'activate') { throw 'Desktop update cancelled.' }
            if (-not $parent.WaitForExit(30000)) { throw 'Desktop did not quit.' }
            Assert-DesktopUnchanged
            Remove-Item Env:MATOLOOP_DESKTOP_*
        }
        if (Get-Process -Name MatoLoop -ErrorAction SilentlyContinue) { throw 'Quit MatoLoop Desktop before continuing.' }
        if ($interactive) { Write-Host 'Installing MatoLoop Desktop...' }
        $result = Start-Process -FilePath $package -ArgumentList "/currentuser /S /D=$desktopRoot" -Wait -PassThru
        if ($result.ExitCode -or (Get-DesktopVersion -AfterInstall) -ne $download.version) { throw 'Desktop installation failed.' }
    } finally { $file.Dispose(); $hash.Dispose() }
}

$work = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
try {
    if ($Desktop -and ($setup -or $adopt)) {
        $package = Join-Path $work 'setup.exe'
        $updatePhase = 'download'
        $download = Get-DesktopPackage
        $updatePhase = 'verify'
        if ($adopt) { $expectedHash = Install-Desktop }
    }
    if ($Agent) {
        $checkout = if ((Split-Path -Leaf $PSScriptRoot) -eq 'scripts') { Split-Path -Parent $PSScriptRoot } elseif ($selectedSource -eq 'checkout') { $PWD.ProviderPath }
        if ($checkout -and (Test-Path -LiteralPath "$checkout\apps\matoloop-agent\pyproject.toml")) {
            $bootstrap = Join-Path $checkout 'scripts\install-matoloop-agent.ps1'
        }
        elseif ($selectedSource -eq 'checkout') { throw 'Run --agent --from-source from the root of your checkout.' }
        elseif ($owned -and (Test-Path -LiteralPath $helper -PathType Leaf) -and ($commands -or -not ($setup -or $adopt))) { $bootstrap = $helper }
        elseif ($setup -or $adopt) {
            # Raw URLs also resolve fork commits. Require an official ancestor before executing a helper.
            if (-not $agentTarget) { $agentTarget = Get-Target agent }
            $sha = $agentTarget.revision
            foreach ($branch in @('develop','main')) {
                $comparison = Invoke-RestMethod -Uri "https://api.github.com/repos/devmato/mato-loop/compare/${sha}...${branch}?per_page=1" -TimeoutSec 30
                if ($comparison.merge_base_commit.sha -ceq $sha) { break }
            }
            if ($comparison.merge_base_commit.sha -cne $sha) { throw 'Bootstrap revision is not in official develop or main history.' }
            $bootstrap = Join-Path $work 'install-matoloop-agent.ps1'
            Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/devmato/mato-loop/$sha/scripts/install-matoloop-agent.ps1" -OutFile $bootstrap -TimeoutSec 60
        } else { throw 'Use the installed matoloop-agent command or a checkout for offline removal.' }
        if (-not (Select-String -LiteralPath $bootstrap -SimpleMatch '[switch] $Unified' -Quiet)) {
            throw 'This revision predates unified setup. Run scripts\install.ps1 from a current checkout.'
        }
    }
    if ($Agent -and ($source -or $adopt)) {
        $options = if ($source) { @{Preference=$Preference} } else { @{InstanceUrl=$InstanceUrl} }
        & $bootstrap $Command @options
        if (-not $?) { throw 'Agent metadata update failed.' }
    }
    if ($Agent -and -not ($source -or $adopt)) {
        if ($interactive -and $setup) { Write-Host 'Preparing the Agent...' }
        $options = @($Command,'-Unified')
        if ($setup) {
            $options += @('-InstanceUrl', $InstanceUrl)
            if ($selectedSource -eq 'checkout') { $options += @('-Source', $checkout) } else { $options += @('-Revision', $agentTarget.revision) }
            if ($selectedSource -eq 'local') { $options += '-BuildLocal' }
            if ($selectedSource -eq 'github') { $options += '-FromGitHub' }
            if ($selectedSource -eq 'auto') { $options += @('-Preference','auto') }
        } elseif ($Purge) { $options += '-Purge' }
        if ($Yes -or -not $setup) { $options += '-Yes' }
        & "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File $bootstrap @options
        if ($LASTEXITCODE) { throw 'Agent command failed.' }
    }
    # Publish the CLI after the first successful component, even if the second fails.
    if ($installCommands -and $Agent) { Install-Commands }
    if ($Desktop) {
        Assert-DesktopUnchanged
        if ($source) {
            $desktopState.mode = $Preference
            Save-Desktop $desktopState
        } elseif ($setup -or $adopt) {
            if ($setup) { Install-Desktop }
            $digest = (Get-FileHash -LiteralPath $uninstaller).Hash
            if ($adopt -and $digest -ne $expectedHash) { throw 'Desktop uninstaller changed during adoption.' }
            Save-Desktop @{component='desktop';layout=$layout;instanceUrl=$InstanceUrl;version=$desktopTarget.version;
                revision=$desktopTarget.revision;build=$download.build;mode=$desktopMode;uninstallerHash=$digest}
            if ($interactive) { Write-SetupLine 'MatoLoop Desktop is ready.' Green }
            elseif (-not $handoff) { Write-Host "Desktop: $app" }
            elseif (-not (Get-Process -Name MatoLoop -ErrorAction SilentlyContinue)) { Start-Process -FilePath $app }
        } else {
            if (Get-Process -Name MatoLoop -ErrorAction SilentlyContinue) { throw 'Quit MatoLoop Desktop before continuing.' }
            $result = Start-Process -FilePath $uninstaller -ArgumentList '/currentuser /S' -Wait -PassThru
            if ($result.ExitCode -or (Test-Path -LiteralPath $app)) { throw 'Desktop removal failed.' }
            [IO.File]::Delete($desktopFile)
            Write-Host 'Desktop removed. Profile preserved.'
        }
    }
    if ($Command -eq 'uninstall' -and $owned -and -not (Test-Path -LiteralPath $agentFile) -and -not (Test-Path -LiteralPath $desktopFile)) {
        Update-CommandPath -Remove
        foreach ($file in $commandFiles) {
            if (Test-CommandFile $file) { [IO.File]::Delete($file) }
        }
        [IO.File]::Delete($commandsFile)
        [IO.File]::Delete($marker)
        foreach ($dir in @($bin,$base)) { if (-not (Get-ChildItem -LiteralPath $dir -Force)) { [IO.Directory]::Delete($dir) } }
    } elseif ($installCommands) {
        if (-not $Agent) { Install-Commands }
        if ($interactive) { Write-Host 'Open a new terminal if needed.' }
        Write-Host "Run 'matoloop-agent' to manage this installation."
    }
} catch {
    if ($handoff -and $updatePhase) { [Console]::WriteLine("error:$updatePhase") }
    throw
} finally { Remove-Item -LiteralPath $work -Recurse -Force }
