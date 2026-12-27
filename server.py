"""Doğuş Hair Designer - Randevu sistemi v3 (sadece Python, ek kurulum yok)
Çalıştır:  python server.py   ->  http://localhost:8000   Yönetim: /admin.html
"""
import json, sqlite3, secrets, threading, os, re, mimetypes, smtplib, ssl, string, base64, time, gzip, hashlib
import http.client, urllib.parse, urllib.request
from email.message import EmailMessage
from datetime import datetime, timedelta, date, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

# ================= VARSAYILAN AYARLAR (çoğu yönetim panelinden de değişir) =================
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "dogus123")   # <-- DEĞİŞTİRİN
PORT = int(os.environ.get("PORT", 8000))
SITE_URL = os.environ.get("SITE_URL", "http://localhost:8000")   # yayınlayınca alan adınız
OPEN_MIN, CLOSE_MIN = 12 * 60, 19 * 60
STEP = 60
BLOCK_MINUTES = 180           # her randevu arası en az 3 saat (180 dk) ara
DAYS_AHEAD = 21
CLOSED_WEEKDAYS = []
MAX_ACTIVE_PER_PHONE = 3
REMINDER_MIN = 120            # randevudan kaç dk önce hatırlatma maili
LOYALTY_EVERY, LOYALTY_PERCENT = 5, 0   # sadakat indirimi KAPALI (%0)
SERVICES = [
    {"id": "sac", "name": "Saç Kesimi", "price": 600, "min": 60, "icon": "✂️", "desc": "Yüz hattınıza uygun modern kesim", "name_en": "Haircut", "desc_en": "Modern cut suited to your face shape"},
    {"id": "sakal", "name": "Sakal Tıraşı", "price": 350, "min": 60, "icon": "🧔", "desc": "Sıcak havlu, ustura ve şekillendirme", "name_en": "Beard Trim", "desc_en": "Hot towel, razor shave and shaping"},
    {"id": "sacsakal", "name": "Saç + Sakal", "price": 850, "min": 60, "icon": "💈", "desc": "Komple bakım paketi", "name_en": "Haircut + Beard", "desc_en": "Complete grooming package"},
    {"id": "bakim", "name": "Cilt Bakımı + Maske", "price": 500, "min": 60, "icon": "🧴", "desc": "Temizlik, peeling ve maske", "name_en": "Skin Care + Mask", "desc_en": "Cleansing, peeling and mask"},
    {"id": "damat", "name": "Damat Tıraşı", "price": 2500, "min": 120, "icon": "🤵", "desc": "Özel gün VIP paketi", "name_en": "Groom Package", "desc_en": "Special day VIP package"},
]
# Merkez: Başakşehir / Kayabaşı. Hizmet verilen Avrupa Yakası ilçeleri (13 ilçe). Ev ziyareti ek ücreti YOK (0 ₺), sadece yol süresi hesaplanır
_NEAR_60 = {"Başakşehir"}
_DISTRICTS_LIST = ["Başakşehir", "Sultangazi", "Küçükçekmece", "Avcılar", "Esenyurt", "Eyüpsultan", "Bahçelievler", "Beylikdüzü", "Büyükçekmece", "Bakırköy", "Zeytinburnu", "Fatih", "Beşiktaş"]
DISTRICTS = {d: 0 for d in _DISTRICTS_LIST}
BRAND = "Doğuş Cut Studio"
PHONE = "0543 649 19 50"
INSTAGRAM = "https://instagram.com/doguscutstudio"
MAPS = ""           # Google işletme profili / harita linki
NOTIFY_EMAIL = os.environ.get("NOTIFY_EMAIL", "doguscutstudio@gmail.com")
SMTP_USER = os.environ.get("SMTP_USER", "mehmetdemr1158@gmail.com")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESEND_FROM = os.environ.get("RESEND_FROM", "onboarding@resend.dev").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
TG_SECRET = hashlib.sha256(TELEGRAM_BOT_TOKEN.encode()).hexdigest()[:24] if TELEGRAM_BOT_TOKEN else ""
MAIL_LOG = {"ok": None, "msg": "Henüz mail gönderilmedi"}
# ====================================================================================

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DATA_DIR", BASE)           # yayında kalıcı disk yolu
PUBLIC = os.path.join(BASE, "public")
UPLOADS = os.path.join(DATA, "uploads")
os.makedirs(UPLOADS, exist_ok=True)
LOCK = threading.Lock()
TOKENS = set()

TURSO_URL = os.environ.get("TURSO_URL", "").strip()
TURSO_TOKEN = os.environ.get("TURSO_TOKEN", "").strip()


class _TursoRes:
    def __init__(self, rows, lastrowid):
        self._rows, self.lastrowid = rows, lastrowid
    def fetchone(self): return self._rows[0] if self._rows else None
    def fetchall(self): return self._rows
    def __iter__(self): return iter(self._rows)


