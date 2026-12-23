#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Puente local del Hub de Edición — y núcleo compartido con la nube (cloud/publish.py
importa este mismo archivo; cloud/server.py es una copia idéntica).
- Sirve el dashboard (index.html) en http://localhost:PUERTO
- GET  /api/data     → payload completo del dashboard (Notion en vivo, caché 3 min)
- GET  /api/summary  → resumen compacto para los widgets
- POST /api/session  → registra un sprint de enfoque como sesión en Notion
- POST /api/close    → al terminar un sprint, cierra su escena (y su etapa) en Notion: 🟢 + fecha de fin
- GET/POST /api/sprint-state → estado compartido del sprint entre el dashboard y la
  ventana flotante del Mac (mac/SprintFlotante); solo local, en .sprint-state.json
- GET  /api/outbox   → cola local de envíos a Notion (lo guardado sin internet; .outbox.json)
- POST /api/outbox/flush → sube la cola ya (la app del reloj: volvió la red / despertó el Mac)
- GET  /api/health   → {ok, hasToken}
- El token de Notion NUNCA vive en el HTML: se lee de la variable de entorno
  NOTION_TOKEN o del archivo ~/.notion-dashboard-token

Solo usa la librería estándar de Python 3 (no hay que instalar nada).
Referencia técnica completa: docs/arquitectura.md

Uso:
    python3 server.py            # arranca el servidor
    python3 server.py --check    # prueba el token y lista las bodas detectadas
