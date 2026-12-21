"""SOCKS5-сервер (CONNECT, без авторизации) с исходящими соединениями через заданный сетевой интерфейс.

Исходящие сокеты и DNS-запросы привязаны к локальному адресу (--bind), поэтому трафик идёт мимо
VPN-клиента в режиме TUN и системных маршрутов. Вместе с обратным SSH-туннелем (reverse-socks.ps1 /
reverse-socks.sh) делает из любой машины upstream-прокси для AniMax: сервер ходит в интернет с её IP.

    python bind_socks.py --bind 192.168.0.10 --dns 192.168.0.1 --listen 127.0.0.1:1092
"""
import argparse
import random
import socket
import struct
import threading

_args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
_args.add_argument('--bind', required=True, help='локальный IP сетевой карты, через которую выходить')
_args.add_argument('--dns', default='192.168.1.1,1.1.1.1', help='DNS-серверы через запятую (запросы тоже с --bind)')
_args.add_argument('--listen', default='127.0.0.1:1092', help='где слушать SOCKS5')
ARGS = _args.parse_args()
LAN_IP = ARGS.bind
DNS = tuple(x.strip() for x in ARGS.dns.split(',') if x.strip())
LISTEN = (ARGS.listen.rpartition(':')[0], int(ARGS.listen.rpartition(':')[2]))


def resolve(name):
    try:
        socket.inet_aton(name)
        return name
    except OSError:
        pass
    qid = random.randint(0, 65535)
    query = struct.pack('>HHHHHH', qid, 256, 1, 0, 0, 0)
    query += b''.join(bytes([len(p)]) + p.encode() for p in name.rstrip('.').split('.')) + b'\0' + struct.pack('>HH', 1, 1)
    for server in DNS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((LAN_IP, 0))
            sock.settimeout(3)
            sock.sendto(query, (server, 53))
            data = sock.recv(4096)
        except OSError:
            continue
        finally:
            sock.close()
        count = struct.unpack('>H', data[6:8])[0]
        i = 12
        while data[i]:
            i += data[i] + 1
        i += 5
        for _ in range(count):
            if data[i] & 0xC0 == 0xC0:
                i += 2
            else:
                while data[i]:
                    i += data[i] + 1
                i += 1
            kind, _, _, length = struct.unpack('>HHIH', data[i:i + 10])
            i += 10
            if kind == 1:
                return socket.inet_ntoa(data[i:i + 4])
            i += length
    raise OSError(f'не резолвится {name}')


def pipe(src, dst):
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        for sock in (src, dst):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def recv_exact(sock, size):
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise OSError('обрыв')
        data += chunk
    return data


def handle(client):
    try:
        client.settimeout(30)
        _, methods = recv_exact(client, 2)
        recv_exact(client, methods)
        client.sendall(b'\x05\x00')
        _, cmd, _, atyp = recv_exact(client, 4)
        if atyp == 1:
            host = socket.inet_ntoa(recv_exact(client, 4))
        elif atyp == 3:
            host = recv_exact(client, recv_exact(client, 1)[0]).decode()
        else:
            client.sendall(b'\x05\x08\x00\x01' + b'\0' * 6)
            return
        port = struct.unpack('>H', recv_exact(client, 2))[0]
        if cmd != 1:
            client.sendall(b'\x05\x07\x00\x01' + b'\0' * 6)
            return
        try:
            remote = socket.create_connection((resolve(host), port), timeout=15, source_address=(LAN_IP, 0))
        except OSError:
            client.sendall(b'\x05\x04\x00\x01' + b'\0' * 6)
            return
        client.sendall(b'\x05\x00\x00\x01' + b'\0' * 6)
        client.settimeout(None)
        remote.settimeout(None)
        threading.Thread(target=pipe, args=(remote, client), daemon=True).start()
        pipe(client, remote)
    except OSError:
        pass
    finally:
        client.close()


server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(LISTEN)
server.listen(64)
while True:
    conn, _ = server.accept()
    threading.Thread(target=handle, args=(conn,), daemon=True).start()
