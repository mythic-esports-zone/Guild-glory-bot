#!/usr/bin/env python3
# ============================================================
#   dev Partho Glory  ::  app.py  ::  single file
#   Guild Glory Automation Panel
#   60 glory/match/bot | 4-bot squads (4v4 CS) | hard stop at 15k
#   Run: sudo apt install -y android-tools-adb
#        pip install fastapi uvicorn pillow
#        python app.py  ->  http://SERVER_IP:8000
# ============================================================
import asyncio, io, os, re, sqlite3, subprocess, time

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, FileResponse
from pydantic import BaseModel
from PIL import Image

BRAND        = "dev Partho Glory"
DB_PATH      = os.getenv("DB_PATH", "glory.db")
ADB_BIN      = os.getenv("ADB_BIN", "adb")
BOT_PREFIX   = os.getenv("BOT_PREFIX", "partho")

GLORY_PER_MATCH = int(os.getenv("GLORY_PER_MATCH", "60"))
BOT_TARGET      = int(os.getenv("BOT_TARGET", "15000"))
SQUAD_SIZE      = 4
BOTS_PER_MATCH  = SQUAD_SIZE * 2
DEFAULT_GUILD_TARGET = int(os.getenv("DEFAULT_GUILD_TARGET", "8"))
JOIN_WAIT       = int(os.getenv("JOIN_WAIT", "25"))
FF_PKGS         = ["com.dts.freefireth", "com.dts.freefiremax"]

TAP = {
    "cs_icon":       (0.885, 0.855),
    "create_squad":  (0.820, 0.930),
    "squad_slot_2":  (0.250, 0.520),
    "invite_tab":    (0.500, 0.330),
    "invite_first":  (0.500, 0.430),
    "invite_close":  (0.880, 0.180),
    "start_cs":      (0.880, 0.930),
    "confirm_start": (0.500, 0.780),
    "fire":          (0.905, 0.760),
    "store":         (0.800, 0.880),
    "buy_primary":   (0.300, 0.430),
    "close_store":   (0.930, 0.140),
    "result_ok":     (0.500, 0.880),
    "guild_icon":    (0.735, 0.930),
    "guild_search":  (0.500, 0.180),
    "guild_input":   (0.500, 0.120),
    "guild_apply":   (0.500, 0.820),
    "guild_back":    (0.060, 0.060),
    "ok_dialog":     (0.500, 0.620),
}
PIX = {
    "in_lobby": (0.500, 0.930, 240, 190,  60, 60),
    "in_match": (0.905, 0.760, 255, 255, 255, 70),
    "result":   (0.500, 0.880, 200, 200, 200, 90),
}
ROUND_SECONDS = 45
MATCH_ROUNDS  = 7