class TursoDB:
    """Turso (libSQL) HTTP v2 istemcisi - keep-alive ile hızlı."""
    def __init__(self, url, token):
        u = urlparse(url.replace("libsql://", "https://"))
        self.host = u.netloc
        self.token = token
        self._lock = threading.Lock()
        self._conn = None

    def _arg(self, v):
        if v is None: return {"type": "null"}
        if isinstance(v, bool): return {"type": "integer", "value": str(int(v))}
        if isinstance(v, int): return {"type": "integer", "value": str(v)}
        if isinstance(v, float): return {"type": "float", "value": v}
        return {"type": "text", "value": str(v)}

    def _val(self, c):
        t = c.get("type")
        if t == "null": return None
        if t == "integer": return int(c["value"])
        if t == "float": return float(c["value"])
        return c.get("value")

    def _post(self, payload):
        hdrs = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "Connection": "keep-alive"}
        with self._lock:
            for _ in range(2):
                try:
                    if not self._conn:
                        self._conn = http.client.HTTPSConnection(self.host, timeout=20)
                    self._conn.request("POST", "/v2/pipeline", payload, hdrs)
                    r = self._conn.getresponse()
                    raw = r.read()
                    if r.status >= 400:
                        raise RuntimeError(f"Turso HTTP {r.status}: {raw[:200]}")
                    return json.loads(raw)["results"]
                except Exception:
                    try:
                        if self._conn: self._conn.close()
                    except Exception: pass
                    self._conn = None
            raise RuntimeError("Turso bağlantı hatası")

    def _pipe(self, stmts):
        reqs = [{"type": "execute", "stmt": {"sql": s, "args": [self._arg(x) for x in p]}} for s, p in stmts]
        reqs.append({"type": "close"})
        res = self._post(json.dumps({"requests": reqs}).encode())
        out = []
        for item in res[:-1]:
            if item["type"] == "error":
                msg = item["error"].get("message", "Turso error")
                if "UNIQUE constraint" in msg: raise sqlite3.IntegrityError(msg)
                raise RuntimeError(msg)
            d = item["response"]["result"]
            cols = [c["name"] for c in d.get("cols", [])]
            rows = [{cols[i]: self._val(row[i]) for i in range(len(cols))} for row in d.get("rows", [])]
            lid = d.get("last_insert_rowid")
            out.append(_TursoRes(rows, int(lid) if lid is not None else None))
        return out

    def execute(self, sql, params=()): return self._pipe([(sql, params)])[0]
    def many(self, stmts): return self._pipe(stmts)
    def executescript(self, script):
        stmts = [(s.strip(), ()) for s in script.split(";") if s.strip()]
        if stmts: self._pipe(stmts)
    def commit(self): pass


def db_many(stmts):
    return db.many(stmts) if hasattr(db, "many") else [db.execute(s, p) for s, p in stmts]


CFG_CACHE = {"day": None, "data": None}
LIVE_CACHE = {"ts": 0, "n": None}
STREET_CACHE = {}
def clear_cache(): CFG_CACHE["data"] = None; LIVE_CACHE["ts"] = 0


