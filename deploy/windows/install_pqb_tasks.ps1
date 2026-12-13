# install_pqb_tasks.ps1 - register the four PQB scheduled tasks so the
# node, miner, monitor and Cloudflare tunnel survive reboots WITHOUT
# requiring an interactive logon.
#
# Uses S4U logon: tasks run whether or not the user is logged on, and NO
# password is stored anywhere (unlike "run whether logged on or not"
# with stored credentials). Safe to re-run - existing tasks are
# overwritten (/f). Does not start or stop anything by itself.
#
# Usage - MUST run elevated (S4U tasks are an admin-level grant):
#   Right-click PowerShell -> Run as administrator, then:
#   powershell -ExecutionPolicy Bypass -File C:\BitCoin\deploy\windows\install_pqb_tasks.ps1
#
# Optional overrides for non-default installs:
#   .\install_pqb_tasks.ps1 -InstallDir D:\pqbit -CloudflaredPath "C:\tools\cloudflared.exe"

param(
    [string]$InstallDir      = "C:\BitCoin",
    [string]$UserId          = "",
    [string]$CloudflaredPath = "C:\Program Files (x86)\cloudflared\cloudflared.exe",
    [string]$TunnelConfig    = "$env:USERPROFILE\.cloudflared\pqb-config.yml",
    [string]$TunnelName      = "pqb"
)

$ErrorActionPreference = "Stop"

if (-not $UserId) {
    # SID of the current user - always resolves, unlike NAME\user which
    # fails for Microsoft-account-linked profiles.
    $UserId = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
}

$bat     = Join-Path $InstallDir "deploy\windows\start_pqb.bat"
$monitor = Join-Path $InstallDir "pqbit_monitor.py"

foreach ($p in @($bat, $monitor)) {
    if (-not (Test-Path $p)) { throw "missing $p - check -InstallDir" }
}

$startBoundary = Get-Date -Format "yyyy-MM-ddTHH:mm:ss"

# Settings block: battery-proof (a node must not stop on battery),
# unlimited run time for long-lived tasks, PT4M cap for the monitor.
function Settings-Xml {
    param([string]$ExecLimit = "PT0S")
    return @"
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>$ExecLimit</ExecutionTimeLimit>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <StartWhenAvailable>true</StartWhenAvailable>
    <IdleSettings>
      <Duration>PT10M</Duration>
      <WaitTimeout>PT1H</WaitTimeout>
      <StopOnIdleEnd>true</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
  </Settings>
"@
}

$bootLogon = @"
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
    </BootTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
    </LogonTrigger>
  </Triggers>
"@

$every5 = @"
  <Triggers>
    <TimeTrigger>
      <StartBoundary>$startBoundary</StartBoundary>
      <Repetition>
        <Interval>PT5M</Interval>
      </Repetition>
    </TimeTrigger>
  </Triggers>
"@

function Task-Xml {
    param(
        [string]$Name,
        [string]$TriggersXml,
        [string]$SettingsXml,
        [string]$Command,
        [string]$Arguments = "",
        [string]$WorkingDir = ""
    )
    $argsXml = if ($Arguments) { "      <Arguments>$Arguments</Arguments>`n" } else { "" }
    $wdXml   = if ($WorkingDir) { "      <WorkingDirectory>$WorkingDir</WorkingDirectory>`n" } else { "" }
    return @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <URI>\$Name</URI>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>$UserId</UserId>
      <LogonType>S4U</LogonType>
    </Principal>
  </Principals>
$SettingsXml$TriggersXml  <Actions Context="Author">
    <Exec>
      <Command>$Command</Command>
$argsXml$wdXml    </Exec>
  </Actions>
</Task>
"@
}

$tasks = @(
    @{
        Name       = "PQB-Node"
        Settings   = (Settings-Xml)
        Triggers   = $bootLogon
        Command    = $bat
        WorkingDir = $InstallDir
    },
    @{
        Name       = "PQB-Node-Keepalive"
        Settings   = (Settings-Xml)
        Triggers   = $every5
        Command    = $bat
        WorkingDir = $InstallDir
    },
    @{
        Name       = "PQB-Monitor"
        Settings   = (Settings-Xml -ExecLimit "PT4M")
        Triggers   = $every5
        Command    = "python"
        Arguments  = $monitor
        WorkingDir = $InstallDir
    },
    @{
        Name       = "PQB-Tunnel"
        Settings   = (Settings-Xml)
        Triggers   = $bootLogon
        Command    = $CloudflaredPath
        Arguments  = "tunnel --config `"$TunnelConfig`" run $TunnelName"
        WorkingDir = $InstallDir
    }
)

$tmp = Join-Path $env:TEMP "pqb_tasks"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

foreach ($t in $tasks) {
    $xml = Task-Xml -Name $t.Name -TriggersXml $t.Triggers `
        -SettingsXml $t.Settings `
        -Command $t.Command -Arguments $t.Arguments -WorkingDir $t.WorkingDir
    $file = Join-Path $tmp ($t.Name + ".xml")
    [System.IO.File]::WriteAllText($file, $xml, [System.Text.Encoding]::Unicode)
    schtasks /create /tn $t.Name /xml $file /f | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "schtasks /create failed for $($t.Name)" }
    Write-Host "registered $($t.Name)  (S4U, user: $UserId)"
}

Write-Host ""
Write-Host "Done. Tasks now run at boot whether or not anyone logs on."
Write-Host "Verify:  schtasks /query /tn PQB-Node /xml | findstr LogonType"