"""

import os, re, sys, json, time, threading, unicodedata, urllib.request, urllib.error, datetime, socketserver, http.server

# ── Configuración ────────────────────────────────────────────────────────────
PORT = int(os.environ.get("DASHBOARD_PORT", "4599"))
NOTION_VERSION = "2022-06-28"
HERE = os.path.dirname(os.path.abspath(__file__))

# IDs de Notion y precio por defecto: NO van en el código (el repo es público). Salen de
# .hub-config.json junto a este script (solo en la Mac, no va a git) o de variables de entorno,
# que mandan sobre el archivo:
#   HUB_TRABAJO_DB_ID       DB raíz "Trabajo" (de aquí se descubren las bodas activas)
#   HUB_FALLBACK_PAGES      respaldo si la consulta a la DB raíz falla: páginas de boda conocidas,
#                           separadas por comas
#   HUB_PRICE_DEFAULT       precio (MXN) para la rentabilidad $/h si una boda no tiene "Total"
# Formato del archivo: {"trabajo_db_id": "…", "fallback_pages": ["…"], "price_default": 0}
HUB_CONFIG_FILE = os.environ.get("HUB_CONFIG_FILE") or os.path.join(HERE, ".hub-config.json")


def _load_hub_config():
    cfg = {}
    if os.path.isfile(HUB_CONFIG_FILE):
        try:
            with open(HUB_CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except Exception as e:
            sys.stderr.write("[aviso] .hub-config.json ilegible (%s)\n" % e)
    env = os.environ.get
    if env("HUB_TRABAJO_DB_ID", "").strip():
        cfg["trabajo_db_id"] = env("HUB_TRABAJO_DB_ID").strip()
    if env("HUB_FALLBACK_PAGES", "").strip():
        cfg["fallback_pages"] = [p.strip() for p in env("HUB_FALLBACK_PAGES").split(",") if p.strip()]
    if env("HUB_PRICE_DEFAULT", "").strip():
        cfg["price_default"] = env("HUB_PRICE_DEFAULT").strip()
    try:
        cfg["price_default"] = float(cfg.get("price_default") or 0) or None
    except (TypeError, ValueError):
        cfg["price_default"] = None
    return cfg


_HUB_CONFIG = _load_hub_config()
TRABAJO_DB_ID = (_HUB_CONFIG.get("trabajo_db_id") or "").strip()
FALLBACK_WEDDING_PAGES = list(_HUB_CONFIG.get("fallback_pages") or [])
PRICE_DEFAULT = _HUB_CONFIG.get("price_default")
if not TRABAJO_DB_ID:
    sys.stderr.write("[aviso] falta trabajo_db_id: ponlo en .hub-config.json o en HUB_TRABAJO_DB_ID\n")

CACHE_TTL = 180  # segundos antes de refrescar EN SEGUNDO PLANO; el botón 🔄 fuerza
CACHE_FILE = os.path.join(HERE, ".cache.json")
_cache = {"at": 0, "data": None}
_lock = threading.Lock()          # protege _cache
_build_lock = threading.Lock()    # una sola extracción a la vez (cada una son ~200 peticiones)


# ── Token ────────────────────────────────────────────────────────────────────
def get_token():
    tok = os.environ.get("NOTION_TOKEN", "").strip()
    if tok:
        return tok
    path = os.path.expanduser("~/.notion-dashboard-token")
    if os.path.isfile(path):
        with open(path, "r") as f:
            return f.read().strip()
    return None


# ── Enlaces para Notion (/embed) ─────────────────────────────────────────────
# El botón </> del dashboard pide aquí el enlace de una tarjeta. La clave es la misma que valida
# la nube (functions/embed/data.js): HMAC-SHA256(EMBED_SECRET, "embed:" + boda), 20 hex. El secreto
# sale de la variable EMBED_SECRET o del archivo .embed-secret junto a este script (solo en el Mac;
# no va a git). Debe ser el MISMO valor que el secreto EMBED_SECRET de Cloudflare Pages.
EMBED_ORIGIN = os.environ.get("HUB_EMBED_ORIGIN", "https://hub-edicion.pages.dev")


def get_embed_secret():
    s = os.environ.get("EMBED_SECRET", "").strip()
    if s:
        return s
    path = os.path.join(HERE, ".embed-secret")
    if os.path.isfile(path):
        with open(path, "r") as f:
            return f.read().strip() or None
    return None


def embed_link(boda):
    """{boda, url} para pegar en Notion, o None sin secreto. boda = slug ("renata-emilio")."""
    import hmac, hashlib
    secret = get_embed_secret()
    if not secret:
        return None
    k = hmac.new(secret.encode(), ("embed:" + boda).encode(), hashlib.sha256).hexdigest()[:20]
    return {"boda": boda, "url": "%s/embed?boda=%s&k=%s" % (EMBED_ORIGIN, boda, k)}


# ── Cliente Notion ───────────────────────────────────────────────────────────
# Notion limita a ~3 peticiones/segundo de media. Una extracción completa son
# ~200 peticiones (una por sub-DB de escenas/sesiones de cada etapa de cada boda),
# así que sin freno el extractor dispara ráfagas por encima del límite y Notion
# responde 429. Antes eso reventaba la extracción entera (en GitHub Actions llegaba un correo de
# "Publicar dashboard failed" cada pocas horas): 4 intentos separados 1-3 s no
# alcanzan cuando el bloqueo dura más. El arreglo es doble: espaciar SIEMPRE las
# peticiones por debajo del límite (así casi nunca se toca el 429) y, si aun así
# aparece, reintentar con backoff exponencial de verdad.
NOTION_MIN_INTERVAL = 0.40          # s entre peticiones → 2.5 req/s, con margen bajo el 3/s
NOTION_TRIES = 6                    # intentos por petición ante 429 / 5xx / red
_rate_lock = threading.Lock()
_last_req = [0.0]


def _throttle():
    """Espacia las peticiones a Notion para no pasar de ~3 req/s."""
    with _rate_lock:
        gap = time.time() - _last_req[0]
        if gap < NOTION_MIN_INTERVAL:
            time.sleep(NOTION_MIN_INTERVAL - gap)
        _last_req[0] = time.time()


class NotionError(RuntimeError):
    """Respuesta de error de Notion (HTTP). code: 429/5xx = temporal; el resto, rechazo."""
    def __init__(self, code, msg):
        RuntimeError.__init__(self, msg)
        self.code = code


# Modo "cola" (solo en el hilo que sube la cola local): sin internet falla en ~1-2 s en vez de
# ~30 s de reintentos, y el POST que CREA una página no se reintenta solo (si la respuesta se
# perdió, Notion ya la creó: la cola lo comprueba antes de volver a crearla).
_notion_opts = threading.local()


def notion(method, path, body=None):
    fast = getattr(_notion_opts, "fast", False)
    creates = method == "POST" and path == "/pages"
    token = get_token()
    if not token:
        raise RuntimeError("NO_TOKEN")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        "https://api.notion.com/v1" + path, data=data, method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        })
    for attempt in range(NOTION_TRIES):
        last = attempt == NOTION_TRIES - 1
        _throttle()
        try:
            with urllib.request.urlopen(req, timeout=8 if fast else 30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            # 429 = rate limit · 5xx = fallo temporal de Notion. Ambos se reintentan
            # respetando Retry-After y subiendo la espera (2, 4, 8… hasta 30 s).
            # (Un 5xx al CREAR en modo cola no: pudo crearse igual; la cola lo comprueba.)
            if e.code in (429, 500, 502, 503, 504) and not last and not (fast and creates and e.code != 429):
                try:
                    hinted = float(e.headers.get("Retry-After", "") or 0)
                except ValueError:
                    hinted = 0.0
                time.sleep(min(max(hinted, 2.0 * (2 ** attempt)), 30.0))
                continue
            detail = e.read().decode("utf-8", "ignore")
            raise NotionError(e.code, "Notion %s: %s" % (e.code, detail[:300]))
        except Exception:
            if fast and (creates or attempt >= 1):
                raise                # sin red: que la cola lo guarde y reintente después
            if not last:
                time.sleep(min(1.0 * (2 ** attempt), 15.0))
                continue
            raise


def query_db(db_id, filt=None):
    out, cursor = [], None
    while True:
        body = {"page_size": 100}
        if filt:
            body["filter"] = filt
        if cursor:
            body["start_cursor"] = cursor
        d = notion("POST", "/databases/%s/query" % db_id, body)
        out += d.get("results", [])
        if d.get("has_more"):
            cursor = d.get("next_cursor")
        else:
            break
    return out


def children(block_id):
    out, cursor = [], None
    while True:
        q = "/blocks/%s/children?page_size=100" % block_id
        if cursor:
            q += "&start_cursor=" + cursor
        d = notion("GET", q)
        out += d.get("results", [])
        if d.get("has_more"):
            cursor = d.get("next_cursor")
        else:
            break
    return out


_CONTAINERS = {"column_list", "column", "toggle", "synced_block", "callout",
               "quote", "bulleted_list_item", "numbered_list_item", "to_do", "template"}
def iter_child_databases(block_id, depth=0):
    """Devuelve TODOS los bloques child_database bajo un bloque, incluso si están
    anidados dentro de columnas, toggles, etc."""
    out = []
    if depth > 3:
        return out
    for blk in children(block_id):
        t = blk.get("type")
        if t == "child_database":
            out.append(blk)
        elif blk.get("has_children") and t in _CONTAINERS:
            out += iter_child_databases(blk["id"], depth + 1)
    return out


# En Notion las columnas título de las sub-DBs conviven acentuadas y sin acentuar
# ("Sesión" y "Sesion" en la misma boda), así que comparamos sin acentos.
def _sinacento(s):
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()


def _is_sesion(title_prop):
    return _sinacento(title_prop).startswith("sesion")


_db_meta_cache = {}
_db_has_dates = {}   # db_id -> tiene fechas "Inicio" y "Fin" (= registro de sesiones de verdad)
def db_title_prop(db_id):
    if db_id in _db_meta_cache:
        return _db_meta_cache[db_id]
    d = notion("GET", "/databases/%s" % db_id)
    name = None
    for k, v in d.get("properties", {}).items():
        if v.get("type") == "title":
            name = k
            break
    _db_meta_cache[db_id] = name
    dates = {_sinacento(k) for k, v in d.get("properties", {}).items() if v.get("type") == "date"}
    _db_has_dates[db_id] = {"inicio", "fin"} <= dates
    return name


def is_session_log_db(db_id):
    """OJO: la DB "Tiempo total" de cada etapa TAMBIÉN titula su columna "Sesión"; solo
    la DB de Sesiones de verdad tiene fechas Inicio y Fin. El sprint escribe solo en esa."""
    try:
        db_title_prop(db_id)
    except Exception:
        return False
    return _db_has_dates.get(db_id, False)


# ── Extractores de propiedades ───────────────────────────────────────────────
def p_title(props, name):
    v = props.get(name)
    if v and v.get("type") == "title":
        return "".join(t["plain_text"] for t in v["title"])
    return ""

def title_any(props):
    for k, v in props.items():
        if v.get("type") == "title":
            return "".join(t["plain_text"] for t in v["title"])
    return ""

def p_select(props, name):
    v = props.get(name)
    if not v:
        return None
    if v.get("type") == "select":
        return v["select"]["name"] if v.get("select") else None
    if v.get("type") == "status":
        return v["status"]["name"] if v.get("status") else None
    if v.get("type") == "formula" and (v.get("formula") or {}).get("type") == "string":
        return v["formula"].get("string") or None
    return None

def p_number(props, name):
    v = props.get(name)
    return v.get("number") if v and v.get("type") == "number" else None

def p_orden(props):
    """Propiedad "Orden" (admite decimales: 4.1…4.4); sin valor va al final."""
    o = p_number(props, "Orden")
    return 99 if o is None else o

def p_rich(props, *names):
    for name in names:
        v = props.get(name)
        if v and v.get("type") == "rich_text":
            txt = "".join(t["plain_text"] for t in v["rich_text"])
            if txt:
                return txt
    return ""

def first_date(props):
    for k, v in props.items():
        if v.get("type") == "date" and v.get("date"):
            return v["date"].get("start"), v["date"].get("end")
    return None, None

def p_date(props, name):
    v = props.get(name)
    if v and v.get("type") == "date" and v.get("date"):
        return v["date"].get("start")
    return None

def parse_iso_local(s):
    """Parsea un ISO datetime de Notion (puede venir en UTC 'Z' o con offset)
    y lo convierte a HORA LOCAL de esta Mac. Devuelve datetime naive local."""
    if not s or "T" not in s:
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except Exception:
        try:
            return datetime.datetime.strptime(s[:16], "%Y-%m-%dT%H:%M")
        except Exception:
            return None

def hours_between(ini, fin):
    """Horas entre dos ISO datetimes. Precisión a minuto."""
    a = parse_iso_local(ini)
    b = parse_iso_local(fin)
    if not a or not b:
        return None
    h = (b - a).total_seconds() / 3600.0
    return h if h > 0 else None

def page_icon(page):
    ic = page.get("icon")
    if ic and ic.get("type") == "emoji":
        return ic["emoji"]
    return "⛪"

def norm_estado(s):
    if not s:
        return "wait"
    t = s.lower()
    if "🟢" in s or "complet" in t or "hecho" in t:
        return "done"
    if "🔵" in s or "progreso" in t or "curso" in t:
        return "live"
    return "wait"

def _dia_extra(valor):
    """Columna «Día» de una escena: Preboda → "Día 1", Tornaboda → "Día 3"; si no, None."""
    v = _sinacento(valor or "")
    if v == "preboda":
        return "Día 1"
    if v == "tornaboda":
        return "Día 3"
    return None


def parse_day(title):
    if not title:
        return "Escenas"
    t = title.lower()
    if "día 2" in t or "dia 2" in t or "d2" in t:
        return "Día 2"
    if "día 1" in t or "dia 1" in t or "d1" in t:
        return "Día 1"
    return "Escenas"


# ── Construcción del modelo del dashboard ────────────────────────────────────
def read_session_db(sb_id):
    """Lee una DB de 'Sesiones' -> (sessionLog, horas_totales, n_sesiones)."""
    log = []; total_h = 0.0; nsess = 0
    for ses in query_db(sb_id):
        pp = ses.get("properties", {})
        ini = p_date(pp, "Inicio"); fin = p_date(pp, "Fin")
        if not ini:  # fallback: primer prop date con rango
            for k, v in pp.items():
                if v.get("type") == "date" and v.get("date"):
                    ini = v["date"].get("start"); fin = fin or v["date"].get("end"); break
        h = hours_between(ini, fin)
        if h:
            total_h += h; nsess += 1
            ini_local = parse_iso_local(ini)
            esc = None
            for k, v in pp.items():
                if v.get("type") == "relation" and _sinacento(k).startswith("escena") and v.get("relation"):
                    esc = v["relation"][0]["id"]; break
            log.append({
                "name": p_title(pp, "Sesion") or title_any(pp),
                "inicio": ini_local.strftime("%Y-%m-%dT%H:%M") if ini_local else ini,
                "min": int(round(h * 60)),
                "tipo": p_select(pp, "Tipo"),
                "ronda": p_number(pp, "Ronda"),
                "escena": esc,   # para que el sprint proponga la última escena trabajada
            })
    return log, total_h, nsess


def _etapa_sin_escenas(etapa, fase):
    """Etapas que se trabajan sin escenas aunque tengan tabla con columna «Escena»:
    Música (DCT) / Selección musical (DCT). No toca «Musicalización» ni Música (TEAS/HL/SF)."""
    e = _sinacento(etapa or "")
    musica = e.startswith("musica (") or e.startswith("seleccion musical")
    return musica and ("dct" in e or _sinacento(fase or "") == "dct")


def build_wedding(page):
    props = page.get("properties", {})
    name = p_title(props, "Nombre") or title_any(props)
    studio = p_select(props, "Cliente / Línea")   # 13-nov-2026: «Subcategoría» se borró de Notion
    status = p_select(props, "Status")
    prioridad = p_select(props, "Prioridad")
    ps, pe = first_date(props)
    wedding = {
        "id": page.get("id"),   # ID de la página en Notion: identidad estable (el nombre se puede corregir)
        "name": name, "icon": page_icon(page), "studio": studio,
        "status": status, "priority": prioridad,
        "price": p_number(props, "Total"),   # precio cobrado (MXN) para rentabilidad $/h
        # 20-nov: qué se entrega (select «Entregables» de Trabajo: Teaser · DCT + SF/HL ·
        # Completo). Vacío = el front lo deduce de las fases y escenas, como antes.
        "entregables": p_select(props, "Entregables"),
        "url": page.get("url", ""),
        "projectStart": ps, "projectEnd": pe,
        "stages": [],
    }
    # Encontrar la sub-DB "Tracking de Edición" dentro de la página de la boda. Puede estar
    # dentro de columnas (p. ej. con la tarjeta /embed al lado, 11-nov): antes solo se miraba
    # el primer nivel y la boda se quedaba sin etapas y desaparecía del tablero.
    blocks = iter_child_databases(page["id"])
    tracking_db = None
    for blk in blocks:
        if blk.get("type") == "child_database":
            t = blk["child_database"].get("title", "")
            if "tracking" in t.lower():
                tracking_db = blk["id"]
                break
    if not tracking_db:
        # Bodas de SOLO correcciones / sesiones sueltas: un "Sesiones" directo bajo la
        # página (sin etapas). Capturamos sus sesiones como una etapa "Correcciones".
        for blk in blocks:
            if blk.get("type") != "child_database":
                continue
            bid = blk["id"]; title = blk["child_database"].get("title", "")
            try:
                is_ses = _is_sesion(db_title_prop(bid)) or ("sesi" in _sinacento(title))
            except Exception:
                is_ses = "sesi" in _sinacento(title)
            if is_ses:
                log, th, ns = read_session_db(bid)
                if ns:
                    wedding["stages"].append({
                        "etapa": "Correcciones", "fase": None,
                        "estado": "done", "orden": 99,
                        "start": None, "end": None,
                        "isCorrections": True, "sessionDb": bid if is_session_log_db(bid) else None,
                        "scenes": [], "hours": round(th, 1), "sessions": ns, "sessionLog": log,
                    })
        return wedding

    for st in query_db(tracking_db):
        wedding["stages"].append(build_stage(st))
    wedding["stages"].sort(key=lambda x: x["orden"])
    return wedding


def build_stage(st):
    """Una etapa (fila de «Tracking de Edición») con sus escenas y sesiones. La usa
    build_wedding para cada etapa y refresh_item para releer solo la etapa del sprint."""
    sp = st.get("properties", {})
    s_start, s_end = first_date(sp)
    s_etapa = p_title(sp, "Etapa") or title_any(sp)
    stage = {
        "id": st["id"],      # página de la etapa (el sprint la pasa a 🔵 si estaba ⚪️)
        "etapa": s_etapa,
        "fase": p_select(sp, "Fase"),
        "estado": norm_estado(p_select(sp, "Estado")),
        "orden": p_orden(sp),
        "start": s_start, "end": s_end,
        # "Cambios"/"Correcciones" se trackean pero NO cuentan como tiempo de edición
        # (dependen de terceros: el estudio). OJO: "correcciones" plural ≠
        # "Corrección de Color y Finalización" (etapa normal de edición, singular).
        "isCorrections": ("cambios" in s_etapa.lower()) or ("correcciones" in s_etapa.lower()),
        "scenes": [], "hours": None, "sessions": 0, "sessionLog": [],
        "sessionDb": None,   # DB "Sesiones" de la etapa (el sprint registra aquí)
    }
    total_h = 0.0
    nsess = 0
    # 2-dic-2026: Música (DCT) ya no se registra por escenas (se musicaliza brincando
    # entre escenas): solo sesiones y «Finalizar la etapa», como Setup. Su tabla
    # «Selección musical» sigue (lista de canciones para musicar), pero nunca cuenta
    # como escenas, aunque una boda vieja o una plantilla aún tenga la columna «Escena».
    sin_escenas = _etapa_sin_escenas(s_etapa, stage["fase"])
    # Sub-DBs dentro de la etapa: "Escena" -> escenas · "Sesion" -> horas efectivas
    for sb in iter_child_databases(st["id"]):
        sb_id = sb["id"]
        sb_title = sb["child_database"].get("title", "")
        try:
            title_prop = db_title_prop(sb_id)
        except Exception:
            # Notion niega el acceso a algunas sub-DBs huérfanas ("Untitled", sin
            # data sources). Antes se saltaba la sub-DB entera, así que si una DB
            # de Sesiones real fallara se perderían sus horas EN SILENCIO. Ahora
            # caemos al nombre del bloque, igual que la rama de solo-correcciones.
            title_prop = None
        if _sinacento(title_prop).startswith("escena") and not sin_escenas:
            day = parse_day(sb_title)
            for sc in query_db(sb_id):
                scp = sc.get("properties", {})
                c_start, c_end = first_date(scp)
                stage["scenes"].append({
                    "id": sc["id"],
                    "escena": p_title(scp, "Escena") or title_any(scp),
                    "estado": norm_estado(p_select(scp, "Estado")),
                    "orden": p_orden(scp),
                    "cancion": p_rich(scp, "Cancion", "Canción"),
                    # Preboda (13-nov): las escenas «Civil (Pre)», «Sesión (Pre)»… llevan la
                    # columna Día = Preboda; cuentan como el Día 1 (boda de 2 días).
                    # Tornaboda (22-nov): «Sesión (Tor)», «Comida (Tor)»… llevan Día = Tornaboda;
                    # son el día después de la boda → "Día 3" (suma un día más).
                    "dia": _dia_extra(p_select(scp, "Día") or p_select(scp, "Dia")) or day,
                    "start": c_start, "end": c_end,
                })
        elif _is_sesion(title_prop) or "sesion" in _sinacento(sb_title):
            log, th, ns = read_session_db(sb_id)
            stage["sessionLog"].extend(log); total_h += th; nsess += ns
            if not stage["sessionDb"] and is_session_log_db(sb_id):
                stage["sessionDb"] = sb_id
    if nsess:
        stage["hours"] = round(total_h, 1)
        stage["sessions"] = nsess
    stage["scenes"].sort(key=lambda x: x["orden"])
    return stage


# ── Registrar una sesión (sprint de enfoque) ─────────────────────────────────
def _iso_ok(v):
    try:
        return datetime.datetime.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None


def validate_session(item):
    """Devuelve un mensaje de error o None. item = {id, db, inicio, fin, tipo, escena?, ronda?}."""
    if not isinstance(item, dict) or not item.get("db") or not item.get("id"):
        return "Faltan datos de la sesión"
    a, b = _iso_ok(item.get("inicio")), _iso_ok(item.get("fin"))
    if not a or not b or a.tzinfo is None or b.tzinfo is None:
        return "Inicio/Fin inválidos"
    mins = (b - a).total_seconds() / 60
    if mins < 1:
        return "Sesión de menos de 1 minuto"
    if mins > 8 * 60:
        return "Sesión de más de 8 horas"
    if item.get("tipo") not in (None, "Edición", "Gestión"):
        return "Tipo inválido"
    return None


def _same_instant(notion_iso, dt):
    """¿La fecha de Notion (puede venir en UTC o con milisegundos) es el mismo minuto que dt?"""
    try:
        a = datetime.datetime.fromisoformat((notion_iso or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if a.tzinfo is None or dt is None:
        return False
    return abs((a - dt).total_seconds()) < 60


def find_session_page(db, schema, item):
    """¿Ya hay en esa DB una sesión con este mismo Inicio y Fin? Pasa cuando un envío se cortó
    justo después de que Notion la creara (la respuesta no llegó): así no se duplica."""
    ini = next((k for k, v in schema.items() if v.get("type") == "date" and _sinacento(k) == "inicio"), None)
    fin = next((k for k, v in schema.items() if v.get("type") == "date" and _sinacento(k) == "fin"), None)
    a, b = _iso_ok(item.get("inicio")), _iso_ok(item.get("fin"))
    if not ini or not fin or not a or not b:
        return None
    since = (a - datetime.timedelta(days=1)).isoformat()
    for r in query_db(db, {"property": ini, "date": {"on_or_after": since}}):
        p = r.get("properties", {})
        if _same_instant(((p.get(ini) or {}).get("date") or {}).get("start"), a) and \
           _same_instant(((p.get(fin) or {}).get("date") or {}).get("start"), b):
            return r
    return None


def total_db_ok(total_db, session_db):
    """¿La DB "Tiempo total" a la que apunta la columna Total es de ESTA tabla de Sesiones?
    Al copiar una tabla Sesiones de otra boda, su columna Total sigue apuntando al "Tiempo
    total" de la boda original (pasó con el primer proyecto freelance, copiado de la etapa
    Cambios de una boda: el sprint ligaba sus sesiones a esa boda). La DB buena tiene una
    relación de vuelta a esta tabla; si tiene relaciones pero ninguna vuelve aquí, no se liga."""
    try:
        props = notion("GET", "/databases/%s" % total_db).get("properties", {})
    except Exception:
        return False
    targets = {(v.get("relation") or {}).get("database_id", "").replace("-", "")
               for v in props.values() if v.get("type") == "relation"}
    targets.discard("")
    return not targets or session_db.replace("-", "") in targets


def create_session(item, step=None, save_step=None):
    """Crea una fila en la DB "Sesiones" de una etapa IGUAL que el registro manual:
    título "Sesión", Inicio, Fin, Tipo, Escena (relación) y Total (relación a la fila
    de "Tiempo total" de la etapa que corresponde a su Tipo: Edición / Gestión).
    Solo llena las propiedades que existen en esa DB (las plantillas varían).
    step/save_step (cola local): lo ya hecho de un envío anterior que se cortó (página
    creada, estados movidos), para retomarlo sin duplicar. save_step() lo guarda en disco."""
    step = step if step is not None else {}
    save_step = save_step or (lambda: None)
    db = item["db"]; tipo = item.get("tipo") or "Edición"
    if step.get("page"):
        return _session_status(item, step, save_step)
    schema = notion("GET", "/databases/%s" % db).get("properties", {})
    dates = {_sinacento(k) for k, v in schema.items() if v.get("type") == "date"}
    if not {"inicio", "fin"} <= dates:      # salvaguarda: nunca escribir en "Tiempo total" u otra DB
        raise RuntimeError("Esa DB no es un registro de Sesiones (sin Inicio/Fin)")
    if step.get("posting"):                 # el envío anterior se cortó al crearla: ¿llegó a Notion?
        dup = find_session_page(db, schema, item)
        if dup:
            step["page"] = {"id": dup.get("id"), "url": dup.get("url")}
            step.pop("posting", None); save_step()
            return _session_status(item, step, save_step)
    props = {}
    for name, p in schema.items():
        t, n = p.get("type"), _sinacento(name)
        if t == "title":
            props[name] = {"title": [{"text": {"content": "Sesión"}}]}
        elif t == "date" and n == "inicio":
            props[name] = {"date": {"start": item["inicio"]}}
        elif t == "date" and n == "fin":
            props[name] = {"date": {"start": item["fin"]}}
        elif t == "select" and n == "tipo":
            if tipo in [o["name"] for o in p["select"].get("options", [])]:
                props[name] = {"select": {"name": tipo}}
        elif t == "number" and n == "ronda" and item.get("ronda") is not None:
            props[name] = {"number": item["ronda"]}
        elif t == "relation" and n.startswith("escena") and item.get("escena"):
            props[name] = {"relation": [{"id": item["escena"]}]}
        elif t == "relation" and n == "total":
            tid = p["relation"].get("database_id")
            if tid and total_db_ok(tid, db):
                for r in query_db(tid):
                    if _sinacento(title_any(r.get("properties", {}))) == _sinacento(tipo):
                        props[name] = {"relation": [{"id": r["id"]}]}
                        break
    step["posting"] = True; save_step()     # a partir de aquí, un corte puede dejarla creada
    page = notion("POST", "/pages", {"parent": {"database_id": db}, "properties": props})
    step["page"] = {"id": page.get("id"), "url": page.get("url")}
    step.pop("posting", None); save_step()
    return _session_status(item, step, save_step)


def _session_status(item, step, save_step):
    """La sesión ya existe: etapa/escena ⚪️ → 🔵. Si es un fallo de red en modo cola, se
    reintenta luego (la sesión no se vuelve a crear); si Notion lo rechaza, se avisa y listo."""
    out = {"id": step["page"]["id"], "url": step["page"]["url"], "moved": list(step.get("moved", []))}
    done = step.setdefault("status", [])
    for kind, pid in (("etapa", item.get("stageId")), ("escena", item.get("escena"))):
        if not pid or kind in done:
            continue
        try:
            if set_in_progress(pid, item["inicio"], kind):
                out["moved"].append(kind)
                step["moved"] = out["moved"]
        except Exception as e:
            if getattr(_notion_opts, "fast", False) and is_transient(e):
                raise
            out.setdefault("warn", []).append("%s: %s" % (kind, str(e)[:120]))
        done.append(kind); save_step()
    return out


def set_in_progress(page_id, start_iso, kind):
    """Lo que harías a mano al empezar a trabajar algo: Estado ⚪️/vacío → 🔵 (nunca
    retrocede un 🔵/🟢) y, si su fecha de inicio está vacía, la llena con la de la sesión.
    kind="etapa": fecha "Del → Al" (solo día) · kind="escena": fecha "Inicio" (con hora).
    Devuelve True si cambió el estado."""
    page = notion("GET", "/pages/%s" % page_id)
    props = page.get("properties", {})
    upd, moved = {}, False
    est = next((n for n in ("Estado (Select)", "Estado")
                if (props.get(n) or {}).get("type") in ("select", "status")), None)
    if est:
        t = props[est]["type"]
        cur = (props[est].get(t) or {}).get("name")
        if norm_estado(cur) == "wait":
            dbid = (page.get("parent") or {}).get("database_id")
            opts = []
            if dbid:
                opts = notion("GET", "/databases/%s" % dbid).get("properties", {}).get(est, {}).get(t, {}).get("options", [])
            blue = next((o["name"] for o in opts if norm_estado(o["name"]) == "live"), None)
            if blue:
                upd[est] = {t: {"name": blue}}
                moved = True
    for name, v in props.items():
        if v.get("type") != "date" or v.get("date"):
            continue
        if kind == "etapa":          # la etapa tiene una sola fecha (rango "Del → Al")
            upd[name] = {"date": {"start": start_iso[:10]}}
            break
        if _sinacento(name) == "inicio":
            upd[name] = {"date": {"start": start_iso}}
            break
    if upd:
        notion("PATCH", "/pages/%s" % page_id, {"properties": upd})
    return moved


def set_done(page_id, fin_iso, kind):
    """Lo que harías a mano al acabar algo: Estado → 🟢 y su fecha de fin, si está vacía.
    kind="escena": "Fin" (con hora) · kind="etapa": el final del rango "Del → Al" (solo día;
    si tampoco tenía inicio, lo pone el mismo día). Devuelve True si cambió el estado."""
    page = notion("GET", "/pages/%s" % page_id)
    props = page.get("properties", {})
    upd, moved = {}, False
    est = next((n for n in ("Estado (Select)", "Estado")
                if (props.get(n) or {}).get("type") in ("select", "status")), None)
    if est:
        t = props[est]["type"]
        cur = (props[est].get(t) or {}).get("name")
        if norm_estado(cur) != "done":
            dbid = (page.get("parent") or {}).get("database_id")
            opts = []
            if dbid:
                opts = notion("GET", "/databases/%s" % dbid).get("properties", {}).get(est, {}).get(t, {}).get("options", [])
            green = next((o["name"] for o in opts if norm_estado(o["name"]) == "done"), None)
            if green:
                upd[est] = {t: {"name": green}}
                moved = True
    for name, v in props.items():
        if v.get("type") != "date":
            continue
        d = v.get("date") or {}
        if kind == "etapa":          # la etapa tiene una sola fecha (rango "Del → Al")
            if not d.get("end"):
                upd[name] = {"date": {"start": d.get("start") or fin_iso[:10], "end": fin_iso[:10]}}
            break
        if _sinacento(name) == "fin":
            if not d.get("start"):
                upd[name] = {"date": {"start": fin_iso}}
            break
    if upd:
        notion("PATCH", "/pages/%s" % page_id, {"properties": upd})
    return moved


def last_session_end(db, escena=None):
    """Fin de la última sesión registrada en esa DB de Sesiones (solo las de esa escena si se
    da). Es la hora de cierre de «Finalizar la escena / la etapa»: se termina cuando acabó la
    última sesión, no cuando se toca el botón. ISO con la zona del Mac, o None si no hay."""
    schema = notion("GET", "/databases/%s" % db).get("properties", {})
    fin = next((k for k, v in schema.items() if v.get("type") == "date" and _sinacento(k) == "fin"), None)
    if not fin:
        return None
    filt = {"property": fin, "date": {"is_not_empty": True}}
    if escena:
        rel = next((k for k, v in schema.items()
                    if v.get("type") == "relation" and _sinacento(k).startswith("escena")), None)
        if not rel:
            return None
        filt = {"and": [filt, {"property": rel, "relation": {"contains": escena}}]}
    d = notion("POST", "/databases/%s/query" % db,
               {"page_size": 1, "filter": filt, "sorts": [{"property": fin, "direction": "descending"}]})
    for r in d.get("results", []):
        v = (((r.get("properties") or {}).get(fin) or {}).get("date") or {}).get("start")
        try:
            dt = datetime.datetime.fromisoformat((v or "").replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:            # fecha sin hora: no sirve como hora de cierre
            return None
        if dt.utcoffset():               # tal cual se registró (con la zona de quien la registró)
            return dt.isoformat(timespec="seconds")
        return dt.astimezone().isoformat(timespec="seconds")   # en UTC: a la hora del Mac
    return None


def validate_close(item):
    """item = {id, db, cerrar: "escena"|"etapa", fin, stageId?, escena?, ultima?}.
    ultima=True (botones «Finalizar…» sin bloque en marcha): la fecha de fin es la de la
    última sesión de esa escena/etapa; "fin" queda solo de respaldo si no hay ninguna."""
    if not isinstance(item, dict) or not item.get("db") or not item.get("id"):
        return "Faltan datos del cierre"
    if item.get("cerrar") not in ("escena", "etapa"):
        return "Cierre inválido"
    f = _iso_ok(item.get("fin"))
    if not f or f.tzinfo is None:
        return "Fin inválido"
    if item["cerrar"] == "escena" and not item.get("escena"):
        return "Falta la escena"
    if item["cerrar"] == "etapa" and not item.get("stageId"):
        return "Falta la etapa"
    return None


def close_targets(item, step=None, save_step=None):
    """Cierra la escena (y la etapa si cerrar="etapa") al terminar un sprint.
    Devuelve las que pasaron a 🟢: ["escena", "etapa"]. step/save_step: como en create_session
    (cerrar es idempotente; solo evita repetir peticiones y conserva lo que pasó a 🟢)."""
    step = step if step is not None else {}
    save_step = save_step or (lambda: None)
    done = step.setdefault("closed", [])
    hecho = step.setdefault("did", [])
    order = [("escena", item.get("escena"))]
    if item.get("cerrar") == "etapa":
        order.append(("etapa", item.get("stageId")))
    if item.get("ultima") and "fin" not in step:     # se calcula una vez (los reintentos usan la misma)
        step["fin"] = last_session_end(item["db"], item.get("escena") if item.get("cerrar") == "escena" else None) \
            or item["fin"]
        save_step()
    fin = step.get("fin") or item["fin"]
    for kind, pid in order:
        if not pid or kind in hecho:
            continue
        if set_done(pid, fin, kind):
            done.append(kind)
        hecho.append(kind); save_step()
    return list(done)


def session_targets(data):
    """DB de Sesiones → {etapa: id de su página, escenas: ids}. Es la lista blanca del
    registro: solo se escribe en etapas/escenas que existen en el tablero."""
    out = {}
    for w in (data or {}).get("weddings", []):
        for s in w.get("stages", []):
            if s.get("sessionDb"):
                out[s["sessionDb"]] = {"stage": s.get("id"),
                                       "scenes": {sc.get("id") for sc in s.get("scenes") or [] if sc.get("id")}}
    for p in (data or {}).get("projects", []):     # otros proyectos: sin etapa ni escenas
        if p.get("sessionDb"):
            out[p["sessionDb"]] = {"stage": None, "scenes": set()}
    return out


def target_error(item, targets):
    t = targets.get(item.get("db"))
    if not t:
        return "Etapa desconocida"
    if item.get("stageId") and t["stage"] and item["stageId"] != t["stage"]:
        return "La etapa no corresponde a esa DB de Sesiones"
    if item.get("escena") and item["escena"] not in t["scenes"]:
        return "La escena no es de esa etapa"
    return None


RECENT_DONE_DAYS = 45  # bodas finalizadas editadas en los últimos N días siguen en el tablero

# Estados de Notion que cuentan como "boda terminada/entregada". Se comparan en
# minúsculas. OJO: las opciones del estado en Notion se han renombrado en el
# pasado ("Hecho" → "Finalizadas"), así que filtramos en Python por este conjunto
# en vez de codificar un nombre exacto en la consulta (que reventaba con un 400
# cuando la opción dejaba de existir y tiraba todo a las bodas de respaldo).
DONE_STATUSES = {"hecho", "finalizadas", "finalizada", "complete", "completado", "done"}

# Se pone a True cuando la consulta a Notion falla y caemos a FALLBACK_WEDDING_PAGES.
# Ese respaldo son 2 bodas hardcodeadas: un tablero MUTILADO que parece sano. Sin esta
# marca, publish.py lo subía a KV y borraba el tablero bueno en silencio (ya pasó una
# vez, con el 400 del Status renombrado). Ahora build_data lo etiqueta y el publicador
# se niega a sobrescribir la nube con datos degradados.
DISCOVERY_DEGRADED = [False]

# Páginas de bodas finalizadas que la última consulta dejó FUERA del tablero (más de
# RECENT_DONE_DAYS sin cambios). build_data las usa para rellenar, una sola vez, la
# curva ("ghost") de las entradas del archivo que aún no la tienen.
DROPPED_DONE_PAGES = []


def discover_wedding_pages(archive=None):
    """Trae TODAS las páginas Tipo=Boda y descarta solo las finalizadas que llevan
    inactivas más de RECENT_DONE_DAYS días — para no perder proyectos recién
    cerrados (p.ej. correcciones post-entrega que acabas hoy) ni las que siguen en
    curso o en correcciones. Robusto ante renombrados del estado en Notion.

    "Inactiva" = última SESIÓN trackeada (lastActivity del archivo histórico), no la
    fecha de edición de la página: una edición masiva en Notion (p. ej. la reestructura
    del 1-nov-2026, que añadió "Cliente / Línea" a todas las filas) ponía todas las
    bodas entregadas como "editadas hoy" y las regresaba al tablero. Cuenta la más
    reciente entre esa última sesión y el fin del rango "Fecha" (la entrega); solo si
    no hay ninguna de las dos se usa last_edited_time (así una boda recién cerrada
    nunca se queda fuera sin archivarse)."""
    DISCOVERY_DEGRADED[0] = False
    last_act = {}   # por ID de página (y por nombre, para entradas viejas del archivo sin ID)
    for e in (archive or []):
        v = e.get("lastActivity") or e.get("lastEnd")
        for k in (e.get("id"), (e.get("name") or "").strip().lower()):
            if k:
                last_act[k] = v
    del DROPPED_DONE_PAGES[:]
    cutoff = (datetime.date.today() - datetime.timedelta(days=RECENT_DONE_DAYS)).isoformat()
    filt = {"property": "Tipo", "select": {"equals": "Boda"}}
    try:
        pages = query_db(TRABAJO_DB_ID, filt)
        if pages:
            kept = []
            for p in pages:
                status = (p_select(p.get("properties", {}), "Status") or "").strip().lower()
                props = p.get("properties", {})
                name = (p_title(props, "Nombre") or title_any(props)).strip().lower()
                ps, pe = first_date(props)  # rango "Fecha" del proyecto: el fin es la entrega
                activity = max(last_act.get(p.get("id")) or last_act.get(name) or "", (pe or ps or "")[:10]) \
                    or (p.get("last_edited_time") or "")[:10]
                if status in DONE_STATUSES and activity < cutoff:
                    DROPPED_DONE_PAGES.append(p)  # para rellenar su curva en el archivo
                    continue  # finalizada y sin actividad reciente → fuera del tablero
                kept.append(p)
            if kept:
                return kept
    except Exception as e:
        sys.stderr.write("[aviso] consulta a DB raíz falló (%s); usando bodas conocidas\n" % e)
    # Respaldo: traer las páginas conocidas directamente (tablero degradado)
    DISCOVERY_DEGRADED[0] = True
    pages = []
    for pid in FALLBACK_WEDDING_PAGES:
        try:
            pages.append(notion("GET", "/pages/%s" % pid))
        except Exception as e:
            sys.stderr.write("[aviso] no se pudo traer %s (%s)\n" % (pid, e))
    return pages


# ── Otros proyectos (no bodas): freelance, iglesia, etc. ─────────────────────
# Filas de "Trabajo" con Tipo = Proyecto (12-nov-2026; el primero, un video musical freelance).
# No siguen la plantilla de bodas: solo una DB "Sesiones" directa en la página (más
# "Total" y "Panel de Control", como una etapa). Viajan en el payload como "projects",
# APARTE de "weddings", para que nada de las estadísticas de bodas (carrera, historial,
# tarifa, dona por etapa, archivo) los vea. Cuentan en Hoy y Tu ritmo (lo pidió Jordi).
# Hay ~50 proyectos viejos (2021-2025, todos "Finalizadas"): para no gastar peticiones,
# un proyecto finalizado solo se lee si su "Fecha" cae en los últimos RECENT_DONE_DAYS.
def discover_project_pages():
    cutoff = (datetime.date.today() - datetime.timedelta(days=RECENT_DONE_DAYS)).isoformat()
    try:
        pages = query_db(TRABAJO_DB_ID, {"property": "Tipo", "select": {"equals": "Proyecto"}})
    except Exception as e:
        sys.stderr.write("[aviso] no se pudieron leer los proyectos (%s)\n" % e)
        return []
    kept = []
    for p in pages:
        props = p.get("properties", {})
        status = (p_select(props, "Status") or "").strip().lower()
        ps, pe = first_date(props)
        if status in DONE_STATUSES and (pe or ps or "")[:10] < cutoff:
            continue   # terminado hace tiempo (o sin fecha): fuera, sin leer su contenido
        kept.append(p)
    return kept


def build_project(page):
    """Proyecto que no es boda → {name, client, status, price, sessionDb, sessionLog, …}.
    None si la página no tiene una DB de Sesiones de verdad (con Inicio y Fin)."""
    props = page.get("properties", {})
    ps, pe = first_date(props)
    proj = {
        "id": page.get("id"),   # para «Actualizar desde Notion» de solo este proyecto (refresh_item)
        "name": p_title(props, "Proyecto") or title_any(props), "icon": page_icon(page),
        "client": p_select(props, "Cliente / Línea"),
        "status": p_select(props, "Status"),
        "price": p_number(props, "Total"),
        "url": page.get("url", ""), "projectStart": ps, "projectEnd": pe,
        "sessionDb": None, "sessionLog": [], "hours": 0, "sessions": 0,
    }
    for blk in iter_child_databases(page["id"]):
        bid = blk["id"]
        if not is_session_log_db(bid):    # "Total" y "Panel de Control" no tienen Inicio/Fin
            continue
        log, th, ns = read_session_db(bid)
        proj["sessionDb"] = proj["sessionDb"] or bid
        proj["sessionLog"].extend(log)
        proj["hours"] = round(proj["hours"] + th, 1)
        proj["sessions"] += ns
    return proj if proj["sessionDb"] else None


# ── Archivo de proyectos que no son bodas (P7, 18-dic-2026) ─────────────────────
# Un proyecto terminado sale del tablero a los RECENT_DONE_DAYS y con él se iban sus horas de
# Hoy y Tu ritmo. Como el archivo de bodas, cada extracción guarda de los proyectos TERMINADOS
# con horas lo mínimo para seguir contándolas (fecha-hora de inicio y minutos de cada sesión),
# por ID de página. Solo crece; viaja en el payload como "projectArchive" y el front y los
# widgets suman las entradas que ya no están en "projects". Nada más (carrera, tarifa,
# historial) lo ve.
PROJECT_ARCHIVE_FILE = os.path.join(HERE, ".archive-projects.json")


def load_project_archive():
    try:
        with open(PROJECT_ARCHIVE_FILE, "r") as f:
            arc = json.load(f)
        return arc if isinstance(arc, list) else []
    except Exception:
        return []


def merge_project_archive(prev, projects):
    by = {e.get("id"): dict(e) for e in prev if isinstance(e, dict) and e.get("id")}
    today = datetime.date.today().isoformat()
    for pj in projects:
        status = (pj.get("status") or "").strip().lower()
        if status not in DONE_STATUSES or not pj.get("id") or not (pj.get("hours") or 0) > 0:
            continue
        old = by.get(pj["id"]) or {}
        by[pj["id"]] = {
            "id": pj["id"], "name": pj.get("name"), "client": pj.get("client"),
            "hours": pj.get("hours"), "sessions": pj.get("sessions"),
            "projectStart": pj.get("projectStart"), "projectEnd": pj.get("projectEnd"),
            "archivedAt": old.get("archivedAt") or today,
            "sessionLog": [{"inicio": x.get("inicio"), "min": x.get("min") or 0}
                           for x in pj.get("sessionLog") or [] if x.get("inicio")],
        }
    return sorted(by.values(), key=lambda e: e.get("projectEnd") or e.get("archivedAt") or "")


def union_project_archive(primary, extra):
    """Como union_archive: suma de `extra` lo que le falte a `primary` (por ID). Nunca quita."""
    out = [e for e in (primary or []) if isinstance(e, dict) and e.get("id")]
    have = {e["id"] for e in out}
    out += [e for e in (extra or []) if isinstance(e, dict) and e.get("id") and e["id"] not in have]
    return out


def archived_projects_off_board(data):
    """Entradas del archivo de proyectos que ya no están en el tablero (para sumar sus horas)."""
    on = {_norm_pid(p.get("id")) for p in (data or {}).get("projects", []) if p.get("id")}
    return [e for e in (data or {}).get("projectArchive", []) if _norm_pid(e.get("id")) not in on]


def build_projects():
    out = []
    for p in discover_project_pages():
        try:
            pr = build_project(p)
        except Exception as e:
            sys.stderr.write("[aviso] proyecto %s: %s\n" % (p.get("id"), e))
            continue
        if pr:
            out.append(pr)
    return out


# ── Archivo histórico de bodas entregadas ────────────────────────────────────
# El tablero solo conserva los datos COMPLETOS (etapas/escenas/sesiones) de bodas
# activas o recién cerradas (RECENT_DONE_DAYS) — así el selector no se vuelve una
# lista infinita y la extracción de Notion no crece sin fin. Para no perder la historia
# cuando una boda sale del tablero, cada extracción guarda/actualiza sus stats compactas
# (horas, escenas, días, precio, rondas) + su "ghost" en un archivo persistente que viaja
# en el payload como "archive". Lo usan la Carrera (fantasma), el Archivo de Proyectos y
# el heatmap. Solo se archivan bodas terminadas CON horas de edición trackeadas: las que
# no tienen sesiones no son referencia válida.
ARCHIVE_FILE = os.path.join(HERE, ".archive.json")


GHOST_VERSION = 3  # v2: + estado y nº de sesiones por etapa (para el Archivo de Proyectos)
                   # v3: + minutos por hora del día (hod), duración de cada sesión (durs) y
                   #     boda de 1 o 2 días (nDays) — para el Historial y "Tu ritmo" con todo

# boda de 2 días = tiene una escena "Día 1…"; +1 si tiene Tornaboda ("Día 3") (misma regla que daysOf del front)
DAY1_RE = re.compile(r"^\s*d[ií]a\s*(1|uno|previo)\b", re.I)


def wedding_entregables(w):
    """«Entregables» normalizado: 'teaser' (solo teaser), 'dct' (documental + SF/HL, sin
    teaser), 'completo' (teaser + todo) o None si está vacío. Misma regla que entOf del front."""
    t = _sinacento(w.get("entregables") or "")
    if not t:
        return None
    if "complet" in t:
        return "completo"
    if "dct" in t or "doc" in t or "hl" in t or "sf" in t:
        return "dct"
    if "teaser" in t:
        return "teaser"
    return None


def wedding_days(w):
    # solo teaser: no hay día previo que editar (la boda de 1 o 2 días es del documental)
    if wedding_entregables(w) == "teaser":
        return 1
    # 22-nov: días = boda + día previo (Preboda / «Día 1») + día después (Tornaboda / "Día 3")
    pre = tor = False
    for s in w.get("stages") or []:
        for sc in (s.get("scenes") or []):
            if DAY1_RE.match(sc.get("escena") or "") or sc.get("dia") == "Día 1":
                pre = True
            elif sc.get("dia") == "Día 3":
                tor = True
    return 1 + pre + tor


def wedding_ghost(w):
    """Esqueleto compacto de una boda para que la Carrera ("Contra tu fantasma"), el
    ADN, Dinero y el Archivo de Proyectos puedan seguir usándola cuando sale del
    tablero: por etapa, su estado, horas, nº de sesiones y escenas, y los minutos
    trabajados por día (no cada sesión). Desde v3 también los minutos por hora del día
    y la duración de cada sesión: lo poco que hace falta para "Tu ritmo" e Historial."""
    stages = []
    for s in w.get("stages") or []:
        days, hod, durs = {}, {}, []
        for x in (s.get("sessionLog") or []):
            if x.get("inicio"):
                d = x["inicio"][:10]
                m = x.get("min") or 0
                days[d] = days.get(d, 0) + m
                h = x["inicio"][11:13]
                if h.isdigit():
                    hod[str(int(h))] = hod.get(str(int(h)), 0) + m
                durs.append(m)
        stages.append({
            "etapa": s.get("etapa"), "fase": s.get("fase"),
            "isCorrections": bool(s.get("isCorrections")),
            "estado": s.get("estado"), "sessions": s.get("sessions") or 0,
            "hours": s.get("hours"), "nScenes": len(s.get("scenes") or []),
            "days": days, "hod": hod, "durs": durs,
        })
    return {"v": GHOST_VERSION, "projectStart": w.get("projectStart"),
            "projectEnd": w.get("projectEnd"), "nDays": wedding_days(w), "stages": stages}


def wedding_archive_stats(w):
    """Stats compactas de una boda (mismas semánticas que weddingStats del front)."""
    edit = [s for s in w["stages"] if not s.get("isCorrections")]
    hours = round(sum(s.get("hours") or 0 for s in edit), 1)
    scenes = sum(len(s.get("scenes") or []) for s in edit)
    days = sorted(d[:10] for s in edit for d in (s.get("start"), s.get("end")) if d)
    span = None
    if days:
        try:
            a = datetime.date.fromisoformat(days[0])
            b = datetime.date.fromisoformat(days[-1])
            span = max(1, (b - a).days + 1)
        except ValueError:
            pass
    # última actividad real: cualquier sesión (edición o cambios) o fecha de etapa
    acts = days + [(x.get("inicio") or "")[:10] for s in w["stages"] for x in (s.get("sessionLog") or [])]
    acts = [d for d in acts if d]
    rondas, any_corr = set(), False
    for s in w["stages"]:
        if not s.get("isCorrections"):
            continue
        for x in (s.get("sessionLog") or []):
            any_corr = True
            if x.get("ronda") is not None:
                rondas.add(x["ronda"])
    return {
        "id": w.get("id"), "name": (w.get("name") or "").strip(), "icon": w.get("icon"),
        "hours": hours, "scenes": scenes, "span": span,
        "price": w.get("price"), "rounds": len(rondas) or (1 if any_corr else 0),
        "entregables": w.get("entregables"),
        "lastEnd": days[-1] if days else None,
        "lastActivity": max(acts) if acts else None,  # lo usa discover_wedding_pages
        "ghost": wedding_ghost(w),
    }


def _write_json_atomic(path, obj):
    """Escribe a un temporal y lo renombra encima. Si el Mac se apaga o el proceso muere a
    media escritura, el archivo anterior queda intacto (antes podía quedar truncado: y un
    .archive.json ilegible se leía como "sin historia" y se sobrescribía vacío)."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_archive():
    try:
        with open(ARCHIVE_FILE, "r") as f:
            arc = json.load(f)
        return arc if isinstance(arc, list) else []
    except Exception:
        return []


