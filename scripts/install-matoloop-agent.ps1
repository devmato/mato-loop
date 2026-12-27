param(
    [ValidateSet('install', 'update', 'status', 'uninstall', 'pair', 'run', 'maintenance-run', 'adopt', 'source')]
    [string] $Command = 'install',
    [string] $InstanceUrl,
    [Alias('Home')]
    [string] $HomeDirectory,
    [ValidateNotNullOrEmpty()]
    [string] $Revision,
    [ValidateNotNullOrEmpty()]
    [string] $Source,
    [switch] $FromSource,
    [switch] $FromGitHub,
    [switch] $BuildLocal,
    [ValidateNotNullOrEmpty()]
    [string] $FromPackage,
    [switch] $VerifyOnly,
    [Alias('-build')]
    [switch] $Build,
    [Alias('-output-dir')]
    [string] $OutputDir,
    [switch] $Purge,
    [switch] $Yes,
    [switch] $Desktop,
    [switch] $Unified,
    [ValidateSet('auto','github','local')][string] $Preference
)

$ErrorActionPreference = 'Stop'
function Fail([string] $Message) { throw "MatoLoop Agent: $Message" }
trap {
    if ($_.Exception.Message.StartsWith('MatoLoop Agent: ')) {
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
    break
}

if ($Source) { $FromSource = $true }
if ((($BuildLocal -or $FromGitHub) -and ($Build -or $FromSource -or $FromPackage -or $Desktop -or
        $Command -notin @('install', 'update') -or ($BuildLocal -and $FromGitHub))) -or
    ($Desktop -and ($Build -or $FromSource -or $FromPackage -or $VerifyOnly)) -or
    ($FromSource -and ($FromPackage -or $Revision)) -or ($VerifyOnly -and -not $FromPackage) -or
    ($OutputDir -and -not $Build) -or ($Build -and ($FromSource -or $FromPackage -or $Revision)) -or
    (($Build -or $VerifyOnly) -and $Command -ne 'install') -or
    (($FromSource -or $FromPackage) -and $Command -notin @('install', 'update'))) {
    Fail 'Invalid combination of installation options.'
}
if ($Build) {
    $builder = Join-Path $PSScriptRoot 'build-agent.py'
    if (-not (Test-Path -LiteralPath $builder -PathType Leaf)) { Fail 'Build requires a source checkout.' }
    $options = @()
    if ($OutputDir) { $options = @('--output-dir', $OutputDir) }
    & uv run --no-project --python 3.13 $builder @options
    if ($LASTEXITCODE) { Fail 'Native Agent build failed.' }
    return
}

$desktopNonInteractive = $Desktop -and $env:MATOLOOP_DESKTOP_NONINTERACTIVE -eq '1'
if ($Desktop) {
    $Command = $env:MATOLOOP_DESKTOP_ACTION
    $InstanceUrl = $env:MATOLOOP_DESKTOP_ORIGIN
    if ($Command -eq 'install') { $Revision = $env:MATOLOOP_DESKTOP_REVISION }
    if ($Command -notin @('install', 'pair') -or -not $InstanceUrl -or
        ($Command -eq 'install' -and $Revision -cnotmatch '\A[0-9a-f]{40}\z') -or
        (-not $desktopNonInteractive -and [Console]::IsInputRedirected) -or
        ($desktopNonInteractive -and $Command -eq 'pair' -and -not [Console]::IsInputRedirected)) {
        Fail 'Invalid desktop setup request.'
    }
    $env:MATOLOOP_AGENT_PAIRING_TOKEN = $null
    $env:MATOLOOP_AGENT_ID = $null
    $env:MATOLOOP_AGENT_BACKEND_URL = $null
    $env:MATOLOOP_AGENT_SOURCE_URL = $null
}
if ($Command -in @('install', 'update') -and -not $FromSource) {
    $architecture = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    $platform = switch ($architecture) {
        'AMD64' { 'windows-x64' }
        'ARM64' {
            if (-not $FromPackage) { Fail 'Official Windows Agent packages are available for x64 only.' }
            'windows-arm64'
        }
        default { Fail 'The native Agent requires x64 or ARM64 Windows.' }
    }
    if ($Revision -and $Revision -cnotmatch '\A[0-9a-f]{40}\z') { Fail 'Invalid Agent revision.' }
    if ($FromPackage) {
        $FromPackage = (Resolve-Path -LiteralPath $FromPackage).ProviderPath
        $name = [IO.Path]::GetFileName($FromPackage)
        if ($name -cnotmatch ('\Amatoloop-agent-([0-9a-f]{40})-' + $platform + '\.zip\z')) {
            Fail 'Invalid Agent package name or architecture.'
        }
        if ($Revision -and $Revision -cne $Matches[1]) { Fail 'Agent package revision mismatch.' }
        $Revision = $Matches[1]
    }
}

function Expand-AgentPackage([string] $Archive, [string] $Destination, [string] $ExpectedRevision) {
    $name = [IO.Path]::GetFileName($Archive)
    $checksum = [IO.File]::ReadAllText("$Archive.sha256")
    if ($checksum -cnotmatch ('\A([0-9a-fA-F]{64}) [ *]' + [regex]::Escape($name) + '(?:\r?\n)?\z')) {
        Fail 'Invalid Agent package checksum file.'
    }
    $expectedHash = $Matches[1]
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    Add-Type -AssemblyName System.IO.Compression
    $stream = [IO.File]::OpenRead($Archive)
    try {
        if ((Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash -ne $expectedHash) {
            Fail 'Agent package checksum mismatch.'
        }
        $zip = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read)
        try {
            # Only create ordinary files under a fresh directory, never paths, streams or links outside it.
            New-Item -ItemType Directory -Path $Destination | Out-Null
            foreach ($entry in $zip.Entries) {
                $relative = $entry.FullName.Replace('\', '/')
                if ($relative -match '(^/|//|:|[. ](/|$)|(^|/)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])([./]|$))' -or
                    (($entry.ExternalAttributes -shr 16) -band 0xf000) -eq 0xa000) {
                    Fail 'Unsafe path in Agent package.'
                }
                if ($relative.EndsWith('/')) { continue }
                $path = [IO.Path]::GetFullPath([IO.Path]::Combine($Destination, $relative))
                if (-not $path.StartsWith($Destination + '\', [StringComparison]::OrdinalIgnoreCase)) {
                    Fail 'Unsafe path in Agent package.'
                }
                [void] [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $path, $false)
            }
        } finally { $zip.Dispose() }
    } finally { $stream.Dispose() }
    $stamp = [IO.File]::ReadAllText((Join-Path $Destination 'revision.txt'))
    if ($stamp -cnotmatch ('\A' + $ExpectedRevision + '(?:\r?\n)?\z')) { Fail 'Agent package revision mismatch.' }
    foreach ($file in @('bin\matoloop-agent.exe', 'scripts\install-matoloop-agent.ps1',
        'scripts\matoloop-agent.cmd', 'scripts\matoloop-agent-cli.ps1')) {
        if (-not (Test-Path -LiteralPath (Join-Path $Destination $file) -PathType Leaf)) { Fail 'Incomplete Agent package.' }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $Destination 'bin\_internal') -PathType Container)) {
        Fail 'Missing Agent runtime dependencies.'
    }
}

function Test-AgentRuntime([string] $Executable) {
    & $Executable --help | Out-Null
    if ($LASTEXITCODE) { Fail 'The new Agent executable failed its startup check.' }
}

if ($VerifyOnly) {
    $temporary = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    $release = Join-Path $temporary 'venvs\smoke'
    $commands = Join-Path $temporary 'bin'
    try {
        # Exercise the actual command launcher and its install.json lookup in a disposable tree.
        New-Item -ItemType Directory -Path $commands, (Split-Path -Parent $release) -Force | Out-Null
        Expand-AgentPackage $FromPackage $release $Revision
        Copy-Item -LiteralPath (Join-Path $release 'scripts\matoloop-agent.cmd') -Destination $commands
        Copy-Item -LiteralPath (Join-Path $release 'scripts\matoloop-agent-cli.ps1') -Destination (Join-Path $commands 'cli.ps1')
        @{activeVenv=$release; packageRevision=$Revision} | ConvertTo-Json |
            Set-Content -LiteralPath (Join-Path $temporary 'install.json') -Encoding UTF8
        Test-AgentRuntime (Join-Path $commands 'matoloop-agent.cmd')
    } finally { Remove-Item -LiteralPath $temporary -Recurse -Force -ErrorAction SilentlyContinue }
    return
}

$legacy = Join-Path $env:LOCALAPPDATA 'matoloop-agent'
$root = Join-Path $env:LOCALAPPDATA 'MatoLoop\agent'
if ($PSCommandPath -and (Split-Path -Leaf $PSCommandPath) -eq 'installer.ps1') {
    $root = $PSScriptRoot
} elseif (Test-Path -LiteralPath $legacy) {
    if (Test-Path -LiteralPath $root) { Fail 'Both Windows Agent directories exist. Resolve the conflict first.' }
    $root = $legacy
}
$data = Join-Path $root 'data'
$stateFile = Join-Path $root 'install.json'
$taskName = 'MatoLoop Agent'
$maintenanceTask = 'MatoLoop Agent Maintenance'
$marker = Join-Path $root '.managed-by-matoloop-agent'
$commandDirectory = Join-Path $root 'bin'

# Managed state and executable paths must never traverse directory junctions.
function Assert-PlainPath([string] $Path) {
    try { $attributes = [IO.File]::GetAttributes($Path) }
    catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { return }
    if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
        Fail "The installation path contains a reparse point: $Path"
    }
}
function Assert-PlainParents([IO.DirectoryInfo] $Directory) {
    if ($Directory.Parent) { Assert-PlainParents $Directory.Parent }
    Assert-PlainPath $Directory.FullName
}
Assert-PlainParents $root
foreach ($path in @($data, $stateFile, "$stateFile.new", $marker, $commandDirectory, "$root\venvs", "$root\installer.ps1",
        "$root\sources", "$root\tools", "$root\cache", "$data\config.json", "$data\agent-state")) { Assert-PlainPath $path }