def streets_for(district, mah):
    key = (district, mah)
    if key in STREET_CACHE:
        return STREET_CACHE[key]
    if district not in DISTRICTS or not mah:
        return []
    for url in ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"):
        try:
            d_esc = re.sub(r'["\\]', "", district)
            m_esc = re.sub(r'["\\^$.*+?()[\]{}|]', "", mah.split()[0])
            q = f'[out:json][timeout:12];area[name="{d_esc}"]->.d;area[name~"^{m_esc}"]->.m;way(area.d)(area.m)[highway][name];out tags;'
            req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": q}).encode(),
                                         headers={"User-Agent": "DogusCutStudio/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                els = json.loads(r.read()).get("elements", [])
            names = sorted({e["tags"]["name"] for e in els if "name" in e.get("tags", {})})
            if names:
                STREET_CACHE[key] = names
                return names
        except Exception:
            continue
    return []


if TURSO_URL and TURSO_TOKEN:
    db = TursoDB(TURSO_URL, TURSO_TOKEN)
else:
    db = sqlite3.connect(os.path.join(DATA, "randevu.db"), check_same_thread=False)
    db.row_factory = sqlite3.Row

db.executescript("""
CREATE TABLE IF NOT EXISTS appointments(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, phone TEXT, address TEXT,
 service TEXT, date TEXT, time TEXT, note TEXT, status TEXT DEFAULT 'bekliyor', created TEXT);
CREATE TABLE IF NOT EXISTS blocked(date TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS gallery(id INTEGER PRIMARY KEY AUTOINCREMENT, file TEXT, caption TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY AUTOINCREMENT, appt_id INTEGER UNIQUE, name TEXT, rating INTEGER, text TEXT, status TEXT DEFAULT 'bekliyor', created TEXT);
""")
cols = {r["name"] for r in db.execute("PRAGMA table_info(appointments)").fetchall()}
for c, t in [("code", "TEXT"), ("email", "TEXT"), ("district", "TEXT"), ("total", "INTEGER"), ("minutes", "INTEGER DEFAULT 30"), ("reminded", "INTEGER DEFAULT 0"), ("latlng", "TEXT")]:
    if c not in cols:
        db.execute(f"ALTER TABLE appointments ADD COLUMN {c} {t}")
gcols = {r["name"] for r in db.execute("PRAGMA table_info(gallery)").fetchall()}
if "data" not in gcols:
    db.execute("ALTER TABLE gallery ADD COLUMN data TEXT")
db.commit()


def get_settings():
    return {"services": SERVICES, "open": hm(OPEN_MIN), "close": hm(CLOSE_MIN), "closed_weekdays": CLOSED_WEEKDAYS,
            "phone": PHONE, "instagram": INSTAGRAM, "maps": MAPS}


def apply_settings(s):
    global SERVICES, OPEN_MIN, CLOSE_MIN, CLOSED_WEEKDAYS, PHONE, INSTAGRAM, MAPS
    if "services" in s:
        out = []
        for i, x in enumerate(s["services"]):
            name = str(x.get("name", "")).strip()
            if not name: continue
            out.append({"id": str(x.get("id") or f"s{i}{secrets.token_hex(2)}"), "name": name[:60],
                        "price": max(0, int(x.get("price", 0))), "min": max(5, int(x.get("min", 60))),
                        "icon": str(x.get("icon", "✂️"))[:4], "desc": str(x.get("desc", ""))[:120],
                        "name_en": str(x.get("name_en", ""))[:60], "desc_en": str(x.get("desc_en", ""))[:120]})
        if out: SERVICES = out
    if "open" in s: OPEN_MIN = mins(s["open"])
    if "close" in s: CLOSE_MIN = mins(s["close"])
    if "closed_weekdays" in s: CLOSED_WEEKDAYS = [int(i) for i in s["closed_weekdays"]]
    if "phone" in s: PHONE = str(s["phone"])[:30]
    if "instagram" in s: INSTAGRAM = str(s["instagram"]).strip()[:200]
    if "maps" in s: MAPS = str(s["maps"]).strip()[:300]


TR_TZ = timezone(timedelta(hours=3))  # Türkiye saati (UTC+3)
def now_tr(): return datetime.now(TR_TZ).replace(tzinfo=None)
def today_tr(): return now_tr().date()
def hm(t): return f"{t // 60:02d}:{t % 60:02d}"
def mins(s): h, m = str(s).split(":"); return int(h) * 60 + int(m)
def fdate(d): return datetime.strptime(d, "%Y-%m-%d").strftime("%d.%m.%Y")


row = db.execute("SELECT v FROM settings WHERE k='main'").fetchone()
if row:
    apply_settings(json.loads(row["v"]))


def _send_mail_sync(to, subject, text):
    if not to:
        return False, "Alıcı e-posta boş"
    if RESEND_API_KEY:
        try:
            conn = http.client.HTTPSConnection("api.resend.com", timeout=15)
            body = json.dumps({"from": f"{BRAND} <{RESEND_FROM}>", "to": [to], "subject": subject, "text": text}).encode()
            conn.request("POST", "/emails", body, {"Authorization": f"Bearer {RESEND_API_KEY}", "Content-Type": "application/json"})
            r = conn.getresponse(); raw = r.read().decode(errors="ignore")
            if r.status < 300:
                MAIL_LOG.update({"ok": True, "msg": f"Resend OK -> {to}"}); return True, MAIL_LOG["msg"]
            MAIL_LOG.update({"ok": False, "msg": f"Resend {r.status}: {raw[:160]}"}); return False, MAIL_LOG["msg"]
        except Exception as e:
            MAIL_LOG.update({"ok": False, "msg": f"Resend hata: {e}"}); return False, MAIL_LOG["msg"]
    if not SMTP_PASS:
        MAIL_LOG.update({"ok": False, "msg": "SMTP_PASS ayarlı değil"}); return False, MAIL_LOG["msg"]
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, f"{BRAND} <{SMTP_USER}>", to
    m.set_content(text)
    ctx, errs = ssl.create_default_context(), []
    for mode, port in (("ssl", 465), ("tls", 587)):
        try:
            if mode == "ssl":
                with smtplib.SMTP_SSL("smtp.gmail.com", port, context=ctx, timeout=10) as s:
                    s.login(SMTP_USER, SMTP_PASS); s.send_message(m)
            else:
                with smtplib.SMTP("smtp.gmail.com", port, timeout=10) as s:
                    s.starttls(context=ctx); s.login(SMTP_USER, SMTP_PASS); s.send_message(m)
            MAIL_LOG.update({"ok": True, "msg": f"Gmail ({port}) OK -> {to}"}); return True, MAIL_LOG["msg"]
        except Exception as e:
            errs.append(f"{port}: {e}")
    MAIL_LOG.update({"ok": False, "msg": " | ".join(errs)})
    print("[HATA] E-posta:", MAIL_LOG["msg"])
    return False, MAIL_LOG["msg"]


def send_mail(to, subject, text):
    if not to or (not SMTP_PASS and not RESEND_API_KEY):
        return
    threading.Thread(target=_send_mail_sync, args=(to, subject, text), daemon=True).start()


def tg_call(method, payload):
    if not TELEGRAM_BOT_TOKEN:
        return None
    try:
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=10)
        body = json.dumps(payload, ensure_ascii=False).encode()
        conn.request("POST", f"/bot{TELEGRAM_BOT_TOKEN}/{method}", body, {"Content-Type": "application/json"})
        r = conn.getresponse()
        return json.loads(r.read() or b"{}")
    except Exception as e:
        print("[HATA] Telegram:", e)
        return None


def send_tg(text, buttons=None):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return
    def run():
        p = {"chat_id": TELEGRAM_CHAT_ID, "text": text}
        if buttons:
            p["reply_markup"] = {"inline_keyboard": buttons}
        tg_call("sendMessage", p)
    threading.Thread(target=run, daemon=True).start()


def setup_tg_webhook():
    if TELEGRAM_BOT_TOKEN and SITE_URL.startswith("https://"):
        tg_call("setWebhook", {"url": f"{SITE_URL.rstrip('/')}/api/tg/{TG_SECRET}"})