# ============================== DB ==============================
def db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init_db():
    c = db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS devices(id INTEGER PRIMARY KEY, serial TEXT UNIQUE,
        label TEXT, busy INTEGER DEFAULT 0, ok INTEGER DEFAULT 1, last_seen REAL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS guilds(id INTEGER PRIMARY KEY, name TEXT, guild_uid TEXT,
        region TEXT DEFAULT 'BD', active INTEGER DEFAULT 0, bot_target INTEGER DEFAULT 8,
        created_at REAL);
    CREATE TABLE IF NOT EXISTS bots(id INTEGER PRIMARY KEY, name TEXT UNIQUE,
        guild_id INTEGER, device_id INTEGER, state TEXT DEFAULT 'idle',
        matches INTEGER DEFAULT 0, glory_est INTEGER DEFAULT 0,
        day TEXT, joined_at REAL, updated_at REAL);
    CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, ts REAL, level TEXT, msg TEXT);
    CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
    """)
    c.commit(); c.close()

init_db()

def logev(msg, level="info"):
    try:
        c = db(); c.execute("INSERT INTO logs(ts,level,msg) VALUES(?,?,?)",
                            (time.time(), level, msg)); c.commit()
        c.execute("DELETE FROM logs WHERE id NOT IN (SELECT id FROM logs ORDER BY id DESC LIMIT 300)")
        c.commit(); c.close()
    except Exception:
        pass

# ============================== ADB ==============================
_res = {}

def adb(serial, *args, timeout=30):
    try:
        return subprocess.run([ADB_BIN, "-s", serial, *args],
                              capture_output=True, timeout=timeout).stdout
    except Exception:
        return b""

def sh(serial, cmd, timeout=30):
    return adb(serial, "shell", cmd, timeout=timeout)

def resolution(serial):
    if serial in _res: return _res[serial]
    m = re.search(r"(\d+)x(\d+)", sh(serial, "wm size").decode(errors="ignore"))
    _res[serial] = (int(m.group(1)), int(m.group(2))) if m else (1280, 720)
    return _res[serial]

def tap_n(serial, key):
    x, y = TAP[key]; w, h = resolution(serial)
    sh(serial, f"input tap {int(x*w)} {int(y*h)}")

def swipe_n(serial, a, b, ms=180):
    x1, y1 = TAP[a]; x2, y2 = TAP[b]; w, h = resolution(serial)
    sh(serial, f"input swipe {int(x1*w)} {int(y1*h)} {int(x2*w)} {int(y2*h)} {ms}")

def shot(serial):
    try:
        return Image.open(io.BytesIO(adb(serial, "exec-out", "screencap -p", timeout=40))).convert("RGB")
    except Exception:
        return None

def probe(serial, name):
    img = shot(serial)
    if not img: return False
    x, y, r, g, b, tol = PIX[name]
    px = img.getpixel((int(x*img.width), int(y*img.height)))
    return all(abs(px[i] - v) <= tol for i, v in enumerate((r, g, b)))

async def wait_state(serial, name, timeout=40, poll=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if probe(serial, name): return True
        await asyncio.sleep(poll)
    return False

def connect(serial):
    if ":" in serial:
        subprocess.run([ADB_BIN, "connect", serial], capture_output=True, timeout=20)
    out = subprocess.run([ADB_BIN, "devices"], capture_output=True, timeout=20).stdout.decode(errors="ignore")
    return serial in out and "offline" not in out.split(serial)[-1][:12]

# ============================ DEVICES / BOTS ============================
def claim_device():
    c = db()
    r = c.execute("SELECT id,serial FROM devices WHERE busy=0 AND ok=1 ORDER BY id LIMIT 1").fetchone()
    if not r: c.close(); return None
    c.execute("UPDATE devices SET busy=1 WHERE id=?", (r["id"],)); c.commit(); c.close()
    return r

def release_device(did):
    if did is None: return
    c = db(); c.execute("UPDATE devices SET busy=0 WHERE id=?", (did,)); c.commit(); c.close()

def next_bot_name(c):
    n = c.execute("SELECT COUNT(*) FROM bots").fetchone()[0] + 1
    while c.execute("SELECT 1 FROM bots WHERE name=?", (f"{BOT_PREFIX}{n}",)).fetchone():
        n += 1
    return f"{BOT_PREFIX}{n}"

def spawn_bots(guild_id, count):
    made = []
    for _ in range(count):
        dev = claim_device()
        if not dev: break
        c = db(); name = next_bot_name(c)
        c.execute("INSERT INTO bots(name,guild_id,device_id,state,day,joined_at,updated_at) "
                  "VALUES(?,?,?,'joining',?,?,?)",
                  (name, guild_id, dev["id"], time.strftime("%Y-%m-%d"), time.time(), time.time()))
        c.commit(); c.close()
        made.append(name)
        logev(f"{name} spawned -> guild {guild_id}")
    return made

def set_bot(bid, **kw):
    if not kw: return
    kw["updated_at"] = time.time()
    c = db()
    c.execute("UPDATE bots SET " + ", ".join(f"{k}=?" for k in kw) + " WHERE id=?",
              (*kw.values(), bid))
    c.commit(); c.close()

# ============================ GUILD JOIN ============================
def launch_ff(serial):
    for p in FF_PKGS:
        if sh(serial, f"pm list packages {p}").decode(errors="ignore").strip():
            sh(serial, f"monkey -p {p} -c android.intent.category.LAUNCHER 1")
            return p
    return None

async def join_guild(bot_id, serial, uid):
    for attempt in range(3):
        set_bot(bot_id, state="joining")
        launch_ff(serial)
        await asyncio.sleep(25)
        await wait_state(serial, "in_lobby", 90)
        tap_n(serial, "guild_icon");     await asyncio.sleep(3)
        tap_n(serial, "guild_search");   await asyncio.sleep(2)
        tap_n(serial, "guild_input");    await asyncio.sleep(1.5)
        sh(serial, f"input text {uid}"); await asyncio.sleep(1.5)
        tap_n(serial, "guild_apply");    await asyncio.sleep(3)
        tap_n(serial, "ok_dialog");      await asyncio.sleep(2)
        tap_n(serial, "guild_back");     await asyncio.sleep(2)
        await asyncio.sleep(JOIN_WAIT)
        set_bot(bot_id, state="idle", joined_at=time.time())
        logev(f"bot {bot_id} joined guild {uid} (try {attempt+1})", "ok")
        return True
    set_bot(bot_id, state="join_failed")
    logev(f"bot {bot_id} JOIN FAILED on guild {uid}", "err")
    return False

# ============================ MATCH ENGINE ============================
async def run_squad(squad, aggressive):
    ser = squad[0]["serial"]
    try:
        await wait_state(ser, "in_lobby", 60)
        tap_n(ser, "cs_icon"); await asyncio.sleep(2)
        tap_n(ser, "create_squad"); await asyncio.sleep(2.5)
        for _ in range(len(squad) - 1):
            tap_n(ser, "squad_slot_2"); await asyncio.sleep(1.2)
            tap_n(ser, "invite_tab");   await asyncio.sleep(1.2)
            tap_n(ser, "invite_first"); await asyncio.sleep(1.0)
            tap_n(ser, "invite_close"); await asyncio.sleep(1.0)
        for b in squad[1:]:
            set_bot(b["id"], state="accepted")
        await asyncio.sleep(3)
        tap_n(ser, "start_cs"); await asyncio.sleep(1.5)
        tap_n(ser, "confirm_start")
        if not await wait_state(ser, "in_match", 90):
            return False
        for _ in range(MATCH_ROUNDS):
            for _ in range(4):
                tap_n(ser, "fire"); await asyncio.sleep(0.35)
            if aggressive:
                swipe_n(ser, "fire", "fire", 120)
            await asyncio.sleep(ROUND_SECONDS / 6)
        await wait_state(ser, "result", 120)
        tap_n(ser, "result_ok")
        return True
    except Exception:
        return False

async def run_match(rows):
    a, b = rows[:SQUAD_SIZE], rows[SQUAD_SIZE:]
    for r in rows:
        set_bot(r["id"], state="in_match")
    res = await asyncio.gather(run_squad(a, True), run_squad(b, False),
                               return_exceptions=True)
    played = all(x is True for x in res)
    for r in rows:
        c = db()
        c.execute("UPDATE bots SET matches=matches+1, glory_est=glory_est+? WHERE id=?",
                  (GLORY_PER_MATCH if played else 0, r["id"]))
        row = c.execute("SELECT glory_est FROM bots WHERE id=?", (r["id"],)).fetchone()
        c.commit(); c.close()
        if row["glory_est"] >= BOT_TARGET:
            set_bot(r["id"], state="done")
            logev(f"{r['name']} reached {row['glory_est']} glory -> DONE", "ok")
        else:
            set_bot(r["id"], state="idle")
        release_device(r["device_id"])
    if not played:
        logev("match failed to start (squad/lobby timeout)", "err")
    return played

# ============================ SCHEDULER ============================
_running = set()
_joining = set()

async def _join_wrap(bid, serial, uid):
    try: await join_guild(bid, serial, uid)
    finally: _joining.discard(bid)

async def _wrap(rows, key):
    try: await run_match(rows)
    finally: _running.discard(key)

def daily_reset():
    c = db()
    today = time.strftime("%Y-%m-%d")
    last = c.execute("SELECT v FROM meta WHERE k='day'").fetchone()
    if last and last["v"] == today:
        c.close(); return
    c.execute("INSERT INTO meta(k,v) VALUES('day',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (today,))
    c.execute("UPDATE bots SET matches=0, glory_est=0, day=?, state='idle' "
              "WHERE state NOT IN ('in_match','joining')", (today,))
    c.commit(); c.close()
    logev("daily reset done")

async def scheduler():
    while True:
        try:
            daily_reset()
            c = db()
            for g in c.execute("SELECT * FROM guilds WHERE active=1").fetchall():
                live = c.execute("SELECT COUNT(*) FROM bots WHERE guild_id=? AND state!='done'",
                                 (g["id"],)).fetchone()[0]
                free_dev = c.execute("SELECT COUNT(*) FROM devices WHERE busy=0 AND ok=1").fetchone()[0]
                need = min(g["bot_target"] - live, free_dev)
                if need > 0:
                    spawn_bots(g["id"], need)

                for jb in c.execute(
                    "SELECT b.id, d.serial FROM bots b JOIN devices d ON d.id=b.device_id "
                    "WHERE b.guild_id=? AND b.state IN ('joining','join_failed') LIMIT 4",
                    (g["id"],)).fetchall():
                    if jb["id"] in _joining: continue
                    _joining.add(jb["id"])
                    asyncio.create_task(_join_wrap(jb["id"], jb["serial"], g["guild_uid"]))

                pool = c.execute(
                    "SELECT b.id,b.name,b.device_id,b.glory_est,d.serial FROM bots b "
                    "JOIN devices d ON d.id=b.device_id "
                    "WHERE b.guild_id=? AND b.state='idle' AND d.ok=1 AND b.glory_est<? LIMIT ?",
                    (g["id"], BOT_TARGET, BOTS_PER_MATCH)).fetchall()
                if len(pool) < BOTS_PER_MATCH: continue
                key = tuple(sorted(x["id"] for x in pool))
                if key in _running: continue
                _running.add(key)
                asyncio.create_task(_wrap([dict(x) for x in pool], key))
            c.close()
        except Exception as e:
            logev(f"scheduler: {e}", "err")
        await asyncio.sleep(5)

# ============================== API ==============================
class DevIn(BaseModel):
    serial: str
    label: str = ""

class GuildIn(BaseModel):
    name: str
    guild_uid: str
    region: str = "BD"
    bot_target: int = DEFAULT_GUILD_TARGET

class SpawnIn(BaseModel):
    guild_id: int
    count: int = 8

app = FastAPI(title=BRAND)

@app.on_event("startup")
async def _startup():
    asyncio.create_task(scheduler())
    logev(f"{BRAND} panel started")

@app.get("/app.py")
async def download():
    return FileResponse(__file__, filename="app.py", media_type="text/plain")

@app.post("/api/devices")
async def add_device(d: DevIn):
    ok = connect(d.serial)
    c = db()
    c.execute("INSERT INTO devices(serial,label,ok,last_seen) VALUES(?,?,?,?) "
              "ON CONFLICT(serial) DO UPDATE SET ok=excluded.ok,label=excluded.label",
              (d.serial, d.label, 1 if ok else 0, time.time()))
    c.commit(); c.close()
    logev(f"device {d.serial} {'connected' if ok else 'ADD FAILED'}", "ok" if ok else "err")
    return {"connected": ok}

@app.delete("/api/devices/{did}")
async def del_device(did: int):
    c = db(); c.execute("DELETE FROM devices WHERE id=?", (did,)); c.commit(); c.close()
    return {"ok": True}

@app.post("/api/guilds")
async def add_guild(g: GuildIn):
    c = db()
    c.execute("INSERT INTO guilds(name,guild_uid,region,bot_target,created_at) VALUES(?,?,?,?,?)",
              (g.name, g.guild_uid, g.region, g.bot_target, time.time()))
    c.commit(); gid = c.execute("SELECT last_insert_rowid() AS i").fetchone()["i"]; c.close()
    logev(f"guild {g.name} added (uid {g.guild_uid})")
    return {"guild_id": gid}

@app.post("/api/guilds/{gid}/toggle")
async def toggle_guild(gid: int):
    c = db(); c.execute("UPDATE guilds SET active=1-active WHERE id=?", (gid,)); c.commit()
    r = c.execute("SELECT active,name FROM guilds WHERE id=?", (gid,)).fetchone(); c.close()
    logev(f"guild {r['name']} -> {'ACTIVE' if r['active'] else 'paused'}")
    return {"active": r["active"]}

@app.post("/api/spawn")
async def spawn(s: SpawnIn):
    return {"spawned": len(spawn_bots(s.guild_id, s.count))}

@app.post("/api/bots/{bid}/idle")
async def bot_idle(bid: int):
    set_bot(bid, state="idle")
    logev(f"bot {bid} manually requeued")
    return {"ok": True}

@app.post("/api/bots/reset")
async def reset_bots():
    c = db()
    c.execute("UPDATE bots SET glory_est=0, matches=0, state='idle' WHERE state='done'")
    c.commit(); c.close()
    logev("finished bots requeued")
    return {"ok": True}

@app.delete("/api/bots/{bid}")
async def del_bot(bid: int):
    c = db(); r = c.execute("SELECT device_id FROM bots WHERE id=?", (bid,)).fetchone()
    c.execute("DELETE FROM bots WHERE id=?", (bid,)); c.commit(); c.close()
    if r: release_device(r["device_id"])
    return {"ok": True}

@app.get("/api/log")
async def get_log():
    c = db()
    rows = [dict(x) for x in c.execute(
        "SELECT ts,level,msg FROM logs ORDER BY id DESC LIMIT 80").fetchall()]
    c.close()
    return {"logs": rows}

@app.get("/api/state")
async def state():
    c = db()
    devs  = [dict(x) for x in c.execute("SELECT * FROM devices").fetchall()]
    gs    = [dict(x) for x in c.execute("SELECT * FROM guilds").fetchall()]
    bots  = [dict(x) for x in c.execute("SELECT b.*, d.serial FROM bots b "
              "LEFT JOIN devices d ON d.id=b.device_id ORDER BY b.id DESC LIMIT 500").fetchall()]
    tot   = c.execute("SELECT COALESCE(SUM(glory_est),0) g, COALESCE(SUM(matches),0) m FROM bots").fetchone()
    st    = {r["state"]: r["n"] for r in c.execute(
        "SELECT state, COUNT(*) n FROM bots GROUP BY state").fetchall()}
    c.close()
    return {"devices": devs, "guilds": gs, "bots": bots, "states": st,
            "total_glory_est": tot["g"], "total_matches": tot["m"], "target": BOT_TARGET}

@app.get("/", response_class=HTMLResponse)
async def index():
    return HTML.replace("__TARGET__", f"{BOT_TARGET:,}")

HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>dev Partho Glory</title>
<style>
:root{--bg:#080b10;--card:#0f151d;--line:#1d2733;--fg:#e8eef5;--mut:#7d8ea3;
--acc:#22c55e;--acc2:#0ea5e9;--gold:#f5c451;--err:#ef4444}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(900px 400px at 15% -10%,#12251a 0,transparent 60%),var(--bg);
color:var(--fg);font:13px/1.55 system-ui,Segoe UI,Roboto,sans-serif}
a{color:var(--acc2);text-decoration:none}
header{display:flex;align-items:center;gap:12px;padding:14px 20px;border-bottom:1px solid var(--line);
background:#0b1017cc;position:sticky;top:0;backdrop-filter:blur(8px);z-index:5}
.logo{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;font-weight:800;
background:linear-gradient(135deg,var(--acc),var(--acc2));color:#04140a;font-size:13px}
.brand{font-weight:800;font-size:15px;letter-spacing:.2px}
.brand span{display:block;font-weight:400;font-size:10.5px;color:var(--mut);letter-spacing:1.4px}
.dot{width:7px;height:7px;border-radius:50%;background:var(--acc);box-shadow:0 0 8px var(--acc);
animation:p 1.6s infinite}
@keyframes p{50%{opacity:.25}}
.chip{font-size:11px;padding:4px 9px;border-radius:99px;border:1px solid var(--line);color:var(--mut)}
nav{display:flex;gap:6px;padding:10px 20px;border-bottom:1px solid var(--line);overflow-x:auto}
nav button{background:transparent;border:1px solid transparent;color:var(--mut);padding:7px 14px;
border-radius:8px;font-size:12.5px;cursor:pointer;font-weight:600;white-space:nowrap}
nav button.on{background:#14202b;color:var(--fg);border-color:var(--line)}
main{padding:18px 20px 40px;max-width:1080px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.card .k{font-size:10.5px;color:var(--mut);text-transform:uppercase;letter-spacing:1px}
.card .v{font-size:22px;font-weight:800;margin-top:4px}
.v.green{color:var(--acc)}.v.gold{color:var(--gold)}.v.blue{color:var(--acc2)}
h3{font-size:12px;text-transform:uppercase;letter-spacing:1.2px;color:var(--mut);margin:22px 0 9px}
input{background:#0c1219;border:1px solid var(--line);color:var(--fg);padding:9px;border-radius:8px;
font-size:12.5px;margin:0 4px 4px 0;outline:0}
input:focus{border-color:#2c4a63}
button.b{background:linear-gradient(135deg,var(--acc),#16a34a);border:0;color:#04140a;font-weight:700;
padding:9px 15px;border-radius:8px;cursor:pointer;font-size:12.5px}
button.g{background:#182430;color:var(--fg);border:1px solid var(--line);padding:7px 12px;
border-radius:8px;cursor:pointer;font-size:12px}
button.r{background:#2a1216;color:#ffb4b4;border:1px solid #47242a;padding:6px 10px;
border-radius:7px;cursor:pointer;font-size:11.5px}
table{width:100%;border-collapse:collapse;font-size:12px}
th{text-align:left;color:var(--mut);font-weight:600;font-size:10.5px;text-transform:uppercase;
letter-spacing:.8px;padding:7px;border-bottom:1px solid var(--line)}
td{padding:7px;border-bottom:1px solid #121a23}
.s{font-size:10.5px;padding:3px 8px;border-radius:99px;font-weight:700}
.s.idle{background:#12242e;color:#7dd3fc}.s.in_match{background:#123021;color:#6ee7a8}
.s.joining{background:#2a2410;color:var(--gold)}.s.done{background:#1a1a2e;color:#a5b4fc}
.s.join_failed{background:#2a1216;color:#fca5a5}
.bar{height:6px;background:#131b24;border-radius:4px;width:110px;overflow:hidden}
.bar i{display:block;height:6px;background:linear-gradient(90deg,var(--acc2),var(--acc))}
.log{font:11.5px/1.7 ui-monospace,Menlo,monospace;background:#0a0f15;border:1px solid var(--line);
border-radius:10px;padding:12px;max-height:340px;overflow:auto}
.log div{border-bottom:1px solid #10161e;padding:3px 0;color:var(--mut)}
.log .ok{color:#6ee7a8}.log .err{color:#fca5a5}
.hide{display:none}
.note{font-size:11.5px;color:var(--mut);margin-top:8px}
#toast{position:fixed;right:16px;bottom:16px;display:flex;flex-direction:column;gap:8px;z-index:9}
#toast div{background:#132019;border:1px solid #1f4630;color:#a7f3c8;padding:9px 14px;
border-radius:9px;font-size:12px}
</style></head><body>
<header>
  <div class="logo">PG</div>
  <div class="brand">dev Partho Glory<span>GUILD GLORY PANEL</span></div>
  <div class="dot"></div><span class="chip">live</span>
  <span class="chip" style="margin-left:auto">target __TARGET__ / bot</span>
  <a class="chip" href="/app.py">app.py</a>
</header>

<nav>
  <button class="on" data-t="ov">Overview</button>
  <button data-t="bots">Bots</button>
  <button data-t="guilds">Guilds</button>
  <button data-t="devs">Devices</button>
  <button data-t="log">Live Log</button>
</nav>

<main>
<section id="ov">
  <div class="grid">
    <div class="card"><div class="k">Glory (est)</div><div class="v green" id="s_glory">0</div></div>
    <div class="card"><div class="k">Matches</div><div class="v blue" id="s_match">0</div></div>
    <div class="card"><div class="k">Working</div><div class="v gold" id="s_work">0</div></div>
    <div class="card"><div class="k">Done (15k+)</div><div class="v" id="s_done">0</div></div>
  </div>
  <h3>Quick add</h3>
  <div class="card">
    <input id="ds" placeholder="device ip:port" style="width:180px">
    <input id="dl" placeholder="label" style="width:110px">
    <button class="b" onclick="addDev()">Add device</button>
    <div style="height:8px"></div>
    <input id="gn" placeholder="guild name" style="width:150px">
    <input id="gu" placeholder="guild UID" style="width:130px">
    <input id="gr" placeholder="region" value="BD" style="width:70px">
    <input id="gt" placeholder="bots" value="8" style="width:70px">
    <button class="b" onclick="addGuild()">Add guild</button>
    <div class="note">গিল্ডে Auto Approve + min level 1 রাখ, আর প্রতিটা ডিভাইসে Free Fire লগইন করা রাখ।</div>
  </div>
  <h3>Live log</h3>
  <div class="log" id="ovlog"></div>
</section>

<section id="bots" class="hide">
  <h3>Bots <span style="color:var(--mut);font-weight:400" id="bcount"></span></h3>
  <div style="margin-bottom:10px">
    <button class="g" onclick="filter='all';tick()">All</button>
    <button class="g" onclick="filter='work';tick()">Working</button>
    <button class="g" onclick="filter='done';tick()">Done</button>
    <button class="g" onclick="filter='stuck';tick()">Stuck</button>
    <button class="g" onclick="resetBots()">Requeue done</button>
  </div>
  <table><thead><tr><th>bot</th><th>guild</th><th>state</th><th>matches</th>
  <th>glory</th><th>progress</th><th></th></tr></thead><tbody id="btb"></tbody></table>
</section>

<section id="guilds" class="hide">
  <h3>Guilds</h3>
  <table><thead><tr><th>id</th><th>name</th><th>uid</th><th>region</th><th>bots</th>
  <th>status</th><th></th></tr></thead><tbody id="gtb"></tbody></table>
  <h3>Manual spawn</h3>
  <div class="card"><input id="sg" placeholder="guild id" style="width:90px">
  <input id="sc" placeholder="count" value="8" style="width:80px">
  <button class="b" onclick="spawn()">Spawn</button></div>
</section>

<section id="devs" class="hide">
  <h3>Devices</h3>
  <table><thead><tr><th>id</th><th>serial</th><th>ok</th><th>busy</th><th></th></tr></thead>
  <tbody id="dtb"></tbody></table>
</section>

<section id="log" class="hide">
  <h3>Event log</h3>
  <div class="log" id="full"></div>
</section>
</main>
<div id="toast"></div>

<script>
let filter='all';
const $=id=>document.getElementById(id);
const J=(u,m,b)=>fetch(u,{method:m||'GET',headers:{'content-type':'application/json'},
  body:b?JSON.stringify(b):null}).then(r=>r.json());
function toast(t){const d=document.createElement('div');d.textContent=t;$('toast').appendChild(d);
  setTimeout(()=>d.remove(),2600)}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
  document.querySelectorAll('nav button').forEach(x=>x.classList.remove('on'));
  b.classList.add('on');
  ['ov','bots','guilds','devs','log'].forEach(s=>$(s).classList.add('hide'));
  $(b.dataset.t).classList.remove('hide'); tick();
});
const addDev=async()=>{const r=await J('/api/devices','POST',{serial:$('ds').value,label:$('dl').value});
  toast(r.connected?'Device connected':'Device failed');$('ds').value=''};
const addGuild=async()=>{await J('/api/guilds','POST',{name:$('gn').value,guild_uid:$('gu').value,
  region:$('gr').value,bot_target:+$('gt').value});toast('Guild added');$('gn').value='';$('gu').value=''};
const spawn=async()=>{const r=await J('/api/spawn','POST',{guild_id:+$('sg').value,count:+$('sc').value});
  toast(r.spawned+' bots spawned')};
const tog=id=>J('/api/guilds/'+id+'/toggle','POST');
const delB=id=>J('/api/bots/'+id,'DELETE');
const idleB=id=>J('/api/bots/'+id+'/idle','POST');
const delD=id=>J('/api/devices/'+id,'DELETE');
const resetBots=()=>J('/api/bots/reset','POST').then(()=>toast('Requeued'));
function loghtml(rows){
  return rows.map(l=>`<div class="${l.level}">${new Date(l.ts*1000).toLocaleTimeString()} · ${l.msg}</div>`).join('')
    || '<div>no events yet</div>';
}
async function tick(){
  const s=await J('/api/state');
  $('s_glory').textContent=s.total_glory_est.toLocaleString();
  $('s_match').textContent=s.total_matches;
  $('s_work').textContent=(s.states.in_match||0)+(s.states.idle||0)+(s.states.joining||0);
  $('s_done').textContent=s.states.done||0;
  $('bcount').textContent='('+s.bots.length+')';
  const rows=s.bots.filter(x=>filter==='all'?1:filter==='work'?['in_match','idle','joining','accepted'].includes(x.state)
    :filter==='done'?x.state==='done':['join_failed'].includes(x.state));
  $('btb').innerHTML=rows.map(x=>{const p=Math.min(100,Math.round(x.glory_est/s.target*100));
    return `<tr><td>${x.name}</td><td>${x.guild_id}</td><td><span class="s ${x.state}">${x.state}</span></td>
    <td>${x.matches}</td><td>${x.glory_est.toLocaleString()}</td>
    <td><div class="bar"><i style="width:${p}%"></i></div></td>
    <td><button class="g" onclick="idleB(${x.id})">idle</button>
    <button class="r" onclick="delB(${x.id})">x</button></td></tr>`}).join('')
    || '<tr><td colspan="7" style="color:var(--mut)">no bots</td></tr>';
  $('gtb').innerHTML=s.guilds.map(x=>`<tr><td>${x.id}</td><td>${x.name}</td><td>${x.guild_uid}</td>
    <td>${x.region}</td><td>${x.bot_target}</td>
    <td><span class="s ${x.active?'in_match':'idle'}">${x.active?'active':'paused'}</span></td>
    <td><button class="g" onclick="tog(${x.id})">toggle</button></td></tr>`).join('')
    || '<tr><td colspan="7" style="color:var(--mut)">no guilds</td></tr>';
  $('dtb').innerHTML=s.devices.map(x=>`<tr><td>${x.id}</td><td>${x.serial}</td><td>${x.ok}</td>
    <td>${x.busy}</td><td><button class="r" onclick="delD(${x.id})">x</button></td></tr>`).join('')
    || '<tr><td colspan="5" style="color:var(--mut)">no devices</td></tr>';
  const lg=await J('/api/log');
  $('ovlog').innerHTML=loghtml(lg.logs.slice(0,25));
  $('full').innerHTML=loghtml(lg.logs);
}
setInterval(tick,3000); tick();
</script></body></html>"""

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))