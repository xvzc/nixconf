# netmode for Windows: switches this guest between IPv4 only (@ipv4@), IPv6
# only (@ipv6@) and dual stack; @mgmt@ stays up in every mode. The same modes
# as ./netmode.sh, on a guest whose NICs are named after their network.
# ./config.nix fills in the networks and the resolvers. Windows PowerShell 5.1.
#
# Windows keeps an adapter's enabled state and its DNS servers across reboots,
# so a mode needs no reapplying at boot; the mode file only records it.
param([string]$Mode = '')

$mgmt = '@mgmt@'
$ipv4 = '@ipv4@'
$ipv6 = '@ipv6@'
$dns4 = '@dns4@'
$dns6 = '@dns6@'
$modeFile = '@windowsModeFile@'

function Show-Usage {
  @'
Usage: netmode <mode>

  ipv4-only  @ipv4@ up, @ipv6@ down; DNS from @ipv4@ (@dns4@)
  ipv6-only  @ipv6@ up, @ipv4@ down; DNS64 (@dns6@)
  dual       both up; DNS64 (@dns6@)
  status     the mode, links, default routes and resolvers
  setup      bind IPv4 and IPv6 to their NICs only; once, from the setup

A mode is kept across reboots. @mgmt@ is never touched.
'@
}

# Adapters come up and down with their addresses, DHCP lease, RAs and routes.
function Set-Link([string]$name, [bool]$up) {
  if ($up) {
    Enable-NetAdapter -Name $name -Confirm:$false
  } else {
    Disable-NetAdapter -Name $name -Confirm:$false
  }
}

# Every name goes to $server alone, so dual stack too uses DNS64 only: one
# name resolution policy rule (NRPT) for the whole namespace, which overrides
# the NICs' servers (from DHCP or RAs). The NIC of $server's address family
# gets it as its server too.
function Set-Resolver([string]$server) {
  Get-DnsClientNrptRule | Where-Object { $_.Comment -eq 'netmode' } | ForEach-Object {
    Remove-DnsClientNrptRule -Name $_.Name -Force
  }
  Add-DnsClientNrptRule -Namespace '.' -NameServers $server -Comment 'netmode'
  if ($server.Contains(':')) { $name = $ipv6 } else { $name = $ipv4 }
  Set-DnsClientServerAddress -InterfaceAlias $name -ServerAddresses $server
  Clear-DnsClientCache
}

function Get-DefaultRoutes([int]$af) {
  if ($af -eq 4) {
    $family = 'IPv4'; $prefix = '0.0.0.0/0'
  } else {
    $family = 'IPv6'; $prefix = '::/0'
  }
  Get-NetRoute -AddressFamily $family -DestinationPrefix $prefix -ErrorAction SilentlyContinue
}

function Wait-DefaultRoute([int]$af, [string]$name, [int]$seconds) {
  for ($i = 0; $i -lt $seconds; $i++) {
    if (Get-DefaultRoutes $af | Where-Object { $_.InterfaceAlias -eq $name }) { return $true }
    Start-Sleep -Seconds 1
  }
  [Console]::Error.WriteLine("netmode: no IPv$af default route on $name after ${seconds}s")
  $false
}

function Test-NoDefaultRoute([int]$af) {
  $routes = Get-DefaultRoutes $af
  if ($routes) {
    [Console]::Error.WriteLine("netmode: unexpected IPv$af default route:")
    [Console]::Error.WriteLine(($routes | Format-Table -AutoSize | Out-String))
    return $false
  }
  $true
}

function Show-Status {
  $saved = Get-Content -Path $modeFile -ErrorAction SilentlyContinue
  if (-not $saved) { $saved = 'unset' }
  "mode: $saved"
  ''
  Get-NetAdapter -Name $ipv4, $ipv6 | Format-Table -AutoSize Name, Status, MacAddress | Out-String
  Get-NetIPAddress -InterfaceAlias $ipv4, $ipv6 -ErrorAction SilentlyContinue |
    Format-Table -AutoSize InterfaceAlias, IPAddress, PrefixLength, PrefixOrigin | Out-String
  'IPv4 default routes:'
  Get-DefaultRoutes 4 | Format-Table -AutoSize InterfaceAlias, NextHop, RouteMetric | Out-String
  'IPv6 default routes:'
  Get-DefaultRoutes 6 | Format-Table -AutoSize InterfaceAlias, NextHop, RouteMetric | Out-String
  'Resolver (NRPT):'
  Get-DnsClientNrptRule | Where-Object { $_.Comment -eq 'netmode' } |
    Format-Table -AutoSize Namespace, NameServers | Out-String
  'NIC resolvers:'
  Get-DnsClientServerAddress -InterfaceAlias $ipv4, $ipv6 -ErrorAction SilentlyContinue |
    Where-Object { $_.ServerAddresses } |
    Format-Table -AutoSize InterfaceAlias, AddressFamily, ServerAddresses | Out-String
}

# Each NIC carries one protocol: no IPv6 (RAs, link-local) on $mgmt and $ipv4,
# no IPv4 (DHCP, APIPA) on $ipv6. None registers its address in DNS.
function Invoke-Setup {
  Disable-NetAdapterBinding -Name $mgmt, $ipv4 -ComponentID ms_tcpip6
  Disable-NetAdapterBinding -Name $ipv6 -ComponentID ms_tcpip
  Set-DnsClient -InterfaceAlias $mgmt, $ipv4, $ipv6 -RegisterThisConnectionsAddress $false
  'netmode: set up'
}

switch ($Mode) {
  { $_ -in 'ipv4-only', 'ipv6-only', 'dual', 'setup' } { break }
  'status' { Show-Status; exit 0 }
  { $_ -in '', '-h', '--help', 'help' } { Show-Usage; exit 0 }
  default { [Console]::Error.WriteLine((Show-Usage)); exit 2 }
}

$principal = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  [Console]::Error.WriteLine('netmode: run as an administrator')
  exit 1
}

$ErrorActionPreference = 'Stop'

if ($Mode -eq 'setup') {
  try { Invoke-Setup } catch {
    [Console]::Error.WriteLine("netmode: setup failed: $_")
    exit 1
  }
  exit 0
}

# The new link comes up before the old one goes down.
try {
  switch ($Mode) {
    'ipv4-only' { Set-Link $ipv4 $true; Set-Link $ipv6 $false; Set-Resolver $dns4 }
    'ipv6-only' { Set-Link $ipv6 $true; Set-Link $ipv4 $false; Set-Resolver $dns6 }
    'dual' { Set-Link $ipv4 $true; Set-Link $ipv6 $true; Set-Resolver $dns6 }
  }
} catch {
  [Console]::Error.WriteLine("netmode: failed to switch to ${Mode}: $_")
  exit 1
}

# Kept even if the routes below fail to show: the IPv6 router may still be
# booting.
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $modeFile) | Out-Null
Set-Content -Path $modeFile -Value $Mode

$ErrorActionPreference = 'Continue'
# IPv6 waits longer: its route comes from an RA.
$ok = switch ($Mode) {
  'ipv4-only' { (Wait-DefaultRoute 4 $ipv4 30) -and (Test-NoDefaultRoute 6) }
  'ipv6-only' { (Wait-DefaultRoute 6 $ipv6 120) -and (Test-NoDefaultRoute 4) }
  'dual' { (Wait-DefaultRoute 4 $ipv4 30) -and (Wait-DefaultRoute 6 $ipv6 120) }
}
if (-not $ok) { exit 1 }
"netmode: $Mode"
