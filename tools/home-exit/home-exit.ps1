# Выход "без VPN" для AniMax с домашнего Windows-ПК: SOCKS (direct_socks.py) + обратный ssh-туннель на сервер.
# Держит оба процесса живыми. Запуск при входе:
#   Register-ScheduledTask AniMaxHomeExit -Action (New-ScheduledTaskAction powershell.exe `
#     '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\path\home-exit.ps1 -Server me@my-server -Bind 192.168.0.10') `
#     -Trigger (New-ScheduledTaskTrigger -AtLogOn) -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0)
param(
  [Parameter(Mandatory)] [string] $Server,         # ssh-адрес сервера AniMax: user@host или алиас из ~/.ssh/config
  [Parameter(Mandatory)] [string] $Bind,           # локальный IP сетевой карты провайдера
  [string] $Dns = '192.168.1.1,1.1.1.1',
  [int] $LocalPort = 1092,                         # SOCKS на ПК
  [int] $RemotePort = 1091,                        # SOCKS на сервере - его указать в exits config.json
  [string] $SshPort = '22'
)
$dir = $PSScriptRoot
$log = Join-Path $dir 'home-exit.log'
$python = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = (Get-Command python.exe).Source }
$socks = $null
$ssh = $null
while ($true) {
  if (-not $socks -or $socks.HasExited) {
    $socks = Start-Process $python -ArgumentList "`"$dir\direct_socks.py`"", '--bind', $Bind, '--dns', $Dns, '--listen', "127.0.0.1:$LocalPort" `
      -WindowStyle Hidden -PassThru
    Add-Content $log "$(Get-Date -Format s) socks pid $($socks.Id)"
  }
  if (-not $ssh -or $ssh.HasExited) {
    $ssh = Start-Process ssh.exe -ArgumentList '-N', '-p', $SshPort, '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
      '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2', '-o', 'ConnectTimeout=10',
      '-R', "127.0.0.1:${RemotePort}:127.0.0.1:$LocalPort", $Server -WindowStyle Hidden -PassThru
    Add-Content $log "$(Get-Date -Format s) ssh pid $($ssh.Id)"
  }
  Start-Sleep 5
}
