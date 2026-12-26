"""Логины, запись в Shikimori и общая очередь - на поддельном Shikimori, настоящие списки не трогаются.

  uv run tests/accounts.py [путь к animax.py]           проверки, около 10 с
  uv run tests/accounts.py [путь к animax.py] --serve   поднять сайт на 8811 (логины A, B, C, пароль - "pw" + логин)
"""
import http.client
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SERVE = "--serve" in sys.argv
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
SRC = os.path.abspath(ARGS[0] if ARGS else os.path.join(os.path.dirname(__file__), "..", "animax.py"))
PORT = int(os.environ.get("PORT", 8811))
FAKE = PORT + 1
DATA = tempfile.mkdtemp()

NAMES = {"52991": "Фрирен", "5114": "Стальной алхимик", "16498": "Атака титанов", "1": "Ковбой Бибоп"}
ANIME = {i: {"id": int(i), "name": "Title " + i, "russian": n, "score": "8.5", "kind": "tv", "status": "released", "episodes": 12,
             "episodes_aired": 12, "aired_on": "2023-01-01", "image": {"original": ""}} for i, n in NAMES.items()}
USERS = {"A": 101, "B": 102, "C": 103}
RATES = {}  # id записи -> запись
FAIL = {"down": False}
CALLS = []


class Shikimori(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def out(self, obj, code=200, headers=None):
        body = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(code)
        for k, v in {"Content-Type": "application/json", "Content-Length": str(len(body)), **(headers or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def who(self):
        tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        return next((u for u in USERS if tok.startswith("acc-" + u)), None)

    def handle_any(self):
        url = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        path, parts = url.path, url.path.strip("/").split("/")
        CALLS.append((self.command, path))
        if FAIL["down"]:
            return self.out({"error": "down"}, 503)
        if path == "/anime":  # YummyAnime
            return self.out({"response": [{"anime_id": 7, "remote_ids": {"shikimori_id": int(q["shikimori_ids"])}}] if q["shikimori_ids"] != "1" else []})
        if path == "/anime/7/videos":
            return self.out({"response": [{"data": {"dubbing": d}, "views": v} for d, v in (("Озвучка AniDUB", 5), ("Озвучка AniLibria", 40), ("Озвучка AniLibria", 30), ("Субтитры Crunchyroll", 9), ("Субтитры", 3))]})
        if parts[0] == "anime":  # MyAnimeList
            page = "Opening Theme <script>(eps 99)</script> #1 A <span>(eps 1-12)</span> #2 B <span>(eps 13-24)</span> (ep 25) Ending Theme (eps 7-9)".encode()
            self.send_response(200), self.send_header("Content-Length", str(len(page))), self.end_headers()
            return self.wfile.write(page)
        if path == "/oauth/authorize":
            sep = "&" if "?" in q["redirect_uri"] else "?"
            return self.out(None, 302, {"Location": q["redirect_uri"] + sep + urllib.parse.urlencode({"code": FAIL.get("as", "A"), "state": q["state"]})})
        if path == "/oauth/token":
            f = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
            if f.get("client_secret") != "secret":
                return self.out({"error": "invalid_client"}, 401)
            u = f["code"] if f["grant_type"] == "authorization_code" else f["refresh_token"].split("-")[1]
            return self.out({"access_token": f"acc-{u}-{time.time()}", "refresh_token": f"ref-{u}-{time.time()}", "expires_in": 86400})
        if path == "/api/users/whoami":
            return self.out({"id": USERS[self.who()], "nickname": self.who()})
        if path == "/api/graphql":
            hidden = [{"id": "777", "name": "Hidden", "russian": "Скрытое", "score": 7, "airedOn": {"date": "2025-10-01"}, "kind": "tv", "status": "released",
                       "episodes": 13, "episodesAired": 13, "description": "", "poster": None}] if "censored:false" in raw and "777" in raw else []
            return self.out({"data": {"animes": hidden, "genres": []}})
        if path.startswith("/api/v2/user_rates"):
            me = self.who()
            if self.command == "GET":
                return self.out([r for r in RATES.values() if str(r["user_id"]) == q["user_id"] and str(r["target_id"]) == q["target_id"]])
            if not me:
                return self.out({"error": "unauthorized"}, 401)
            f = json.loads(raw)["user_rate"] if raw else {}
            if self.command == "POST":
                rid = max(RATES, default=0) + 1
                RATES[rid] = {"id": rid, "episodes": 0, "status": "planned", "score": 0, **f}
                return self.out(RATES[rid], 201)
            rid = int(parts[-1])
            if RATES[rid]["user_id"] != USERS[me]:
                return self.out({"error": "forbidden"}, 403)
            if self.command == "DELETE":
                del RATES[rid]
                return self.out(None, 204)
            RATES[rid].update(f)
            if f.get("status") == "completed":
                RATES[rid]["episodes"] = 12
            return self.out(RATES[rid])
        if parts[1] == "users" and len(parts) == 3:
            nick = next((u for u in USERS if u.lower() == urllib.parse.unquote(parts[2]).lower()), None)
            return self.out({"id": USERS[nick], "nickname": nick, "avatar": ""} if nick else {"error": "404"}, 200 if nick else 404)
        if path.endswith("/anime_rates"):
            return self.out([{**r, "anime": ANIME[str(r["target_id"])]} for r in RATES.values() if str(r["user_id"]) == parts[2]])
        if path.endswith("/friends"):
            return self.out([])
        if path.endswith("/franchise"):
            return self.out({"nodes": []})
        if parts[1] == "animes" and len(parts) == 3:
            return self.out(ANIME[parts[2]]) if parts[2] in ANIME else self.out({"code": 404}, 404)
        rows = list(ANIME.values())
        if "ids" in q:
            rows = [ANIME[i] for i in q["ids"].split(",") if i in ANIME]
        if "search" in q:
            rows = [a for a in rows if urllib.parse.unquote(q["search"]).lower() in a["russian"].lower()]
        return self.out(rows)

    do_GET = do_POST = do_PATCH = do_DELETE = handle_any


os.environ.update(ANIMAX_DATA_DIR=DATA, ANIMAX_PORT=str(PORT), ANIMAX_SHIKIMORI_NICK="A", ANIMAX_PASSWORD="общий", ANIME_PASSWORD="общий")
if "server_site" in SRC or SRC.endswith("server.py"):  # копия сайта держит данные рядом с собой
    shutil.copy(SRC, DATA + "/server.py")
    for name in ("index.html", "hls.min.js"):
        shutil.copy(os.path.join(os.path.dirname(SRC), "site" if name == "hls.min.js" else ".", "index_site.html" if name == "index.html" else name), os.path.join(DATA, name))
    SRC = DATA + "/server.py"
spec = importlib.util.spec_from_file_location("srv", SRC)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.SHIKI_BASE = f"http://127.0.0.1:{FAKE}"
m.YUMMY_BASE = m.MAL_BASE = m.SHIKI_BASE
m.DEFAULT_NICK = "A"  # в копии сайта ник хозяина записан в самом файле
m.SOCKS_PROXIES = {k: None for k in m.SOCKS_PROXIES}
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", FAKE), Shikimori).serve_forever, daemon=True).start()
site = ThreadingHTTPServer(("127.0.0.1", PORT), m.AnimeHandler)
threading.Thread(target=site.serve_forever, daemon=True).start()

res = []


def ok(name, value):
    res.append(bool(value))
    print("+" if value else "-", name, flush=True)


def call(method, path, cookie="", body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    c.request(method, path if path.startswith("/anime") else "/anime/api" + path, json.dumps(body) if body is not None else None,
              {"Cookie": cookie, "Content-Type": "application/json"})
    r = c.getresponse()
    raw = r.read()
    setc = (r.getheader("Set-Cookie") or "").split(";")[0]
    try:
        data = json.loads(raw)
    except ValueError:
        data = raw
    return r.status, data, setc, r.getheader("Location") or ""


def login(name, pw):
    return call("POST", "/login", body={"login": name, "password": pw})


def rate(user, aid):
    return next(((r["status"], r["episodes"]) for r in RATES.values() if r["user_id"] == USERS[user] and str(r["target_id"]) == aid), None)


def until(fn, sec=6):
    end = time.time() + sec
    while time.time() < end and not fn():
        time.sleep(0.05)
    return fn()


# --- до логинов: общий пароль, как раньше
old = call("POST", "/login", body={"password": "общий"})[2]
if not SERVE:
    ok("без логинов общий пароль работает", call("GET", "/me", old)[1]["owner"] is True)
    ok("неверный пароль не пускает", login("", "нет")[0] == 403)
    call("POST", "/data/progress", old, {"id": "1", "title": "Ковбой Бибоп", "ep": "3", "time": 100, "duration": 1400})
for u in USERS:
    m.user_save(u, "pw" + u, u == "A")
threading.Thread(target=m._push_loop, daemon=True).start()

if SERVE:
    with m._shiki_auth_lock:
        m.write_private(m.SHIKI_AUTH_FILE, {"client": {"id": "id", "secret": "secret"}})
    RATES.update({1: {"id": 1, "user_id": 101, "target_id": 1, "status": "planned", "episodes": 0, "score": 0},
                  2: {"id": 2, "user_id": 102, "target_id": 1, "status": "planned", "episodes": 0, "score": 0},
                  3: {"id": 3, "user_id": 103, "target_id": 5114, "status": "planned", "episodes": 0, "score": 0}})
    RATES.update({4: {"id": 4, "user_id": 101, "target_id": 52991, "status": "completed", "episodes": 12, "score": 9},
                  5: {"id": 5, "user_id": 102, "target_id": 52991, "status": "completed", "episodes": 12, "score": 10},
                  6: {"id": 6, "user_id": 101, "target_id": 16498, "status": "planned", "episodes": 0, "score": 0}})
    print("готов", flush=True)
    threading.Event().wait(float(os.environ.get("SERVE_SEC", 600)))
    os._exit(0)

# --- логины и свои данные
ok("старый вход по общему паролю больше не действует", call("GET", "/me", old)[0] == 401)
ok("общий пароль без логина не пускает", login("", "общий")[0] == 403 and login("A", "общий")[0] == 403)
A, B = login("a", "pwA")[2], login("B", "pwB")[2]
me_a, me_b = call("GET", "/me", A)[1], call("GET", "/me", B)[1]
ok("логин в любом регистре, у каждого свой ник", me_a["settings"]["shikimori_nick"] == "A" and me_b["settings"]["shikimori_nick"] == "B" and me_b["login"] == "B")
ok("хозяин - только A", me_a["owner"] and not me_b["owner"])
ok("история хозяина на месте, у друга пусто", "1" in call("GET", "/data", A)[1]["history"] and not call("GET", "/data", B)[1]["history"])
call("POST", "/data/progress", B, {"id": "5114", "title": "x", "ep": "2", "time": 9, "duration": 99})
call("POST", "/data/settings", B, {"source_lang": "en"})
call("POST", "/data/favorite", B, {"id": "5114", "item": {"id": "5114"}})
da, db = call("GET", "/data", A)[1], call("GET", "/data", B)[1]
ok("запись друга не попадает хозяину", "5114" not in da["history"] and not da["favorites"] and "source_lang" not in da["settings"])
ok("и сохраняется у друга", "5114" in db["history"] and db["favorites"] and db["settings"]["source_lang"] == "en")
ok("ник, которого нет, не сохраняется", call("POST", "/data/settings", B, {"shikimori_nick": "нетакого"})[0] == 400)
ok("друзья по сайту видны в \"Вместе\" без настройки", {u["nick"] for u in call("GET", "/social", B)[1]["users"]} == {"A", "B", "C"})
bad = B[:-1] + ("0" if B[-1] != "0" else "1")
ok("поддельная кука не пускает", call("GET", "/me", bad)[0] == 401 and call("GET", "/me", B.replace("user%3AB", "x").replace(":b:", ":a:"))[0] == 401)
m.user_save("C", "pwC2", False)
ok("новый пароль работает, старый нет", login("C", "pwC")[0] == 403 and login("C", "pwC2")[0] == 200)
C = login("C", "pwC2")[2]
m.user_save("C", "pwC3", False)
ok("после смены пароля прежний вход закрыт", call("GET", "/me", C)[0] == 401)
C = login("C", "pwC3")[2]

# --- гость по ссылке
room = call("POST", "/room", A, {"key": "k", "member": "ma", "name": "A", "state": {"anime_id": "1", "ep": "1", "position": 0, "playing": True, "rate": 1}})[1]
guest = call("GET", f"/room/{room['id']}/join")[2]
ok("гость входит по ссылке, чужого ника не видит", call("GET", "/me", guest)[1] == {"authed": True, "guest": room["id"], "settings": {"shikimori_nick": ""}})
ok("гостю закрыты данные, очередь и запись в Shikimori", not call("GET", "/data", guest)[1]["history"] and call("GET", "/queue", guest)[0] == 403
   and call("POST", "/queue", guest, {"action": "add", "id": "1"})[0] == 403 and call("POST", "/shikimori/rate", guest, {"id": "1", "remove": True})[0] == 403
   and call("GET", "/shikimori/connect", guest)[0] == 403 and call("POST", "/data/progress", guest, {"id": "1"})[0] == 403)
ok("друг с логином по ссылке остаётся собой", call("GET", f"/room/{room['id']}/join", B)[2] == "" and call("GET", "/me", B)[1]["login"] == "B")
again = call("POST", "/room", B, {"id": room["id"], "key": "k2", "member": "mb", "name": "B", "state": {}})[1]
ok("поднять живую комнату второй раз - войти в неё", again["id"] == room["id"] and again["host"] == "ma")

# --- Shikimori
ok("без подключения статус не пишется", call("POST", "/shikimori/rate", A, {"id": "1", "status": "planned"})[0] == 400 and not RATES)
ok("ключи приложения меняет только хозяин", call("POST", "/shikimori/client", B, {"id": "x", "secret": "x"})[0] == 404)
call("POST", "/shikimori/client", A, {"id": "id", "secret": "не тот"})


def connect(cookie, as_user):
    FAIL["as"] = as_user
    to = call("GET", "/shikimori/connect", cookie)[3]
    c = http.client.HTTPConnection("127.0.0.1", FAKE, timeout=5)
    c.request("GET", to.split(str(FAKE), 1)[1])
    back = c.getresponse().getheader("Location")
    return back, back.split(str(PORT), 1)[1]


ok("неверный секрет - понятная ошибка", "Client" in urllib.parse.unquote(call("GET", connect(A, "A")[1], A)[3]))
call("POST", "/shikimori/client", A, {"id": "id", "secret": "secret"})
back = connect(A, "A")[1]
ok("чужая ссылка с кодом не подключает", "ok" not in call("GET", back, B)[3].split("=")[-1] and not call("GET", "/me", B)[1]["shiki"]["nick"])
ok("подключение", call("GET", back, A)[3].endswith("shiki=ok") and call("GET", "/me", A)[1]["shiki"]["nick"] == "A")
call("GET", connect(B, "B")[1], B)
ok("секреты не отдаются странице", all("secret" not in json.dumps(call("GET", p, A)[1]) and "acc-" not in json.dumps(call("GET", p, A)[1]) for p in ("/me", "/data")))
r = call("POST", "/shikimori/rate", A, {"id": "5114", "status": "planned"})[1]
ok("\"Хочу посмотреть\" создаёт запись", r["rate"]["status"] == "planned" and rate("A", "5114") == ("planned", 0))
call("POST", "/shikimori/rate", A, {"id": "5114", "status": "watching"})
ok("смена статуса правит ту же запись", rate("A", "5114")[0] == "watching" and len(RATES) == 1)
call("POST", "/shikimori/rate", A, {"id": "5114", "remove": True})
ok("удаление убирает запись", rate("A", "5114") is None)
ok("мусор не уходит", call("POST", "/shikimori/rate", A, {"id": "5114", "status": "x"})[0] == 400 and call("POST", "/shikimori/rate", A, {"id": "1/2", "status": "planned"})[0] == 400
   and call("POST", "/shikimori/rate", A, {"id": "5114"})[0] == 400)


def watch(cookie, aid, ep):
    call("POST", "/data/progress", cookie, {"id": aid, "title": "x", "ep": ep, "time": 1300, "duration": 1400, "mark_watched": True})


watch(A, "52991", "3")
ok("досмотрел 3-ю - на Shikimori \"смотрю\", 3 серии", until(lambda: rate("A", "52991") == ("watching", 3)))
ok("у друга список не тронут", rate("B", "52991") is None)
watch(A, "52991", "2")
time.sleep(0.4)
ok("назад счётчик не идёт", rate("A", "52991") == ("watching", 3))
watch(A, "52991", "12")
ok("последняя серия - \"просмотрено\"", until(lambda: rate("A", "52991") == ("completed", 12)))
watch(A, "52991", "4")
time.sleep(0.4)
ok("пересмотр законченного ничего не меняет", rate("A", "52991") == ("completed", 12))
until(lambda: not m.shiki_auth()["pending"]["owner"])
n = len(CALLS)
for _ in range(5):
    watch(A, "52991", "4")
time.sleep(0.4)
ok("та же серия повторно не отправляется", not [c for c in CALLS[n:] if "user_rates" in c[1]])
FAIL["down"] = True
watch(A, "16498", "1")
time.sleep(0.6)
FAIL["down"] = False
ok("Shikimori лежал - отметка сохранена", m.shiki_auth()["pending"]["owner"] == {"16498": 1} and "1" in call("GET", "/data", A)[1]["watched"]["16498"])
m._push_wake.set()
ok("и ушла, когда ожил", until(lambda: rate("A", "16498") == ("watching", 1)) and until(lambda: not m.shiki_auth()["pending"]["owner"]))
call("POST", "/data/settings", A, {"shiki_sync": False})
watch(A, "16498", "2")
time.sleep(0.4)
ok("отметки выключены - не отправляет", rate("A", "16498") == ("watching", 1))
with m._shiki_auth_lock:
    dbx = m.shiki_auth()
    dbx["tokens"]["owner"]["expires"] = 0
    m.write_private(m.SHIKI_AUTH_FILE, dbx)
n = len(CALLS)
ts = [threading.Thread(target=call, args=("POST", "/shikimori/rate", A, {"id": "16498", "episodes": 5})) for _ in range(6)]
[t.start() for t in ts], [t.join() for t in ts]
ok("просроченный токен обновляется один раз на все запросы", len([c for c in CALLS[n:] if c[1] == "/oauth/token"]) == 1 and rate("A", "16498") == ("watching", 5))

# --- очереди
with open(m.QUEUE_FILE, "w", encoding="utf-8") as f:  # прежний вид: одна очередь на всех
    json.dump({"1": {"id": "1", "russian": "Ковбой Бибоп", "episodes": 12, "status": "released", "by": "A", "at": 5, "votes": {"A": 1, "B": 1}}}, f)
q = call("GET", "/queue", A)[1]
ok("старая очередь перешла в \"Вместе\" на всех, оценки целы", [(x["name"], x["people"], x["items"][0]["votes"], x["items"][0]["state"]) for x in q["lists"]] == [("Вместе", ["A", "B", "C"], {"A": 1, "B": 1}, "next")])


def queue(ck, **body):
    s, d = call("POST", "/queue", ck, body)[:2]
    return (s, d, {x["id"]: x for x in d.get("lists", [])}.get(d.get("list")))


s, d, duo = queue(B, action="new", name="  Вечером   вдвоём ", people=["A", "B", "нет такого"])
D = duo["id"]
ok("новая очередь: название и состав", (duo["name"], duo["people"], duo["by"]) == ("Вечером вдвоём", ["A", "B"], "B"))
ok("без названия не создаётся", queue(B, action="new", name=" ", people=[])[0] == 400)
links = "вот https://shikimori.io/animes/z5114-fma и https://shikimori.one/animes/16498-attack-on-titanhttps://shikimori.io/animes/1 https://shikimori.io/animes/5114"
s, d, x = queue(B, action="add", list=D, text=links)
ok("ссылки пачкой: добавились 3, повтор не задвоился", d["added"] == 3 and [i["id"] for i in x["items"]] == ["5114", "16498", "1"] and all(i["votes"] == {"B": 1} for i in x["items"]))
s, d, x = queue(A, action="add", list=D, id="5114")
ok("уже в очереди - не затирает", d["added"] == 0 and d["already"] == 1 and x["items"][0]["by"] == "B")
ok("то же аниме в двух очередях независимо", queue(A, action="add", list="all", id="5114")[1]["added"] == 1)
s, d, x = queue(B, action="add", list=D, text="/animes/52991 /animes/777 /animes/999")
ok("скрытое на Shikimori тоже добавляется, лишнее посчитано", (d["added"], d["missed"]) == (2, 1) and next(i for i in x["items"] if i["id"] == "777")["russian"] == "Скрытое")
ok("и открывается", call("GET", "/anime/api/anime/777", B)[1].get("episodes_total") == 13)
ok("очередь без людей не создаётся", queue(B, action="new", name="x", people=[])[0] == 400)
ok("очередь без меня видна, и менять её можно", D in [i["id"] for i in call("GET", "/queue", C)[1]["lists"]] and queue(C, action="vote", list=D, id="1", vote=1)[0] == 200
   and queue(C, action="vote", list=D, id="1", vote=0)[0] == 200)
ok("своя очередь первой", [i["id"] for i in call("GET", "/queue", C)[1]["lists"]] == ["all", D])
codes = []
ts = [threading.Thread(target=lambda *z: codes.append(call(*z)[0]), args=("POST", "/queue", ck, {"action": "vote", "list": "all", "id": i, "vote": v})) for ck, v in ((A, 1), (B, 1), (C, -1)) for i in ("5114", "1")]
ts += [threading.Thread(target=lambda: codes.append(call("GET", "/queue", B)[0])) for _ in range(12)]
[t.start() for t in ts], [t.join() for t in ts]
q = call("GET", "/queue", C)[1]["lists"][0]
ok(f"голоса сразу от троих не теряются {sorted(set(codes))}", set(codes) == {200} and all(i["votes"] == {"A": 1, "B": 1, "C": -1} for i in q["items"]))
x = queue(A, action="vote", list="all", id="1", vote=0)[2]
ok("голос снимается", next(i for i in x["items"] if i["id"] == "1")["votes"] == {"B": 1, "C": -1})
ok("без ссылок - понятная ошибка", queue(A, action="add", list=D, text="просто текст")[0] == 400)
item = lambda lid, aid: next(i for x in call("GET", "/queue", A)[1]["lists"] if x["id"] == lid for i in x["items"] if i["id"] == aid)
queue(A, action="state", list=D, id="16498", state="watching", step=3)
ok("статус и серия ставятся вручную", (item(D, "16498")["state"], item(D, "16498")["ep"]) == ("watching", 3))
queue(A, action="state", list=D, id="16498", step=99)
ok("серий не больше, чем есть", item(D, "16498")["ep"] == 12)
ok("чужой статус не проходит", queue(A, action="state", list=D, id="16498", state="x")[0] == 400 and queue(A, action="state", list=D, id="16498", step="3")[0] == 400)
queue(A, action="state", list=D, id="16498", state="done")
ok("досмотрели", (item(D, "16498")["state"], item(D, "16498")["ep"]) == ("done", 12))

# серия двигается сама, когда смотрят в комнате
rid = call("POST", "/room", A, {"key": "k", "member": "m1", "name": "A", "state": {"anime_id": "5114", "ep": "1", "position": 0, "playing": True, "rate": 1}})[1]["id"]


def prog(ck, aid, ep, mark=True):
    call("POST", "/data/progress", ck, {"id": aid, "title": "x", "ep": ep, "time": 5, "duration": 99, "mark_watched": mark, "room": rid})


prog(A, "5114", "1")
ok("один в комнате - очередь стоит", item(D, "5114")["state"] == "next")
with m.room_get(rid)["cond"]:
    m.room_get(rid)["members"]["m2"] = {"name": "B", "user": "", "seen": time.time(), "last_post": time.time()}
prog(A, "5114", "2")
ok("гость без логина с именем друга не считается", item(D, "5114")["state"] == "next")
with m.room_get(rid)["cond"]:
    m.room_get(rid)["members"]["m1"]["user"] = "owner"
    m.room_get(rid)["members"]["m2"].update(user="b", away=True)
prog(A, "5114", "2")
ok("друг ушёл на другую страницу - тоже", item(D, "5114")["state"] == "next")
with m.room_get(rid)["cond"]:
    m.room_get(rid)["members"]["m2"]["away"] = False
prog(A, "5114", "2", False)
ok("начали вдвоём - \"смотрим\", серия ещё не засчитана", (item(D, "5114")["state"], item(D, "5114")["ep"]) == ("watching", 0))
prog(A, "5114", "2"), prog(B, "5114", "1")
ok("досмотрели - серия сдвинулась и назад не идёт", item(D, "5114")["ep"] == 2)
ok("очередь на троих, где то же аниме, не тронута: смотрят вдвоём", item("all", "5114")["ep"] == 0)
with m.room_get(rid)["cond"]:
    m.room_get(rid)["members"]["m2"]["user"] = "c"
prog(A, "5114", "9")
ok("смотрю с другим другом - очередь этой пары стоит", item(D, "5114")["ep"] == 2 and item("all", "5114")["ep"] == 9)
with m.room_get(rid)["cond"]:
    m.room_get(rid)["members"]["m2"]["user"] = "b"
x = queue(B, action="state", list=D, id="5114", state="watching", step=1)[2]
ok("\"+ серия\" считает от сервера", item(D, "5114")["ep"] == 3)
prog(B, "5114", "12")
ok("последняя серия - \"посмотрели\"", item(D, "5114")["state"] == "done")
prog(A, "16498", "1")
ok("досмотренное заново не открывается", item(D, "16498")["state"] == "done")
x = queue(B, action="edit", list=D, name="Наше", people=["B", "C"])[2]
ok("переименовали и сменили состав, оценка ушедшего снята", (x["name"], x["people"]) == ("Наше", ["B", "C"]) and all("A" not in i["votes"] for i in x["items"]))
x = queue(B, action="remove", list=D, id="1")[2]
ok("аниме убирается", "1" not in [i["id"] for i in x["items"]])
M1 = queue(A, action="new", name="Трое", people=["A", "B", "C"])[2]["id"]
M2 = queue(A, action="new", name="Двое", people=["A", "B"])[2]["id"]
queue(A, action="add", list=M1, text="/animes/5114 /animes/16498")
queue(B, action="vote", list=M1, id="5114", vote=1), queue(C, action="vote", list=M1, id="5114", vote=-1)
x = {i["id"]: i for i in queue(C, action="move", list=M1, id="5114", to=M2)[1]["lists"]}
ok("перенос: в старой нет, в новой есть, оценки её людей целы", [i["id"] for i in x[M1]["items"]] == ["16498"] and [(i["id"], i["votes"]) for i in x[M2]["items"]] == [("5114", {"A": 1, "B": 1})])
queue(A, action="add", list=M2, id="16498"), queue(A, action="state", list=M1, id="16498", state="watching", step=4)
x = {i["id"]: i for i in queue(A, action="move", list=M1, id="16498", to=M2)[1]["lists"]}
ok("перенос туда, где уже лежит: без дубля, серия не теряется", not x[M1]["items"] and [(i["state"], i["ep"]) for i in x[M2]["items"] if i["id"] == "16498"] == [("watching", 4)])
ok("перенос в пропавшую очередь - ошибка, аниме на месте", queue(A, action="move", list=M2, id="5114", to="нет")[0] == 400 and "5114" in [i["id"] for i in queue(A, action="move", list=M2, id="5114", to=M2)[2]["items"]])
ok("очередь удаляется", queue(C, action="delete", list=D)[0] == 200 and D not in [i["id"] for i in call("GET", "/queue", A)[1]["lists"]])

# оценка
r = call("POST", "/shikimori/rate", A, {"id": "16498", "score": 9})[1]["rate"]
ok("оценка уходит на Shikimori, статус прежний", r["score"] == 9 and next(x for x in RATES.values() if x["user_id"] == 101 and x["target_id"] == 16498)["score"] == 9 and rate("A", "16498")[0] == "watching")
ok("снять оценку у того, чего в списке нет, - ничего не создаёт", call("POST", "/shikimori/rate", A, {"id": "5114", "score": 0})[0] == 200 and rate("A", "5114") is None)
call("POST", "/shikimori/rate", A, {"id": "5114", "score": 7})
ok("оценка того, чего нет в списке, - просмотрено", rate("A", "5114")[0] == "completed")
FAIL["down"] = True
call("POST", "/data/settings", A, {"shiki_sync": True})
watch(A, "16498", "8")
until(lambda: "16498" in m.shiki_auth()["pending"]["owner"])
time.sleep(0.4)
FAIL["down"] = False
call("POST", "/shikimori/rate", A, {"id": "16498", "score": 8})
m._push_wake.set()
ok("оценка не отменяет отложенную серию", until(lambda: rate("A", "16498") == ("watching", 8)))
ok("оценка только 0-10", [call("POST", "/shikimori/rate", A, {"id": "16498", "score": z})[0] for z in (11, -1, "9", 5.5)] == [400] * 4)

# --- по замечаниям ревью
try:
    m.user_save("Owner", "x", False)
    ok("логин owner не заводится", False)
except ValueError:
    ok("логин owner не заводится", "owner" not in m.load_users())
ok("при подключённом Shikimori чужой ник не поставить", call("POST", "/data/settings", A, {"shikimori_nick": "B"})[0] == 400 and call("POST", "/data/settings", A, {"shikimori_nick": "a"})[0] == 200)
call("POST", "/data/settings", B, {"shiki_sync": True})
FAIL["down"] = True
watch(B, "5114", "4")
watch(B, "1", "2")
time.sleep(0.5)
FAIL["down"] = False
call("POST", "/shikimori/rate", B, {"id": "5114", "remove": True})
m._push_wake.set()
ok("удалённое вручную не возвращает отложенная отметка", until(lambda: rate("B", "1") == ("watching", 2)) and rate("B", "5114") is None)
FAIL["down"] = True
watch(B, "16498", "7")
time.sleep(0.5)
FAIL["down"] = False
call("GET", connect(B, "C")[1], B)
m._push_wake.set()
time.sleep(0.6)
ok("отложенное для одного аккаунта не уходит в другой", rate("C", "16498") is None and rate("B", "16498") is None and call("GET", "/me", B)[1]["shiki"]["nick"] == "C")
now = time.time()
rid = room["id"]
with m._rooms_lock:
    m._rooms[rid]["members"]["ma"]["conns"] = 1
ev = lambda kind, sent, **kw: call("POST", f"/room/{rid}/event", A, {"type": kind, "member": "ma", "name": "A", "ep": "1", "sent": sent, **kw})[1]["state"]
ev("rate", now + 0.2, rate=1.5)
st = ev("pause", now + 0.1, position=5)
ok("пауза, которую обогнала смена скорости, не теряется", st["playing"] is False and st["rate"] == 1.5)
ok("а опоздавшая старая скорость отбрасывается", ev("rate", now, rate=1.25)["rate"] == 1.5)
os.rename(m.USERS_FILE, m.USERS_FILE + ".x")
ok("файл логинов пропал - вход закрыт всем", [call("GET", "/data", ck)[0] for ck in (A, old, "")] == [401] * 3 and login("", "общий")[0] == 403 and login("A", "pwA")[0] == 403)
m.user_save("C", "pwC4", False)
ok("и логин можно завести заново", login("C", "pwC4")[0] == 200 and list(m.load_users()) == ["c"])
os.replace(m.USERS_FILE + ".x", m.USERS_FILE)
ok("вернулся - всё работает", call("GET", "/data", A)[0] == 200)

m.user_save("A", "pwA2", False)
A = login("A", "pwA2")[2]
ok("смена пароля хозяина не снимает с него роль", call("GET", "/me", A)[1].get("owner") is True and "1" in call("GET", "/data", A)[1]["history"])
call("POST", "/data/settings", A, {"shiki_sync": True})
call("POST", "/data/watched", A, {"id": "1", "ep": "5", "watched": True})
first = until(lambda: rate("A", "1") == ("watching", 5))
call("POST", "/data/watched", A, {"id": "1", "ep": "5", "watched": False})
call("POST", "/shikimori/rate", A, {"id": "1", "episodes": 4})
call("POST", "/data/watched", A, {"id": "1", "ep": "5", "watched": True})
ok("снял отметку и поставил снова - ушло ещё раз", first and until(lambda: rate("A", "1") == ("watching", 5)))
FAIL["down"] = True
watch(A, "52991", "12")
call("POST", "/data/watched", A, {"id": "1", "ep": "6", "watched": True})
until(lambda: "1" in m.shiki_auth()["pending"]["owner"])
fails = call("POST", "/shikimori/rate", A, {"id": "1", "status": "on_hold"})[0]
call("POST", "/data/watched", A, {"id": "1", "ep": "2", "watched": False})
ok("ручное изменение не прошло - отложенная серия цела", fails == 400 and m.shiki_auth()["pending"]["owner"].get("1") == 6)
call("POST", "/data/watched", A, {"id": "1", "ep": "6", "watched": False})
ok("сняли отметку с неё самой - не отправляется", until(lambda: "1" not in m.shiki_auth()["pending"]["owner"]))
FAIL["down"] = False

# --- отметка в очереди уходит на Shikimori тому, кто нажал
for x in [r for r in RATES.values() if r["target_id"] in (5114, 52991)]:
    del RATES[x["id"]]
m._pushed.clear()
call("GET", connect(B, "B")[1], B)
for ck in (A, B):
    call("POST", "/data/settings", ck, {"shiki_sync": True})
QS = queue(A, action="new", name="Отметки", people=["A", "B"])[2]["id"]
queue(A, action="add", list=QS, text="/animes/5114 /animes/52991")
queue(A, action="state", list=QS, id="5114", state="watching")
ok("\"Начали смотреть\" - на Shikimori \"смотрю\"", until(lambda: rate("A", "5114") == ("watching", 0)))
queue(A, action="state", list=QS, id="5114", state="watching", step=1), queue(A, action="state", list=QS, id="5114", state="watching", step=1)
ok("\"+ серия\" двигает и там", until(lambda: rate("A", "5114") == ("watching", 2)))
queue(A, action="state", list=QS, id="5114", state="watching", step=-1)
ok("\"−\" возвращает лишнюю", until(lambda: rate("A", "5114") == ("watching", 1)))
time.sleep(0.4)
ok("друга чужое нажатие не трогает", rate("B", "5114") is None)
queue(A, action="state", list=QS, id="5114", state="dropped")
ok("\"Бросили\" - брошено", until(lambda: rate("A", "5114") == ("dropped", 1)))
queue(A, action="state", list=QS, id="5114", state="watching")
ok("\"Вернуть\" - снова смотрю", until(lambda: rate("A", "5114") == ("watching", 1)))
queue(A, action="state", list=QS, id="5114", state="done")
ok("\"Досмотрели\" - просмотрено", until(lambda: rate("A", "5114") == ("completed", 12)))
queue(A, action="state", list=QS, id="5114", state="watching", step=-3), queue(A, action="state", list=QS, id="5114", state="dropped")
time.sleep(0.6)
ok("просмотренное очередь не портит", rate("A", "5114") == ("completed", 12))
call("POST", "/data/settings", B, {"shiki_sync": False})
queue(B, action="state", list=QS, id="52991", state="watching", step=2), queue(B, action="state", list=QS, id="52991", state="dropped")
time.sleep(0.6)
call("POST", "/data/settings", B, {"shiki_sync": True})
QA = queue(B, action="new", name="Без меня", people=["A"])[2]["id"]
queue(B, action="add", list=QA, id="52991"), queue(B, action="state", list=QA, id="52991", state="watching", step=2)
time.sleep(0.6)
ok("поправил очередь, где сам не смотришь, - свой Shikimori не тронут", rate("B", "52991") is None)
call("POST", "/data/settings", B, {"shiki_sync": False})
ok("отметки выключены - очередь на Shikimori не пишет", rate("B", "52991") is None)

# --- популярность озвучек и новые опенинги
x = call("GET", "/watch/extra?shikimori_id=52991", A)[1]
ok("озвучки: просмотры сложены и по убыванию", [(v["title"], v["type"], v["views"]) for v in x["voices"]] == [("AniLibria", "voice", 70), ("Crunchyroll", "sub", 9), ("AniDUB", "voice", 5)])
ok("новые опенинги: серии 1, 13, 25, эндинги и скрипты не считаются", x["openings"] == [1, 13, 25])
FAIL["down"] = True
ok("сайты лежат: пустой ответ, а не ошибка", call("GET", "/watch/extra?shikimori_id=5114", A)[:2] == (200, {"voices": [], "openings": [1]}) and call("GET", "/watch/extra?shikimori_id=52991", A)[1] == x)
FAIL["down"] = False
ok("и не запоминается", call("GET", "/watch/extra?shikimori_id=5114", A)[1]["voices"])

# Одно соединение на много запросов, как у Caddy: отказ не должен портить следующий запрос, он может быть чужим
def after_refusal(path, headers, body):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("POST", "/anime/api" + path, body, {"Content-Type": "application/json", **headers})
    first = c.getresponse()
    first.read()
    c.request("GET", "/anime/api/me", headers={"Cookie": A})
    second = c.getresponse()
    second.read()
    return first.status, second.status


long = json.dumps({"id": "1", "text": "x" * 500})
got = [after_refusal("/data/progress", {}, long), after_refusal("/logout", {}, long), after_refusal("/room/nope/event", {"Cookie": old}, long),
       after_refusal("/login", {}, "не json".encode()), after_refusal("/data/progress", {"Cookie": A}, "{битый".encode())]
ok(f"после отказа соединение исправно {got}", all(b == 200 for _, b in got))

print(f"\nИтого: {sum(res)} из {len(res)}")
sys.stdout.flush()
shutil.rmtree(DATA, ignore_errors=True)
os._exit(0 if all(res) else 1)
