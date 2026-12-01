# win-portproxy.ps1 - cloud/server-replica R1 front door (DD-15/DD-16). RUN BY THE USER in an elevated PowerShell.
# Forwards <ListenAddress>:{443,80,8888,8003} -> <WSL eth0 IP>:8120 (replica mux) and adds one inbound firewall
# rule that admits only the speaker. The WSL IP changes on WSL restart: it is resolved at run time, so re-run
# `-Action Add` after every WSL restart (owned entries are replaced in place, transactionally).
#   .\win-portproxy.ps1 -Action Show      # read-only
#   .\win-portproxy.ps1 -Action Add       # needs admin
#   .\win-portproxy.ps1 -Action Remove    # needs admin; removes OWNED entries only, then verifies they are gone
# Fail closed (R1-step2 offline safety hardening):
#  * Add runs every preflight check BEFORE any change; any failure = nothing changed (exit 1).
#  * Add creates the speaker-scoped firewall rule FIRST, verifies it in the ActiveStore (enabled, Allow, TCP,
#    local = ListenAddress, remote = Speaker only, exact ports), then adds the proxies, then verifies them.
#    Any error rolls back what THIS run did and verifies the restore (exit 1; exit 2 = rollback incomplete).
#  * Ownership: the rule is ours only with the Name+Group+Description marker; a proxy entry only with
#    listen = ListenAddress:<device port> and connectport = ReplicaPort. Foreign entries are reported, never touched.
#  * -AcceptOverlap: operator gate; proceed although other enabled inbound Allow rules overlap the device ports
#    with a remote scope wider than the speaker (they would admit other hosts too).
# NOT checkable from this script (operator gates): GPO/third-party firewall or AV filters, the Hyper-V/WSL
# firewall, that the process behind WSL:ReplicaPort is really the replica (only a TCP connect is tested), and
# that nothing else on the LAN can reach ListenAddress. Run -Action Show afterwards and re-check.
# Exit: 0 ok | 1 failed, host state unchanged or fully rolled back | 2 failed and rollback/removal INCOMPLETE.
param(
  [ValidateSet('Show','Add','Remove')][string]$Action = 'Show',
  [string]$ListenAddress = '192.168.50.10',
  [string]$Speaker = '192.168.50.64',
  [int]$ReplicaPort = 8120,
  [int[]]$DevicePorts = @(443, 80, 8888, 8003),
  [string]$Distro = '',
  [string]$WslIp = '',
  [switch]$AcceptOverlap
)
$ErrorActionPreference = 'Stop'
$RuleName   = 'baobao-replica-r1'
$RuleGroup  = 'baobao-replica-r1'
$RuleMarker = 'baobao-replica-r1: owned by scripts/device/win-portproxy.ps1 (cloud/server-replica DD-15)'
$AllowedPorts = @(443, 80, 8888, 8003)
$Ipv4Re = '^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)$'
$script:ExitCode = 0
$script:ResolvedWslIp = $null
$script:Warnings = New-Object System.Collections.Generic.List[string]

# ---- thin wrappers over the live system. The offline test harness overrides exactly these. ----
function Test-IsAdmin {
  $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
  return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}