def reminder_loop():
    while True:
        try:
            now = now_tr()
            for a in db.execute("SELECT * FROM appointments WHERE reminded=0 AND status IN('bekliyor','onaylandi') AND date>=?",
                                (today_tr().isoformat(),)).fetchall():
                start = datetime.strptime(f"{a['date']} {a['time']}", "%Y-%m-%d %H:%M")
                if timedelta(0) < start - now <= timedelta(minutes=REMINDER_MIN):
                    txt = (f"Hatırlatma: bugün {a['time']} - {a['service']}\nAd: {a['name']} · {a['phone']}\nAdres: {a['district']} / {a['address']}")
                    send_mail(NOTIFY_EMAIL, f"⏰ Yaklaşan randevu {a['time']} - {a['name']}", txt)
                    send_mail(a["email"], f"{BRAND} - Randevu hatırlatması",
                              f"Merhaba {a['name']},\n\nBugün saat {a['time']} için {a['service']} randevunuz var. Sizi bekleyeceğiz.\n"
                              f"Gelemeyecekseniz lütfen {PHONE} numarasını arayın veya sitemizden iptal edin.\n\n{BRAND}")
                    with LOCK:
                        db.execute("UPDATE appointments SET reminded=1 WHERE id=?", (a["id"],)); db.commit()
        except Exception as e:
            print("[HATA] hatırlatma:", e)
        time.sleep(60)


def valid_date(d):
    try:
        dt = datetime.strptime(d, "%Y-%m-%d").date()
    except Exception:
        return None
    if dt < today_tr() or dt > today_tr() + timedelta(days=DAYS_AHEAD):
        return None
    return dt


def day_open(dt):
    return dt.weekday() not in CLOSED_WEEKDAYS and not db.execute(
        "SELECT 1 FROM blocked WHERE date=?", (dt.isoformat(),)).fetchone()


def travel_min(district):
    if district in _NEAR_60: return 60
    return 120


def slots_for(dt, svc_dur, district="", exclude_id=None):
    if dt.weekday() in CLOSED_WEEKDAYS:
        return []
    r_blk, r_app = db_many([
        ("SELECT 1 FROM blocked WHERE date=?", (dt.isoformat(),)),
        ("SELECT id,time,minutes,district FROM appointments WHERE date=? AND status!='iptal'", (dt.isoformat(),)),
    ])
    if r_blk.fetchone():
        return []
    busy = [(mins(r["time"]), mins(r["time"]) + (r["minutes"] or 60) + travel_min(r["district"] or ""))
            for r in r_app if exclude_id is None or r["id"] != exclude_id]
    need = svc_dur + travel_min(district)
    now, res, t = now_tr(), [], OPEN_MIN
    while t <= CLOSE_MIN:
        past = dt == now.date() and t <= now.hour * 60 + now.minute
        ok = not past and all(t + need <= b0 or t >= b1 for b0, b1 in busy)
        res.append({"time": hm(t), "available": ok})
        t += STEP
    return res


def loyalty(phone):
    phone = re.sub(r"\D", "", str(phone))
    n = db.execute("SELECT COUNT(*) c FROM appointments WHERE phone=? AND status='tamamlandi'", (phone,)).fetchone()["c"]
    return {"done": n, "every": LOYALTY_EVERY, "next_discount": (n + 1) % LOYALTY_EVERY == 0,
            "percent": LOYALTY_PERCENT, "left": LOYALTY_EVERY - ((n + 1) % LOYALTY_EVERY or LOYALTY_EVERY)}


def price_for(svc, district, phone, persons=1):
    fee = DISTRICTS.get(district, 0)
    disc = 0  # indirim yok
    return round(svc["price"] * persons * (100 - disc) / 100) + fee, fee, disc


