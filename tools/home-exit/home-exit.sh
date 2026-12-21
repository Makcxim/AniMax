#!/bin/sh
# Выход "без VPN" для AniMax с домашнего Linux/macOS: SOCKS (direct_socks.py) + обратный ssh-туннель на сервер.
#   SERVER=me@my-server BIND=192.168.0.10 ./home-exit.sh
# Для автозапуска - systemd --user или cron @reboot.
: "${SERVER:?укажи SERVER=user@host}" "${BIND:?укажи BIND=локальный IP карты}"
DNS="${DNS:-192.168.1.1,1.1.1.1}"; LOCAL_PORT="${LOCAL_PORT:-1092}"; REMOTE_PORT="${REMOTE_PORT:-1091}"
cd "$(dirname "$0")"
python3 direct_socks.py --bind "$BIND" --dns "$DNS" --listen "127.0.0.1:$LOCAL_PORT" &
trap 'kill $!' EXIT
while true; do
  ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=10 -o ServerAliveCountMax=2 \
    -o ConnectTimeout=10 -R "127.0.0.1:$REMOTE_PORT:127.0.0.1:$LOCAL_PORT" "$SERVER"
  sleep 5
done