def save_archive(archive):
    try:
        _write_json_atomic(ARCHIVE_FILE, archive)
    except Exception as e:
        sys.stderr.write("[archivo] no se pudo guardar %s: %s\n" % (ARCHIVE_FILE, e))


def _page_ident(p):
    """(id, nombre actual, inicio, fin) de una página de boda de Notion."""
    props = p.get("properties", {})
    ps, pe = first_date(props)
    return (p.get("id"), (p_title(props, "Nombre") or title_any(props) or "").strip(),
            (ps or "")[:10], (pe or "")[:10])


def adopt_archive_ids(archive, idents):
    """Identidad por ID de página (20-nov-2026). Antes el archivo se indexaba por NOMBRE:
    al corregir el título de una boda en Notion, su entrada vieja seguía viva con el
    nombre anterior y el dashboard la usaba como fantasma (la boda contra sí misma).
    `idents` = TODAS las bodas de Notion como (id, nombre, inicio, fin).
    · Entrada sin ID (de antes de este cambio): se le pone el de la página con su mismo
      nombre; si ninguna se llama así (la renombraron), el de la ÚNICA página sin entrada
      con el mismo inicio de proyecto (rango «Fecha»; el fin solo desempata). Si hay duda,
      se queda como está.
    · Entrada con ID cuyo nombre cambió en Notion: toma el nombre nuevo y guarda el viejo
      en "aka" (así siguen sirviendo los enlaces /embed que se pegaron con el nombre viejo).
    · Dos entradas con el mismo ID: se quedan en una (la más reciente)."""
    by_id = {i[0]: i for i in idents if i[0]}
    by_name = {}
    for i in idents:
        by_name.setdefault(i[1].lower(), []).append(i)
    claimed = {e.get("id") for e in archive if e.get("id")}
    for e in archive:
        if e.get("id") or not e.get("name"):
            continue
        hit = by_name.get(e["name"].strip().lower()) or []
        if len(hit) == 1 and hit[0][0] not in claimed:
            e["id"] = hit[0][0]; claimed.add(e["id"])
    for e in archive:
        if e.get("id") or not e.get("name"):
            continue
        g = e.get("ghost") or {}
        gs, ge = (g.get("projectStart") or "")[:10], (g.get("projectEnd") or "")[:10]
        if not gs:
            continue
        # el inicio del proyecto casi nunca cambia; la entrega (fin) sí se mueve, así que
        # solo desempata (pasó en la nube: archivada con fin 20-nov, Notion ya decía 18-nov)
        cands = [i for i in idents if i[0] and i[0] not in claimed and i[2] == gs]
        if len(cands) > 1 and ge:
            cands = [i for i in cands if i[3] == ge]
        if len(cands) == 1:
            e["id"] = cands[0][0]; claimed.add(e["id"])
            sys.stderr.write("[archivo] entrada renombrada en Notion: se une a su página por fechas\n")
    for e in archive:
        cur = by_id.get(e.get("id"))
        if cur and cur[1] and cur[1] != e.get("name"):
            aka = [a for a in (e.get("aka") or []) if a.strip().lower() != cur[1].lower()]
            if e.get("name") and e["name"] not in aka:
                aka.append(e["name"])
            e["name"], e["aka"] = cur[1], aka
    out, seen = [], {}
    for e in sorted(archive, key=lambda e: e.get("lastEnd") or e.get("archivedAt") or ""):
        k = e.get("id")
        if k and k in seen:          # duplicada: gana la más reciente, conserva fecha y alias
            old = out[seen[k]]
            dates = [x for x in (old.get("archivedAt"), e.get("archivedAt")) if x]
            e["archivedAt"] = min(dates) if dates else None
            e["aka"] = sorted({*(old.get("aka") or []), *(e.get("aka") or []), old.get("name")} - {e.get("name"), None})
            out[seen[k]] = e
            continue
        if k:
            seen[k] = len(out)
        out.append(e)
    archive[:] = out
    return archive


