"""Seguimiento de clientes · Ventas Chalatenango.

Cada día se carga el reporte de planificación (Bitácora / Detalle) y, cuando cambian, las bases de RTIs de
distribución, de BDR y (opcional) el maestro de clientes. Con el código de cliente se ve en qué ruta va, en qué
parada, a qué hora y con qué RTI.

Los Excel se leen en el navegador; el servidor guarda el resultado en PostgreSQL (Railway) o en SQLite (local).
La base nunca se borra al arrancar: las tablas se crean solo si no existen.
"""
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta
from functools import wraps
from hashlib import sha256
from zoneinfo import ZoneInfo

import gzip

import click
from flask import Flask, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for

TZ = ZoneInfo("America/El_Salvador")
FECHA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LISTA_RE = re.compile(r"^[a-z0-9-]{2,40}$")
PERIODO_RE = re.compile(r"^\d{4}-\d{2}$")
CODIGO_RE = re.compile(r"^\d{1,15}$")
DESARROLLO = "solo-para-desarrollo"
VERSION = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "local")[:7]

ESQUEMA = """
CREATE TABLE IF NOT EXISTS seg_planes (
    fecha    TEXT PRIMARY KEY,
    archivo  TEXT,
    cargado  TEXT,
    rutas    INTEGER,
    visitas  INTEGER,
    datos    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seg_bases (
    tipo     TEXT PRIMARY KEY,
    archivo  TEXT,
    cargado  TEXT,
    n        INTEGER,
    datos    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seg_visitas (
    lista    TEXT NOT NULL,
    periodo  TEXT NOT NULL,
    codigo   TEXT NOT NULL,
    cuando   TEXT NOT NULL,
    rol      TEXT,
    PRIMARY KEY (lista, periodo, codigo)
);
CREATE TABLE IF NOT EXISTS seg_bitacora (
    id       {PK},
    cuando   TEXT NOT NULL,
    rol      TEXT,
    accion   TEXT NOT NULL,
    detalle  TEXT
)
"""

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    "img-src 'self' data: blob: https://tile.openstreetmap.org",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])


def ahora():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")


def hoy():
    return datetime.now(TZ).strftime("%Y-%m-%d")


def marca_de(lista, datos):
    """Quién marca visitas: lo elegido en Cargar, o por defecto solo el TL en Cero compra."""
    return datos.get("marca") or ("tl" if lista == "cero-compra" else "todos")


