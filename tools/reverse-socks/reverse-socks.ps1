# Upstream-прокси для AniMax с Windows-машины: SOCKS5 (bind_socks.py) + обратный SSH-туннель (ssh -R) на сервер.
# Сервер получает SOCKS5 на 127.0.0.1:RemotePort и выходит в интернет с IP этой машины. Держит оба процесса живыми.
# Автозапуск при входе:
#   Register-ScheduledTask AniMaxReverseSocks -Action (New-ScheduledTaskAction powershell.exe `
#     '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\path\reverse-socks.ps1 -Server me@my-server -Bind 192.168.0.10') `
#     -Trigger (New-ScheduledTaskTrigger -AtLogOn) -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0)
param(
  [Parameter(Mandatory)] [string] $Server,         # ssh-адрес сервера AniMax: user@host или алиас из ~/.ssh/config
  [Parameter(Mandatory)] [string] $Bind,           # локальный IP интерфейса, через который выходить
  [string] $Dns = '192.168.1.1,1.1.1.1',
  [int] $LocalPort = 1092,                         # SOCKS на ПК
  [int] $RemotePort = 1091,                        # порт SOCKS5 на сервере - его указать в upstreams config.json
  [string] $SshPort = '22'
)
$dir = $PSScriptRoot
$log = Join-Path $dir 'reverse-socks.log'
$python = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = (Get-Command python.exe).Source }
$socks = $null
$ssh = $null
while ($true) {
  if (-not $socks -or $socks.HasExited) {
    $socks = Start-Process $python -ArgumentList "`"$dir\bind_socks.py`"", '--bind', $Bind, '--dns', $Dns, '--listen', "127.0.0.1:$LocalPort" `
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