def merge_archive(prev, weddings, idents=None):
    """Upsert de las bodas terminadas con horas trackeadas del tablero actual sobre el
    archivo previo; las que ya salieron del tablero se conservan tal cual. Mientras una
    boda archivada siga visible (ventana de 45 días) sus stats se refrescan en cada
    extracción (p. ej. si le corriges una sesión en Notion). La llave es el ID de la
    página de Notion (el nombre solo para entradas viejas sin ID): ver adopt_archive_ids."""
    prev = [dict(e) for e in prev if isinstance(e, dict)]
    if idents:
        adopt_archive_ids(prev, idents)
    key_of = lambda e: e.get("id") or "n:" + (e.get("name") or "").strip().lower()
    by = {key_of(e): e for e in prev if e.get("name")}
    today = datetime.date.today().isoformat()
    for w in weddings:
        status = (w.get("status") or "").strip().lower()
        if status not in DONE_STATUSES:
            continue
        st = wedding_archive_stats(w)
        if not st["name"] or st["hours"] <= 0:
            continue
        old = by.pop(key_of(st), None) or by.pop("n:" + st["name"].lower(), None) or {}
        st["archivedAt"] = old.get("archivedAt") or today
        if old.get("aka"):
            st["aka"] = old["aka"]
        by[key_of(st)] = st
    return sorted(by.values(), key=lambda e: e.get("lastEnd") or e.get("archivedAt") or "")