def a_json(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- base de datos

class Conexion:
    """SQLite en local, PostgreSQL publicado. Las consultas usan «?»; en PostgreSQL se cambian por «%s»."""

    def __init__(self, url):
        url = url.replace("postgres://", "postgresql://", 1)
        self.pg = url.startswith("postgresql://")
        if self.pg:
            import psycopg
            from psycopg.rows import dict_row
            self.cn = psycopg.connect(url, row_factory=dict_row, connect_timeout=10)
        else:
            ruta = url.replace("sqlite:///", "", 1)
            os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
            self.cn = sqlite3.connect(ruta)
            self.cn.row_factory = sqlite3.Row

    def q(self, sql, params=()):
        if self.pg:
            sql = sql.replace("?", "%s")
        cur = self.cn.cursor()
        cur.execute(sql, tuple(params))
        return cur

    def todos(self, sql, params=()):
        return [dict(r) for r in self.q(sql, params).fetchall()]

    def uno(self, sql, params=()):
        r = self.q(sql, params).fetchone()
        return dict(r) if r else None

    def commit(self):
        self.cn.commit()

    def cerrar(self):
        self.cn.close()


def db():
    if "db" not in g:
        g.db = Conexion(current_app.config["DATABASE_URL"])
    return g.db


def cerrar_db(_exc=None):
    cn = g.pop("db", None)
    if cn is not None:
        cn.cerrar()


def crear_esquema():
    """Crea las tablas que falten. Nunca borra ni vacía nada."""
    cn = db()
    pk = "SERIAL PRIMARY KEY" if cn.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    for sentencia in [s.strip() for s in ESQUEMA.replace("{PK}", pk).split(";") if s.strip()]:
        cn.q(sentencia)
    if cn.pg:
        cn.q("ALTER TABLE seg_visitas ADD COLUMN IF NOT EXISTS quien TEXT")
    elif "quien" not in [r["name"] for r in cn.todos("PRAGMA table_info(seg_visitas)")]:
        cn.q("ALTER TABLE seg_visitas ADD COLUMN quien TEXT")
    cn.commit()


def llave_guardada(url):
    """Sin SECRET_KEY en las variables: genera una al azar la primera vez y la guarda en la base, para que las
    sesiones sigan valiendo después de cada despliegue."""
    cn = Conexion(url)
    try:
        cn.q("CREATE TABLE IF NOT EXISTS seg_config (clave TEXT PRIMARY KEY, valor TEXT NOT NULL)")
        cn.q("INSERT INTO seg_config (clave, valor) VALUES ('secret_key', ?) ON CONFLICT (clave) DO NOTHING",
             (secrets.token_urlsafe(48),))
        cn.commit()
        return cn.uno("SELECT valor FROM seg_config WHERE clave = 'secret_key'")["valor"]
    finally:
        cn.cerrar()


_MAESTRO = {}  # (archivo, cargado) -> (mapa cliente->ruta de venta, clientes por ruta de venta)


def maestro_actual(cn):
    r = cn.uno("SELECT archivo, cargado, n FROM seg_bases WHERE tipo = 'maestro'")
    if not r:
        return {}, {}
    llave = (current_app.config["DATABASE_URL"], r["archivo"], r["cargado"], r["n"])
    if llave not in _MAESTRO:
        mapa = json.loads(cn.uno("SELECT datos FROM seg_bases WHERE tipo = 'maestro'")["datos"])
        cartera = {}
        for ruta in mapa.values():
            cartera[ruta] = cartera.get(ruta, 0) + 1
        _MAESTRO.clear()
        _MAESTRO[llave] = (mapa, cartera)
    return _MAESTRO[llave]


_BASES = {}  # (url, tipo, archivo, cargado, n) -> base ya transformada


def base_cacheada(cn, tipo, transformar, defecto):
    r = cn.uno("SELECT archivo, cargado, n FROM seg_bases WHERE tipo = ?", (tipo,))
    if not r:
        return defecto
    llave = (current_app.config["DATABASE_URL"], tipo, transformar.__name__, r["archivo"], r["cargado"], r["n"])
    if llave not in _BASES:
        for k in [k for k in _BASES if k[:3] == llave[:3]]:
            del _BASES[k]
        _BASES[llave] = transformar(json.loads(cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", (tipo,))["datos"]))
    return _BASES[llave]


def limpio(x):
    """Valor de una celda de la base: número, texto o vacío. Repara el «None» que guardaba una versión anterior."""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return x
    t = str(x).strip()[:160]
    return None if t in ("", "None", "null", "nan") else t


NCAMPOS = 14          # código, nombre, SP, día, frecuencia, subcanal, dirección, cajas 3M, despacho gratis, cajas Beer, cajas Nabs, drop size, otros datos, teléfono
EXTRAS = 12           # posición de «otros datos» ({etiqueta: valor})


def extras_limpios(x):
    """Otras columnas de la base (p. ej. tipo de cooler): {etiqueta: valor}."""
    if not isinstance(x, dict):
        return None
    out = {}
    for k, v in list(x.items())[:12]:
        v = limpio(v)
        if v is not None:
            out[str(k)[:40]] = v if isinstance(v, (int, float)) else str(v)[:120]
    return out or None


def fila_limpia(r):
    r = (list(r) + [None] * NCAMPOS)[:NCAMPOS]
    return [extras_limpios(x) if k == EXTRAS else limpio(x) for k, x in enumerate(r)]


def clientes_limpios(lista):
    return [fila_limpia(r) for r in lista]


def clientes_por_codigo(lista):
    return {r[0]: r for r in clientes_limpios(lista)}


def clientes_actual(cn):
    return base_cacheada(cn, "clientes", clientes_por_codigo, {})


def anotar(accion, detalle=""):
    db().q("INSERT INTO seg_bitacora (cuando, rol, accion, detalle) VALUES (?, ?, ?, ?)",
           (ahora(), g.get("rol"), accion, detalle[:500]))


# ---------------------------------------------------------------- acceso

FALLOS = {}  # ip -> (intentos, bloqueado_hasta)


def _igual(a, b):
    return bool(b) and hmac.compare_digest(a.encode(), b.encode())


def _sello(rol):
    """Cambia si cambia la clave del rol: al cambiar la clave en Railway se cierran las sesiones abiertas."""
    clave = current_app.config["CLAVE_ADMIN" if rol == "admin" else "CLAVE_EQUIPO"]
    return hmac.new(current_app.config["SECRET_KEY"].encode(), (rol + ":" + clave).encode(), sha256).hexdigest()[:20]


def requiere(rol=None):
    def deco(f):
        @wraps(f)
        def envoltura(*a, **kw):
            if not g.get("rol"):
                if request.path.startswith("/api/"):
                    return jsonify(error="sesion"), 401
                return redirect(url_for("entrar"))
            if rol == "admin" and g.rol != "admin":
                abort(403)
            return f(*a, **kw)
        return envoltura
    return deco


# ---------------------------------------------------------------- aplicación

def create_app(config=None):
    app = Flask(__name__)
    base = os.path.dirname(os.path.abspath(__file__))
    publicado = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_ENVIRONMENT_NAME"))
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", DESARROLLO),
        DATABASE_URL=os.environ.get("DATABASE_URL", "sqlite:///" + os.path.join(base, "instance", "seguimiento.db")),
        CLAVE_ADMIN=os.environ.get("CLAVE_ADMIN", "" if publicado else "admin"),
        CLAVE_EQUIPO=os.environ.get("CLAVE_EQUIPO", "" if publicado else "equipo"),
        MAX_CONTENT_LENGTH=30 * 1024 * 1024,
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SEGURA", "1" if publicado else "0") == "1",
    )
    if config:
        app.config.update(config)

    if publicado and not app.config.get("TESTING"):
        faltan = []
        if not app.config["DATABASE_URL"].startswith(("postgres://", "postgresql://")):
            # Sin PostgreSQL se usaría un SQLite dentro del contenedor, que Railway borra en cada despliegue.
            faltan.append("DATABASE_URL (New Variable > Add Reference > Postgres > DATABASE_URL; "
                          "si no aparece Postgres, primero + New > Database > PostgreSQL)")
        if not app.config["CLAVE_ADMIN"]:
            faltan.append("CLAVE_ADMIN (tu clave para cargar archivos)")
        if faltan:
            raise RuntimeError("Faltan variables en Railway (servicio web > Variables): " + " | ".join(faltan))
        if app.config["SECRET_KEY"] == DESARROLLO:
            app.config["SECRET_KEY"] = llave_guardada(app.config["DATABASE_URL"])
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    app.teardown_appcontext(cerrar_db)

    if not app.config.get("TESTING"):
        try:
            with app.app_context():
                crear_esquema()
        except Exception as e:  # la base podría estar arrancando; el comando «arranque» ya la revisó
            app.logger.warning("No se pudo revisar el esquema al arrancar: %s", e)

    @app.before_request
    def antes():
        g.rol = None
        rol = session.get("rol")
        g.quien = ""
        if rol in ("admin", "equipo") and session.get("v") == _sello(rol):
            g.rol = rol
            g.quien = session.get("quien") or ""
        elif rol:
            session.clear()
        if request.method == "POST":
            origen = request.headers.get("Origin")
            if origen and origen.split("://", 1)[-1] != request.host:
                abort(403)
            if request.path.startswith("/api/") and request.headers.get("X-Requested-With") != "fetch":
                abort(403)

    @app.after_request
    def cabeceras(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy", CSP)
        if app.config["SESSION_COOKIE_SECURE"]:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.endpoint != "static":
            resp.headers.setdefault("Cache-Control", "no-store")
        if (resp.mimetype == "application/json" and resp.status_code == 200 and not resp.direct_passthrough
                and "gzip" in request.headers.get("Accept-Encoding", "") and "Content-Encoding" not in resp.headers):
            datos = resp.get_data()
            if len(datos) > 20000:
                resp.set_data(gzip.compress(datos, 6))
                resp.headers["Content-Encoding"] = "gzip"
                resp.headers["Vary"] = "Accept-Encoding"
        return resp

    # ---------- páginas

    @app.get("/salud")
    def salud():
        try:
            db().q("SELECT 1")
            return jsonify(ok=True, base="postgresql" if db().pg else "sqlite", version=VERSION)
        except Exception:
            return jsonify(ok=False), 503

    @app.route("/entrar", methods=["GET", "POST"])
    def entrar():
        error = None
        if request.method == "POST":
            ip = request.remote_addr or "?"
            n, hasta = FALLOS.get(ip, (0, 0))
            if hasta > time.time():
                error = "Demasiados intentos. Espera 15 minutos."
            else:
                clave = request.form.get("clave", "")
                rol = ("admin" if _igual(clave, app.config["CLAVE_ADMIN"])
                       else "equipo" if _igual(clave, app.config["CLAVE_EQUIPO"]) else None)
                if rol:
                    FALLOS.pop(ip, None)
                    session.clear()
                    session.permanent = True
                    session.update(rol=rol, v=_sello(rol), quien=re.sub(r"\s+", " ", request.form.get("nombre", "")).strip()[:40])
                    return redirect(url_for("inicio"))
                n += 1
                FALLOS[ip] = (n, time.time() + 900 if n >= 5 else 0)
                time.sleep(0.4)
                error = "Clave incorrecta."
        return render_template("entrar.html", error=error), (401 if error else 200)

    @app.post("/salir")
    def salir():
        session.clear()
        return redirect(url_for("entrar"))

    @app.get("/sw.js")
    def sw():
        """Service worker: deja la app lista para usarse sin señal (lo último que se vio con señal)."""
        with open(os.path.join(app.static_folder, "sw.js"), encoding="utf-8") as f:
            js = f.read().replace("__VERSION__", (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "local")[:7])
        r = app.response_class(js, mimetype="application/javascript")
        r.headers["Cache-Control"] = "no-cache"
        r.headers["Content-Security-Policy"] = ("default-src 'self'; connect-src 'self' https://tile.openstreetmap.org "
                                                "https://fonts.googleapis.com https://fonts.gstatic.com")
        return r

    @app.get("/manifest.webmanifest")
    def manifiesto():
        r = jsonify(name="Seguimiento de clientes · Chalatenango", short_name="Seguimiento", start_url="/", scope="/",
                    display="standalone", background_color="#141311", theme_color="#141311", lang="es",
                    icons=[{"src": "/static/icono-192.png", "sizes": "192x192", "type": "image/png"},
                           {"src": "/static/icono-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}])
        r.mimetype = "application/manifest+json"
        r.headers["Cache-Control"] = "no-cache"
        return r

    @app.get("/")
    @requiere()
    def inicio():
        return render_template("app.html", rol=g.rol, quien=g.quien)

    # ---------- API

    @app.get("/api/datos")
    @requiere()
    def datos():
        cn = db()
        fechas = cn.todos("SELECT fecha, archivo, cargado, rutas, visitas FROM seg_planes ORDER BY fecha DESC")
        f = request.args.get("fecha", "")
        existentes = {x["fecha"] for x in fechas}
        if f not in existentes:
            f = hoy() if hoy() in existentes else (fechas[0]["fecha"] if fechas else None)
        plan = None
        if f:
            r = cn.uno("SELECT archivo, cargado, datos FROM seg_planes WHERE fecha = ?", (f,))
            plan = json.loads(r["datos"])
            plan.update(date=f, file=r["archivo"], loaded=r["cargado"])
        bases = {r["tipo"]: r for r in cn.todos("SELECT tipo, archivo, cargado, n FROM seg_bases")}
        def base(t, defecto):
            if t not in bases:
                return defecto
            return json.loads(cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", (t,))["datos"])
        files = {t: {"name": b["archivo"], "n": b["n"], "when": b["cargado"]} for t, b in bases.items()}
        for t in files:
            if t.startswith("seg:"):
                files[t]["marca"] = marca_de(t[4:], json.loads(cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", (t,))["datos"]))
        log = (cn.todos("SELECT cuando, rol, accion, detalle FROM seg_bitacora ORDER BY id DESC LIMIT 8")
               if g.rol == "admin" else [])
        # El maestro puede ser de todo el país: al navegador solo van los clientes del plan y el tamaño de cada cartera.
        mapa, cartera = maestro_actual(cn)
        en_plan = {s.get("c") for s in (plan or {}).get("stops", []) if isinstance(s, dict) and not s.get("L")}
        return jsonify(fechas=fechas, cur=f, plan=plan, rtis=base("rti", []), bdr=base("bdr", []),
                       maestro={c: mapa[c] for c in en_plan if c in mapa}, cartera=cartera, files=files,
                       rol=g.rol, log=log, hoy=hoy(), version=VERSION)

    @app.get("/api/cliente/<codigo>")
    @requiere()
    def historial(codigo):
        """Días en que el cliente aparece en la planificación, con su ruta y parada."""
        if not CODIGO_RE.match(codigo):
            abort(400)
        filas = db().todos("SELECT fecha, datos FROM seg_planes WHERE datos LIKE ? ORDER BY fecha DESC LIMIT 90",
                           ('%"c":"' + codigo + '"%',))
        out = []
        for fila in filas:
            stops = json.loads(fila["datos"]).get("stops", [])
            por_ruta = {}
            for s in stops:
                if isinstance(s, dict) and not s.get("L"):
                    por_ruta.setdefault(s.get("r"), []).append(s)
            for ruta, lista in por_ruta.items():
                lista.sort(key=lambda s: (s.get("a") or 0, s.get("s") or 0))
                for k, s in enumerate(lista, 1):
                    if s.get("c") == codigo:
                        out.append(dict(fecha=fila["fecha"], ruta=ruta, k=k, tot=len(lista), a=s.get("a"),
                                        cj=s.get("cj")))
        info = clientes_actual(db()).get(codigo)
        segs = []
        for r in db().todos("SELECT tipo, datos FROM seg_bases WHERE tipo LIKE ? AND datos LIKE ?", ("seg:%", '%"c":"' + codigo + '"%')):
            l = json.loads(r["datos"])
            it = next((it for it in l["items"] if it.get("c") == codigo), None)
            if it:
                v = db().uno("SELECT cuando FROM seg_visitas WHERE lista = ? AND periodo = ? AND codigo = ?",
                             (r["tipo"][4:], l["periodo"], codigo))
                segs.append(dict(nombre=l["nombre"], periodo=l["periodo"], visitado=v["cuando"] if v else None,
                                 corte=l.get("corte"), m=it.get("m"), dm=it.get("dm")))
        return jsonify(visitas=out, ruta_venta=maestro_actual(db())[0].get(codigo), seguimientos=segs,
                       visita=[info[3], info[4], info[5]] if info else None,
                       cliente={"n": info[1], "dir": info[6]} if info else None,
                       ubic=base_cacheada(db(), "coords", dict, {}).get(codigo),
                       tier=base_cacheada(db(), "tiers", dict, {}).get(codigo))

    @app.post("/api/cargar")
    @requiere("admin")
    def cargar():
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            abort(400)
        cn, hechos = db(), []
        for p in d.get("plans") or []:
            if not (isinstance(p, dict) and FECHA_RE.match(str(p.get("date", ""))) and isinstance(p.get("stops"), list)
                    and isinstance(p.get("routes"), dict) and len(p["stops"]) <= 50000):
                abort(400, "Planificación con formato inesperado.")
            stops = [s for s in p["stops"] if isinstance(s, dict)]
            visitas = sum(1 for s in stops if not s.get("L"))
            datos = a_json({"routes": p["routes"], "stops": stops, "kpi": p.get("kpi") or []})
            archivo = str(p.get("file") or "")[:200]
            cn.q("INSERT INTO seg_planes (fecha, archivo, cargado, rutas, visitas, datos) VALUES (?, ?, ?, ?, ?, ?) "
                 "ON CONFLICT (fecha) DO UPDATE SET archivo = excluded.archivo, cargado = excluded.cargado, "
                 "rutas = excluded.rutas, visitas = excluded.visitas, datos = excluded.datos",
                 (p["date"], archivo, ahora(), len(p["routes"]), visitas, datos))
            anotar("Planificación", f"{p['date']} · {archivo} · {visitas} visitas")
            hechos.append(f"Planificación {p['date']}")
        for tipo, campo in (("rti", "list"), ("bdr", "list"), ("maestro", "map"), ("clientes", "list"),
                            ("coords", "map"), ("tiers", "map"), ("equipos", "map")):
            b = d.get(tipo)
            if not b:
                continue
            valor = b.get(campo) if isinstance(b, dict) else None
            if not isinstance(valor, list if campo == "list" else dict):
                abort(400, f"Base {tipo} con formato inesperado.")
            if tipo == "clientes":
                valor = [fila_limpia(r) for r in valor if isinstance(r, list) and r and CODIGO_RE.match(str(r[0]))]
                campos = b.get("campos")
                if isinstance(campos, list) and 8 <= len(campos) <= NCAMPOS:
                    campos = (campos + [False] * NCAMPOS)[:NCAMPOS]   # una versión anterior de la página manda 8
                if isinstance(campos, list) and len(campos) == NCAMPOS and not all(campos):
                    # el archivo no trae todas las columnas (p. ej. el de coordenadas no trae subcanal ni cajas):
                    # lo que falta se conserva de la base guardada
                    previo = cn.uno("SELECT datos FROM seg_bases WHERE tipo = 'clientes'")
                    viejo = {r[0]: r for r in clientes_limpios(json.loads(previo["datos"]))} if previo else {}
                    valor = [[v if campos[k] or r[0] not in viejo or k >= len(viejo[r[0]]) else viejo[r[0]][k]
                              for k, v in enumerate(r)] for r in valor]
            if tipo == "coords":
                valor = {str(c): [round(float(v[0]), 6), round(float(v[1]), 6)] for c, v in valor.items()
                         if CODIGO_RE.match(str(c)) and isinstance(v, list) and len(v) == 2
                         and all(isinstance(z, (int, float)) and not isinstance(z, bool) for z in v)
                         and 12.5 <= v[0] <= 15 and -91 <= v[1] <= -87}
            if tipo == "tiers":
                valor = {str(c): str(v).strip()[:30] for c, v in valor.items()
                         if CODIGO_RE.match(str(c)) and isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip()}
            if tipo == "equipos":
                limpio_eq = {}
                for c, lst in valor.items():
                    if CODIGO_RE.match(str(c)) and isinstance(lst, list):
                        eqs = [[v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v if v is not None else "")[:60]
                                 for v in e[:11]] for e in lst[:12] if isinstance(e, list)]
                        eqs = [e + [""] * (5 - len(e)) for e in eqs]
                        if eqs:
                            limpio_eq[str(c)] = eqs
                valor = limpio_eq
            if tipo in ("maestro", "clientes") and not d.get("forzar"):
                previo = cn.uno("SELECT n FROM seg_bases WHERE tipo = ?", (tipo,))
                if previo and previo["n"] and len(valor) < previo["n"] * 0.5:
                    abort(409, f"La base de clientes actual tiene {previo['n']} clientes y este archivo solo {len(valor)}; "
                               "no la reemplacé. Si es una lista de seguimiento, debe traer latitud y longitud.")
            if tipo == "coords" or (tipo in ("tiers", "equipos") and len(valor) < 1000 and not b.get("completa")):
                # coordenadas: se suman; Tier: un archivo completo reemplaza, una lista corta solo actualiza a sus clientes;
                # equipos: una lista corta (p. ej. Cero compra) solo agrega clientes nuevos, no pisa la base completa de Equipo frío
                previo = cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", (tipo,))
                previo = json.loads(previo["datos"]) if previo else {}
                valor = {**valor, **previo} if tipo == "equipos" else {**previo, **valor}
            archivo = str(b.get("name") or "")[:200]
            cn.q("INSERT INTO seg_bases (tipo, archivo, cargado, n, datos) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT (tipo) DO UPDATE SET archivo = excluded.archivo, cargado = excluded.cargado, "
                 "n = excluded.n, datos = excluded.datos",
                 (tipo, archivo, ahora(), len(valor), a_json(valor)))
            anotar("Base " + tipo, f"{archivo} · {len(valor)} registros")
            hechos.append("Base " + tipo)
        for l in d.get("seguimientos") or []:
            if not (isinstance(l, dict) and LISTA_RE.match(str(l.get("id", ""))) and PERIODO_RE.match(str(l.get("periodo", "")))
                    and isinstance(l.get("items"), list) and isinstance(l.get("cols"), list) and len(l["items"]) <= 20000):
                abort(400, "Lista de seguimiento con formato inesperado.")
            items = []
            for it in l["items"]:
                if not (isinstance(it, dict) and CODIGO_RE.match(str(it.get("c", "")))):
                    continue
                p = it.get("p")
                ok = (isinstance(p, list) and len(p) == 2 and all(isinstance(z, (int, float)) and not isinstance(z, bool) for z in p)
                      and 12.5 <= p[0] <= 15 and -91 <= p[1] <= -87)
                fila = {"c": str(it["c"]), "n": str(it.get("n") or "")[:160], "sp": str(it.get("sp") or "")[:12],
                        "d": str(it.get("d") or "")[:3], "p": [round(float(p[0]), 6), round(float(p[1]), 6)] if ok else None,
                        "x": [str(v)[:300] for v in (it.get("x") or [])][:30]}
                # mora: saldo vencido y días de atraso
                for k, conv in (("m", lambda v: round(float(v), 2)), ("dm", lambda v: int(round(float(v))))):
                    v = it.get(k)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e9:
                        fila[k] = conv(v)
                items.append(fila)
            antes = cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", ("seg:" + l["id"],))
            marca = json.loads(antes["datos"]).get("marca") if antes else None
            datos = {"nombre": str(l.get("nombre") or l["id"])[:80], "periodo": l["periodo"],
                     "cols": [str(c)[:60] for c in l["cols"]][:30], "items": items,
                     "marca": marca or ("tl" if l["id"] == "cero-compra" else "todos")}
            if FECHA_RE.match(str(l.get("corte") or "")):
                datos["corte"] = l["corte"]
            archivo = str(l.get("name") or "")[:200]
            cn.q("INSERT INTO seg_bases (tipo, archivo, cargado, n, datos) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT (tipo) DO UPDATE SET archivo = excluded.archivo, cargado = excluded.cargado, "
                 "n = excluded.n, datos = excluded.datos",
                 ("seg:" + l["id"], archivo, ahora(), len(items), a_json(datos)))
            anotar("Seguimiento " + datos["nombre"], f"{l['periodo']} · {archivo} · {len(items)} clientes")
            hechos.append("Seguimiento " + datos["nombre"])
        cn.commit()
        return jsonify(ok=True, hechos=hechos)

    @app.get("/api/mapa")
    @requiere()
    def mapa():
        """Base completa de clientes (ruta de venta, día de visita, subcanal…) y sus coordenadas, para el mapa."""
        cn = db()
        def base(t, defecto):
            r = cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", (t,))
            return json.loads(r["datos"]) if r else defecto
        listas = []
        for r in cn.todos("SELECT tipo, archivo, cargado, n, datos FROM seg_bases WHERE tipo LIKE ? ORDER BY tipo", ("seg:%",)):
            l = json.loads(r["datos"])
            vis = {v["codigo"]: {"cuando": v["cuando"], "rol": v["rol"], "quien": v["quien"] or ""} for v in cn.todos(
                "SELECT codigo, cuando, rol, quien FROM seg_visitas WHERE lista = ? AND periodo = ?", (r["tipo"][4:], l["periodo"]))}
            listas.append(dict(id=r["tipo"][4:], nombre=l["nombre"], periodo=l["periodo"], archivo=r["archivo"],
                               cargado=r["cargado"], corte=l.get("corte"), cols=l["cols"], items=l["items"], visitas=vis,
                               marca=marca_de(r["tipo"][4:], l)))
        return jsonify(clientes=base_cacheada(cn, "clientes", clientes_limpios, []), coords=base("coords", {}),
                       tiers=base("tiers", {}), equipos=base("equipos", {}), listas=listas)

    @app.post("/api/visitas")
    @requiere()
    def visita():
        """Marca (o desmarca) la visita a un cliente de una lista de seguimiento, para el periodo vigente de la lista."""
        d = request.get_json(silent=True) or {}
        lista, codigo = str(d.get("lista", "")), str(d.get("codigo", ""))
        if not (LISTA_RE.match(lista) and CODIGO_RE.match(codigo)):
            abort(400)
        cn = db()
        r = cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", ("seg:" + lista,))
        if not r:
            abort(404)
        datos = json.loads(r["datos"])
        if marca_de(lista, datos) == "tl" and g.rol != "admin":
            abort(403, "Las visitas de esta lista las marca solo el TL.")
        periodo = datos["periodo"]
        cn.q("DELETE FROM seg_visitas WHERE lista = ? AND periodo = ? AND codigo = ?", (lista, periodo, codigo))
        cuando = None
        if d.get("hecho"):
            cuando = ahora()
            dicho = str(d.get("cuando") or "")          # visita marcada sin señal: se respeta la hora del teléfono (hasta 7 días atrás)
            if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", dicho):
                try:
                    dif = datetime.strptime(dicho, "%Y-%m-%d %H:%M").replace(tzinfo=TZ) - datetime.now(TZ)
                    if timedelta(days=-7) <= dif <= timedelta(minutes=10):
                        cuando = dicho
                except ValueError:
                    pass
            cn.q("INSERT INTO seg_visitas (lista, periodo, codigo, cuando, rol, quien) VALUES (?, ?, ?, ?, ?, ?)",
                 (lista, periodo, codigo, cuando, g.rol, g.quien))
        cn.commit()
        return jsonify(ok=True, cuando=cuando, quien=g.quien)

    @app.post("/api/seguimientos/<lista>/permiso")
    @requiere("admin")
    def permiso_lista(lista):
        """Quién marca las visitas de la lista: solo el TL («tl») o todo el equipo («todos»)."""
        marca = (request.get_json(silent=True) or {}).get("marca")
        if not LISTA_RE.match(lista) or marca not in ("tl", "todos"):
            abort(400)
        cn = db()
        r = cn.uno("SELECT datos FROM seg_bases WHERE tipo = ?", ("seg:" + lista,))
        if not r:
            abort(404)
        datos = json.loads(r["datos"])
        datos["marca"] = marca
        cn.q("UPDATE seg_bases SET datos = ? WHERE tipo = ?", (a_json(datos), "seg:" + lista))
        anotar("Permiso de visitas", f"{lista}: {'solo TL' if marca == 'tl' else 'todo el equipo'}")
        cn.commit()
        return jsonify(ok=True, marca=marca)

    @app.post("/api/seguimientos/<lista>/quitar")
    @requiere("admin")
    def quitar_lista(lista):
        if not LISTA_RE.match(lista):
            abort(400)
        n = db().q("DELETE FROM seg_bases WHERE tipo = ?", ("seg:" + lista,)).rowcount
        anotar("Quitar seguimiento", lista)
        db().commit()
        return jsonify(ok=bool(n))

    @app.post("/api/planes/<fecha>/quitar")
    @requiere("admin")
    def quitar(fecha):
        if not FECHA_RE.match(fecha):
            abort(400)
        n = db().q("DELETE FROM seg_planes WHERE fecha = ?", (fecha,)).rowcount
        anotar("Quitar planificación", fecha)
        db().commit()
        return jsonify(ok=bool(n))

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(413)
    def error_api(e):
        if request.path.startswith("/api/"):
            return jsonify(error=getattr(e, "description", "")), e.code
        return e

    # ---------- consola

    @app.cli.command("arranque")
    def arranque():
        """Al publicar: verifica la conexión y crea las tablas que falten (no borra datos)."""
        crear_esquema()
        cn = db()
        n = cn.uno("SELECT COUNT(*) AS n FROM seg_planes")["n"]
        click.echo(f"Base lista ({'PostgreSQL' if cn.pg else 'SQLite'}) · {n} planificaciones guardadas.")

    return app
