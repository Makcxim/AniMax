# Браузер для автотеста без окон: headless Edge на порту 9335, свой профиль, без звука
try { Invoke-RestMethod http://127.0.0.1:9335/json/version -TimeoutSec 2 | Out-Null; exit 0 } catch {}
Start-Process 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' -WindowStyle Hidden -ArgumentList '--headless=new',
  '--remote-debugging-port=9335', "--user-data-dir=$env:TEMP\animax-headless", '--mute-audio',
  '--autoplay-policy=no-user-gesture-required', '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
  '--disable-backgrounding-occluded-windows', '--no-first-run', 'about:blank'