def create_booking(d, admin=False):
    name, phone = str(d.get("name", "")).strip(), re.sub(r"\D", "", str(d.get("phone", "")))
    address, email = str(d.get("address", "")).strip(), str(d.get("email", "")).strip()
    district = d.get("district", "")
    svc = next((s for s in SERVICES if s["id"] == d.get("service")), None)
    dt, t = valid_date(str(d.get("date", ""))), str(d.get("time", ""))
    try: persons = min(5, max(1, int(d.get("persons", 1) or 1)))
    except Exception: persons = 1
    latlng = str(d.get("latlng", "")).strip()[:40]
    outside_ist = False
    if latlng:
        m_ll = re.match(r"^(-?\d+\.\d+),(-?\d+\.\d+)$", latlng)
        if not m_ll:
            latlng = ""
        else:
            la, lo = float(m_ll.group(1)), float(m_ll.group(2))
            if not (40.80 <= la <= 41.60 and 27.95 <= lo <= 29.95):
                outside_ist = True
    if re.search(r"\b(ankara|izmir|bursa|antalya|adana|konya|kocaeli|izmit|gebze|sakarya|tekirdağ|tekirdag|çorlu|corlu|yalova|edirne|eskişehir|eskisehir|mersin|gaziantep|kayseri|trabzon|samsun)\b", address.lower()):
        outside_ist = True
    if not (name and address and svc and dt and len(phone) >= 10 and district in DISTRICTS):
        return {"error": "Lütfen tüm alanları doğru doldurun."}, 400
    if not admin and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return {"error": "Geçerli bir e-posta adresi girin."}, 400
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return {"error": "E-posta adresi geçersiz."}, 400
    dur = svc["min"] * persons
    svc_label = svc["name"] + (f" ({persons} kişi)" if persons > 1 else "")
    with LOCK:
        if not admin:
            n = db.execute("SELECT COUNT(*) c FROM appointments WHERE phone=? AND status IN('bekliyor','onaylandi') AND date>=?",
                           (phone, today_tr().isoformat())).fetchone()["c"]
            if n >= MAX_ACTIVE_PER_PHONE:
                return {"error": "Aktif randevu limitine ulaştınız. Lütfen bizi arayın."}, 429
        if t not in [s["time"] for s in slots_for(dt, dur, district) if s["available"]]:
            return {"error": "Bu saat dolu, lütfen başka bir saat seçin."}, 409
        total, fee, disc = price_for(svc, district, phone, persons)
        code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
        note_txt = str(d.get("note", ""))[:280]
        if outside_ist:
            note_txt = ("⚠️ [İL DIŞI] " + note_txt).strip()
        cur = db.execute(
            "INSERT INTO appointments(name,phone,address,service,date,time,note,created,code,email,district,total,minutes,status,latlng)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, phone, address, svc_label, dt.isoformat(), t, note_txt,
             now_tr().isoformat(timespec="seconds"), code, email, district, total, dur,
             "onaylandi" if admin else "bekliyor", latlng))
        db.commit()
    clear_cache()
    loc_line = f"Konum: https://www.google.com/maps?q={latlng}\n" if latlng else ""
    warn_line = "⚠️ DİKKAT: Müşterinin konumu/adresi İSTANBUL DIŞINDA görünüyor!\n\n" if outside_ist else ""
    subj_prefix = "⚠️ İL DIŞI RANDEVU" if outside_ist else "Yeni randevu"
    info = (f"Randevu kodu: {code}\nHizmet: {svc_label} ({dur} dk)\nTarih: {fdate(dt.isoformat())} {t}\n"
            f"İlçe: {district}\nAdres: {address}\n{loc_line}Toplam: {total} ₺ (ev ziyareti {fee} ₺)\n")
    send_mail(NOTIFY_EMAIL, f"{subj_prefix}: {fdate(dt.isoformat())} {t} - {name}",
              f"{warn_line}Yeni randevu (#{cur.lastrowid})\n\nAd: {name}\nTelefon: {phone}\nE-posta: {email}\n{info}Not: {note_txt}\n")
    map_url = f"https://www.google.com/maps?q={latlng}" if latlng else f"https://www.google.com/maps/search/{urllib.parse.quote(address + ' ' + district + ' İstanbul')}"
    btns = [[{"text": "✅ Onayla", "callback_data": f"ok:{cur.lastrowid}"},
             {"text": "❌ İptal", "callback_data": f"no:{cur.lastrowid}"}],
            [{"text": "📍 Haritada Gör", "url": map_url}]]
    send_tg(f"{warn_line}💈 {subj_prefix} (#{cur.lastrowid})\n👤 {name} · {phone}\n✂️ {svc_label}\n📅 {fdate(dt.isoformat())} {t}\n📍 {district} / {address}\n💰 {total} ₺" + (f"\n📝 {note_txt}" if note_txt else ""), btns)
    send_mail(email, f"{BRAND} - Randevunuz alındı",
              f"Merhaba {name},\n\nRandevu talebiniz alındı, kısa süre içinde onaylanacak.\n\n{info}\n"
              f"Değişiklik/iptal için {SITE_URL} adresindeki 'Randevumu Sorgula' bölümünü veya {PHONE} numarasını kullanabilirsiniz.\n\n{BRAND}")
    return {"ok": True, "id": cur.lastrowid, "code": code, "service": svc_label, "date": dt.isoformat(),
            "time": t, "minutes": dur, "total": total, "discount": disc, "persons": persons}, 200


def find(code, phone):
    return db.execute("SELECT * FROM appointments WHERE code=? AND phone=?",
                      (str(code).strip().upper(), re.sub(r"\D", "", str(phone)))).fetchone()


def reviews_public():
    rows = [dict(r) for r in db.execute("SELECT name,rating,text,created FROM reviews WHERE status='onay' ORDER BY id DESC LIMIT 30")]
    for r in rows:  # soyad gizle
        p = r["name"].split(); r["name"] = p[0] + (" " + p[-1][0] + "." if len(p) > 1 else "")
    return rows


def build_config():
    now = now_tr()
    today_str = now.date().isoformat()
    skip_today = (now.hour * 60 + now.minute) >= CLOSE_MIN
    ckey = f"{today_str}:{int(skip_today)}"
    if CFG_CACHE["data"] is not None and CFG_CACHE["day"] == ckey:
        return CFG_CACHE["data"]
    r_blk, r_cnt, r_gal, r_rev, r_app = db_many([
        ("SELECT date FROM blocked", ()),
        ("SELECT COUNT(*) c, AVG(rating) a FROM reviews WHERE status='onay'", ()),
        ("SELECT id,file,caption FROM gallery ORDER BY id DESC", ()),
        ("SELECT name,rating,text,created FROM reviews WHERE status='onay' ORDER BY id DESC LIMIT 30", ()),
        ("SELECT date,time,minutes,district FROM appointments WHERE status!='iptal' AND date>=?", (today_str,)),
    ])
    blk_set = {r["date"] for r in r_blk}
    by_day = {}
    for r in r_app:
        by_day.setdefault(r["date"], []).append((mins(r["time"]), mins(r["time"]) + (r["minutes"] or 60) + travel_min(r["district"] or "")))
    days = []
    start_i = 1 if skip_today else 0
    for i in range(start_i, DAYS_AHEAD + 1):
        d = now.date() + timedelta(days=i)
        ds = d.isoformat()
        is_open = d.weekday() not in CLOSED_WEEKDAYS and ds not in blk_set
        is_full = False
        if is_open:
            busy = by_day.get(ds, [])
            svc_dur = SERVICES[0]["min"]
            need = svc_dur + 60  # en kısa (Başakşehir) bile sığmıyorsa gün tamamen doludur
            t, any_free = OPEN_MIN, False
            while t <= CLOSE_MIN:
                past = (d == now.date()) and (t <= now.hour * 60 + now.minute)
                if not past and all(t + need <= b0 or t >= b1 for b0, b1 in busy):
                    any_free = True; break
                t += STEP
            is_full = not any_free
        days.append({"date": ds, "weekday": d.weekday(), "open": is_open, "full": is_full})
    rv = r_cnt.fetchone()
    revs = [dict(r) for r in r_rev]
    for r in revs:
        p = r["name"].split(); r["name"] = p[0] + (" " + p[-1][0] + "." if len(p) > 1 else "")
    data = {"brand": BRAND, "phone": PHONE, "services": SERVICES, "days": days, "districts": DISTRICTS,
            "open": hm(OPEN_MIN), "close": hm(CLOSE_MIN), "instagram": INSTAGRAM, "maps": MAPS,
            "loyalty": {"every": LOYALTY_EVERY, "percent": LOYALTY_PERCENT},
            "gallery": [dict(r) for r in r_gal], "reviews": revs,
            "rating": {"count": rv["c"], "avg": round(rv["a"] or 0, 1)}}
    CFG_CACHE["day"], CFG_CACHE["data"] = ckey, data
    return data