BACKFILL_MAX = 2  # bodas viejas a reconstruir por extracción (~1 min c/u: cabe en los 10 min de Actions)


def backfill_ghosts(archive):
    """Entradas archivadas sin "ghost" o con uno de versión vieja (bodas ya fuera del
    tablero): se reconstruyen desde Notion una sola vez. Después viajan en el archivo y
    no se vuelven a consultar."""
    missing = {}
    for e in archive:
        if e.get("name") and (e.get("ghost") or {}).get("v", 1) < GHOST_VERSION:
            missing[e.get("id") or e["name"].strip().lower()] = e
    done = 0
    for p in DROPPED_DONE_PAGES:
        if not missing or done >= BACKFILL_MAX:
            break
        props = p.get("properties", {})
        key = ((p_title(props, "Nombre") or title_any(props)) or "").strip().lower()
        entry = missing.pop(p.get("id"), None) or missing.pop(key, None)
        if not entry:
            continue
        try:
            entry["ghost"] = wedding_ghost(build_wedding(p))
            done += 1
        except Exception as e:
            sys.stderr.write("[archivo] no se pudo reconstruir %s (%s)\n" % (key, e))


def sync_archive_entregables(archive):
    """«Entregables» de las bodas que ya salieron del tablero: viene en las propiedades de
    la página que la consulta ya trajo (DROPPED_DONE_PAGES), así que no cuesta peticiones.
    Si en Notion se corrige, el archivo lo sigue en la siguiente extracción."""
    by_id = {e.get("id"): e for e in archive if e.get("id")}
    for p in DROPPED_DONE_PAGES:
        e = by_id.get(p.get("id"))
        if e is not None:
            v = p_select(p.get("properties", {}), "Entregables")
            if v:
                e["entregables"] = v
            else:
                e.pop("entregables", None)


def union_archive(primary, extra):
    """Suma al archivo `primary` las entradas de `extra` que le falten (por ID de página o,
    sin ID, por nombre). Nunca quita nada: el archivo histórico solo crece.
    Nació el 10-dic-2026: al publicar a Cloudflare desde el Mac (cloud/publish.py) el archivo
    previo llegó vacío de KV y build_data guardó ese resultado ENCIMA del .archive.json local,
    y el Historial perdió las bodas viejas en la Mac y en la nube a la vez."""
    out = [dict(e) for e in (primary or []) if isinstance(e, dict)]
    keys = set()
    for e in out:
        if e.get("id"):
            keys.add(e["id"])
        keys.add("n:" + (e.get("name") or "").strip().lower())
        for a in (e.get("aka") or []):
            keys.add("n:" + (a or "").strip().lower())
    for e in (extra or []):
        if not isinstance(e, dict) or not e.get("name"):
            continue
        if (e.get("id") and e["id"] in keys) or "n:" + e["name"].strip().lower() in keys:
            continue
        out.append(dict(e))
    return out


def build_data(prev_archive=None, prev_project_archive=None):
    # Local: el archivo del disco. Nube (publish.py): el de KV, MÁS lo que tenga el disco y a
    # KV le falte (en el Mac, publish.py usa este server.py y su .archive.json; en Actions no
    # hay archivo local con datos). Así ninguno de los dos puede vaciar al otro.
    prev = load_archive() if prev_archive is None else union_archive(prev_archive, load_archive())
    pages = discover_wedding_pages(prev)
    weddings = [build_wedding(p) for p in pages]
    # ordenar: activas (con etapa en progreso) primero
    weddings.sort(key=lambda w: 0 if any(s["estado"] == "live" for s in w["stages"]) else 1)
    # archivo histórico: local se persiste en disco; el extractor de la nube pasa
    # el previo leído de KV (prev_archive) y publica el resultado él mismo.
    # identidades de TODAS las bodas de Notion (tablero + las que salieron); en modo
    # degradado solo hay las de respaldo, así que no se adoptan IDs ni se renombra nada
    idents = None if DISCOVERY_DEGRADED[0] else [_page_ident(p) for p in pages + DROPPED_DONE_PAGES]
    archive = merge_archive(prev, weddings, idents)
    backfill_ghosts(archive)
    if not DISCOVERY_DEGRADED[0]:
        sync_archive_entregables(archive)
    save_archive(archive)
    projects = build_projects()
    # archivo de proyectos: como el de bodas (disco en local; KV + disco al publicar desde el Mac)
    pprev = load_project_archive() if prev_project_archive is None else \
        union_project_archive(prev_project_archive, load_project_archive())
    project_archive = merge_project_archive(pprev, projects)
    try:
        _write_json_atomic(PROJECT_ARCHIVE_FILE, project_archive)
    except Exception as e:
        sys.stderr.write("[archivo] no se pudo guardar %s: %s\n" % (PROJECT_ARCHIVE_FILE, e))
    now = datetime.datetime.now()
    return {
        "generatedAt": now.isoformat(timespec="seconds"),
        "today": now.strftime("%Y-%m-%d"),
        "live": True,
        "degraded": DISCOVERY_DEGRADED[0],   # True = solo las bodas de respaldo; no publicar
        "weddings": weddings,
        "projects": projects,           # otros proyectos (no bodas): ver build_project
        "projectArchive": project_archive,   # proyectos terminados (solo sus sesiones): ver merge_project_archive
        "archive": archive,
        "priceDefault": PRICE_DEFAULT,   # de .hub-config.json / HUB_PRICE_DEFAULT (no va en el código)
    }


# ── Resumen compacto para widgets (iPhone Scriptable / Mac SwiftBar) ──────────
# Color por FASE, igual que el dashboard (tokens --f-prep, --f-teas, --sun-block,
# --violeta, --naranja de index.html) — antes era un mapa por nombre de etapa de la
# plantilla vieja y las etapas nuevas caían en colores al azar.
PHASE_COLORS = {"prep": "#5aa3ec", "teas": "#40d9c1", "doc": "#d9ed2f", "hl": "#685bc7", "cam": "#de6b45"}
_PREP_ROLES = ("importacion", "setup", "separacion", "escenas", "limpieza", "sincroniz")

def phase_of(st):
    """Fase de una etapa: misma regla que phaseOf() de deriveModel (plantilla nueva por
    la propiedad Fase; en la vieja, "Documental" incluía la preparación)."""
    if st.get("isCorrections"):
        return "cam"
    f, n = _sinacento(st.get("fase")), _sinacento(st.get("etapa"))
    if "teas" in f or "(teas" in n:
        return "teas"
    if "hl" in f or "sf" in f or "(hl" in n or "(sf" in n or "hl/sf" in n:
        return "hl"
    if "prep" in f or any(n.startswith(r) or (" " + r) in n for r in _PREP_ROLES):
        return "prep"
    return "doc"

