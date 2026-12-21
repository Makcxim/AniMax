<p align="center">
  <img src="static/icon.png" width="120" alt="AniMax">
</p>

<h1 align="center">AniMax</h1>

<p align="center">
  Свой сервис для просмотра аниме в браузере: Shikimori, русские и английские озвучки,<br>
  обход блокировок через ваши VPN-выходы. Один Python-файл и одна HTML-страница.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/frontend-1%20HTML%20file-7c5cff" alt="1 HTML file">
  <img src="https://img.shields.io/badge/RAM-%3C100%20MB-2ea043" alt="RAM">
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT">
</p>

<p align="center"><img src="docs/home.jpg" alt="Главная"></p>

## Что умеет

- **Shikimori.** Поиск, карточки с описанием и жанрами, ваш список по нику: что смотрите, что в планах и уже
  вышло, на какой серии остановились.
- **Вместе с друзьями.** Друзья подтягиваются с Shikimori или добавляются по нику. Фильтры: "хотим вместе",
  "друг посмотрел - я хочу", "я посмотрел - друг хочет", "только у меня".
- **Шесть источников с авто-выбором.** Kodik (десятки озвучек), AniLibria, AnimeGO (плеер Aniboom), Anime365
  (сотни переводов и субтитров), HiAnime и Miruro (английские, как в [ani-cli](https://github.com/pystardust/ani-cli)).
  В режиме "Авто" сервис берёт источник, который у вас чаще срабатывал, а если поток не пошёл, переходит к
  следующему.
- **Обход гео-блоков.** Видео сначала грузится прямо в браузер. Не вышло - сервер проксирует его через ваши
  выходы по очереди: VPN, сам сервер, домашний интернет. Что сработало для домена, запоминается на сутки.
- **Плеер.** Превью кадров при наведении на шкалу, отметки опенинга и эндинга, автопропуск (таймкоды
  источников и [AniSkip](https://aniskip.com)), кнопка следующей серии, скорость, картинка в картинке,
  переподключение после обрыва связи с того же места.
- **Своё.** История с позицией, избранное, плейлисты, громкость для каждого аниме, вход по паролю.

| Каталог | Плеер | Телефон |
|---|---|---|
| ![](docs/catalog.jpg) | ![](docs/player.jpg) | ![](docs/mobile.jpg) |

## Быстрый старт

```sh
git clone https://github.com/Makcxim/animax && cd animax
python3.12 -m venv venv && venv/bin/pip install -r requirements.txt
cp config.example.json config.json   # поменяйте пароль и выходы
venv/bin/python animax.py             # http://127.0.0.1:8790/anime/
```

Или в Docker: `docker compose up -d` (конфиг монтируется из `./config.json`, данные - в `./data`).

Наружу сервис стоит отдавать через reverse proxy с HTTPS: пример для Caddy - `deploy/Caddyfile.example`,
служба systemd - `deploy/animax.service`.

## Настройка

`config.json` рядом с `animax.py` (или путь в `ANIMAX_CONFIG`). Любое поле можно задать переменной окружения.

| Поле | Переменная | По умолчанию | Что это |
|---|---|---|---|
| `host` | `ANIMAX_HOST` | `127.0.0.1` | где слушать |
| `port` | `ANIMAX_PORT` | `8790` | порт |
| `base_path` | `ANIMAX_BASE_PATH` | `/anime` | путь сайта, `/` - корень домена |
| `password` | `ANIMAX_PASSWORD` | пусто | пароль входа; пусто - без пароля (только для локальной сети) |
| `shikimori_nick` | `ANIMAX_SHIKIMORI_NICK` | пусто | ник по умолчанию, меняется в настройках сайта |
| `data_dir` | `ANIMAX_DATA_DIR` | `./data` | история, избранное, ключ подписи ссылок |
| `exits` | - | один выход "Сервер" | выходы для запросов к источникам и потоков, по порядку перебора |

### Выходы

Каждый выход - это `{"id", "label", "socks"}`: `socks: null` - напрямую с сервера, `"127.0.0.1:1090"` - через
SOCKS5. В плеере они появятся в списке "Выход" в том же порядке, после "Браузера".

```json
"exits": [
  {"id": "vpn",    "label": "VPN",          "socks": "127.0.0.1:1090"},
  {"id": "server", "label": "Сервер",       "socks": null},
  {"id": "home",   "label": "Без VPN (дом)", "socks": "127.0.0.1:1091"}
]
```

Где взять SOCKS:

- **Другой свой сервер или VPN-узел** - `ssh -D`, шаблон службы `deploy/socks-exit@.service`.
- **Домашний интернет** - если источник пускает только IP вашей страны (Kodik отдаёт плеер только российским
  адресам). На домашнем ПК запускается `tools/home-exit`: маленький SOCKS с выходом через сетевую карту
  провайдера (работает и при включённом VPN в режиме TUN) и обратный ssh-туннель на сервер.

```sh
# Linux / macOS
SERVER=me@my-server BIND=192.168.0.10 tools/home-exit/home-exit.sh
# Windows
powershell -File tools\home-exit\home-exit.ps1 -Server me@my-server -Bind 192.168.0.10
```

Прокси сервера не открытый: он принимает только ссылки, подписанные самим сервером (HMAC), и только после входа.

## Источники

| Источник | Язык | Озвучки | Пропуск OP/ED | Как достаётся |
|---|---|---|---|---|
| Kodik | RU | десятки озвучек и субтитров | да | [AnimeParsers](https://github.com/YaNesyTortiK/AnimeParsers), токен ищется сам |
| AniLibria | RU | AniLibria | да | открытый API |
| AnimeGO | RU | 10-20 озвучек | AniSkip | AnimeParsers, плеер Aniboom |
| Anime365 | RU / EN | сотни переводов | - | API, только их встроенный плеер |
| HiAnime | EN | sub / dub | AniSkip | как в ani-cli 5.1 |
| Miruro | EN | sub / dub | AniSkip | как в ani-cli 5.2 |

## Как устроено

```
браузер ── index.html ──► animax.py ──► Shikimori API (карточки, списки, друзья)
   │                          │
   │  поток напрямую          ├──► источники (Kodik, AniLibria, ...) через выходы по очереди
   └──── или через ──────────►└──► /api/proxy: потоковая отдача, Range, переписывание m3u8
```

- `animax.py` - сервер на стандартной библиотеке Python плюс AnimeParsers для Kodik и AnimeGO.
- `static/index.html` - весь интерфейс, без сборки; hls.js с CDN.
- Данные - один `data.json` с атомарной записью.

## Планы

- [ ] Совместный просмотр с друзьями (синхронная пауза и перемотка)
- [ ] Уведомления о новых сериях из списка "Смотрю"
- [ ] Предзагрузка следующей серии
- [ ] Экспорт и импорт истории, избранного и плейлистов

## Отказ от ответственности

AniMax не хранит и не раздаёт видео. Он показывает в одном интерфейсе то, что сторонние сайты и так отдают
открыто. Ответственность за просмотр в вашей стране - на вас.