def live_today_count(cfg):
    now_ts = time.time()
    if LIVE_CACHE["n"] is not None and now_ts - LIVE_CACHE["ts"] < 30:
        return LIVE_CACHE["n"]
    t0 = cfg["days"][0]
    n = sum(1 for s in slots_for(date.fromisoformat(t0["date"]), SERVICES[0]["min"]) if s["available"]) if (t0["open"] and t0["date"] == today_tr().isoformat()) else 0
    LIVE_CACHE["ts"], LIVE_CACHE["n"] = now_ts, n
    return n


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _out(self, data, ctype, code=200, cache=None):
        gz = "gzip" in self.headers.get("Accept-Encoding", "") and len(data) > 512
        if gz:
            data = gzip.compress(data, compresslevel=6)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if gz: self.send_header("Content-Encoding", "gzip")
        if cache: self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send(self, obj, code=200):
        self._out(json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", code)

    def raw(self, data, ctype, cache=None):
        self._out(data, ctype, 200, cache)

    def body(self):
        n = int(self.headers.get("Content-Length", 0))
        if n > 8_000_000: return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def authed(self):
        return self.headers.get("Authorization", "").replace("Bearer ", "") in TOKENS

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/health":
            return self.send({"ok": True})
        if u.path == "/api/config":
            return self.send(build_config())
        if u.path == "/api/slots":
            dt = valid_date(q.get("date", [""])[0])
            svc = next((s for s in SERVICES if s["id"] == q.get("service", [""])[0]), SERVICES[0])
            try: persons = min(5, max(1, int(q.get("persons", ["1"])[0])))
            except Exception: persons = 1
            dist = q.get("district", [""])[0]
            return self.send({"slots": slots_for(dt, svc["min"] * persons, dist) if dt else []})
        if u.path == "/api/streets":
            return self.send({"streets": streets_for(q.get("district", [""])[0], q.get("mah", [""])[0])})
        if u.path == "/api/loyalty":
            return self.send(loyalty(q.get("phone", [""])[0]))
        if u.path == "/api/admin/list":
            if not self.authed(): return self.send({"error": "yetkisiz"}, 401)
            r_app, r_blk, r_gal, r_rev = db_many([
                ("SELECT * FROM appointments ORDER BY date, time", ()),
                ("SELECT date FROM blocked ORDER BY date", ()),
                ("SELECT id,file,caption FROM gallery ORDER BY id DESC", ()),
                ("SELECT * FROM reviews ORDER BY id DESC", ()),
            ])
            return self.send({"appointments": [dict(r) for r in r_app], "blocked": [r["date"] for r in r_blk],
                              "services": SERVICES, "districts": list(DISTRICTS), "settings": get_settings(),
                              "gallery": [dict(r) for r in r_gal], "reviews": [dict(r) for r in r_rev]})
        if u.path == "/robots.txt":
            return self.raw(f"User-agent: *\nAllow: /\nDisallow: /admin.html\nSitemap: {SITE_URL}/sitemap.xml\n".encode(), "text/plain")
        if u.path == "/sitemap.xml":
            return self.raw(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{SITE_URL}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url></urlset>'.encode(), "application/xml")
        if u.path.startswith("/uploads/"):
            fn = os.path.basename(u.path[9:])
            row = db.execute("SELECT data FROM gallery WHERE file=?", (fn,)).fetchone()
            if row and row["data"]:
                m = re.match(r"data:(image/[^;]+);base64,(.+)", row["data"], re.S)
                if m: return self.raw(base64.b64decode(m.group(2)), m.group(1))
            f = os.path.normpath(os.path.join(UPLOADS, fn))
            if not f.startswith(UPLOADS) or not os.path.isfile(f):
                self.send_response(404); self.end_headers(); return
            return self.raw(open(f, "rb").read(), mimetypes.guess_type(f)[0] or "image/jpeg")
        p = "index.html" if u.path == "/" else u.path.lstrip("/")
        f = os.path.normpath(os.path.join(PUBLIC, p))
        if not f.startswith(PUBLIC) or not os.path.isfile(f):
            self.send_response(404); self.end_headers(); return
        data = open(f, "rb").read()
        if p == "index.html":
            cfg = build_config()
            boot = json.dumps({"cfg": cfg, "liveN": live_today_count(cfg)}, ensure_ascii=False).encode()
            data = data.replace(b"<script>", b"<script>window.__BOOT__=" + boot + b";</script><script>", 1)
            return self.raw(data, "text/html; charset=utf-8")
        self.raw(data, (mimetypes.guess_type(f)[0] or "text/plain") + "; charset=utf-8", "public, max-age=3600")

    def do_POST(self):
        u, d = urlparse(self.path), self.body()
        if u.path == "/api/book":
            r, c = create_booking(d); return self.send(r, c)
        if u.path == "/api/lookup":
            a = find(d.get("code"), d.get("phone"))
            if not a: return self.send({"error": "Randevu bulunamadı. Kod ve telefonu kontrol edin."}, 404)
            out = {k: a[k] for k in ("code", "service", "date", "time", "status", "total", "address", "district")}
            out["can_review"] = a["status"] == "tamamlandi" and not db.execute("SELECT 1 FROM reviews WHERE appt_id=?", (a["id"],)).fetchone()
            return self.send(out)
        if u.path == "/api/review":
            a = find(d.get("code"), d.get("phone"))
            if not a or a["status"] != "tamamlandi": return self.send({"error": "Yorum için tamamlanmış randevu gerekli."}, 400)
            try:
                rating = min(5, max(1, int(d.get("rating"))))
            except Exception:
                return self.send({"error": "Puan seçin."}, 400)
            text = str(d.get("text", "")).strip()[:400]
            try:
                with LOCK:
                    db.execute("INSERT INTO reviews(appt_id,name,rating,text,created) VALUES(?,?,?,?,?)",
                               (a["id"], a["name"], rating, text, now_tr().isoformat(timespec="seconds"))); db.commit()
            except sqlite3.IntegrityError:
                return self.send({"error": "Bu randevu için zaten yorum yaptınız."}, 409)
            send_mail(NOTIFY_EMAIL, f"Yeni yorum ({rating}★) - {a['name']}", f"{text}\n\nPanelden onaylayın: {SITE_URL}/admin.html")
            return self.send({"ok": True})
        if u.path == "/api/cancel":
            a = find(d.get("code"), d.get("phone"))
            if not a: return self.send({"error": "Randevu bulunamadı."}, 404)
            if a["status"] in ("iptal", "tamamlandi"): return self.send({"error": "Bu randevu zaten kapalı."}, 400)
            with LOCK:
                db.execute("UPDATE appointments SET status='iptal' WHERE id=?", (a["id"],)); db.commit()
            clear_cache()
            send_mail(NOTIFY_EMAIL, f"İPTAL: {fdate(a['date'])} {a['time']} - {a['name']}",
                      f"{a['name']} ({a['phone']}) randevusunu iptal etti.\n{a['service']} - {fdate(a['date'])} {a['time']}")
            send_tg(f"❌ Müşteri iptal etti:\n👤 {a['name']} ({a['phone']})\n✂️ {a['service']}\n📅 {fdate(a['date'])} {a['time']}")
            return self.send({"ok": True})
        if TG_SECRET and u.path == f"/api/tg/{TG_SECRET}":
            cq = d.get("callback_query")
            if cq:
                uid = str(cq.get("from", {}).get("id", ""))
                data = str(cq.get("data", ""))
                if uid == str(TELEGRAM_CHAT_ID) and ":" in data:
                    act, aid = data.split(":", 1)
                    st_new = "onaylandi" if act == "ok" else "iptal" if act == "no" else None
                    if st_new:
                        with LOCK:
                            db.execute("UPDATE appointments SET status=? WHERE id=?", (st_new, aid)); db.commit()
                            a = db.execute("SELECT * FROM appointments WHERE id=?", (aid,)).fetchone()
                        clear_cache()
                        if a and a["email"]:
                            msg_st = "onaylandı ✅" if st_new == "onaylandi" else "iptal edildi"
                            send_mail(a["email"], f"{BRAND} - Randevunuz {msg_st}",
                                      f"Merhaba {a['name']},\n\n{fdate(a['date'])} {a['time']} tarihli {a['service']} randevunuz {msg_st}.\n\n{BRAND}\n{PHONE}")
                        lbl = "✅ Onaylandı" if st_new == "onaylandi" else "❌ İptal edildi"
                        tg_call("answerCallbackQuery", {"callback_query_id": cq["id"], "text": lbl})
                        m0 = cq.get("message", {})
                        tg_call("editMessageText", {"chat_id": m0.get("chat", {}).get("id"), "message_id": m0.get("message_id"),
                                                    "text": (m0.get("text") or "") + f"\n\n{lbl}"})
            return self.send({"ok": True})
        if u.path == "/api/admin/login":
            time.sleep(0.5)
            if secrets.compare_digest(str(d.get("password", "")), ADMIN_PASSWORD):
                tok = secrets.token_hex(16); TOKENS.add(tok)
                return self.send({"token": tok})
            return self.send({"error": "Şifre hatalı"}, 401)
        if not u.path.startswith("/api/admin/") or not self.authed():
            return self.send({"error": "yetkisiz"}, 401)
        if u.path == "/api/admin/test_mail":
            ok, msg = _send_mail_sync(NOTIFY_EMAIL, f"{BRAND} - Mail Testi", "Mail bildirim sistemi test edildi.")
            return self.send({"ok": ok, "msg": msg}, 200 if ok else 500)
        if u.path == "/api/admin/add":
            r, c = create_booking(d, admin=True); return self.send(r, c)
        if u.path == "/api/admin/delete":
            with LOCK:
                db.execute("DELETE FROM reviews WHERE appt_id=?", (d.get("id"),))
                db.execute("DELETE FROM appointments WHERE id=?", (d.get("id"),)); db.commit()
            clear_cache()
            return self.send({"ok": True})
        if u.path == "/api/admin/reschedule":
            dt, t = valid_date(str(d.get("date", ""))), str(d.get("time", ""))
            if not (dt and re.match(r"^\d{2}:\d{2}$", t)):
                return self.send({"error": "Geçerli tarih ve saat girin."}, 400)
            with LOCK:
                a = db.execute("SELECT * FROM appointments WHERE id=?", (d.get("id"),)).fetchone()
                if not a: return self.send({"error": "Randevu yok."}, 404)
                if not d.get("force"):
                    free = [s["time"] for s in slots_for(dt, a["minutes"] or 60, a["district"] or "", exclude_id=a["id"]) if s["available"]]
                    if t not in free:
                        return self.send({"error": "Bu saat başka bir randevunun 3 saatlik aralığıyla çakışıyor."}, 409)
                db.execute("UPDATE appointments SET date=?, time=?, reminded=0 WHERE id=?", (dt.isoformat(), t, a["id"])); db.commit()
            clear_cache()
            if a["email"]:
                send_mail(a["email"], f"{BRAND} - Randevu saatiniz güncellendi",
                          f"Merhaba {a['name']},\n\n{a['service']} randevunuz {fdate(dt.isoformat())} saat {t} olarak güncellenmiştir.\n\n{BRAND}\n{PHONE}")
            return self.send({"ok": True})
        if u.path == "/api/admin/status":
            if d.get("status") not in ("bekliyor", "onaylandi", "iptal", "tamamlandi"):
                return self.send({"error": "geçersiz"}, 400)
            with LOCK:
                db.execute("UPDATE appointments SET status=? WHERE id=?", (d["status"], d.get("id"))); db.commit()
                a = db.execute("SELECT * FROM appointments WHERE id=?", (d.get("id"),)).fetchone()
            if a and a["email"]:
                if d["status"] in ("onaylandi", "iptal"):
                    msg = "onaylandı ✅" if d["status"] == "onaylandi" else "iptal edildi"
                    send_mail(a["email"], f"{BRAND} - Randevunuz {msg}",
                              f"Merhaba {a['name']},\n\n{fdate(a['date'])} {a['time']} tarihli {a['service']} randevunuz {msg}.\n\n{BRAND}\n{PHONE}")
                if d["status"] == "tamamlandi":
                    send_mail(a["email"], f"{BRAND} - Memnun kaldınız mı?",
                              f"Merhaba {a['name']},\n\nBizi tercih ettiğiniz için teşekkürler! {SITE_URL} adresinde 'Randevumu Sorgula' bölümüne "
                              f"kodunuzu ({a['code']}) ve telefonunuzu girerek yorum bırakabilirsiniz.\n\n{BRAND}")
            return self.send({"ok": True})
        if u.path == "/api/admin/block":
            with LOCK:
                if d.get("block"):
                    db.execute("INSERT OR IGNORE INTO blocked VALUES(?)", (d.get("date"),))
                else:
                    db.execute("DELETE FROM blocked WHERE date=?", (d.get("date"),))
                db.commit()
            clear_cache()
            return self.send({"ok": True})
        if u.path == "/api/admin/settings":
            try:
                with LOCK:
                    apply_settings(d)
                    db.execute("INSERT OR REPLACE INTO settings VALUES('main',?)", (json.dumps(get_settings(), ensure_ascii=False),)); db.commit()
                clear_cache()
            except Exception as e:
                return self.send({"error": f"Geçersiz ayar: {e}"}, 400)
            return self.send({"ok": True})
        if u.path == "/api/admin/gallery":
            m = re.match(r"data:image/(jpeg|png|webp);base64,(.+)", str(d.get("image", "")), re.S)
            if not m: return self.send({"error": "Geçersiz görsel"}, 400)
            data = base64.b64decode(m.group(2))
            if len(data) > 5_000_000: return self.send({"error": "Görsel çok büyük"}, 400)
            fn = secrets.token_hex(8) + "." + ("jpg" if m.group(1) == "jpeg" else m.group(1))
            if not (TURSO_URL and TURSO_TOKEN):
                open(os.path.join(UPLOADS, fn), "wb").write(data)
            with LOCK:
                db.execute("INSERT INTO gallery(file,caption,data) VALUES(?,?,?)",
                           (fn, str(d.get("caption", ""))[:80], str(d.get("image", "")))); db.commit()
            clear_cache()
            return self.send({"ok": True})
        if u.path == "/api/admin/gallery_del":
            r = db.execute("SELECT file FROM gallery WHERE id=?", (d.get("id"),)).fetchone()
            if r:
                try: os.remove(os.path.join(UPLOADS, r["file"]))
                except OSError: pass
                with LOCK:
                    db.execute("DELETE FROM gallery WHERE id=?", (d.get("id"),)); db.commit()
                clear_cache()
            return self.send({"ok": True})
        if u.path == "/api/admin/review":
            with LOCK:
                if d.get("action") == "onay":
                    db.execute("UPDATE reviews SET status='onay' WHERE id=?", (d.get("id"),))
                else:
                    db.execute("DELETE FROM reviews WHERE id=?", (d.get("id"),))
                db.commit()
            clear_cache()
            return self.send({"ok": True})
        self.send({"error": "yok"}, 404)


if __name__ == "__main__":
    threading.Thread(target=lambda: live_today_count(build_config()), daemon=True).start()
    threading.Thread(target=setup_tg_webhook, daemon=True).start()
    threading.Thread(target=reminder_loop, daemon=True).start()
    print(f"{BRAND}: http://localhost:{PORT} | Yönetim: /admin.html | DB: {'Turso' if TURSO_URL else 'SQLite'} | E-posta: {'AÇIK' if SMTP_PASS else 'KAPALI'}")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