def stage_color(st):
    return PHASE_COLORS[phase_of(st)]

def stage_prog(st):
    """Avance 0..1 de UNA etapa (escenas hechas; en curso cuenta media). Para la
    barra de la etapa activa del widget."""
    scenes = st.get("scenes") or []
    if scenes:
        d = sum(1 for x in scenes if x.get("estado") == "done")
        l = sum(1 for x in scenes if x.get("estado") == "live")
        return (d + l * 0.5) / len(scenes)
    e = st.get("estado")
    return 1.0 if e == "done" else 0.5 if e == "live" else 0.0

def wed_prog(w):
    """Avance 0..1 de una boda = etapas de edición hechas / etapas de edición — el mismo
    "Avance %" del dashboard (Cambios no cuenta)."""
    work = [s for s in (w.get("stages") or []) if not s.get("isCorrections")]
    if not work:
        return 0.0
    return sum(1 for s in work if s.get("estado") == "done") / len(work)

def _js_dow(d):
    """Día de la semana al estilo JS getDay(): 0=Dom .. 6=Sáb."""
    return (d.weekday() + 1) % 7

def meta_min(date_str):
    """Meta de minutos por día: 5h L-V · 2h Sáb · Dom descanso."""
    try:
        d = datetime.date.fromisoformat(date_str)
    except Exception:
        return 300
    dow = _js_dow(d)
    return 0 if dow == 0 else (120 if dow == 6 else 300)

def _all_sessions(data):
    """Todas las sesiones del día a día: bodas + otros proyectos (cuentan para la meta)."""
    logs = [s.get("sessionLog") or [] for w in data.get("weddings", []) for s in w.get("stages", [])]
    logs += [p.get("sessionLog") or [] for p in data.get("projects", [])]
    logs += [p.get("sessionLog") or [] for p in archived_projects_off_board(data)]
    out = []
    for log in logs:
        for x in log:
            ini = x.get("inicio")
            if ini:
                out.append({"key": ini[:10], "min": x.get("min") or 0})
    return out

def _day_totals(sessions):
    m = {}
    for s in sessions:
        m[s["key"]] = m.get(s["key"], 0) + s["min"]
    return m

def calc_streak(tot, today_str):
    """Racha de días consecutivos cumpliendo la meta (salta domingos)."""
    try:
        d = datetime.date.fromisoformat(today_str)
    except Exception:
        return 0
    if tot.get(today_str, 0) < meta_min(today_str):
        d = d - datetime.timedelta(days=1)
    s = 0
    for _ in range(120):
        k = d.isoformat()
        if _js_dow(d) != 0:                     # los domingos no suman ni rompen
            if tot.get(k, 0) >= meta_min(k):
                s += 1
            else:
                break
        d = d - datetime.timedelta(days=1)
    return s

def build_summary(data):
    """Resumen compacto que consumen los widgets. Deriva todo de get_data()."""
    today = data.get("today") or datetime.date.today().isoformat()
    weddings = data.get("weddings", [])
    sessions = _all_sessions(data)
    tot = _day_totals(sessions)
    today_min = tot.get(today, 0)
    meta = meta_min(today)
    streak = calc_streak(tot, today)

    # Últimos 7 días (incluye hoy) para el gráfico del widget.
    week = []
    base = datetime.date.fromisoformat(today)
    for i in range(6, -1, -1):
        d = base - datetime.timedelta(days=i)
        k = d.isoformat()
        week.append({"key": k, "min": tot.get(k, 0), "meta": meta_min(k)})

    # Boda + etapa activa (la primera con etapa "live"; si no, la primera boda).
    active = None
    live_w = next((w for w in weddings if any(s.get("estado") == "live" for s in w.get("stages", []))), None)
    if not live_w and weddings:
        live_w = weddings[0]
    if live_w:
        stages = live_w.get("stages", [])
        live_stage = next((s for s in stages if s.get("estado") == "live" and not s.get("isCorrections")), None)
        if live_stage:
            live_scene = next((sc for sc in (live_stage.get("scenes") or []) if sc.get("estado") == "live"), None)
            active = {
                "wedding": live_w.get("name"),
                "icon": live_w.get("icon"),
                "stage": live_stage.get("etapa"),
                "stageColor": stage_color(live_stage),
                "stageProgress": round(stage_prog(live_stage), 3),
                "stageHours": live_stage.get("hours"),
                "scene": (live_scene or {}).get("escena"),
            }
        else:
            active = {"wedding": live_w.get("name"), "icon": live_w.get("icon"),
                      "stage": None, "stageColor": PHASE_COLORS["doc"], "stageProgress": None}

    weds = []
    for w in weddings:
        stages = w.get("stages", [])
        weds.append({
            "name": w.get("name"),
            "icon": w.get("icon"),
            "progress": round(wed_prog(w), 3),
            "done": sum(1 for s in stages if s.get("estado") == "done"),
            "live": sum(1 for s in stages if s.get("estado") == "live"),
            "wait": sum(1 for s in stages if s.get("estado") == "wait"),
            "stages": len(stages),
            "hours": round(sum(s.get("hours") or 0 for s in stages), 1),
        })

    overall = round(sum(w["progress"] for w in weds) / len(weds), 3) if weds else 0.0

    return {
        "generatedAt": data.get("generatedAt"),
        "today": today,
        "todayMin": today_min,
        "metaMin": meta,
        "streak": streak,
        "week": week,
        "overallProgress": overall,
        "active": active,
        "weddings": weds,
    }


def _load_disk_cache():
    try:
        with open(CACHE_FILE, "r") as f:
            d = json.load(f)
        _cache["data"] = d.get("data")
        _cache["at"] = d.get("at", 0)
    except Exception:
        pass

def _save_disk_cache():
    try:
        _write_json_atomic(CACHE_FILE, {"at": _cache["at"], "data": _cache["data"]})
    except Exception:
        pass

def _do_build(wait=False):
    """Reconstruye los datos y actualiza caché (memoria + disco). Si ya hay una
    extracción en curso no lanza otra: con wait=True espera a que termine y usa su
    resultado (botón ↻, registro de sesiones); sin wait, simplemente no hace nada."""
    if not _build_lock.acquire(blocking=False):
        if wait:
            with _build_lock:
                pass
        return
    try:
        t0 = time.time()
        data = build_data()
        with _lock:
            for k, (kind, item, at) in list(_patches.items()):
                if at > t0:           # refrescado a mano durante esta extracción: gana lo más nuevo
                    data = _apply_item(data, kind, k, item)
                _patches.pop(k, None)
            _cache["data"] = data
            _cache["at"] = time.time()
        _save_disk_cache()
    except Exception as e:
        sys.stderr.write("[refresh] error: %s\n" % e)
    finally:
        _build_lock.release()


def _refresh_in_background():
    if not _build_lock.locked():
        threading.Thread(target=_do_build, daemon=True).start()


def get_data(fresh=False):
    """Stale-while-revalidate: responde YA con lo cacheado y refresca en 2º plano."""
    if fresh:                       # botón ↻ Actualizar → síncrono
        _do_build(wait=True)
        return _cache["data"]
    with _lock:
        cached = _cache["data"]
        age = time.time() - _cache["at"]
    if cached is None:              # primera vez sin caché → construir ya
        _do_build(wait=True)
        return _cache["data"]
    if age > CACHE_TTL:             # caché viejo → refrescar sin bloquear
        _refresh_in_background()
    return cached                   # respuesta instantánea


# ── «Actualizar desde Notion» de UNA boda (o proyecto) ───────────────────────
# El botón del popover del reloj (2-dic-2026): tras cambiar algo en Notion (una escena, una
# etapa de la plantilla…) el sprint lo veía hasta la siguiente extracción completa (~200
# peticiones, 1.5 min o más). Esto relee solo la boda elegida (~3-5 peticiones por etapa,
# unos segundos) y la cambia dentro del caché; lo demás queda igual. Solo acepta IDs que ya
# están en el tablero (no lee páginas cualquiera). Una boda nueva sigue necesitando ↻ completo.
_PID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$")


def _norm_pid(s):
    return (s or "").replace("-", "").lower()


def _apply_item(data, kind, key, fresh):
    """Copia del payload con el elemento `key` de data[kind] cambiado por `fresh` (None = quitarlo:
    proyecto sin DB de Sesiones, como en build_projects). Mismo orden y archivo que build_data."""
    new = dict(data)
    items = [x for x in data.get(kind) or [] if _norm_pid(x.get("id")) != key]
    if len(items) == len(data.get(kind) or []):
        return data                   # ya no está (la extracción completa la quitó): no se agrega
    if fresh:
        items.append(fresh)
    if kind == "weddings":            # activas primero (sort estable: el resto en su orden de Notion)
        orden = {_norm_pid(x.get("id")): i for i, x in enumerate(data.get(kind) or [])}
        items.sort(key=lambda w: (0 if any(s["estado"] == "live" for s in w["stages"]) else 1,
                                  orden.get(_norm_pid(w.get("id")), 999)))
        # una boda cerrada con horas actualiza su entrada del archivo (como merge_archive en
        # build_data; el disco lo pone al día la siguiente extracción completa)
        new["archive"] = merge_archive(data.get("archive") or [], [fresh])
    new[kind] = items
    now = datetime.datetime.now()
    new["generatedAt"] = now.isoformat(timespec="seconds")   # el front repinta (no es "el mismo")
    new["today"] = now.strftime("%Y-%m-%d")
    return new


# Lo refrescado a mano mientras corre una extracción completa (que tarda minutos) se vuelve a
# aplicar sobre su resultado al terminar: si no, su escritura final regresaría la versión vieja.
_patches = {}   # key → (kind, item, time.time())


def refresh_item(pid, stage_id=None):
    """Relee de Notion la boda (o el proyecto) con ese ID de página y devuelve el payload
    completo con ella al día. Con stage_id relee SOLO esa etapa de la boda (~10 peticiones:
    lo que usa el sprint; la boda entera son ~10 por etapa). No espera a una extracción
    completa en curso (ver _patches). Si falla, el caché queda como estaba (lanza RuntimeError)."""
    pid = (pid or "").strip().lower()
    stage_id = (stage_id or "").strip().lower() or None
    if not _PID_RE.match(pid) or (stage_id and not _PID_RE.match(stage_id)):
        raise RuntimeError("ID de boda no válido.")
    if _cache["data"] is None:
        _do_build(wait=True)
    with _lock:
        data = _cache["data"]
    if data is None:
        raise RuntimeError("Sin datos todavía.")
    key = _norm_pid(pid)
    kind, old = None, None
    for k in ("weddings", "projects"):
        old = next((x for x in data.get(k) or [] if _norm_pid(x.get("id")) == key), None)
        if old:
            kind = k
            break
    if not kind:   # solo lo que ya está en el tablero: no se lee cualquier página
        raise RuntimeError("Esa boda no está en el tablero: usa ↻ Actualizar del dashboard.")
    if stage_id and kind == "weddings":
        if not any(_norm_pid(x.get("id")) == _norm_pid(stage_id) for x in old.get("stages") or []):
            raise RuntimeError("Esa etapa no está en la boda: actualiza la boda completa.")
        page = notion("GET", "/pages/%s" % stage_id)
        if page.get("archived") or page.get("in_trash"):
            raise RuntimeError("La etapa está en la papelera de Notion.")
        st = build_stage(page)
    else:
        page = notion("GET", "/pages/%s" % pid)
        if page.get("archived") or page.get("in_trash"):
            raise RuntimeError("La página está en la papelera de Notion.")
        fresh = build_wedding(page) if kind == "weddings" else build_project(page)
    with _lock:
        cur = _cache["data"]
        if stage_id and kind == "weddings":
            # la etapa se pone sobre la boda TAL COMO ESTÁ AHORA en el caché (pudo cambiar mientras)
            w = next((x for x in cur.get(kind) or [] if _norm_pid(x.get("id")) == key), None)
            if w is None:
                return cur
            stages = [x for x in w.get("stages") or [] if _norm_pid(x.get("id")) != _norm_pid(stage_id)]
            stages.append(st)
            stages.sort(key=lambda x: x["orden"])
            fresh = dict(w, stages=stages)
        new = _apply_item(cur, kind, key, fresh)
        _cache["data"] = new          # "at" no cambia: el resto sigue con su edad real
        _patches[key] = (kind, fresh, time.time())
    _save_disk_cache()
    sys.stderr.write("[boda] %s · %s actualizada%s\n" % (time.strftime("%H:%M"),
                     (fresh or {}).get("name") or pid[:8], " (una etapa)" if stage_id else ""))
    return new


# ── Refresco de la nube desde el Mac (cada 15 min) ───────────────────────────
# El server local (siempre encendido por launchd) publica él mismo los datos del dashboard en
# Cloudflare KV: corre cloud/publish.py (Notion → KV) cada 15 min y ~20 s después de cada sesión
# o cierre. Antes se lo pedía a GitHub Actions (`gh workflow run publish.yml`); GitHub suspendió
# la cuenta del 2 al 15-dic-2026 por usar Actions así y avisó que otra falta puede ser bloqueo
# permanente. Por eso aquí NO hay ningún camino a GitHub: sin llaves de Cloudflare no se publica.
# Con el Mac dormido o sin red la nube conserva los últimos datos buenos.
# Solo corre en el server local del puerto por defecto (no en copias de prueba con otro puerto).
# Apagar: HUB_CLOUD_PING=0 en el entorno.
CLOUD_PING_EVERY = 15 * 60       # s entre publicaciones
CLOUD_PING_MIN_GAP = 12 * 60     # no publicar otra si la última fue hace menos