function Get-WslIp {
  if ($WslIp) { return $WslIp }
  $a = @('-e', 'sh', '-c', "ip -4 -o addr show eth0 | awk '{print `$4}' | cut -d/ -f1")
  if ($Distro) { $a = @('-d', $Distro) + $a }
  $ip = (& wsl.exe @a | Out-String).Trim()
  if ($ip -notmatch $Ipv4Re) { throw "cannot resolve WSL eth0 IPv4 (got '$ip')" }
  return $ip
}
function Get-IphlpState {
  $s = Get-Service iphlpsvc
  $svcPid = 0
  try { $svcPid = [int](Get-CimInstance Win32_Service -Filter "Name='iphlpsvc'").ProcessId } catch { }
  return [pscustomobject]@{ Status = "$($s.Status)"; StartType = "$($s.StartType)"; Pid = $svcPid }
}
function Get-HostIPv4 { return @((Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue).IPAddress) }
function Get-Listeners {
  return @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
    [pscustomobject]@{ Address = "$($_.LocalAddress)"; Port = [int]$_.LocalPort; Pid = [int]$_.OwningProcess } })
}
function Test-TcpPort([string]$Ip, [int]$Port, [int]$TimeoutMs = 3000) {
  $c = New-Object Net.Sockets.TcpClient
  try {
    $iar = $c.BeginConnect($Ip, $Port, $null, $null)
    if (-not $iar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
    $c.EndConnect($iar); return $true
  } catch { return $false } finally { $c.Close() }
}

function Get-FwSvcState { return "$((Get-Service mpssvc).Status)" }
function Get-FwProfiles {
  return @(Get-NetFirewallProfile -PolicyStore ActiveStore | ForEach-Object {
    [pscustomobject]@{ Name = "$($_.Name)"; Enabled = "$($_.Enabled)"; DefaultInbound = "$($_.DefaultInboundAction)" } })
}
function Get-AllProxies {
  $lines = @(netsh interface portproxy show v4tov4)
  if ($LASTEXITCODE -ne 0) { throw "netsh portproxy show failed (rc $LASTEXITCODE)" }
  $out = @(); $seen = 0
  foreach ($l in $lines) {
    if ($l -match '\d+\.\d+\.\d+\.\d+' -or $l -match '^\s*\S+\s+\d+\s+\S+\s+\d+\s*$') { $seen++ }
    if ($l -match '^\s*(\d{1,3}(?:\.\d{1,3}){3}|\*)\s+(\d+)\s+(\d{1,3}(?:\.\d{1,3}){3})\s+(\d+)\s*$') {
      $out += [pscustomobject]@{ Listen = $Matches[1]; Port = [int]$Matches[2]; ConnectAddress = $Matches[3]; ConnectPort = [int]$Matches[4] }
    }
  }
  if ($seen -ne $out.Count) { throw "cannot parse every portproxy line ($seen with an address, $($out.Count) parsed); refusing to guess" }
  return $out
}
function Add-Proxy([int]$Port, [string]$ConnectAddress) {
  netsh interface portproxy add v4tov4 listenaddress=$ListenAddress listenport=$Port connectaddress=$ConnectAddress connectport=$ReplicaPort | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "portproxy add $Port failed (rc $LASTEXITCODE)" }
}
function Remove-Proxy([int]$Port) {
  netsh interface portproxy delete v4tov4 listenaddress=$ListenAddress listenport=$Port | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "portproxy delete $Port failed (rc $LASTEXITCODE)" }
}
function ConvertTo-FwDetail($r) {
  $a = $r | Get-NetFirewallAddressFilter -PolicyStore ActiveStore
  $p = $r | Get-NetFirewallPortFilter -PolicyStore ActiveStore
  return [pscustomobject]@{
    Name = "$($r.Name)"; Group = "$($r.Group)"; Description = "$($r.Description)"; Enabled = "$($r.Enabled)"
    Direction = "$($r.Direction)"; Action = "$($r.Action)"; Profile = "$($r.Profile)"; PrimaryStatus = "$($r.PrimaryStatus)"
    Protocol = "$($p.Protocol)"; LocalPort = @($p.LocalPort | ForEach-Object { "$_" })
    LocalAddress = @($a.LocalAddress | ForEach-Object { "$_" }); RemoteAddress = @($a.RemoteAddress | ForEach-Object { "$_" }) }
}
function Get-FwByName {  # every ActiveStore rule whose Name OR DisplayName is ours (owned or not)
  $seen = @{}; $out = @()
  $all = @(Get-NetFirewallRule -PolicyStore ActiveStore -Name $RuleName -ErrorAction SilentlyContinue) +
         @(Get-NetFirewallRule -PolicyStore ActiveStore -DisplayName $RuleName -ErrorAction SilentlyContinue)
  foreach ($r in $all) { if ($r -and -not $seen["$($r.Name)"]) { $seen["$($r.Name)"] = 1; $out += ConvertTo-FwDetail $r } }
  return $out
}
function Get-FwInboundEnabled {
  return @(Get-NetFirewallRule -PolicyStore ActiveStore -Enabled True -Direction Inbound | ForEach-Object { ConvertTo-FwDetail $_ })
}
function New-OwnedRule([string[]]$Remote, [string[]]$Local, [int[]]$Ports) {
  New-NetFirewallRule -Name $RuleName -DisplayName $RuleName -Group $RuleGroup -Description $RuleMarker `
    -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $Local -LocalPort $Ports -RemoteAddress $Remote `
    -Profile Any -Enabled True | Out-Null
}
function Remove-OwnedRule { Remove-NetFirewallRule -Name $RuleName -ErrorAction Stop }
function Show-State {
  Write-Host "== portproxy v4tov4 (all) =="
  netsh interface portproxy show v4tov4 | Out-Host
  Write-Host "== firewall rule $RuleName (ActiveStore) =="
  $r = Get-NetFirewallRule -PolicyStore ActiveStore -Name $RuleName -ErrorAction SilentlyContinue
  if ($r) {
    $r | Format-Table Name, Enabled, Direction, Action, PrimaryStatus, EnforcementStatus -AutoSize | Out-Host
    $r | Get-NetFirewallAddressFilter -PolicyStore ActiveStore | Format-Table RemoteAddress, LocalAddress -AutoSize | Out-Host
    $r | Get-NetFirewallPortFilter -PolicyStore ActiveStore | Format-Table Protocol, LocalPort -AutoSize | Out-Host
  } else { Write-Host "(absent)" }
  Write-Host "== firewall profiles =="
  Get-NetFirewallProfile -PolicyStore ActiveStore | Format-Table Name, Enabled, DefaultInboundAction -AutoSize | Out-Host
  Write-Host "== iphlpsvc / mpssvc =="
  Get-Service iphlpsvc, mpssvc | Format-Table Name, Status, StartType -AutoSize | Out-Host
}
function Wait-Short { Start-Sleep -Milliseconds 1000 }
function Norm-Addr([string]$s) { return (($s -replace '/(255\.255\.255\.255|32)$', '').Trim()) }
function Join-Sorted($v) { return ((@($v | ForEach-Object { "$_" }) | Sort-Object) -join ',') }
function Test-RuleOwned($d) { return ($d.Name -eq $RuleName -and $d.Group -eq $RuleGroup -and $d.Description -eq $RuleMarker) }
function Test-ProxyOwned($p) { return ($p.Listen -eq $ListenAddress -and ($DevicePorts -contains $p.Port) -and $p.ConnectPort -eq $ReplicaPort) }
function Test-PortHit($spec, [int]$port) {
  foreach ($s in @($spec)) {
    if ("$s" -eq 'Any') { return $true }
    if ("$s" -match '^(\d+)-(\d+)$') { if ($port -ge [int]$Matches[1] -and $port -le [int]$Matches[2]) { return $true } }
    elseif ("$s" -eq "$port") { return $true }
  }
  return $false
}
function Test-LocalAddrHit($addrs) {
  foreach ($a in @($addrs)) {
    $n = Norm-Addr "$a"
    if ($n -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { return $true }      # Any, subnet keyword, CIDR, range: assume it covers us
    if ($n -eq '0.0.0.0' -or $n -eq $ListenAddress) { return $true }
  }
  return $false
}
function Get-RuleProblems($d) {
  $e = @()
  if (-not (Test-RuleOwned $d)) { $e += 'rule is not marked as owned by this script' }
  if ($d.Enabled -ne 'True') { $e += "Enabled=$($d.Enabled)" }
  if ($d.Direction -ne 'Inbound') { $e += "Direction=$($d.Direction)" }
  if ($d.Action -ne 'Allow') { $e += "Action=$($d.Action)" }
  if ($d.Protocol -ne 'TCP') { $e += "Protocol=$($d.Protocol)" }
  if ((@($d.LocalAddress | ForEach-Object { Norm-Addr "$_" }) -join ',') -ne $ListenAddress) { $e += "LocalAddress=$(@($d.LocalAddress) -join ',')" }
  if ((@($d.RemoteAddress | ForEach-Object { Norm-Addr "$_" }) -join ',') -ne $Speaker) { $e += "RemoteAddress=$(@($d.RemoteAddress) -join ',') (want only $Speaker)" }
  if ((Join-Sorted $d.LocalPort) -ne (Join-Sorted $DevicePorts)) { $e += "LocalPort=$(@($d.LocalPort) -join ',')" }
  if ($d.PrimaryStatus -and $d.PrimaryStatus -ne 'OK') { $e += "PrimaryStatus=$($d.PrimaryStatus)" }
  return $e
}
function Test-Preflight {
  $err = New-Object System.Collections.Generic.List[string]
  $warn = New-Object System.Collections.Generic.List[string]
  $res = [pscustomobject]@{ Errors = $err; Warnings = $warn; Ip = $null; OwnedProxies = @(); OwnedRule = $null }
  # -- parameters
  if ($ListenAddress -notmatch $Ipv4Re -or $ListenAddress -match '^(0\.|127\.|255\.)') { $err.Add("ListenAddress '$ListenAddress' is not a specific LAN IPv4") }
  if ($Speaker -notmatch $Ipv4Re -or $Speaker -match '^(0\.|127\.|255\.)' -or $Speaker -eq $ListenAddress) { $err.Add("Speaker '$Speaker' is not a single remote IPv4 distinct from ListenAddress") }
  if ($ReplicaPort -lt 1024 -or $ReplicaPort -gt 65535) { $err.Add("ReplicaPort $ReplicaPort outside 1024-65535") }
  if (-not $DevicePorts -or @($DevicePorts | Where-Object { $AllowedPorts -notcontains $_ }).Count -gt 0 -or @($DevicePorts | Select-Object -Unique).Count -ne @($DevicePorts).Count) {
    $err.Add("DevicePorts must be a unique subset of $($AllowedPorts -join ',') (scope is not widened by parameter)") }
  if ($err.Count) { return $res }
  # -- privileges and services
  if (-not (Test-IsAdmin)) { $err.Add('not running as Administrator') }
  $ih = Get-IphlpState
  if ($ih.Status -ne 'Running') { $err.Add("IP Helper (iphlpsvc) is $($ih.Status); portproxy would not forward") }
  elseif ($ih.Pid -le 0) { $warn.Add('iphlpsvc PID unknown: listener ownership cannot be verified') }
  if ((Get-FwSvcState) -ne 'Running') { $err.Add('Windows Firewall service (mpssvc) is not Running; the speaker-scoped rule would not be enforced') }
  foreach ($p in @(Get-FwProfiles)) {
    if ($p.Enabled -ne 'True') { $err.Add("firewall profile $($p.Name) is not enabled (rule would not restrict remote hosts)") }
    if ($p.DefaultInbound -ne 'Block') { $err.Add("firewall profile $($p.Name) default inbound is $($p.DefaultInbound), not Block") }
  }
  if (@(Get-HostIPv4) -notcontains $ListenAddress) { $err.Add("ListenAddress $ListenAddress is not assigned to this host") }
  # -- existing proxies
  $prox = @(Get-AllProxies)
  foreach ($x in $prox) {
    if ($DevicePorts -contains $x.Port -and ($x.Listen -in @($ListenAddress, '*', '0.0.0.0'))) {
      if (Test-ProxyOwned $x) { $res.OwnedProxies += $x }
      else { $err.Add("foreign portproxy $($x.Listen):$($x.Port) -> $($x.ConnectAddress):$($x.ConnectPort) (not touched)") }
    }
  }
  # -- listeners
  foreach ($l in @(Get-Listeners)) {
    if (($DevicePorts -contains $l.Port) -and ($l.Address -in @($ListenAddress, '0.0.0.0', '::'))) {
      $own = @($res.OwnedProxies | Where-Object { $_.Port -eq $l.Port }).Count -gt 0
      if (-not ($own -and $ih.Pid -gt 0 -and $l.Pid -eq $ih.Pid)) { $err.Add("port $($l.Port) already listening on $($l.Address) (pid $($l.Pid)), not an owned portproxy") }
    }
  }
  # -- firewall: our name, then overlapping rules
  $byName = @(Get-FwByName)
  foreach ($d in $byName) {
    if (Test-RuleOwned $d) { $res.OwnedRule = $d } else { $err.Add("firewall rule '$($d.Name)' exists but is not owned by this script (not touched)") }
  }
  if ($byName.Count -gt 1) { $err.Add("$($byName.Count) firewall rules match $RuleName") }
  $over = @()
  foreach ($d in @(Get-FwInboundEnabled)) {
    if ($d.Name -eq $RuleName) { continue }
    if ($d.Protocol -notin @('TCP', 'Any', '6')) { continue }
    $hit = $false; foreach ($p in $DevicePorts) { if (Test-PortHit $d.LocalPort $p) { $hit = $true } }
    if (-not $hit -or -not (Test-LocalAddrHit $d.LocalAddress)) { continue }
    if ($d.Action -eq 'Allow') {
      if ((@($d.RemoteAddress | ForEach-Object { Norm-Addr "$_" }) -join ',') -ne $Speaker) { $over += "$($d.Name) remote=$(@($d.RemoteAddress) -join ',')" }
    } else { $warn.Add("enabled inbound Block rule '$($d.Name)' overlaps the device ports; it overrides our Allow") }
  }
  if ($over.Count) {
    $m = "enabled inbound Allow rule(s) overlap the device ports with a remote scope wider than the speaker: " + ($over -join '; ')
    if ($AcceptOverlap) { $warn.Add("-AcceptOverlap given: $m") } else { $err.Add($m + ' (re-run with -AcceptOverlap only after review)') }
  }
  # -- WSL target
  try { $ip = Get-WslIp } catch { $ip = $null; $err.Add("WSL IP: $($_.Exception.Message)") }
  if ($ip) {
    if ($ip -notmatch $Ipv4Re -or $ip -match '^(0\.|127\.|255\.)' -or $ip -eq $ListenAddress) { $err.Add("WSL IP '$ip' is not a usable forward target") }
    elseif (-not (Test-TcpPort $ip $ReplicaPort)) { $err.Add("replica not reachable at ${ip}:$ReplicaPort (start main.py --mux-port $ReplicaPort first)") }
    else { $res.Ip = $ip }
  }
  $warn.Add('operator gates not checkable here: GPO/third-party firewall or AV, Hyper-V/WSL firewall, that the process on the WSL port is the replica, LAN exposure of ' + $ListenAddress)
  return $res
}
function Get-OwnedProxyState { return @(Get-AllProxies | Where-Object { Test-ProxyOwned $_ }) }
function Format-Journal($j) { return (($j | ForEach-Object { $_.Kind + ':' + $_.Port }) -join ' ') }
function Invoke-Rollback($journal, $preProxies, $hadRule) {
  # undo ONLY what this run did, newest first; then verify the owned state equals the pre-run state
  $bad = New-Object System.Collections.Generic.List[string]
  for ($i = $journal.Count - 1; $i -ge 0; $i--) {
    $j = $journal[$i]
    try {
      switch ($j.Kind) {
        'proxy-added'   { Remove-Proxy $j.Port }
        'proxy-removed' { Add-Proxy $j.Port $j.Prev }
        'rule-created'  { Remove-OwnedRule }
      }
    } catch { $bad.Add("rollback $($j.Kind) $($j.Port): $($_.Exception.Message)") }
  }
  try {
    $now = @(Get-OwnedProxyState)
    foreach ($p in $DevicePorts) {
      $a = @($now | Where-Object { $_.Port -eq $p } | ForEach-Object { $_.ConnectAddress }) -join ','
      $b = @($preProxies | Where-Object { $_.Port -eq $p } | ForEach-Object { $_.ConnectAddress }) -join ','
      if ($a -ne $b) { $bad.Add("proxy $p after rollback = '$a', before = '$b'") }
    }
    $r = @(Get-FwByName | Where-Object { Test-RuleOwned $_ })
    if ((($r.Count -gt 0) -ne $hadRule)) { $bad.Add("firewall rule present=$($r.Count -gt 0) after rollback, before=$hadRule") }
  } catch { $bad.Add("rollback verification failed: $($_.Exception.Message)") }
  return $bad
}
function Invoke-Add {
  $pf = Test-Preflight
  foreach ($w in $pf.Warnings) { Write-Host "WARN: $w" }
  if ($pf.Errors.Count) {
    foreach ($e in $pf.Errors) { Write-Host "REFUSED: $e" }
    Write-Host 'Nothing was changed.'; return 1
  }
  $ip = $pf.Ip; $pre = @($pf.OwnedProxies); $hadRule = [bool]$pf.OwnedRule
  if ($pf.OwnedRule) {
    $pr = @(Get-RuleProblems $pf.OwnedRule)
    if ($pr.Count) { Write-Host "REFUSED: owned firewall rule exists but is wrong ($($pr -join '; ')); run -Action Remove first. Nothing was changed."; return 1 }
  }
  Write-Host "WSL eth0 = $ip ; forwarding ${ListenAddress}:{$($DevicePorts -join ',')} -> ${ip}:$ReplicaPort ; speaker-only $Speaker"
  $journal = New-Object System.Collections.ArrayList
  try {
    if (-not $hadRule) {   # firewall FIRST: the proxy never listens without the speaker-scoped rule in place
      New-OwnedRule @($Speaker) @($ListenAddress) $DevicePorts
      [void]$journal.Add([pscustomobject]@{ Kind = 'rule-created'; Port = 0; Prev = $null })
    }
    $fw = @(Get-FwByName)
    if ($fw.Count -ne 1) { throw "expected exactly 1 firewall rule named $RuleName after create, found $($fw.Count)" }
    $pr = @(Get-RuleProblems $fw[0]); if ($pr.Count) { throw "firewall rule not effective: $($pr -join '; ')" }
    foreach ($p in $DevicePorts) {
      $old = @($pre | Where-Object { $_.Port -eq $p }) | Select-Object -First 1
      if ($old -and $old.ConnectAddress -eq $ip) { continue }
      if ($old) { Remove-Proxy $p; [void]$journal.Add([pscustomobject]@{ Kind = 'proxy-removed'; Port = $p; Prev = $old.ConnectAddress }) }
      Add-Proxy $p $ip
      [void]$journal.Add([pscustomobject]@{ Kind = 'proxy-added'; Port = $p; Prev = $null })
    }
    Wait-Short
    $now = @(Get-OwnedProxyState)
    foreach ($p in $DevicePorts) {
      $x = @($now | Where-Object { $_.Port -eq $p })
      if ($x.Count -ne 1 -or $x[0].ConnectAddress -ne $ip) { throw "portproxy $p not as expected after add" }
    }
    $ih = Get-IphlpState
    foreach ($p in $DevicePorts) {
      $l = @(Get-Listeners | Where-Object { $_.Port -eq $p -and $_.Address -in @($ListenAddress, '0.0.0.0') })
      if ($l.Count -eq 0) { throw "nothing listening on ${ListenAddress}:$p after add" }
      if ($ih.Pid -gt 0 -and @($l | Where-Object { $_.Pid -ne $ih.Pid }).Count) { throw "port $p listener is not iphlpsvc (pid $($ih.Pid))" }
    }
  } catch {
    Write-Host "FAILED: $($_.Exception.Message)"
    Write-Host "rolling back: $(Format-Journal $journal)"
    $bad = @(Invoke-Rollback @($journal) $pre $hadRule)
    if ($bad.Count) { foreach ($b in $bad) { Write-Host "ROLLBACK INCOMPLETE: $b" }; Write-Host 'Run -Action Show; fix by hand or -Action Remove.'; return 2 }
    Write-Host 'Rollback verified: owned state equals the state before this run.'; return 1
  }
  Show-State
  Write-Host 'OK. Operator gates still open (see header): GPO/AV/Hyper-V firewall, LAN exposure, replica identity.'
  return 0
}
function Invoke-Remove {
  # removes OWNED entries only (rule marker; proxy listen=ListenAddress, device port, connectport=ReplicaPort), then verifies
  if (-not (Test-IsAdmin)) { Write-Host 'REFUSED: not running as Administrator. Nothing was changed.'; return 1 }
  $bad = New-Object System.Collections.Generic.List[string]
  $pre = @(Get-OwnedProxyState)
  $fw = @(Get-FwByName)
  foreach ($d in $fw) { if (-not (Test-RuleOwned $d)) { Write-Host "NOTE: firewall rule '$($d.Name)' is not owned by this script; left untouched" } }
  foreach ($x in @(Get-AllProxies)) {
    if ($DevicePorts -contains $x.Port -and -not (Test-ProxyOwned $x) -and ($x.Listen -in @($ListenAddress, '*', '0.0.0.0'))) {
      Write-Host "NOTE: foreign portproxy $($x.Listen):$($x.Port) -> $($x.ConnectAddress):$($x.ConnectPort) left untouched" }
  }
  foreach ($x in $pre) { try { Remove-Proxy $x.Port } catch { $bad.Add("remove proxy $($x.Port): $($_.Exception.Message)") } }
  if (@(Get-OwnedProxyState).Count -eq 0) {
    if (@($fw | Where-Object { Test-RuleOwned $_ }).Count -gt 0) { try { Remove-OwnedRule } catch { $bad.Add("remove rule: $($_.Exception.Message)") } }
  } else {
    $bad.Add('kept firewall rule because owned portproxy removal was incomplete')
  }
  try {
    if (@(Get-OwnedProxyState).Count) { $bad.Add('owned portproxy entries still present') }
    if (@(Get-FwByName | Where-Object { Test-RuleOwned $_ }).Count) { $bad.Add('owned firewall rule still present') }
  } catch { $bad.Add("verification failed: $($_.Exception.Message)") }
  if ($bad.Count) { foreach ($b in $bad) { Write-Host "REMOVE INCOMPLETE: $b" }; return 2 }
  Write-Host 'Removed owned entries and verified they are gone.'
  return 0
}

if ($MyInvocation.InvocationName -ne '.') {   # dot-sourcing (offline tests) only defines the functions
  try {
    switch ($Action) {
      'Show'   { Show-State; $script:ExitCode = 0 }
      'Add'    { $script:ExitCode = Invoke-Add }
      'Remove' { $script:ExitCode = Invoke-Remove; Show-State }
    }
  } catch { Write-Host "ERROR: $($_.Exception.Message)"; $script:ExitCode = 2 }
  exit $script:ExitCode
}
