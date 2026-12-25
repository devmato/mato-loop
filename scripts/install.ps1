# Windows x64 setup and the installed matoloop.cmd controller (Windows PowerShell 5.1).
[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('install','update','status','uninstall','source','adopt')][string] $Command = 'install',
    [Parameter(Position=1)][ValidateSet('auto','github','local')][string] $Preference,
    [Alias('-desktop')][switch] $Desktop,
    [Alias('-agent')][switch] $Agent,
    [Alias('-all')][switch] $All,
    [Alias('-from-github','from-github')][switch] $FromGitHub,
    [Alias('-build-local','build-local')][switch] $BuildLocal,
    [Alias('-from-source','from-source')][switch] $FromSource,
    [Alias('-instance-url','instance-url')][string] $InstanceUrl,
    [Alias('-purge')][switch] $Purge,
    [Alias('-yes')][switch] $Yes,
    [Alias('-help','h')][switch] $Help
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($Help) {
    Write-Host 'matoloop install|adopt|update|status|uninstall [--desktop|--agent|--all] [--yes]'
    Write-Host 'matoloop source [auto|github|local] [--desktop|--agent|--all] (local: Agent only)'
    Write-Host 'install/update: [--instance-url URL] [--from-github|--build-local|--from-source] (build/source: Agent only)'
    Write-Host 'uninstall: [--purge] removes Agent data and pairing, never the workspace or Desktop profile.'
    return
}
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -or -not $env:LOCALAPPDATA) { throw 'Use x64 PowerShell on x64 Windows.' }
$ssh = $env:SSH_CONNECTION -or $env:SSH_TTY
$interactive = -not $Yes -and ([Environment]::UserInteractive -or $ssh) -and -not [Console]::IsInputRedirected
$chooseAction = $interactive -and -not $PSBoundParameters.ContainsKey('Command') -and -not ($Desktop -or $Agent -or $All)
if (-not ($Desktop -or $Agent -or $All) -and $Command -notin @('status','source')) {
    if ($Yes) { throw 'Specify --agent, --desktop or --all with --yes.' }
    if ($ssh -or [Diagnostics.Process]::GetCurrentProcess().SessionId -eq 0 -or
        (Get-ItemPropertyValue 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' InstallationType -ErrorAction SilentlyContinue) -in @('Server Core','Nano Server')) {
        $Agent = $true
        Write-Host 'Headless session: Agent only.'
    }
}

function Assert-PlainPath([string] $Path) {
    if ((Test-Path -LiteralPath $Path) -and ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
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
function Get-Target($Url = $InstanceUrl, [int] $Timeout = 30) {
    Assert-InstanceUrl $Url
    $value = Invoke-RestMethod -Uri "$Url/api/execution-agents/installation-target" -MaximumRedirection 0 -TimeoutSec $Timeout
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

function Show-Component($Name, $Actions, $State, $Revision, $Current) {
    $color = $null
    $label = ''
    if ($Revision -cmatch '^[a-f0-9]{40}$') { $label = 'Build ' + $Revision.Substring(0,8) }
    if ($State.version -cmatch '^\d{4}-\d{2}-\d{2}-[a-f0-9]{8}$') { $label = $State.version }
    $status = if ($Current) { $label = $preview.version; $color = 'Green'; 'Up to date' }
        elseif ($Actions -contains 'install') { 'Not installed' }
        elseif ($Actions -contains 'adopt') { 'Not managed' }
        elseif ($Actions -notcontains 'update') { 'Local checkout' }
        elseif ($label -and $State.instanceUrl -ne $previewUrl) { 'Different server' }
        elseif ($label -and $preview) { $color = 'Yellow'; 'Differs from server' }
        else { 'Installed' }
    Write-SetupLine ('  {0,-9} {1,-20} {2}' -f $Name,$label,$status) $color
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
    if (-not ($AfterInstall -or $adopt -or ($owned -and $desktopState))) { throw 'Run matoloop adopt --desktop first.' }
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
$cli = Join-Path $bin 'matoloop.cmd'
$controller = Join-Path $bin 'matoloop.ps1'
$helper = Join-Path $bin 'install-matoloop-agent.ps1'
$marker = Join-Path $bin '.managed-by-matoloop'
$desktopFile = Join-Path $base 'desktop-install.json'
$agentRoot = Join-Path $base 'agent'
$legacy = Join-Path $env:LOCALAPPDATA 'matoloop-agent'
for ($dir = [IO.DirectoryInfo]$base; $dir; $dir = $dir.Parent) { Assert-PlainPath $dir.FullName }
foreach ($path in @($bin,$cli,$controller,$helper,$marker,$agentRoot,$legacy)) { Assert-PlainPath $path }
if (Test-Path -LiteralPath $legacy) {
    if (Test-Path -LiteralPath $agentRoot) { throw 'Both Windows Agent directories exist. Resolve the conflict first.' }
    $agentRoot = $legacy
}
$agentFile = Join-Path $agentRoot 'install.json'
$agentMarker = Join-Path $agentRoot '.managed-by-matoloop-agent'
Assert-PlainPath $agentMarker
$managedAgent = Test-Path -LiteralPath $agentMarker -PathType Leaf
$agentState = Read-Metadata $agentFile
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
$preview = $null
if ($chooseAction) {
    Write-Host "`nMatoLoop Setup`n----------------------------------------`nPlatform: Windows (x64)"
    $previewUrl = if ($InstanceUrl) { $InstanceUrl.TrimEnd('/') } elseif ($agentState) { $agentState.instanceUrl }
        elseif (-not $Agent) { $desktopState.instanceUrl }
    if ($previewUrl) {
        Assert-InstanceUrl $previewUrl
        Write-Host "Server:   $previewUrl"
        if ($found.Count -or $agentState) {
            Write-Host 'Checking for updates...'
            try {
                $preview = Get-Target $previewUrl -Timeout 4
                Write-Host "Version:  $($preview.version)"
            } catch { Write-SetupLine 'Could not check the server version.' Yellow }
        }
    }
    $desktopCurrent = $preview -and $desktopActions -contains 'update' -and $desktopState.instanceUrl -eq $previewUrl -and
        $desktopState.revision -ceq $preview.revision
    $agentCurrent = $preview -and $agentActions -contains 'update' -and $agentState.instanceUrl -eq $previewUrl -and
        ($agentState.packageRevision -ceq $preview.revision -or (-not $agentState.packageRevision -and $agentState.version -ceq $preview.version))
    if ($desktopCurrent) { $desktopActions = 'uninstall' }
    if ($agentCurrent) { $agentActions = 'uninstall' }
    Write-Host ''
    if (-not $Agent) { Show-Component Desktop $desktopActions $desktopState $desktopState.revision $desktopCurrent }
    Show-Component Agent $agentActions $agentState $agentState.packageRevision $agentCurrent
    $actions = @($desktopActions) + @($agentActions)
    $menu = [ordered]@{}
    if ($actions -contains 'adopt') { $menu.adopt = 'Adopt an existing installation' }
    if ($actions -contains 'update') { $menu.update = 'Update' }
    if ($actions -contains 'install') { $menu.install = 'Install' }
    $menu.status = 'Installation details'
    if ($actions -contains 'uninstall') { $menu.uninstall = 'Uninstall' }
    $Command = Read-Choice 'What would you like to do?' $menu
    if ($Command -in @('status','uninstall')) { $InstanceUrl = $null }
}
$setup = $Command -in @('install','update')
$adopt = $Command -eq 'adopt'
$source = $Command -eq 'source'
if ($Preference) { $Preference = $Preference.ToLowerInvariant() }
if (($Desktop -and $Agent) -or ($All -and ($Desktop -or $Agent)) -or
    ($FromGitHub -and ($BuildLocal -or $FromSource)) -or ($BuildLocal -and $FromSource) -or
    (-not $setup -and ($FromGitHub -or $BuildLocal -or $FromSource)) -or ($InstanceUrl -and -not ($setup -or $adopt)) -or
    ($Preference -and -not $source) -or ($Purge -and $Command -ne 'uninstall')) {
    throw 'Invalid options. See matoloop --help.'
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
    if (-not $Yes -or $InstanceUrl -or $FromGitHub -or -not [Console]::IsInputRedirected -or -not [Console]::IsOutputRedirected -or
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
        if ($Desktop -and $Agent) {
            $choice = Read-Choice 'Choose components:' ([ordered]@{all='Desktop + Agent'; desktop='Desktop'; agent='Agent (Headless)'})
            $All = $choice -eq 'all'
            $Desktop = $choice -eq 'desktop'
            $Agent = $choice -eq 'agent'
        }
        if ($setup -and -not ($FromGitHub -or $BuildLocal -or $FromSource)) {
            $sources = [ordered]@{auto='Automatic (keep previous choice, otherwise GitHub)'; github='GitHub package'}
            if ($Agent) { $sources.local = 'Local build'; $sources.checkout = 'Local checkout' }
            $choice = Read-Choice 'Choose a source:' $sources
            $FromGitHub = $choice -eq 'github'
            $BuildLocal = $choice -eq 'local'
            $FromSource = $choice -eq 'checkout'
        }
    } elseif ($Command -eq 'uninstall') { throw 'Choose --agent, --desktop or --all for removal.' }
    else { $All = $true }
}
if ($All) { $Agent = $Desktop = $true }
if ($Desktop -and ($BuildLocal -or $FromSource)) { throw 'Windows Desktop requires a GitHub package. Use --agent for local builds.' }
if ($Purge -and -not $Agent) { throw '--purge applies only to Agent data.' }
$desktopMode = if ($FromGitHub) { 'github' } elseif ($desktopState.mode) { $desktopState.mode } else { 'auto' }
if ($FromSource) { $agentMode = 'checkout' } elseif ($FromGitHub) { $agentMode = 'github' } elseif ($BuildLocal) { $agentMode = 'local' }
if ($Command -eq 'status') {
    if ($Desktop) {
        try {
            $status = if ($desktopState -and (Get-DesktopVersion)) { "$($desktopState.version) source=$desktopMode" }
                elseif ($found.Count) { 'Not managed. Verify with matoloop adopt --desktop' } else { 'not installed' }
        }
        catch { $status = $_.Exception.Message }
        Write-Host "Desktop: $status ($desktopRoot)"
    }
    if ($Agent) {
        $status = if (-not ($managedAgent -and $agentState)) { 'not installed' }
            elseif ($agentState.packageRevision) { 'package' } else { 'source snapshot' }
        $version = if ($agentState.packageRevision) { $agentState.packageRevision } elseif ($agentState.version) { $agentState.version } else { 'unknown' }
        Write-Host "Agent: $status $version ($agentRoot)"
        if ($agentState) {
            Write-Host "Source: $agentMode; Workspace: $($agentState.homeDirectory)"
            if (-not $agentState.setupManaged -and $agentMode -ne 'checkout') { Write-Host 'Not adopted: matoloop adopt --agent' }
        }
    }
    return
}
if ($Desktop -and $Command -eq 'install' -and $found.Count -and $found[0] -ne $layout) { throw 'Run matoloop adopt --desktop first.' }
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
    throw 'Run matoloop adopt --agent first.'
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
if ($Desktop -and -not ($source -or $handoff) -and (Get-Process -Name MatoLoop -ErrorAction SilentlyContinue)) {
    throw 'Quit MatoLoop Desktop before continuing.'
}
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
        if ($preview -and $previewUrl -eq $InstanceUrl -and -not $FromSource -and -not $adopt) {
            Write-Host "Version:  $($preview.version)"
        }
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
    if (-not $FromSource -and ($setup -or $Desktop)) {
        try {
            $target = Get-Target
            if ($handoff -and $target.revision -cne $env:MATOLOOP_DESKTOP_REVISION) { throw 'Desktop update target changed.' }
        } catch {
            if ($handoff) { [Console]::WriteLine('error:target') }
            throw
        }
    }
} elseif ($Command -eq 'uninstall' -and -not $Yes) {
    $selection = if ($Desktop -and $Agent) { 'Desktop + Agent' } elseif ($Desktop) { 'Desktop' } else { 'Agent' }
    if ($Purge) { $selection += ' including Agent data and pairing' }
    if (-not $interactive -or (Read-Host "Uninstall $selection? [y/N]") -notin @('j','ja','y','yes')) { throw 'Removal cancelled.' }
}

function Get-DesktopPackage {
    $sha = $target.revision
    $url = "https://github.com/devmato/mato-loop/releases/download/native-$sha"
    $name = "matoloop-desktop-$sha-windows-x64.exe"
    $release = Invoke-RestMethod -Uri "$url/matoloop-desktop-$sha.json" -TimeoutSec 60
    $digest = $release.sha512.$name
    if ($release.build -isnot [int] -and $release.build -isnot [long] -or $release.build -lt 1 -or $release.build -ge 655360000 -or
        $release.revision -isnot [string] -or $release.revision -cne $sha -or $release.version -isnot [string] -or
        $release.version -cne $target.version -or $digest -isnot [string] -or
        $digest -cnotmatch '\A[A-Za-z0-9+/]{86}==\z') { throw 'Invalid Desktop release manifest.' }
    $version = [version]::new(1, [Math]::Floor($release.build / 10000), ($release.build % 10000))
    if ($adopt -and $version -ne $installedVersion) { throw 'Adoption requires the exact Desktop build published for this instance.' }
    if (-not $adopt -and $installedVersion -and $version -le $installedVersion) {
        if ($version -eq $installedVersion -and $desktopState.revision -ceq $sha) { return }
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
            $current = Get-Target
            if ($current.revision -cne $target.revision -or $current.version -cne $target.version -or $parent.HasExited) {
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
        if (-not $download) { Write-Host 'Desktop already current.'; $Desktop = $false }
        if ($adopt) { $expectedHash = Install-Desktop }
    }
    if ($Agent) {
        $checkout = if ((Split-Path -Leaf $PSScriptRoot) -eq 'scripts') { Split-Path -Parent $PSScriptRoot } elseif ($FromSource) { $PWD.ProviderPath }
        if ($checkout -and (Test-Path -LiteralPath "$checkout\apps\matoloop-agent\pyproject.toml")) {
            $bootstrap = Join-Path $checkout 'scripts\install-matoloop-agent.ps1'
        }
        elseif ($FromSource) { throw 'Run --agent --from-source from the root of your checkout.' }
        elseif ($owned -and (Test-Path -LiteralPath $helper -PathType Leaf)) { $bootstrap = $helper }
        elseif ($setup -or $adopt) {
            # Raw URLs also resolve fork commits. Require an official ancestor before executing a helper.
            if (-not $target) { $target = Get-Target }
            $sha = $target.revision
            foreach ($branch in @('develop','main')) {
                $comparison = Invoke-RestMethod -Uri "https://api.github.com/repos/devmato/mato-loop/compare/${sha}...${branch}?per_page=1" -TimeoutSec 30
                if ($comparison.merge_base_commit.sha -ceq $sha) { break }
            }
            if ($comparison.merge_base_commit.sha -cne $sha) { throw 'Bootstrap revision is not in official develop or main history.' }
            $bootstrap = Join-Path $work 'install-matoloop-agent.ps1'
            Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/devmato/mato-loop/$sha/scripts/install-matoloop-agent.ps1" -OutFile $bootstrap -TimeoutSec 60
        } else { throw 'Use the installed matoloop.cmd or a checkout for offline removal.' }
        if (-not (Select-String -LiteralPath $bootstrap -SimpleMatch '[switch] $Unified' -Quiet)) {
            throw 'This revision predates unified setup. Run scripts\install.ps1 from a current checkout.'
        }
    }
    if ($Agent -and ($source -or $adopt)) {
        $options = if ($source) { @{Preference=$Preference} } else { @{InstanceUrl=$InstanceUrl} }
        & $bootstrap $Command @options
        if (-not $?) { throw 'Agent metadata update failed.' }
    }
    if (($setup -or $adopt) -and -not $handoff) {
        [void][IO.Directory]::CreateDirectory($bin)
        if (-not $owned) { [IO.File]::WriteAllText($marker, 'MatoLoop') }
        if ($PSCommandPath -ne $controller) { Copy-Item -LiteralPath $PSCommandPath -Destination $controller -Force }
        if ($Agent -and $bootstrap -ne $helper) { Copy-Item -LiteralPath $bootstrap -Destination $helper -Force }
        $line = '@"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0matoloop.ps1" %*'
        if (-not (Test-Path -LiteralPath $cli)) { [IO.File]::WriteAllText($cli, $line + "`r`n", [Text.Encoding]::ASCII) }
        if (-not $interactive) { Write-Host "CLI: $cli" }
    }
    if ($Agent -and -not ($source -or $adopt)) {
        if ($interactive -and $setup) { Write-Host 'Preparing the Agent...' }
        $options = @($Command,'-Unified')
        if ($setup) {
            $options += @('-InstanceUrl', $InstanceUrl)
            if ($FromSource) { $options += @('-Source', $checkout) } else { $options += @('-Revision', $target.revision) }
            if ($BuildLocal) { $options += '-BuildLocal' }
            if ($FromGitHub) { $options += '-FromGitHub' }
        } elseif ($Purge) { $options += '-Purge' }
        if ($Yes -or -not $setup) { $options += '-Yes' }
        & "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File $bootstrap @options
        if ($LASTEXITCODE) { throw 'Agent command failed.' }
    }
    if ($Desktop) {
        Assert-DesktopUnchanged
        if ($source) {
            $desktopState.mode = $Preference
            Save-Desktop $desktopState
        } elseif ($setup -or $adopt) {
            if ($setup) { Install-Desktop }
            $digest = (Get-FileHash -LiteralPath $uninstaller).Hash
            if ($adopt -and $digest -ne $expectedHash) { throw 'Desktop uninstaller changed during adoption.' }
            Save-Desktop @{component='desktop';layout=$layout;instanceUrl=$InstanceUrl;version=$target.version;
                revision=$target.revision;build=$download.build;mode=$desktopMode;uninstallerHash=$digest}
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
        foreach ($file in @($helper,$controller,$cli,$marker)) { [IO.File]::Delete($file) }
        foreach ($dir in @($bin,$base)) { if (-not (Get-ChildItem -LiteralPath $dir -Force)) { [IO.Directory]::Delete($dir) } }
    }
} catch {
    if ($handoff -and $updatePhase) { [Console]::WriteLine("error:$updatePhase") }
    throw
} finally { Remove-Item -LiteralPath $work -Recurse -Force }