# Llaves: ~/.hub-cloudflare.env (fuera del repo, chmod 600) con CF_API_TOKEN, CF_ACCOUNT_ID y
# CF_KV_NAMESPACE_ID. Usa ESTE server.py (y su .hub-config.json / token de Notion), no la copia
# de cloud/. Desactivar solo la publicación: HUB_CLOUD_LOCAL=0.
CLOUD_LOCAL_ENV = os.path.expanduser("~/.hub-cloudflare.env")
CLOUD_LOCAL_KEYS = ("CF_API_TOKEN", "CF_ACCOUNT_ID", "CF_KV_NAMESPACE_ID")
_cloud_local = {"last": 0.0}
_cloud_local_lock = threading.Lock()


def _cloud_local_env():
    """Lee ~/.hub-cloudflare.env (líneas CLAVE=valor). None si no aplica o le falta algo."""
    if os.environ.get("HUB_CLOUD_LOCAL", "1") == "0" or not os.path.exists(CLOUD_LOCAL_ENV):
        return None
    vals = {}
    try:
        with open(CLOUD_LOCAL_ENV, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k.startswith("export "):
                    k = k[7:].strip()
                vals[k] = v.strip().strip('"').strip("'")
    except Exception:
        return None
    if not all(vals.get(k) for k in CLOUD_LOCAL_KEYS):
        return None
    return {k: vals[k] for k in CLOUD_LOCAL_KEYS}


def cloud_publish_local(force=False):
    """Corre cloud/publish.py en un proceso aparte con las llaves de Cloudflare del Mac.
    Una a la vez; sin force, no repite si la última fue hace menos de CLOUD_PING_MIN_GAP."""
    import subprocess
    cf = _cloud_local_env()
    if cf is None:
        return None
    if not _cloud_local_lock.acquire(blocking=False):
        return "reciente (publicando)"
    try:
        age = time.time() - _cloud_local["last"]
        if not force and age < CLOUD_PING_MIN_GAP:
            return "reciente (%d min)" % (age // 60)
        script = os.path.join(HERE, "cloud", "publish.py")
        if not os.path.exists(script):
            return "error: falta %s" % script
        env = dict(os.environ, **cf)
        # runpy no mete la carpeta de publish.py en sys.path → "import server" toma ESTE server.py
        code = ("import sys, runpy; sys.path.insert(0, %r); "
                "runpy.run_path(%r, run_name='__main__')" % (HERE, script))
        r = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env,
                           capture_output=True, text=True, timeout=1500)
        if r.returncode != 0:
            return "error local: %s" % ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1][:200]
        _cloud_local["last"] = time.time()
        out = (r.stdout or "").strip().splitlines()
        return "publicado desde el Mac" + (" · " + out[-1][:120] if out else "")
    except Exception as e:
        return "error local: %s" % e
    finally:
        _cloud_local_lock.release()


def cloud_ping_once(force=False):
    """Refresca la nube publicando desde el Mac (ver cloud_publish_local). Nunca usa GitHub.
    Devuelve un texto corto con lo que hizo (para el log)."""
    local = cloud_publish_local(force=force)
    if local is None:
        return "error: faltan las llaves de ~/.hub-cloudflare.env (no se publica)"
    return local


def _cloud_ping_loop():
    # Se mide con la hora del reloj (time.time) y se revisa cada minuto: el sleep de macOS no
    # cuenta el tiempo con el Mac dormido, así que un sleep(15 min) seguido podía tardar hasta
    # 15 min de Mac despierto tras abrir la tapa (9-nov: durmió 18:25-19:50 y no pidió nada al
    # despertar). Tras un error (p. ej. sin red al despertar) reintenta a los 3 min.
    time.sleep(90)                   # deja arrancar el server (y no pide nada en reinicios rápidos)
    next_at = 0.0
    while True:
        if time.time() >= next_at:
            res = cloud_ping_once()
            if not res.startswith("reciente"):
                sys.stderr.write("[nube] %s · %s\n" % (time.strftime("%H:%M"), res))
            next_at = time.time() + (180 if res.startswith("error") else CLOUD_PING_EVERY)
        time.sleep(60)


# Publicación inmediata tras registrar una sesión o cerrar escena/etapa, para que la nube (y el
# iPhone) la vean aunque Jordi cierre la tapa. Agrupa ráfagas (sesión + cierre llegan con
# segundos de diferencia): espera 20 s desde el ÚLTIMO evento y publica una sola vez, sin el
# filtro de 12 min. Si falla (sin red), reintenta 3 veces cada minuto.
CLOUD_SOON_WAIT = 20
_cloud_soon = {"at": 0.0, "busy": False}
_cloud_soon_lock = threading.Lock()


def cloud_ping_soon():
    if os.environ.get("HUB_CLOUD_PING", "1") == "0" or PORT != 4599:
        return
    with _cloud_soon_lock:
        _cloud_soon["at"] = time.time()
        if _cloud_soon["busy"]:
            return                    # ya hay un aviso esperando: solo se alarga la espera
        _cloud_soon["busy"] = True

    def run():
        while True:
            with _cloud_soon_lock:
                wait = _cloud_soon["at"] + CLOUD_SOON_WAIT - time.time()
                if wait <= 0:
                    _cloud_soon["busy"] = False
                    break
            time.sleep(min(wait, CLOUD_SOON_WAIT))
        for _ in range(4):
            res = cloud_ping_once(force=True)
            sys.stderr.write("[nube] %s · %s (tras sesión)\n" % (time.strftime("%H:%M"), res))
            if not res.startswith("error"):
                break
            time.sleep(60)
    threading.Thread(target=run, daemon=True).start()


def start_cloud_ping():
    if os.environ.get("HUB_CLOUD_PING", "1") == "0" or PORT != 4599:
        return
    threading.Thread(target=_cloud_ping_loop, daemon=True).start()


# ── Servidor HTTP ────────────────────────────────────────────────────────────
_session_done = {}   # id del sprint -> resultado (evita duplicados si el navegador reintenta)
_session_lock = threading.Lock()   # un registro a la vez: si llega un reintento del MISMO sprint
                                   # mientras el primero sigue escribiendo en Notion (lento / 429),
                                   # espera y recibe su resultado en vez de crear la sesión dos veces
_close_done = {}     # id del cierre -> resultado (ídem)


# ── Cola local de envíos a Notion (sesiones y cierres del sprint) ───────────
# Todo lo que el sprint manda a Notion se apunta PRIMERO aquí, en disco (.outbox.json):
# sobrevive a cerrar la app, a matar el server y a reiniciar el Mac. Luego se sube en
# orden de llegada (una sesión antes que el cierre de su escena). Cada entrada sale de la
# cola solo cuando Notion confirma. Sin internet se queda y se reintenta sola: cada
# 30-120 s, y al instante cuando la app del reloj avisa que volvió la red o que el Mac
# despertó (POST /api/outbox/flush). Un fallo de red corta la ronda (respeta el orden);
# un rechazo de Notion (4xx) deja esa entrada aparte, reintentándose cada 15 min, y sigue.
# "step" guarda lo ya hecho de cada envío → reanudar un envío cortado no duplica nada.
OUTBOX_FILE = os.environ.get("HUB_OUTBOX_FILE") or os.path.join(HERE, ".outbox.json")
OUTBOX_PERM_RETRY = 15 * 60
_ob = {"items": [], "sent": None}      # sent = {"at": ms, "n": cuántas en la última subida}
_ob_lock = threading.RLock()           # datos de la cola + su archivo
_ob_send_lock = threading.Lock()       # una subida a la vez (y en orden)
_ob_wake = threading.Event()


def is_transient(e):
    """¿Fallo pasajero (sin red, Notion caído, límite de ritmo, sin token) o rechazo de Notion?"""
    if isinstance(e, NotionError):
        return e.code == 429 or e.code >= 500
    if isinstance(e, RuntimeError):
        return str(e) == "NO_TOKEN"
    return True                          # URLError, timeout, conexión cortada…


def outbox_load():
    try:
        with open(OUTBOX_FILE, "r") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            with _ob_lock:
                _ob["items"] = [e for e in d["items"] if isinstance(e, dict) and e.get("id")]
                _ob["sent"] = d.get("sent")
    except FileNotFoundError:
        pass
    except Exception as e:
        sys.stderr.write("[cola] no se pudo leer %s: %s\n" % (OUTBOX_FILE, e))


def _ob_save():
    with _ob_lock:
        for attempt in range(3):           # (si el hilo de subida tocaba un "step" justo ahora, otra vez)
            try:
                _write_json_atomic(OUTBOX_FILE, _ob)
                return
            except RuntimeError:
                time.sleep(0.05)
            except Exception as e:
                sys.stderr.write("[cola] no se pudo guardar: %s\n" % e)
                return


def _now_ms():
    return int(time.time() * 1000)


def outbox_add(kind, item, label=None):
    """Apunta un envío en la cola (en disco). Si ya estaba (mismo id), no lo repite."""
    with _ob_lock:
        for e in _ob["items"]:
            if e["id"] == item["id"]:
                return e
        e = {"kind": kind, "id": item["id"], "item": item, "label": (label or "")[:120],
             "at": _now_ms(), "tries": 0, "err": None, "perm": False, "next": 0, "step": {}}
        _ob["items"].append(e)
        _ob_save()
        return e


def outbox_has(item_id):
    with _ob_lock:
        return any(e["id"] == item_id for e in _ob["items"])


def outbox_drop(item_id):
    with _ob_lock:
        _ob["items"] = [e for e in _ob["items"] if e["id"] != item_id]
        _ob_save()


def outbox_summary():
    """Lo que ven la ventana y el reloj: qué espera subir y cuándo fue la última subida."""
    with _ob_lock:
        items = []
        for e in _ob["items"]:
            it = e.get("item") or {}
            mins = None
            if e["kind"] == "session":
                a, b = _iso_ok(it.get("inicio")), _iso_ok(it.get("fin"))
                mins = round((b - a).total_seconds() / 60) if a and b else None
            items.append({"kind": e["kind"], "label": e.get("label") or "", "mins": mins,
                          "cerrar": it.get("cerrar"), "at": e.get("at"), "err": e.get("err"),
                          "perm": bool(e.get("perm"))})
        return {"n": len(items), "items": items, "sent": _ob["sent"]}


def _ob_send_one(e):
    def save_step():
        _ob_save()
    if e["kind"] == "session":
        res = create_session(e["item"], e["step"], save_step)
        out = {"ok": True, "url": res.get("url"), "moved": res.get("moved", [])}
        if res.get("warn"):
            out["warn"] = res["warn"]
        return out
    closed = close_targets(e["item"], e["step"], save_step)
    return {"ok": True, "closed": closed, "fin": e["step"].get("fin") or e["item"].get("fin")}


def outbox_flush(force=False, until=None):
    """Sube la cola en orden. Devuelve (estado, resultado) del envío `until` si se intentó:
    ("ok", out) · ("perm", error) · ("wait", error) · (None, None) si no llegó a intentarse."""
    result = (None, None)
    sent = 0
    with _ob_send_lock:
        _notion_opts.fast = True
        try:
            with _ob_lock:
                todo = list(_ob["items"])
            for e in todo:
                now = time.time()
                if e.get("perm") and not force and e["id"] != until and now < e.get("next", 0):
                    continue                          # rechazada por Notion: aparte, cada 15 min
                if not e.get("perm") and not force and not until and now < e.get("next", 0):
                    break                             # sin red hace poco: espera su turno (en orden)
                try:
                    out = _ob_send_one(e)
                except Exception as ex:
                    transient = is_transient(ex)
                    with _ob_lock:
                        e["tries"] = e.get("tries", 0) + 1
                        e["err"] = str(ex)[:200] or ex.__class__.__name__
                        e["perm"] = not transient
                        e["next"] = time.time() + (min(30 * e["tries"], 120) if transient else OUTBOX_PERM_RETRY)
                        _ob_save()
                    if e["id"] == until:
                        result = ("wait" if transient else "perm", e["err"])
                    if e["tries"] == 1 or e["tries"] % 20 == 0:
                        sys.stderr.write("[cola] %s · %s %s: %s\n" % (
                            time.strftime("%H:%M"), e["kind"], e["id"][:8], e["err"]))
                    if transient:
                        break                         # sin red: lo demás esperaría igual (y en orden)
                    continue
                (_session_done if e["kind"] == "session" else _close_done)[e["id"]] = out
                deferred = bool(e.get("tries")) or e["id"] != until   # no es el envío en vivo que acaba de llegar
                with _ob_lock:
                    _ob["items"] = [x for x in _ob["items"] if x["id"] != e["id"]]
                    if deferred:                      # subida diferida (la avisa la ventana y el reloj)
                        prev = _ob["sent"] or {}
                        recent = _now_ms() - (prev.get("at") or 0) < 10 * 60 * 1000
                        _ob["sent"] = {"at": _now_ms(), "n": (prev.get("n", 0) if recent else 0) + 1}
                    _ob_save()
                if deferred:
                    sys.stderr.write("[cola] %s · subida: %s %s\n" % (time.strftime("%H:%M"), e["kind"], e["id"][:8]))
                sent += 1
                if e["id"] == until:
                    result = ("ok", out)
        finally:
            _notion_opts.fast = False
    if sent:
        _refresh_in_background()   # que el tablero lo muestre en cuanto se reconstruya
        cloud_ping_soon()          # y la nube (iPhone) en ~3 min
    return result