function State($Path = $stateFile) {
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    }
}
function Assert-ExternalWorkspace([string] $Path) {
    if (-not $Path) { return }
    $workspace = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    if ($workspace -eq $root -or $workspace.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Fail "Workspace overlaps the Agent: $workspace"
    }
}
function Save-State($Value) {
    $temporary = "$stateFile.new"
    [IO.File]::WriteAllText($temporary, ($Value | ConvertTo-Json -Depth 5), [Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $temporary -Destination $stateFile -Force
}
function Task($Name = $taskName) { Get-ScheduledTask -TaskPath '\' -TaskName $Name -ErrorAction SilentlyContinue }
function Assert-AgentTasks {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    foreach ($name in @($taskName, $maintenanceTask)) {
        $job = Task $name
        if (-not $job) { continue }
        $owner = $job.Principal.UserId
        if ($owner -notmatch '^S-1-') {
            $owner = [Security.Principal.NTAccount]::new($owner).Translate([Security.Principal.SecurityIdentifier]).Value
        }
        $action = if ($name -eq $taskName) { 'run' } else { 'maintenance-run' }
        $expected = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + (Join-Path $root 'installer.ps1') + '" ' + $action
        if (-not (State) -or $owner -ne $sid -or $job.Actions.Count -ne 1 -or $job.Actions[0].Arguments -ne $expected -or
            $job.Actions[0].Execute -ne (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe')) {
            Fail "The scheduled task '$name' does not belong to this installation."
        }
    }
}
function Assert-UvPythonJunction([string] $Path) {
    # Match DirectoryInfo.FullName even when LOCALAPPDATA uses an 8.3 path.
    $python = [IO.Path]::GetFullPath((Join-Path $root 'tools\python'))
    if (-not $Path.Equals("$python\cpython-3.13-windows-x86_64-none", [StringComparison]::Ordinal)) {
        Fail "Refusing to remove a linked directory: $Path"
    }
    Assert-PlainParents $python
    $link = Get-Item -LiteralPath $Path -Force
    # Compare the direct target, not a resolved path through another junction.
    if ($link.LinkType -cne 'Junction') { Fail "Refusing to remove a reparse point: $Path" }
    $targets = @($link.Target)
    $pattern = '\A' + [regex]::Escape("$python\") + 'cpython-3\.13\.(?:0|[1-9][0-9]*)-windows-x86_64-none\z'
    if ($targets.Count -ne 1 -or $targets[0] -cnotmatch $pattern) {
        Fail "Refusing to remove a linked directory: $Path"
    }
    $destination = [IO.DirectoryInfo]::new($targets[0])
    if (-not $destination.Exists -or ($destination.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Fail "Invalid Python junction target for ${Path}: $($destination.FullName)"
    }
}
function Assert-NoJunctions([IO.DirectoryInfo] $Directory) {
    Assert-PlainPath $Directory.FullName
    foreach ($child in $Directory.EnumerateFileSystemInfos()) {
        if ($child.Name -eq '.git') { Fail "Refusing to modify a checkout: $($Directory.FullName)" }
        if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            if ($Command -ne 'uninstall' -or $child -isnot [IO.DirectoryInfo]) {
                Fail "Refusing to remove a reparse point: $($child.FullName)"
            }
            Assert-UvPythonJunction $child.FullName
            $child.FullName
        } elseif ($child -is [IO.DirectoryInfo]) { Assert-NoJunctions $child }
    }
}
function Runtime($Value) {
    if (-not $Value) { Fail 'The agent is not installed.' }
    if ($Value.packageRevision) { return Join-Path $Value.activeVenv 'bin\matoloop-agent.exe' }
    return Join-Path $Value.activeVenv 'Scripts\matoloop-agent.exe'
}
function Stop-Agent {
    $job = Task
    if ($job -and $job.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction Stop
        for ($attempt = 0; $attempt -lt 20; $attempt++) {
            if ((Task).State -ne 'Running') { return }
            Start-Sleep -Milliseconds 500
        }
        Fail 'The startup task did not stop; no files were removed.'
    }
}

function Remove-LegacyCommandPath {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    if (-not $key) { return }
    try {
        $value = $key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        if ($null -eq $value) { return }
        $entries = @($value -split ';' | Where-Object { $_.TrimEnd('\') -ine $commandDirectory })
        if (($entries -join ';') -ceq $value) { return }
        if ($entries.Count) { $key.SetValue('Path', ($entries -join ';'), $key.GetValueKind('Path')) }
        else { $key.DeleteValue('Path', $false) }
    } finally { $key.Dispose() }
    if (-not ('MatoLoopEnvironment' -as [type])) {
        Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class MatoLoopEnvironment {
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern IntPtr SendMessageTimeout(IntPtr window, uint message, IntPtr wparam,
        string lparam, uint flags, uint timeout, out UIntPtr result);
}
'@
    }
    $result = [UIntPtr]::Zero
    [void] [MatoLoopEnvironment]::SendMessageTimeout([IntPtr] 0xffff, 0x1a, [IntPtr]::Zero, 'Environment', 2, 1000, [ref] $result)
}

function Resolve-Git {
    $installed = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($installed) { return $installed.Source }
    $destination = Join-Path $root 'tools\git'
    $executable = Join-Path $destination 'cmd\git.exe'
    foreach ($path in @((Join-Path $root 'tools'), $destination, (Join-Path $destination 'cmd'), $executable)) {
        if ((Test-Path -LiteralPath $path) -and
            ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Fail 'The private Git path contains a reparse point.'
        }
    }
    if (Test-Path -LiteralPath $executable -PathType Leaf) { return $executable }
    if (Test-Path -LiteralPath $destination) { Fail 'The private Git directory is incomplete.' }
    $architecture = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    switch ($architecture) {
        'AMD64' { $variant = '64-bit'; $sha256 = 'da35e72aa21c005a5a0d298cfbae110bc1609a815730ea0dde84b01a1b3cd3be' }
        'ARM64' { $variant = 'arm64'; $sha256 = '38b33dc6024026e3315cf88ab2cfea65205bbd7bb3a8e824bd21c8ad4fe609a7' }
        default { Fail 'Private Git requires x64 or ARM64 Windows.' }
    }
    $temporary = Join-Path $root ('tools\git-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $temporary -Force | Out-Null
    try {
        $archive = Join-Path $temporary 'git.zip'
        Write-Host 'Downloading private MinGit 2.56.0.2.'
        Invoke-WebRequest -UseBasicParsing -Uri (
            "https://github.com/git-for-windows/git/releases/download/v2.56.0.windows.2/MinGit-2.56.0.2-${variant}.zip"
        ) -OutFile $archive
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha256) {
            Fail 'The private Git download checksum did not match.'
        }
        $unpacked = Join-Path $temporary 'unpacked'
        Expand-Archive -LiteralPath $archive -DestinationPath $unpacked
        & (Join-Path $unpacked 'cmd\git.exe') --version | Out-Null
        if ($LASTEXITCODE) { Fail 'The private Git executable failed its startup check.' }
        Move-Item -LiteralPath $unpacked -Destination $destination
    } finally { Remove-Item -LiteralPath $temporary -Recurse -Force -ErrorAction SilentlyContinue }
    return $executable
}

function Read-AgentCredential {
    $path = Join-Path $data 'agent-state\credential.dat'
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    Add-Type -AssemblyName System.Security
    $plain = [Security.Cryptography.ProtectedData]::Unprotect(
        [IO.File]::ReadAllBytes($path), $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
    return ([Text.Encoding]::UTF8.GetString($plain) | ConvertFrom-Json)
}

function Register-AgentTasks {
    param([string] $InstallationRoot, [string] $ExpectedUserSid, [switch] $DesktopPrompt)
    $ErrorActionPreference = 'Stop'
    $user = [Security.Principal.WindowsIdentity]::GetCurrent()
    if ($user.User.Value -ne $ExpectedUserSid) {
        throw 'MatoLoop Agent: Elevation must use the installing Windows account, not another administrator account.'
    }
    if (-not ([Security.Principal.WindowsPrincipal]::new($user)).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'MatoLoop Agent: Task registration requires administrator rights.'
    }
    $current = [IO.DirectoryInfo] $InstallationRoot
    while ($current) {
        if ($current.Exists -and ($current.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'MatoLoop Agent: The installation path contains a reparse point.'
        }
        $current = $current.Parent
    }
    if (-not (Test-Path -LiteralPath (Join-Path $InstallationRoot '.managed-by-matoloop-agent') -PathType Leaf)) {
        throw 'MatoLoop Agent: Installation marker is missing.'
    }
    $taskName = 'MatoLoop Agent'
    $maintenanceTask = 'MatoLoop Agent Maintenance'
    $identity = $user.Name
    $installer = Join-Path $InstallationRoot 'installer.ps1'
    if ($DesktopPrompt) {
        # The elevated registration process owns this dialog. Electron never receives the password.
        Add-Type -AssemblyName PresentationFramework
        $dialog = [Windows.Markup.XamlReader]::Parse(@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        Title="MatoLoop Agent" SizeToContent="WidthAndHeight" ResizeMode="NoResize" WindowStartupLocation="CenterScreen">
  <StackPanel Margin="20">
    <TextBlock Text="Die Windows-Aufgabenplanung braucht dein Kontokennwort (nicht die PIN)."/>
    <TextBlock Name="Account" Margin="0,12,0,4"/>
    <PasswordBox Name="Password" Padding="4"/>
    <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,16,0,0">
      <Button IsCancel="True" Padding="12,4" Margin="0,0,8,0">Abbrechen</Button>
      <Button Name="Confirm" IsDefault="True" Padding="12,4">Einrichten</Button>
    </StackPanel>
  </StackPanel>
</Window>
'@)
        $dialog.FindName('Account').Text = $identity
        $dialog.FindName('Confirm').Add_Click({ $dialog.DialogResult = $true })
        if ($dialog.ShowDialog() -ne $true) { throw 'Task registration cancelled.' }
        $password = $dialog.FindName('Password').SecurePassword
        $dialog.FindName('Password').Clear()
    } else {
        Write-Host "Windows Task Scheduler requires the account password for $identity (not the Windows Hello PIN)."
    $password = Read-Host 'Windows account password' -AsSecureString
    }
    $credential = [Management.Automation.PSCredential]::new($identity, $password)
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $created = @()
    try {
        if (-not (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)) {
            $action = New-ScheduledTaskAction -Execute $powershell -Argument (
                '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $installer + '" run')
            $trigger = New-ScheduledTaskTrigger -AtStartup
            $settings = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
                -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
            Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
                -User $identity -Password ($credential.GetNetworkCredential().Password) -RunLevel Limited -ErrorAction Stop | Out-Null
            $created += $taskName
        }
        if (-not (Get-ScheduledTask -TaskName $maintenanceTask -ErrorAction SilentlyContinue)) {
            $action = New-ScheduledTaskAction -Execute $powershell -Argument (
                '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $installer + '" maintenance-run')
            $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 60) `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
            Register-ScheduledTask -TaskName $maintenanceTask -Action $action -Settings $settings `
                -User $identity -Password ($credential.GetNetworkCredential().Password) -RunLevel Limited -ErrorAction Stop | Out-Null
            $created += $maintenanceTask
        }
        # Both tasks run without elevation. Their account can start/stop/manage its own tasks.
        $scheduler = New-Object -ComObject 'Schedule.Service'
        $scheduler.Connect()
        $folder = $scheduler.GetFolder('\')
        foreach ($name in @($taskName, $maintenanceTask)) {
            $folder.GetTask($name).SetSecurityDescriptor("D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;$ExpectedUserSid)", 0)
        }
    } catch {
        $failure = $_
        foreach ($name in $created) {
            Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        }
        throw $failure
    }
}

$installerMutex = $null
if ($Desktop -or $Command -in @('install', 'update', 'uninstall', 'maintenance-run', 'adopt', 'source')) {
    $normalizedRoot = ([IO.Path]::GetFullPath($root)).ToLowerInvariant().TrimEnd('\', '/')
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $suffix = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($normalizedRoot))).Replace('-', '').ToLowerInvariant() }
    finally { $hash.Dispose() }
    $installerMutex = [Threading.Mutex]::new($false, ('Global\MatoLoopAgentInstaller-' + $suffix))
    try { $acquired = $installerMutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $acquired = $true }
    if (-not $acquired) {
        $installerMutex.Dispose()
        Fail 'Another installation or maintenance command is running.'
    }
}
try {
# One on-demand Task Scheduler worker survives stopping the boot-time Agent task.
if ($Command -eq 'maintenance-run') {
    $requestFile = Join-Path $data 'maintenance-request.json'
    $request = Get-Content -LiteralPath $requestFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ((($request.PSObject.Properties.Name | Sort-Object) -join ',') -ne 'action,jobId,revision' -or
        $request.action -notin @('update', 'uninstall') -or
        ([Guid]::Parse($request.jobId)).ToString() -cne $request.jobId) { Fail 'Invalid maintenance request.' }
    if (($request.action -eq 'update' -and $request.revision -cnotmatch '\A[0-9a-f]{40}\z') -or
        ($request.action -eq 'uninstall' -and $null -ne $request.revision)) { Fail 'Invalid maintenance revision.' }
    Remove-Item -LiteralPath $requestFile -Force
    $connection = Read-AgentCredential
    $completionUrl = ($connection.backendUrl -replace '^wss:', 'https:' -replace '^ws:', 'http:')
    $completionUrl = $completionUrl -replace '/connect$', "/$($connection.agentId)/maintenance/$($request.jobId)/complete"
    $result = 'failed'
    try {
        if ($request.action -eq 'update') { & $PSCommandPath update -Revision $request.revision -Yes }
        else { & $PSCommandPath uninstall -Yes }
        if ($LASTEXITCODE -ne 0) { Fail 'Maintenance failed.' }
        $result = 'succeeded'
    } catch { Write-Host 'MatoLoop Agent maintenance failed.' }
    $pending = Join-Path $data ("agent-state\maintenance-$($request.jobId).json")
    $outcome = @{backendUrl=$connection.backendUrl; agentId=$connection.agentId; jobId=$request.jobId; status=$result}
    $temporary = "$pending.new"
    try {
        [IO.File]::WriteAllText($temporary, ($outcome | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
        Move-Item -LiteralPath $temporary -Destination $pending -Force
    } catch { Write-Host 'Maintenance outcome could not be retained; attempting direct delivery.' }
    $reported = $false
    for ($attempt = 0; $attempt -lt 5; $attempt++) {
        try {
            Invoke-RestMethod -Method Post -Uri $completionUrl -TimeoutSec 15 `
                -Headers @{Authorization="Bearer $($connection.accessKey)"} `
                -ContentType 'application/json' -Body (@{status=$result} | ConvertTo-Json -Compress) | Out-Null
            Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue
            $reported = $true
            break
        } catch { Start-Sleep -Seconds 2 }
    }
    if (-not $reported) { Write-Host 'Maintenance result could not be delivered.' }
    exit $(if ($result -eq 'succeeded') { 0 } else { 1 })
}
if ($Command -eq 'run') {
    $state = State
    $env:MATOLOOP_AGENT_CONFIG = Join-Path $data 'config.json'
    & (Runtime $state) run
    exit $LASTEXITCODE
}
if ($Command -eq 'pair') {
    $state = State
    if ($Desktop) {
        if ($state.instanceUrl -cne $InstanceUrl -or -not (Test-Path -LiteralPath $marker -PathType Leaf) -or
            (Test-Path -LiteralPath (Join-Path $data 'agent-state\credential.dat'))) {
            Fail 'The installation or pairing state has changed.'
        }
        $venvs = Join-Path $root 'venvs'
        $active = [IO.Path]::GetFullPath($state.activeVenv)
        if ((Split-Path -Parent $active) -ine $venvs) { Fail 'Invalid installed runtime.' }
        $executable = Runtime $state
        $runtimeDirectory = Split-Path -Parent $executable
        $paths = @($active, $runtimeDirectory, $executable, (Join-Path $data 'config.json'))
        if ($state.packageRevision) { $paths += Join-Path $runtimeDirectory '_internal' }
        if (Test-Path -LiteralPath (Join-Path $data 'agent-state')) { $paths += Join-Path $data 'agent-state' }
        foreach ($path in $paths) {
            if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                Fail 'Invalid installed runtime.'
            }
        }
    }
    $env:MATOLOOP_AGENT_CONFIG = Join-Path $data 'config.json'
    $websocket = $state.instanceUrl.TrimEnd('/') -replace '^https:', 'wss:' -replace '^http:', 'ws:'
    $websocket += '/api/execution-agents/connect'
    if ($desktopNonInteractive) {
        # The existing Agent CLI accepts credentials in its private process environment, not argv.
        try { $pairing = ConvertFrom-Json -InputObject ([Console]::In.ReadLine()) }
        catch { Fail 'Invalid desktop pairing input.' }
        if ($pairing.agentId -isnot [string] -or $pairing.agentId -cnotmatch '\A[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\z' -or
            $pairing.pairingToken -isnot [string] -or $pairing.pairingToken -cnotmatch '\A[A-Za-z0-9_-]{64}\z') {
            Fail 'Invalid desktop pairing input.'
        }
        $start = [Diagnostics.ProcessStartInfo]::new($executable, 'pair')
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardInput = $true
        $start.EnvironmentVariables['MATOLOOP_AGENT_BACKEND_URL'] = $websocket
        $start.EnvironmentVariables['MATOLOOP_AGENT_ID'] = $pairing.agentId
        $start.EnvironmentVariables['MATOLOOP_AGENT_PAIRING_TOKEN'] = $pairing.pairingToken
        $child = [Diagnostics.Process]::Start($start)
        try {
            $child.StandardInput.Close()
            $child.WaitForExit()
            exit $child.ExitCode
        } finally { $child.Dispose() }
    }
    & (Runtime $state) pair --backend-url $websocket
    exit $LASTEXITCODE
}
if ($Command -eq 'status') {
    $state = State
    if (-not $state) { Fail 'The agent is not installed.' }
    Write-Host "Source: $($state.source)"
    Write-Host "Home: $($state.homeDirectory)"
    Write-Host "Data: $data"
    Task | Select-Object TaskName, State
    Get-ScheduledTaskInfo -TaskName $taskName | Select-Object LastRunTime, LastTaskResult
    exit
}
if ($Command -in @('source','adopt')) {
    $state = State
    if (-not $state -or -not (Test-Path -LiteralPath $marker -PathType Leaf) -or -not (Task) -or
        -not (Test-Path -LiteralPath "$root\installer.ps1" -PathType Leaf)) { Fail 'Missing managed Agent installation or task.' }
    Assert-AgentTasks
    $acl = Get-Acl -LiteralPath $root
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if (-not $acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid -or
        ($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | Where-Object {
            $_.AccessControlType -eq 'Allow' -and $_.IdentityReference.Value -notin @($sid,'S-1-5-18','S-1-5-32-544')
        })) { Fail 'Unexpected Agent directory owner or permissions.' }
    if ($state.PSObject.Properties['packageRevision'] -and -not $state.packageRevision) {
        Fail 'Use -FromSource from the original checkout. Development installations cannot be adopted or switched offline.'
    }
    $active = $state.activeVenv
    if ($active -isnot [string] -or $active -notmatch ('\A' + [regex]::Escape("$root\venvs\") + '[a-f0-9]{32}\z') -or
        -not $state.homeDirectory -or -not $state.instanceUrl -or ($InstanceUrl -and $InstanceUrl.TrimEnd('/') -cne $state.instanceUrl)) {
        Fail 'Unexpected Agent path or instance.'
    }
    $runtimePath = Runtime $state
    foreach ($path in @($active,(Split-Path -Parent $runtimePath),$runtimePath,"$data\config.json")) { Assert-PlainPath $path }
    if (-not (Test-Path -LiteralPath $runtimePath -PathType Leaf) -or -not (Test-Path -LiteralPath "$data\config.json" -PathType Leaf)) {
        Fail 'Incomplete Agent installation.'
    }
    if ($state.packageRevision) {
        Assert-PlainPath "$active\revision.txt"
        if ($state.packageRevision -cnotmatch '\A[0-9a-f]{40}\z' -or $state.source -ne $active -or
            [IO.File]::ReadAllText("$active\revision.txt").Trim() -cne $state.packageRevision) { Fail 'Invalid package revision.' }
    } else {
        $snapshot = $state.source
        if ($snapshot -isnot [string] -or $snapshot -notmatch ('\A' + [regex]::Escape("$root\sources\") + '[a-f0-9]{32}\z') -or
            (Test-Path -LiteralPath "$snapshot\.git")) { Fail 'Only managed source snapshots can be adopted.' }
        Assert-NoJunctions $snapshot
        $stamp = "$snapshot\libs\python\version\src\matoloop_version\build-version.txt"
        Assert-PlainPath $stamp
        $version = [IO.File]::ReadAllText($stamp).Trim()
        if ($version -cnotmatch '\A\d{4}-\d{2}-\d{2}-[a-f0-9]{8}\z') { Fail 'Unverified source snapshot.' }
        $state | Add-Member -NotePropertyName version -NotePropertyValue $version -Force
    }
    if ($Command -eq 'source' -and (-not $state.setupManaged -or -not $Preference)) { Fail 'Run matoloop-agent adopt --agent first.' }
    $previousMode = if ($state.buildLocal) { 'local' } elseif ($state.sourceMode) { $state.sourceMode } else { 'auto' }
    if (-not $Preference) { $Preference = $previousMode }
    if ($Command -eq 'source' -and -not $state.installedMode) {
        $state | Add-Member -NotePropertyName installedMode -NotePropertyValue $previousMode -Force
    }
    if ($Command -eq 'adopt') {
        if ((Test-Path -LiteralPath "$root\.git") -or -not [IO.Path]::IsPathRooted($state.homeDirectory)) { Fail 'Unexpected Agent directory.' }
        Assert-ExternalWorkspace $state.homeDirectory
        # The existing tasks and CLI must use the current controller, not an old source updater.
        $staged = Join-Path $root ([Guid]::NewGuid().ToString('N'))
        try {
            [IO.File]::Copy($PSCommandPath, $staged)
            [IO.File]::Replace($staged, "$root\installer.ps1", [NullString]::Value)
        } finally { [IO.File]::Delete($staged) }
    }
    $state | Add-Member -NotePropertyMembers @{setupManaged=$true;sourceMode=$Preference;buildLocal=($Preference -eq 'local')} -Force
    Save-State $state
    return
}
if ($Command -eq 'uninstall') {
    $state = State
    if (-not $state -and -not $Purge) { Fail 'The agent is not installed.' }
    if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) { Fail 'Installation marker is missing.' }
    Assert-AgentTasks
    $prompt = if ($Purge) { 'Remove the Agent AND its local data including pairing?' } else { 'Remove MatoLoop Agent?' }
    if (-not $Yes -and (Read-Host "$prompt [y/N]") -notin @('y', 'Y', 'yes', 'ja')) { exit }
    $names = @('venvs', 'source', 'sources', 'tools', 'cache', 'bin', 'install.json', 'installer.ps1')
    if ($Purge) { $names += 'data' }
    if (Test-Path -LiteralPath "$root\.git") { Fail "Refusing to modify a checkout: $root" }
    Assert-ExternalWorkspace $state.homeDirectory
    Assert-ExternalWorkspace (State "$data\config.json").homeDirectory
    $aliases = foreach ($name in $names) {
        $path = Join-Path $root $name
        Assert-PlainPath $path
        if (Test-Path -LiteralPath $path -PathType Container) { Assert-NoJunctions $path }
    }
    Stop-Agent
    # Windows PowerShell can recurse through junctions. Unlink only the validated alias first.
    foreach ($alias in $aliases) {
        Assert-UvPythonJunction $alias
        [IO.Directory]::Delete($alias)
    }
    foreach ($name in @($taskName, $maintenanceTask)) {
        if (Task $name) {
            Unregister-ScheduledTask -TaskPath '\' -TaskName $name -Confirm:$false
        }
    }
    if ($root -eq $legacy -and $state -and $state.legacyPath -ne $false) { Remove-LegacyCommandPath }
    foreach ($name in $names) {
        $path = Join-Path $root $name
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
    }
    if ($Purge) {
        [IO.File]::Delete($marker)
        if (-not (Get-ChildItem -LiteralPath $root -Force)) { [IO.Directory]::Delete($root) }
    }
    Write-Host 'MatoLoop Agent removed. The workspace was preserved.'
    exit
}

if ($Command -eq 'update' -and -not (State)) { Fail 'The agent is not installed.' }
if ($Desktop -and (Test-Path -LiteralPath $root)) { Fail 'An Agent installation already exists.' }
$existing = State
if ($existing -and -not (Test-Path -LiteralPath $marker -PathType Leaf)) { Fail 'Installation marker is missing.' }
if ($Unified -and $existing -and -not $existing.setupManaged) { Fail 'Run matoloop-agent adopt --agent first.' }
if ($existing -and $existing.source -and (Test-Path -LiteralPath (Join-Path $existing.source '.git'))) {
    Fail 'Refusing to replace an Agent checkout.'
}
# Legacy managed snapshots have no packageRevision property. An explicitly empty
# revision is written only by -FromSource and must not trigger a package switch.
if ($existing -and -not ($FromSource -or $FromPackage -or $FromGitHub -or $BuildLocal) -and
    $existing.PSObject.Properties['packageRevision'] -and -not $existing.packageRevision) {
    Fail 'Local source installation. Run the setup script with -FromSource from your checkout.'
}
if (-not $existing -and -not (Test-Path -LiteralPath $marker) -and ((Test-Path -LiteralPath $root) -and
    (Get-ChildItem -LiteralPath $root -Force | Select-Object -First 1))) { Fail 'The installation directory is not empty.' }
Assert-AgentTasks
$previousMode = if ($existing.buildLocal) { 'local' } elseif ($existing.sourceMode -eq 'github') { 'github' } else { 'auto' }
$mode = if ($FromSource) { 'checkout' } elseif ($FromGitHub -or $FromPackage) { 'github' }
    elseif ($BuildLocal) { 'local' } elseif ($Unified -and $Preference -eq 'auto') { 'auto' } else { $previousMode }
$BuildLocal = $mode -eq 'local'

$connection = Read-AgentCredential
$pairedInstance = if ($connection) {
    ($connection.backendUrl -replace '^wss:', 'https:' -replace '^ws:', 'http:') -replace '/api/execution-agents/connect$', ''
} else { $null }
if ($InstanceUrl -and $pairedInstance -and $InstanceUrl.TrimEnd('/') -ne $pairedInstance) {
    Fail 'The instance URL cannot change while pairing credentials are preserved.'
}
if (-not $InstanceUrl) { $InstanceUrl = if ($pairedInstance) { $pairedInstance } else { $existing.instanceUrl } }
if (-not $InstanceUrl) {
    if ($Yes) { Fail 'Specify -InstanceUrl URL with -Yes.' }
    $InstanceUrl = Read-Host 'MatoLoop instance URL (https://host)'
}
if ($Yes -and (-not (Task) -or -not (Task $maintenanceTask))) {
    Fail 'Agent task registration requires interactive setup. Run without -Yes first.'
}
try { $instance = [Uri] $InstanceUrl } catch { Fail 'Invalid instance URL.' }
if ($instance.Scheme -notin @('https', 'http') -or -not $instance.Host -or $instance.UserInfo -or
    $instance.Query -or $instance.Fragment) { Fail 'Invalid instance URL.' }
$websocket = $InstanceUrl.TrimEnd('/') -replace '^https:', 'wss:' -replace '^http:', 'ws:'
$websocket += '/api/execution-agents/connect'

$sourceUrl = $existing.sourceUrl
if ($FromSource) {
    $checkout = if ($Source) { (Resolve-Path -LiteralPath $Source).ProviderPath } else { Split-Path -Parent $PSScriptRoot }
    if (-not (Test-Path -LiteralPath (Join-Path $checkout 'apps\matoloop-agent\pyproject.toml') -PathType Leaf)) {
        Fail 'Source is not a MatoLoop checkout. Specify -Source with the checkout path.'
    }
    if (-not $sourceUrl) { $sourceUrl = $env:MATOLOOP_AGENT_SOURCE_URL }
} elseif (-not $Revision) {
    try {
        $target = Invoke-RestMethod -Uri ($InstanceUrl.TrimEnd('/') + '/api/execution-agents/installation-target?component=agent') `
            -TimeoutSec 30 -MaximumRedirection 0
    } catch { Fail 'The backend installation target is unavailable; use a published backend build.' }
    if ($target.revision -isnot [string] -or $target.revision -cnotmatch '\A[0-9a-f]{40}\z' -or
        $target.version -isnot [string] -or $target.version -cnotmatch (
            '\A[0-9]{4}-[0-9]{2}-[0-9]{2}-' + $target.revision.Substring(0, 8) + '\z')) {
        Fail 'The backend returned an invalid installation target.'
    }
    $Revision = $target.revision
    if ($Command -eq 'update' -and -not $HomeDirectory -and $existing.instanceUrl -ceq $InstanceUrl.TrimEnd('/') -and
        $existing.packageRevision -ceq $Revision -and $previousMode -eq $mode -and
        (-not $existing.installedMode -or $existing.installedMode -eq $mode)) {
        Write-Host 'Agent is up to date.'
        return
    }
}
$configFile = Join-Path $data 'config.json'
$config = State $configFile
if (-not $config) { $config = [pscustomobject] @{} }
if (-not $HomeDirectory) { $HomeDirectory = if ($config.homeDirectory) { $config.homeDirectory } elseif ($existing) { $existing.homeDirectory } else {
    Join-Path $env:USERPROFILE 'mato-loop-agent\workspace'
} }
$HomeDirectory = [IO.Path]::GetFullPath($HomeDirectory).TrimEnd('\')
foreach ($directory in @($root, (Join-Path $env:LOCALAPPDATA 'MatoLoop'))) {
    if ($HomeDirectory.Equals($directory, [StringComparison]::OrdinalIgnoreCase) -or
        $HomeDirectory.StartsWith($directory + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $directory.StartsWith($HomeDirectory + '\', [StringComparison]::OrdinalIgnoreCase)) { Fail 'Workspace must be outside the installation.' }
}
New-Item -ItemType Directory -Path $root, $data, (Join-Path $root 'venvs') -Force | Out-Null
if (-not (Test-Path -LiteralPath $marker)) {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls $root /inheritance:r /grant:r "*${sid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE) { Fail 'Could not restrict the installation directory ACL.' }
    New-Item -ItemType File -Path $marker -Force | Out-Null
}
New-Item -ItemType Directory -Path $HomeDirectory -Force | Out-Null

if ($FromSource) {
    $env:UV_CACHE_DIR = Join-Path $root 'cache\uv'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $root 'tools\python'
    $env:UV_PYTHON_INSTALL_BIN = '0'
    $env:UV_MANAGED_PYTHON = '1'
    $uv = Join-Path $root 'tools\bin\uv.exe'
    if (-not (Test-Path -LiteralPath $uv)) {
        $bootstrap = Join-Path $root ('tools\uv-' + [Guid]::NewGuid().ToString('N') + '.ps1')
        New-Item -ItemType Directory -Path (Join-Path $root 'tools\bin') -Force | Out-Null
        try {
            Invoke-WebRequest -UseBasicParsing -Uri 'https://astral.sh/uv/0.10.9/install.ps1' -OutFile $bootstrap
            $env:UV_UNMANAGED_INSTALL = Join-Path $root 'tools\bin'
            & $bootstrap
            if ($LASTEXITCODE) { Fail 'Could not install private uv.' }
        } finally { Remove-Item -LiteralPath $bootstrap -Force -ErrorAction SilentlyContinue }
    }
    & $uv python install 3.13
    if ($LASTEXITCODE) { Fail 'Could not install private Python.' }
}

function New-SourceSnapshot {
    $env:VIRTUAL_ENV = $newVenv
    $snapshot = $null
    try {
        $python = & $uv python find 3.13
        if ($LASTEXITCODE) { Fail 'Could not find private Python.' }
        $git = Resolve-Git
        $env:PATH = (Split-Path -Parent $git) + [IO.Path]::PathSeparator + $env:PATH
        $versionScript = Join-Path $checkout 'libs\python\version\src\matoloop_version\__init__.py'
        $snapshot = Join-Path $root ('sources\' + [Guid]::NewGuid().ToString('N'))
        foreach ($relative in @('apps\matoloop-agent\src', 'apps\matoloop-agent\pyproject.toml',
            'apps\matoloop-agent\uv.lock', 'apps\matoloop-agent\README.md',
            'libs\python\version\src', 'libs\python\version\pyproject.toml',
            'scripts\install-matoloop-agent.ps1', 'LICENSE')) {
            $origin = Join-Path $checkout $relative
            $destination = Join-Path $snapshot $relative
            New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
            Copy-Item -LiteralPath $origin -Destination $destination -Recurse -Force
        }
        # Older target commits have no CLI launcher; retain the installed launcher on downgrade.
        foreach ($name in @('matoloop-agent.cmd', 'matoloop-agent-cli.ps1')) {
            $origin = Join-Path $checkout "scripts\$name"
            if (Test-Path -LiteralPath $origin -PathType Leaf) {
                Copy-Item -LiteralPath $origin -Destination (Join-Path $snapshot "scripts\$name") -Force
            }
        }
        $stamp = Join-Path $snapshot 'libs\python\version\src\matoloop_version\build-version.txt'
        & $python $versionScript --source $checkout --output $stamp | Out-Host
        if ($LASTEXITCODE) { Fail 'Could not determine the Agent version.' }
        return $snapshot
    } catch {
        if ($snapshot) { Remove-Item -LiteralPath $snapshot -Recurse -Force -ErrorAction SilentlyContinue }
        throw
    }
}

function Invoke-WithEnvironment($Variables, [scriptblock] $Action) {
    $saved = @{}
    try {
        foreach ($key in $Variables.Keys) {
            $saved[$key] = [Environment]::GetEnvironmentVariable($key)
            [Environment]::SetEnvironmentVariable($key, $Variables[$key], 'Process')
        }
        & $Action
    } finally {
        foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process') }
    }
}

$showProgress = $Unified -and -not $Yes
function Build-AgentPackage([string] $Directory) {
    # Build exactly the official target, never the caller's working tree or a moving ref.
    $tree = Join-Path $Directory 'src'
    $builder = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue
    if (-not $builder) { Fail 'Local builds require uv on PATH. Use -FromGitHub for a prebuilt package.' }
    $git = Resolve-Git
    $buildEnv = @{
        PATH=(Split-Path -Parent $git) + ';' + $env:PATH; BUILD_REVISION=$Revision
        GIT_CONFIG_NOSYSTEM='1'; GIT_CONFIG_GLOBAL='NUL'; GIT_TERMINAL_PROMPT='0'
        UV_CACHE_DIR="$Directory\cache"; UV_PYTHON_INSTALL_DIR="$Directory\python"; UV_PYTHON_INSTALL_BIN='0'
        PYINSTALLER_CONFIG_DIR="$Directory\pyinstaller"
    }
    foreach ($key in Get-ChildItem Env:GIT_* -Name) { if (-not $buildEnv.ContainsKey($key)) { $buildEnv[$key] = $null } }
    Invoke-WithEnvironment $buildEnv {
        & $git init --quiet $tree
        if ($LASTEXITCODE) { Fail 'Could not prepare the temporary checkout.' }
        & $git -C $tree remote add origin https://github.com/devmato/mato-loop.git
        if ($LASTEXITCODE) { Fail 'Cannot set official source.' }
        & $git -C $tree fetch --filter=blob:none --no-tags origin refs/heads/develop:refs/remotes/origin/develop refs/heads/main:refs/remotes/origin/main
        if ($LASTEXITCODE) { Fail 'Could not fetch official Agent history.' }
        & $git -C $tree merge-base --is-ancestor $Revision refs/remotes/origin/develop
        if ($LASTEXITCODE) {
            & $git -C $tree merge-base --is-ancestor $Revision refs/remotes/origin/main
            if ($LASTEXITCODE) { Fail 'Agent revision is not in official develop or main history.' }
        }
        & $git -C $tree checkout --quiet --detach $Revision
        if ($LASTEXITCODE -or (& $git -C $tree rev-parse HEAD) -cne $Revision) { Fail 'Agent checkout revision mismatch.' }
        $buildArgs = 'run','--no-project','--python','3.13',(Join-Path $tree 'scripts\build-agent.py'),'--output-dir',$Directory
        if ($showProgress) {
            # Windows PowerShell treats redirected native stderr as errors, even on success.
            $ErrorActionPreference = 'Continue'
            $global:LASTEXITCODE = $null
            $tail = & $builder @buildArgs 2>&1 | Select-Object -Last 25
            if ($LASTEXITCODE -ne 0) { $tail | Out-Host }
        } else { & $builder @buildArgs }
        if ($LASTEXITCODE -ne 0) { Fail 'Local Agent build failed.' }
    }
}

function Get-AgentPackage {
    $name = "matoloop-agent-$Revision-$platform.zip"
    $url = "https://github.com/devmato/mato-loop/releases/download/native-$Revision/$name"
    $temporary = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $temporary | Out-Null
    try {
        $archive = Join-Path $temporary $name
        $ProgressPreference = 'SilentlyContinue'
        if ($BuildLocal) {
            if ($showProgress) { Write-Host 'Building the Agent locally. This may take a few minutes...' }
            Build-AgentPackage $temporary
        } else {
            if ($showProgress) { Write-Host 'Downloading the Agent package...' }
            Invoke-WebRequest -UseBasicParsing -Uri "$url.sha256" -OutFile "$archive.sha256" -TimeoutSec 60
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive -TimeoutSec 900
        }
        if ($showProgress) { Write-Host 'Verifying and installing the Agent...' }
        Expand-AgentPackage $archive $newVenv $Revision
    } finally { Remove-Item -LiteralPath $temporary -Recurse -Force -ErrorAction SilentlyContinue }
}

$newVenv = Join-Path $root ("venvs\" + [Guid]::NewGuid().ToString('N'))
$installer = Join-Path $root 'installer.ps1'
$previousInstaller = if (Test-Path -LiteralPath $installer) { [IO.File]::ReadAllBytes($installer) } else { $null }
$browserInstallation = Join-Path $root 'tools\browser'
$checkBrowser = Test-Path -LiteralPath $browserInstallation -PathType Container
$snapshot = $null
$previousCommands = @{}
try {
    if ($FromSource) {
        $snapshot = New-SourceSnapshot
        $checkout = $snapshot
        $browserArguments = @()
        $checkBrowser = $checkBrowser -and (Test-Path -LiteralPath (Join-Path $checkout 'apps\matoloop-agent\src\matoloop_agent\browser_windows.py') -PathType Leaf)
        if ($checkBrowser) { $browserArguments = @('--group', 'browser') }
        & $uv sync --directory (Join-Path $checkout 'apps\matoloop-agent') --frozen --no-dev --no-editable --active --refresh-package matoloop-agent --refresh-package matoloop-version @browserArguments
        if ($LASTEXITCODE) { Fail 'Could not prepare the new Agent environment.' }
        $executable = Join-Path $newVenv 'Scripts\matoloop-agent.exe'
    } else {
        $checkout = $newVenv
        if ($FromPackage) { Expand-AgentPackage $FromPackage $newVenv $Revision }
        else { Get-AgentPackage }
        $executable = Join-Path $newVenv 'bin\matoloop-agent.exe'
    }
    Test-AgentRuntime $executable
    if ($checkBrowser) {
        $browserEnvironment = @{
            MATOLOOP_BROWSER_DATA_DIR = $data
            MATOLOOP_BROWSER_ROOT = (Join-Path $data 'tools\browser-update')
            MATOLOOP_BROWSER_INSTALLATION = $browserInstallation
        }
        Invoke-WithEnvironment $browserEnvironment {
            & $executable browser-install
            if ($LASTEXITCODE) { Fail 'The new Agent browser failed its startup check.' }
        }
    }
    $config | Add-Member -NotePropertyName homeDirectory -NotePropertyValue $HomeDirectory -Force
    $config | Add-Member -NotePropertyName allowInsecure -NotePropertyValue ($instance.Scheme -eq 'http') -Force
    if (-not $config.shellExecutable) {
        $config | Add-Member -NotePropertyName shellExecutable -NotePropertyValue (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -Force
    }
    $previousConfig = if (Test-Path -LiteralPath $configFile) { Get-Content -LiteralPath $configFile -Encoding UTF8 -Raw } else { $null }
    $sourceInstaller = Join-Path $checkout 'scripts\install-matoloop-agent.ps1'
    if (-not (Test-Path -LiteralPath $sourceInstaller -PathType Leaf)) {
        Fail 'The source checkout has no Windows installer.'
    }
    # A downgrade must not bring back automatic PATH edits or forget the local build mode.
    if (-not (Select-String -LiteralPath $sourceInstaller -SimpleMatch '[switch] $Unified' -Quiet)) {
        $sourceInstaller = $PSCommandPath
    }
    # Keep the previous launcher until activation succeeds, including package-to-source transitions.
    foreach ($path in @($commandDirectory, "$commandDirectory\matoloop-agent.cmd", "$commandDirectory\cli.ps1")) { Assert-PlainPath $path }
    if (Test-Path -LiteralPath (Join-Path $checkout 'scripts\matoloop-agent.cmd') -PathType Leaf) {
        New-Item -ItemType Directory -Path $commandDirectory -Force | Out-Null
        foreach ($name in @('matoloop-agent.cmd', 'cli.ps1')) {
            $sourceName = if ($name -eq 'cli.ps1') { 'matoloop-agent-cli.ps1' } else { $name }
            $path = Join-Path $commandDirectory $name
            $sourcePath = Join-Path $checkout "scripts\$sourceName"
            if ((Test-Path -LiteralPath $path -PathType Leaf) -and
                (Get-FileHash -LiteralPath $path -ErrorAction Stop).Hash -eq (Get-FileHash -LiteralPath $sourcePath -ErrorAction Stop).Hash) { continue }
            $staged = Join-Path $checkout "command-$name.new"
            Copy-Item -LiteralPath $sourcePath -Destination $staged -Force
            if (Test-Path -LiteralPath $path -PathType Leaf) {
                $previous = [IO.File]::ReadAllBytes($path)
                [IO.File]::Replace($staged, $path, [NullString]::Value)
                $previousCommands[$path] = $previous
            } else {
                [IO.File]::Move($staged, $path)
                $previousCommands[$path] = $null
            }
        }
    }
    if (-not [string]::Equals($sourceInstaller, $installer, [StringComparison]::OrdinalIgnoreCase)) {
        Copy-Item -LiteralPath $sourceInstaller -Destination $installer -Force
    }
    if (-not (Task) -or -not (Task $maintenanceTask)) {
        if ($Yes) { Fail 'Agent tasks changed. Run interactive setup to register them.' }
        $user = [Security.Principal.WindowsIdentity]::GetCurrent()
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        if (([Security.Principal.WindowsPrincipal]::new($user)).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)) {
            Register-AgentTasks -InstallationRoot $root -ExpectedUserSid $user.User.Value -DesktopPrompt:$desktopNonInteractive
        } else {
            Write-Host 'Windows will request administrator approval to register the startup tasks. Use the same Windows account.'
            $registrationError = Join-Path $root 'task-registration-error.txt'
            Remove-Item -LiteralPath $registrationError -ErrorAction SilentlyContinue
            $promptOption = if ($desktopNonInteractive) { ' -DesktopPrompt' } else { '' }
            $window = if ($desktopNonInteractive) { 'Hidden' } else { 'Normal' }
            $registration = 'function Register-AgentTasks {' + ${function:Register-AgentTasks}.ToString() + "}`n" +
                "try { Register-AgentTasks -InstallationRoot '" + $root.Replace("'", "''") + "' -ExpectedUserSid '" + $user.User.Value + "'$promptOption; exit 0 } " +
                "catch { [IO.File]::WriteAllText('" + $registrationError.Replace("'", "''") + "', `$_.Exception.Message); exit 1 }"
            $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($registration))
            try {
                $process = Start-Process -FilePath $powershell -Verb RunAs -WindowStyle $window -Wait -PassThru `
                    -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded) -ErrorAction Stop
                if ($process.ExitCode) {
                    if (Test-Path -LiteralPath $registrationError -PathType Leaf) {
                        Fail ([IO.File]::ReadAllText($registrationError))
                    }
                    Fail 'Task registration failed. Elevation must use the installing Windows account.'
                }
            } finally {
                Remove-Item -LiteralPath $registrationError -ErrorAction SilentlyContinue
            }
        }
    }
    Stop-Agent
    try {
        [IO.File]::WriteAllText($configFile, ($config | ConvertTo-Json -Depth 5), [Text.UTF8Encoding]::new($false))
        $newState = [pscustomobject] @{activeVenv=$newVenv; packageRevision=$Revision; source=$checkout; sourceUrl=$sourceUrl;
            setupManaged=($Unified -or $existing.setupManaged); sourceMode=$mode;
            buildLocal=[bool]$BuildLocal; legacyPath=($root -eq $legacy -and $existing -and $existing.legacyPath -ne $false);
            homeDirectory=$HomeDirectory; instanceUrl=$InstanceUrl.TrimEnd('/'); maintenanceReady=$true}
        if ($FromSource) {
            $stamp = Join-Path $checkout 'libs\python\version\src\matoloop_version\build-version.txt'
            $newState | Add-Member -NotePropertyName version -NotePropertyValue ([IO.File]::ReadAllText($stamp).Trim())
        }
        Save-State $newState
        Start-ScheduledTask -TaskName $taskName -ErrorAction Stop
        Start-Sleep -Seconds 2
        if ((Task).State -ne 'Running') { Fail 'The Agent task did not remain running.' }
    } catch {
        $failure = $_
        try {
            Stop-Agent
            if ($existing) { Save-State $existing } else { Remove-Item -LiteralPath $stateFile -ErrorAction SilentlyContinue }
            if ($previousConfig) { [IO.File]::WriteAllText($configFile, $previousConfig, [Text.UTF8Encoding]::new($false)) } else {
                Remove-Item -LiteralPath $configFile -ErrorAction SilentlyContinue
            }
            if ($previousInstaller) { [IO.File]::WriteAllBytes($installer, $previousInstaller) }
            if (-not $existing) {
                Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
                Unregister-ScheduledTask -TaskName $maintenanceTask -Confirm:$false -ErrorAction SilentlyContinue
            }
            if ($existing -and (Task)) { Start-ScheduledTask -TaskName $taskName -ErrorAction Stop }
        } catch {
            Write-Warning "The previous Agent could not be restored: $_"
        }
        throw $failure
    }
    if ($existing -and $existing.activeVenv -ne $newVenv -and
        ([IO.Path]::GetFullPath($existing.activeVenv)).StartsWith((Join-Path $root 'venvs') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Remove-Item -LiteralPath $existing.activeVenv -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($existing -and $existing.source -ne $checkout -and
        ([IO.Path]::GetFullPath($existing.source)).StartsWith((Join-Path $root 'sources') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Remove-Item -LiteralPath $existing.source -Recurse -Force -ErrorAction SilentlyContinue
    }
} catch {
    $failure = $_
    try {
        Remove-Item -LiteralPath $newVenv -Recurse -Force -ErrorAction SilentlyContinue
        if ($snapshot) { Remove-Item -LiteralPath $snapshot -Recurse -Force -ErrorAction SilentlyContinue }
        if ($previousInstaller) { [IO.File]::WriteAllBytes($installer, $previousInstaller) } else {
            Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
        }
        foreach ($path in $previousCommands.Keys) {
            if ($null -eq $previousCommands[$path]) { [IO.File]::Delete($path) }
            else { [IO.File]::WriteAllBytes($path, $previousCommands[$path]) }
        }
        # Desktop setup requires an absent root. Leave no empty installation after cancellation.
        if ($Desktop -and -not $existing) {
            foreach ($path in @($commandDirectory, $data, (Join-Path $root 'venvs'))) {
                if ((Test-Path -LiteralPath $path) -and -not (Get-ChildItem -LiteralPath $path -Force)) {
                    [IO.Directory]::Delete($path)
                }
            }
            if (-not (Get-ChildItem -LiteralPath $root -Force | Where-Object { $_.FullName -ne $marker })) {
                [IO.File]::Delete($marker)
                [IO.Directory]::Delete($root)
            }
        }
    } catch {
        Write-Warning "Installation cleanup failed: $_"
    }
    throw $failure
}
Write-Host "MatoLoop Agent installed. Workspace: $HomeDirectory"
$pairCommand = 'matoloop-agent pair'
if (-not $Unified) {
    $entry = Join-Path $commandDirectory 'matoloop-agent.cmd'
    if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) { $entry = $installer }
    $pairCommand = "& '" + $entry.Replace("'", "''") + "' pair"
    Write-Host "Pair with: $pairCommand"
}
if ($Command -eq 'install' -and -not $desktopNonInteractive -and -not $Yes -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected -and
    -not (Test-Path -LiteralPath (Join-Path $data 'agent-state\credential.dat'))) {
    Write-Host 'Create a computer under Einstellungen > Computer, then enter its values.'
    $env:MATOLOOP_AGENT_CONFIG = Join-Path $data 'config.json'
    while ($true) {
        & $executable pair --backend-url $websocket
        if ($LASTEXITCODE -eq 0) { break }
        if ((Read-Host 'Pairing failed. Retry? [y/N]') -notin @('y', 'yes', 'j', 'ja')) {
            Write-Host "The Agent remains installed. Pair later with: $pairCommand"
            exit 0
        }
    }
}
} finally {
    if ($installerMutex) {
        $installerMutex.ReleaseMutex()
        $installerMutex.Dispose()
    }
    if ($Desktop -and -not $desktopNonInteractive) { [void](Read-Host 'Press Enter to close') }
}
