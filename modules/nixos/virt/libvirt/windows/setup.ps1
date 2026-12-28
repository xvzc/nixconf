# Sets a `windows` image guest up, once, at the end of Windows Setup
# (SetupComplete.cmd, as SYSTEM), from guest.json next to it: see
# ./default.nix. Windows PowerShell 5.1.
#
# Each step is logged and may fail on its own; sshd starts last, so ssh
# answering means the guest is set up.

$ErrorActionPreference = 'Stop'
$logDir = 'C:\ProgramData\nixos-setup'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
Start-Transcript -Path (Join-Path $logDir 'setup.log') -Append | Out-Null

$guest = Get-Content -Raw -Path (Join-Path $PSScriptRoot 'guest.json') | ConvertFrom-Json
$failed = @()

function Step([string]$name, [scriptblock]$body) {
  try {
    & $body
    Write-Output "setup: ${name}: ok"
  } catch {
    Write-Output "setup: ${name}: FAILED: $_"
    $script:failed += $name
  }
}

# A random password nobody keeps: logins are by ssh key only.
function New-RandomPassword {
  $bytes = New-Object byte[] 24
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  # The suffix meets the complexity rules whatever the random part holds.
  ConvertTo-SecureString -AsPlainText -Force ([Convert]::ToBase64String($bytes) + 'aA1!')
}

Step 'network interfaces' {
  foreach ($i in $guest.interfaces) {
    $adapter = Get-NetAdapter | Where-Object { $_.MacAddress -eq $i.mac }
    if (-not $adapter) { throw "no adapter with MAC $($i.mac) ($($i.network))" }
    if ($adapter.Name -ne $i.network) {
      Rename-NetAdapter -Name $adapter.Name -NewName $i.network
    }
    if ($i.config -eq 'static') {
      Set-NetIPInterface -InterfaceAlias $i.network -AddressFamily IPv4 -Dhcp Disabled
      Get-NetIPAddress -InterfaceAlias $i.network -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Remove-NetIPAddress -Confirm:$false
      # No gateway and no DNS: this network gives neither.
      New-NetIPAddress -InterfaceAlias $i.network -AddressFamily IPv4 `
        -IPAddress $i.address -PrefixLength $i.prefixLength | Out-Null
      Set-DnsClient -InterfaceAlias $i.network -RegisterThisConnectionsAddress $false
    }
  }
}

Step 'accounts' {
  $user = $guest.user
  if (-not (Get-LocalUser -Name $user -ErrorAction SilentlyContinue)) {
    New-LocalUser -Name $user -Password (New-RandomPassword) `
      -PasswordNeverExpires -AccountNeverExpires | Out-Null
  }
  if (-not (Get-LocalGroupMember -Group Administrators -Member $user -ErrorAction SilentlyContinue)) {
    Add-LocalGroupMember -Group Administrators -Member $user
  }
  # Replaces the answer file's public one.
  Set-LocalUser -Name Administrator -Password (New-RandomPassword)
  # Administrators' ssh sessions get their full (elevated) token: netmode
  # and the tests change the network.
  New-ItemProperty -Force -Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' `
    -Name LocalAccountTokenFilterPolicy -PropertyType DWord -Value 1 | Out-Null
}

Step 'sshd' {
  if (-not (Get-Service -Name sshd -ErrorAction SilentlyContinue)) {
    # Not preinstalled: a Feature on Demand, from Windows Update (through
    # vmnat, whose DHCP may still be on its way).
    $done = $false
    for ($try = 1; -not $done; $try++) {
      try {
        Add-WindowsCapability -Online -Name 'OpenSSH.Server~~~~0.0.1.0' | Out-Null
        $done = $true
      } catch {
        if ($try -ge 5) { throw }
        Start-Sleep -Seconds 30
      }
    }
  }
  # The first start writes the default sshd_config.
  Start-Service sshd
  Stop-Service sshd
  $config = 'C:\ProgramData\ssh\sshd_config'
  $text = (Get-Content -Raw -Path $config) -replace '(?m)^#?\s*PasswordAuthentication\s+\S+', 'PasswordAuthentication no'
  [IO.File]::WriteAllText($config, $text)

  # Administrators' keys are read from here only, and only with these rights.
  $keys = 'C:\ProgramData\ssh\administrators_authorized_keys'
  [IO.File]::WriteAllText($keys, (($guest.authorizedKeys -join "`n") + "`n"))
  icacls.exe $keys /inheritance:r /grant 'Administrators:F' /grant 'SYSTEM:F' | Out-Null

  New-Item -Force -Path 'HKLM:\SOFTWARE\OpenSSH' | Out-Null
  New-ItemProperty -Force -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell -PropertyType String `
    -Value 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' | Out-Null

  # vmnet only, like the other guests.
  Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Disable-NetFirewallRule
  Get-NetFirewallRule -Name 'nixos-sshd-vmnet' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  $mgmt = ($guest.interfaces | Where-Object { $_.config -eq 'static' } | Select-Object -First 1).network
  New-NetFirewallRule -Name 'nixos-sshd-vmnet' -DisplayName 'OpenSSH (vmnet)' -Direction Inbound `
    -Protocol TCP -LocalPort 22 -InterfaceAlias $mgmt -Action Allow -Profile Any | Out-Null
  Set-Service -Name sshd -StartupType Automatic
}

Step 'netmode' {
  $dir = 'C:\ProgramData\netmode'
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  Copy-Item -Force -Path (Join-Path $PSScriptRoot 'netmode.ps1') -Destination $dir
  $path = [Environment]::GetEnvironmentVariable('Path', 'Machine')
  if (($path -split ';') -notcontains $dir) {
    [Environment]::SetEnvironmentVariable('Path', "$path;$dir", 'Machine')
  }
  & (Join-Path $dir 'netmode.ps1') setup
  if ($LASTEXITCODE) { throw "netmode setup: exit $LASTEXITCODE" }
  & (Join-Path $dir 'netmode.ps1') dual
  if ($LASTEXITCODE) { throw "netmode dual: exit $LASTEXITCODE" }
}

Step 'system' {
  # No automatic updates: no reboots or downloads during tests. The guest is
  # reinstalled when the evaluation expires anyway.
  $au = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
  New-Item -Force -Path $au | Out-Null
  New-ItemProperty -Force -Path $au -Name NoAutoUpdate -PropertyType DWord -Value 1 | Out-Null
  # The evaluation must be activated online within 10 days.
  cscript.exe //nologo C:\Windows\System32\slmgr.vbs /ato
}

Step 'start sshd' {
  Start-Service sshd
}

if ($failed.Count) {
  Write-Output "setup: failed steps: $($failed -join ', ')"
} else {
  Write-Output 'setup: done'
}
Set-Content -Path (Join-Path $logDir 'done') -Value ($failed -join "`n")
Stop-Transcript | Out-Null