def outbox_poke():
    """Volvió la red / despertó el Mac / "Subir ahora": que el hilo de la cola lo intente ya."""
    _ob_wake.set()


def _outbox_loop():
    forced = False
    while True:
        with _ob_lock:
            pending = bool(_ob["items"])
        if pending:
            try:
                outbox_flush(force=forced)
            except Exception as e:
                sys.stderr.write("[cola] error inesperado: %s\n" % e)
        forced = _ob_wake.wait(timeout=30)
        _ob_wake.clear()


def start_outbox():
    outbox_load()
    threading.Thread(target=_outbox_loop, daemon=True).start()


# ── Estado compartido del sprint (dashboard ⇄ ventana flotante del Mac) ─────
# Cada cliente guarda su sprint en localStorage; aquí vive la copia común. Gana la
# versión con "rev" (ms) más reciente. La ventana flotante pregunta con ?from=mini y
# eso sirve de latido: el dashboard sabe si está abierta (miniOpen).
SPRINT_FILE = os.path.join(HERE, ".sprint-state.json")
SPRINT_KEYS = ("scSprint", "scSprintPend", "scSprintDest", "scSprintMode", "scSprintBrk", "scSprintCyc",
               # cierre de escena/etapa en espera y ids recién cerrados: el front ya los sincronizaba, pero
               # aquí se descartaban → el reloj del Mac nunca veía «Deshacer el cierre» ni su aviso de error
               "scSprintClose", "scSprintClosed")
_sprint_lock = threading.Lock()
_sprint = {"rev": 0, "data": {}}
_mini_seen = [0.0]
try:
    with open(SPRINT_FILE, "r") as f:
        _prev = json.load(f)
    if isinstance(_prev, dict) and isinstance(_prev.get("data"), dict):
        _sprint = {"rev": int(_prev.get("rev") or 0), "data": _prev["data"]}
except Exception:
    pass


# Sesiones pendientes que se descartaron o se registraron con otra hora de fin (aviso «sesión sin
# registrar»): la original se guarda aquí, en el Mac y fuera del repo. Nunca se borra nada.
DISCARD_FILE = os.path.join(HERE, ".sesiones-descartadas.json")
_discard_lock = threading.Lock()


def archive_session(rec):
    if not isinstance(rec, dict) or not isinstance(rec.get("item"), dict):
        return False
    with _discard_lock:
        try:
            with open(DISCARD_FILE, encoding="utf-8") as f:
                lst = json.load(f)
            if not isinstance(lst, list):
                lst = []
        except Exception:
            lst = []
        lst.append(rec)
        tmp = DISCARD_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(lst, f, ensure_ascii=False, indent=1)
        os.replace(tmp, DISCARD_FILE)
        try:
            os.chmod(DISCARD_FILE, 0o600)
        except OSError:
            pass
    return True


def sprint_state(from_mini=False, incoming=None):
    with _sprint_lock:
        if from_mini:
            _mini_seen[0] = time.time()
        if incoming is not None:
            rev, data = incoming.get("rev"), incoming.get("data")
            if isinstance(rev, (int, float)) and isinstance(data, dict) and rev > _sprint["rev"]:
                _sprint["rev"] = int(rev)
                _sprint["data"] = {k: data.get(k) for k in SPRINT_KEYS}
                try:
                    _write_json_atomic(SPRINT_FILE, _sprint)
                except Exception as e:
                    sys.stderr.write("[sprint] no se pudo guardar: %s\n" % e)
        return {"rev": _sprint["rev"], "data": _sprint["data"],
                "miniOpen": time.time() - _mini_seen[0] < 6,
                "outbox": outbox_summary()}     # cola local de envíos a Notion (ventana y reloj)


class Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def _send_payload(self, build):
        """Responde JSON con build() o {"error": ...} legible (siempre 200: el front
        lo distingue por la clave "error")."""
        try:
            self._send(200, json.dumps(build(), ensure_ascii=False))
        except RuntimeError as e:
            msg = str(e)
            if msg == "NO_TOKEN":
                msg = ("Falta el token de Notion. Crea una integración en "
                       "notion.so/my-integrations, comparte tu workspace 'Trabajo' con ella "
                       "y guarda el token en ~/.notion-dashboard-token")
            self._send(200, json.dumps({"error": msg}, ensure_ascii=False))
        except Exception as e:
            self._send(200, json.dumps({"error": str(e)}, ensure_ascii=False))

    def _close(self):
        """POST /api/close: cierra la escena (y la etapa) del sprint que acaba de terminar."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            item = json.loads(self.rfile.read(min(n, 20000)).decode("utf-8") or "{}")
        except Exception:
            self._send(400, json.dumps({"ok": False, "error": "JSON inválido"}))
            return
        label = item.pop("label", None) if isinstance(item, dict) else None
        err = validate_close(item)
        if err:
            self._send(400, json.dumps({"ok": False, "error": err}, ensure_ascii=False))
            return
        if item["id"] in _close_done:
            self._send(200, json.dumps(_close_done[item["id"]]))
            return
        if outbox_has(item["id"]):
            self._queued()
            return
        targets = session_targets(_cache.get("data"))      # misma lista blanca que /api/session
        terr = target_error(item, targets)
        if terr:
            self._send(400, json.dumps({"ok": False, "error": terr}, ensure_ascii=False))
            return
        self._via_outbox("close", item, label)

    def _queued(self):
        """Guardado en la cola del Mac: se sube solo a Notion cuando se pueda."""
        self._send(200, json.dumps({"ok": True, "queued": True, "local": True,
                                    "pending": outbox_summary()["n"]}))

    def _via_outbox(self, kind, item, label):
        """Apunta el envío en la cola (en disco) y sube la cola hasta él. Con internet: igual
        que antes (registrado en Notion). Sin internet: queda guardado → ok + queued/local.
        Si Notion lo RECHAZA (4xx) al primer intento, sale de la cola y la página lo muestra
        como siempre (Reintentar / Descartar), porque no es cosa de la red."""
        outbox_add(kind, item, label)
        st, res = outbox_flush(until=item["id"])
        if st == "ok":
            self._send(200, json.dumps(res))
        elif st == "perm":
            outbox_drop(item["id"])
            self._send(502, json.dumps({"ok": False, "error": res}, ensure_ascii=False))
        else:
            self._queued()

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/sprint-state":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 50000)).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "JSON inválido"}))
                return
            self._send(200, json.dumps(sprint_state("from=mini" in self.path, body), ensure_ascii=False))
            return
        if path == "/api/close":
            self._close()
            return
        if path == "/api/session-archive":   # sesión pendiente descartada o ajustada: se archiva, nunca se borra
            try:
                n = int(self.headers.get("Content-Length") or 0)
                rec = json.loads(self.rfile.read(min(n, 20000)).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "JSON inválido"}))
                return
            self._send(200, json.dumps({"ok": archive_session(rec)}))
            return
        if path == "/api/outbox/flush":       # la app del reloj: volvió la red, despertó el Mac o "Subir ahora"
            outbox_poke()
            self._send(200, json.dumps(outbox_summary(), ensure_ascii=False))
            return
        if path != "/api/session":
            self._send(404, json.dumps({"ok": False, "error": "No existe"}))
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            item = json.loads(self.rfile.read(min(n, 20000)).decode("utf-8") or "{}")
        except Exception:
            self._send(400, json.dumps({"ok": False, "error": "JSON inválido"}))
            return
        label = item.pop("label", None) if isinstance(item, dict) else None
        err = validate_session(item)
        if err:
            self._send(400, json.dumps({"ok": False, "error": err}, ensure_ascii=False))
            return
        with _session_lock:
            if item["id"] in _session_done:
                self._send(200, json.dumps(_session_done[item["id"]]))
                return
            if outbox_has(item["id"]):        # ya está guardada en el Mac (reintento de la página)
                self._queued()
                return
            # solo DBs de Sesiones / etapas / escenas del tablero (no escribe donde le pidan)
            targets = session_targets(_cache.get("data"))
            if not any(t["stage"] for t in targets.values()):
                _do_build(wait=True)  # caché de antes del sprint (sin ids de etapa) → reconstruir una vez
                targets = session_targets(_cache.get("data"))
            terr = target_error(item, targets)
            if terr:
                self._send(400, json.dumps({"ok": False, "error": terr}, ensure_ascii=False))
                return
            # cola local: con internet se registra ya (y el tablero/la nube se refrescan al subir);
            # sin internet queda guardada en el Mac y se sube sola al volver la red
            self._via_outbox("session", item, label)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            try:
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except Exception as e:
                self._send(500, "Error: %s" % e, "text/plain; charset=utf-8")
            return
        if path == "/api/health":
            self._send(200, json.dumps({"ok": True, "hasToken": bool(get_token())}))
            return
        if path == "/api/sprint-state":
            self._send(200, json.dumps(sprint_state("from=mini" in self.path), ensure_ascii=False))
            return
        if path == "/api/outbox":
            self._send(200, json.dumps(outbox_summary(), ensure_ascii=False))
            return
        if path == "/api/embed-link":
            from urllib.parse import urlparse, parse_qs
            boda = (parse_qs(urlparse(self.path).query).get("boda") or [""])[0].strip().lower()
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", boda):
                self._send(400, json.dumps({"error": "Falta la boda."}, ensure_ascii=False))
                return
            link = embed_link(boda)
            if not link:
                self._send(503, json.dumps({"error": "Falta .embed-secret en el Mac."}, ensure_ascii=False))
                return
            self._send(200, json.dumps(link, ensure_ascii=False))
            return
        fresh = "fresh=1" in self.path
        if path == "/api/data":
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            boda = (q.get("boda") or [""])[0]
            if boda:                  # «Actualizar desde Notion» del sprint: solo esa boda (o esa etapa)
                self._send_payload(lambda: refresh_item(boda, (q.get("etapa") or [""])[0]))
                return
            self._send_payload(lambda: get_data(fresh=fresh))
            return
        if path == "/api/summary":
            self._send_payload(lambda: build_summary(get_data(fresh=fresh)))
            return
        # Estáticos de la PWA (lista blanca, sin acceso libre al disco)
        statics = {
            "/manifest.json": "application/manifest+json",
            "/icon-180.png": "image/png",
            "/icon-192.png": "image/png",
            "/icon-512.png": "image/png",
            # fuentes del dashboard (alfabeto latino; el nombre lleva versión → caché larga)
            "/fonts/archivo-latin-v1.woff2": "font/woff2",
            "/fonts/inter-latin-v1.woff2": "font/woff2",
            "/fonts/jetbrains-mono-latin-v1.woff2": "font/woff2",
        }
        if path in statics:
            try:
                with open(os.path.join(HERE, path.lstrip("/")), "rb") as f:
                    self._send(200, f.read(), statics[path],
                               "public, max-age=31536000, immutable" if path.startswith("/fonts/") else "no-store")
            except Exception:
                self._send(404, "Not found", "text/plain; charset=utf-8")
            return
        self._send(404, "Not found", "text/plain; charset=utf-8")

    def log_message(self, *a):
        pass  # silencioso


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    if "--check" in sys.argv:
        tok = get_token()
        print("Token detectado:" , "sí" if tok else "NO")
        if not tok:
            print("→ Crea el token y guárdalo en ~/.notion-dashboard-token (ver README).")
            return
        try:
            data = build_data()
            print("Conexión a Notion OK. Bodas activas detectadas: %d" % len(data["weddings"]))
            for w in data["weddings"]:
                done = sum(1 for s in w["stages"] if s["estado"] == "done")
                toth = sum(s.get("hours") or 0 for s in w["stages"])
                tots = sum(s.get("sessions") or 0 for s in w["stages"])
                print("  • %s — %d/%d etapas · %.1fh efectivas en %d sesiones" % (
                    w["name"], done, len(w["stages"]), toth, tots))
                for s in w["stages"]:
                    h = s.get("hours")
                    print("      - %-34s %s · %d sesión(es)" % (
                        s["etapa"][:34],
                        ("%.1fh" % h) if h else "sin horas",
                        s.get("sessions") or 0))
        except Exception as e:
            print("ERROR al consultar Notion:", e)
        return

    print("Hub de Edición — puente local")
    print("Abre:  http://localhost:%d" % PORT)
    print("(Ctrl+C para detener)")
    _load_disk_cache()                       # carga instantánea de la última extracción
    if get_token():                          # precalienta en 2º plano para la 1ª carga
        _refresh_in_background()
    start_cloud_ping()                       # la nube se refresca cada 15 min mientras el Mac esté encendido
    start_outbox()                           # lo que quedó guardado sin internet se sube solo
    # solo este Mac (antes 0.0.0.0: cualquiera en la misma Wi-Fi podía leer los datos o registrar sesiones)
    ThreadingServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
