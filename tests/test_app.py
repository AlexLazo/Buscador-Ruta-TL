"""Pruebas: python tests/test_app.py  (con TEST_DATABASE_URL=postgresql://… prueba también con PostgreSQL)."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as modulo  # noqa: E402

H = {"X-Requested-With": "fetch"}
PLAN = {
    "date": "2026-12-07", "file": "Bitacora.xlsx",
    "routes": {"DS0801": {"r": "DS0801", "v": "SV-6005", "cw": 0.97}},
    "stops": [
        {"c": "14409725", "n": "SUPER TIENDA BETANIA", "r": "DS0801", "a": 481, "s": 497, "cj": 30},
        {"L": 1, "r": "DS0801", "a": 701, "s": 746},
        {"c": "13158156", "n": "EL BARATILLO", "r": "DS0801", "a": 470, "s": 480, "cj": 5},
    ],
    "kpi": [["Cajas", "35"]],
}


def nueva(url):
    return modulo.create_app({"TESTING": True, "DATABASE_URL": url, "SECRET_KEY": "x" * 32,
                              "CLAVE_ADMIN": "clave-admin", "CLAVE_EQUIPO": "clave-equipo"})


def preparar(url):
    if url.startswith("postgres"):
        import psycopg
        with psycopg.connect(url) as cn:
            cn.execute("DROP TABLE IF EXISTS seg_planes, seg_bases, seg_bitacora, seg_visitas")
    a = nueva(url)
    with a.app_context():
        modulo.crear_esquema()
    return a


def entrar(c, clave, nombre=""):
    return c.post("/entrar", data={"clave": clave, "nombre": nombre})


def probar(url):
    a = preparar(url)
    c = a.test_client()
    assert c.get("/salud").get_json()["ok"]
    # Para usar la app sin señal: service worker y manifiesto, sin iniciar sesión
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and sw.mimetype == "application/javascript" and "__VERSION__" not in sw.get_data(as_text=True)
    assert "tile.openstreetmap.org" in sw.headers["Content-Security-Policy"] and sw.headers["Cache-Control"] == "no-cache"
    mf = c.get("/manifest.webmanifest")
    assert mf.status_code == 200 and mf.get_json()["start_url"] == "/" and c.get("/static/icono-512.png").status_code == 200
    assert c.get("/").status_code == 302                      # sin sesión
    assert c.get("/api/datos").status_code == 401
    modulo.FALLOS.clear()
    assert entrar(c, "mala").status_code == 401
    assert entrar(c, "clave-equipo").status_code == 302

    r = c.get("/api/datos").get_json()
    assert r["rol"] == "equipo" and r["plan"] is None
    assert c.post("/api/cargar", json={"plans": [PLAN]}, headers=H).status_code == 403   # equipo no carga
    assert b"data-tab=\"cargar\"" not in c.get("/").data
    assert b"Menor ocupaci" not in c.get("/").data                  # Ventas no ve indicadores de Distribución

    c2 = a.test_client()
    entrar(c2, "clave-admin", "Manuel")
    assert b"Menor ocupaci" in c2.get("/").data
    assert c2.post("/api/cargar", json={"plans": [PLAN]}).status_code == 403             # falta cabecera
    r = c2.post("/api/cargar", headers=H, json={
        "plans": [PLAN],
        "rti": {"name": "RTIS.xlsx", "list": [{"r": "DS0801", "n": "Carlos Alexis Soriano", "t": "77458930"}]},
        "bdr": {"name": "BDR.xlsx", "list": [{"r": "SP0170", "n": "JUAN", "t": "7740-6732", "tm": "BRIAN", "tl": "TL2"}]},
        "maestro": {"name": "Maestro.xlsx", "map": {"14409725": "SP0170", "99999999": "SP0170", "88888888": "SP0171"}}})
    assert r.status_code == 200, r.data
    assert c2.post("/api/cargar", headers=H, json={"plans": [{"date": "ayer"}]}).status_code == 400

    # Lo que carga el TL lo ve el equipo
    d = c.get("/api/datos").get_json()
    assert d["cur"] == "2026-12-07" and len(d["plan"]["stops"]) == 3
    assert d["rtis"][0]["n"] == "Carlos Alexis Soriano" and d["maestro"] == {"14409725": "SP0170"}  # solo los del plan
    assert d["cartera"] == {"SP0170": 2, "SP0171": 1}
    assert c.get("/api/cliente/99999999").get_json() == {"visitas": [], "ruta_venta": "SP0170", "seguimientos": [], "visita": None, "cliente": None, "ubic": None, "tier": None}
    assert d["log"] == []                                    # la bitácora solo la ve el TL
    assert len(c2.get("/api/datos").get_json()["log"]) == 4

    # Historial: 13158156 llega antes (07:50), así que Betania es la parada 2
    v = c.get("/api/cliente/14409725").get_json()["visitas"]
    assert v == [{"fecha": "2026-12-07", "ruta": "DS0801", "k": 2, "tot": 2, "a": 481, "cj": 30}], v
    assert c.get("/api/cliente/abc").status_code == 400

    # Un archivo chico no reemplaza una base grande (p. ej. una lista de seguimiento leída como base)
    grande = {str(10000000 + i): "SP0170" for i in range(10)}
    assert c2.post("/api/cargar", headers=H, json={"maestro": {"name": "BASE.xlsx", "map": grande}}).status_code == 200
    r = c2.post("/api/cargar", headers=H, json={"maestro": {"name": "ICE.xlsx", "map": {"14409725": "SP0170"}}})
    assert r.status_code == 409 and "no la reemplac" in r.get_json()["error"]
    assert c2.post("/api/cargar", headers=H, json={"forzar": True, "maestro": {"name": "M.xlsx", "map": {"14409725": "SP0170", "99999999": "SP0170", "88888888": "SP0171"}}}).status_code == 200

    # Base completa y coordenadas para el mapa (las coordenadas fuera de El Salvador se descartan)
    r = c2.post("/api/cargar", headers=H, json={
        "clientes": {"name": "BASE_CH.xlsx", "list": [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5],
                                                       ["x", "malo"]]},
        "coords": {"name": "Coordenadas.xlsx", "map": {"14409725": [14.0333, -88.9333], "13158156": [40.4, -3.7]}}})
    assert r.status_code == 200, r.data
    m = c.get("/api/mapa").get_json()
    assert m["clientes"] == [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5, None, None, None, None, None, None]]
    # Celdas vacías quedan vacías (y se repara el «None» que guardaba una versión anterior)
    c2.post("/api/cargar", headers=H, json={"clientes": {"name": "B.xlsx", "list": [
        ["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", None, "", "Calle", None], ["13158156", "X", "SP0170", "J", 1, "None", "None", "None"]]}})
    assert c.get("/api/mapa").get_json()["clientes"] == [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", None, None, "Calle", None, None, None, None, None, None, None],
                                                       ["13158156", "X", "SP0170", "J", 1, None, None, None, None, None, None, None, None, None]]
    c2.post("/api/cargar", headers=H, json={"clientes": {"name": "BASE_CH.xlsx", "list": [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5]]}})
    assert m["coords"] == {"14409725": [14.0333, -88.9333]}
    # Las coordenadas se suman a las que ya había
    c2.post("/api/cargar", headers=H, json={"coords": {"name": "otra.xlsx", "map": {"13158156": [14.1, -89.0]}}})
    assert c.get("/api/mapa").get_json()["coords"] == {"14409725": [14.0333, -88.9333], "13158156": [14.1, -89.0]}
    # Tier: una lista corta actualiza; un archivo completo (1000+) reemplaza
    assert c.get("/api/mapa").get_json()["tiers"] == {}
    c2.post("/api/cargar", headers=H, json={"tiers": {"name": "Tier.xlsx", "map": {"14409725": "Tier 1", "13158156": "Tier 3", "x1": "Tier 2", "13158917": True}}})
    assert c.get("/api/mapa").get_json()["tiers"] == {"14409725": "Tier 1", "13158156": "Tier 3"}
    c2.post("/api/cargar", headers=H, json={"tiers": {"name": "Tier2.xlsx", "map": {"13158156": "Tier 2"}}})
    assert c.get("/api/mapa").get_json()["tiers"] == {"14409725": "Tier 1", "13158156": "Tier 2"}
    assert c.get("/api/cliente/14409725").get_json()["tier"] == "Tier 1"
    completo = {str(20000000 + i): "Tier 3" for i in range(1200)}
    c2.post("/api/cargar", headers=H, json={"tiers": {"name": "TierFull.xlsx", "map": completo}})
    assert c.get("/api/mapa").get_json()["tiers"] == completo and c.get("/api/cliente/14409725").get_json()["tier"] is None
    c2.post("/api/cargar", headers=H, json={"tiers": {"name": "Tier.xlsx", "map": {"14409725": "Tier 1"}}})
    # Un archivo que no trae subcanal, dirección ni cajas (el de coordenadas) conserva esos datos de la base guardada
    c2.post("/api/cargar", headers=H, json={"clientes": {"name": "Coord.xlsx", "campos": [True, True, True, True, True, False, False, False],
                                                          "list": [["14409725", "BETANIA", "SP0170", "J", 0.5, None, None, None]]}})
    assert c.get("/api/mapa").get_json()["clientes"] == [["14409725", "BETANIA", "SP0170", "J", 0.5, "TIENDA", "Calle", 12.5, None, None, None, None, None, None]]
    # Campos nuevos: despacho gratis, cajas Beer/Nabs, drop size y otras columnas (p. ej. cooler); la página vieja manda 8 campos y no los borra
    c2.post("/api/cargar", headers=H, json={"clientes": {"name": "BASE_CH.xlsx", "list": [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5,
             "LJ", 4.5, 8, None, {"Tipo de cooler": "VR-12", "Cupo": 12, "vacío": "", "x": None}]]}})
    assert c.get("/api/mapa").get_json()["clientes"][0][8:] == ["LJ", 4.5, 8, None, {"Tipo de cooler": "VR-12", "Cupo": 12}, None]
    c2.post("/api/cargar", headers=H, json={"clientes": {"name": "Coord.xlsx", "campos": [True] * 5 + [False] * 3,
                                                          "list": [["14409725", "BETANIA", "SP0170", "J", 0.5]]}})
    assert c.get("/api/mapa").get_json()["clientes"][0] == ["14409725", "BETANIA", "SP0170", "J", 0.5, "TIENDA", "Calle", 12.5, "LJ", 4.5, 8, None, {"Tipo de cooler": "VR-12", "Cupo": 12}, None]
    # Teléfono del cliente (campo 14): se guarda; un archivo que no lo trae (o la página vieja, que manda 13 campos) no lo borra
    c2.post("/api/cargar", headers=H, json={"clientes": {"name": "BASE_CH.xlsx", "list": [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5,
             "LJ", 4.5, 8, None, {"Tipo de cooler": "VR-12"}, "7777-8888 / 2330-1234"]]}})
    assert c.get("/api/mapa").get_json()["clientes"][0][12:] == [{"Tipo de cooler": "VR-12"}, "7777-8888 / 2330-1234"]
    for campos in ([True] * 5 + [False] * 9, [True] * 12 + [False]):
        c2.post("/api/cargar", headers=H, json={"clientes": {"name": "Coord.xlsx", "campos": campos, "list": [["14409725", "BETANIA", "SP0170", "J", 0.5]]}})
        assert c.get("/api/mapa").get_json()["clientes"][0][13] == "7777-8888 / 2330-1234"
    # Equipos de frío: una lista corta actualiza a sus clientes; un archivo completo reemplaza
    c2.post("/api/cargar", headers=H, json={"equipos": {"name": "0_COMPRA.xlsx", "map": {"14409725": [["Nabs", "FROST192PV", "1", "2010102198", "5055321"]], "x": [["a"]]}}})
    c2.post("/api/cargar", headers=H, json={"equipos": {"name": "ICE.xlsx", "map": {"13158156": [["Beer", "V-19 HC", "2", "S1"]]}}})
    assert c.get("/api/mapa").get_json()["equipos"] == {"14409725": [["Nabs", "FROST192PV", "1", "2010102198", "5055321"]], "13158156": [["Beer", "V-19 HC", "2", "S1", ""]]}
    c2.post("/api/cargar", headers=H, json={"equipos": {"name": "Equipos.xlsx", "completa": True, "map": {"13158156": [["Beer", "V-19 HC", "2", "S1", ""]]}}})
    assert c.get("/api/mapa").get_json()["equipos"] == {"13158156": [["Beer", "V-19 HC", "2", "S1", ""]]}
    # Base de Equipo frío con cuota, cajas del mes y estado; una lista corta después no la pisa
    eqf = {"13158156": [["Beer", "FROST192PV", "1", "S9", "I9", 10, 10, 4, "N", "ANA PEREZ", "SP0170"]]}
    c2.post("/api/cargar", headers=H, json={"equipos": {"name": "EQF.xlsx", "completa": True, "map": eqf}})
    c2.post("/api/cargar", headers=H, json={"equipos": {"name": "0_COMPRA.xlsx", "map": {"13158156": [["Beer", "FROST192PV", "1", "S9", "I9"]], "14409725": [["Nabs", "V-252", "1", "S1", ""]]}}})
    assert c.get("/api/mapa").get_json()["equipos"] == {**eqf, "14409725": [["Nabs", "V-252", "1", "S1", ""]]}
    c2.post("/api/cargar", headers=H, json={"clientes": {"name": "BASE_CH.xlsx", "list": [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5]]}})

    # Listas de seguimiento del mes y visitas (el equipo también marca)
    lista = {"id": "cero-compra", "nombre": "Cero compra", "periodo": "2026-12", "name": "CERO.xlsx", "cols": ["Equipo"],
             "items": [{"c": "14409725", "n": "BETANIA", "sp": "SP0170", "d": "L", "p": [14.03, -88.93], "x": ["Beer / Nabs"]},
                       {"c": "13158156", "n": "BARATILLO", "sp": "SP0170", "d": "J", "p": [40.0, -3.0], "x": [""]}]}
    assert c.post("/api/cargar", headers=H, json={"seguimientos": [lista]}).status_code == 403
    assert c2.post("/api/cargar", headers=H, json={"seguimientos": [dict(lista, id="Mal Id")]}).status_code == 400
    assert c2.post("/api/cargar", headers=H, json={"seguimientos": [lista]}).status_code == 200
    l = c.get("/api/mapa").get_json()["listas"][0]
    assert l["id"] == "cero-compra" and l["periodo"] == "2026-12" and l["items"][1]["p"] is None and l["visitas"] == {}
    l0 = c.get("/api/mapa").get_json()["listas"][0]
    assert l0["marca"] == "tl"                                                   # Cero compra: solo el TL marca
    # Mora: saldo, días y fecha de corte; el equipo puede marcar la visita
    mora = {"id": "mora", "nombre": "Mora", "periodo": "2026-12", "corte": "2026-12-21", "name": "MORA_LA_21-12-2026.xlsx", "cols": ["Saldo en mora"],
            "items": [{"c": "14409725", "n": "BETANIA", "sp": "SP0170", "d": "L", "p": None, "x": ["$79.15"], "m": 79.149, "dm": 13},
                      {"c": "13158156", "n": "BARATILLO", "sp": "SP0170", "d": "J", "x": [], "m": "mucho", "dm": True}]}
    assert c2.post("/api/cargar", headers=H, json={"seguimientos": [mora]}).status_code == 200
    lm = next(x for x in c.get("/api/mapa").get_json()["listas"] if x["id"] == "mora")
    assert lm["corte"] == "2026-12-21" and lm["marca"] == "todos"
    assert lm["items"][0]["m"] == 79.15 and lm["items"][0]["dm"] == 13 and "m" not in lm["items"][1] and "dm" not in lm["items"][1]
    sm = [x for x in c.get("/api/cliente/14409725").get_json()["seguimientos"] if x["nombre"] == "Mora"][0]
    assert sm["m"] == 79.15 and sm["dm"] == 13 and sm["corte"] == "2026-12-21"
    assert c.post("/api/visitas", headers=H, json={"lista": "mora", "codigo": "14409725", "hecho": True}).get_json()["ok"]
    # Visita marcada sin señal: llega después con la hora del teléfono (si es de los últimos 7 días)
    from datetime import datetime, timedelta
    from app import TZ
    hace = (datetime.now(TZ) - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
    assert c.post("/api/visitas", headers=H, json={"lista": "mora", "codigo": "14409725", "hecho": True, "cuando": hace}).get_json()["cuando"] == hace
    viejo = (datetime.now(TZ) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M")
    assert c.post("/api/visitas", headers=H, json={"lista": "mora", "codigo": "14409725", "hecho": True, "cuando": viejo}).get_json()["cuando"] != viejo
    assert c2.post("/api/seguimientos/mora/quitar", headers=H).get_json()["ok"]
    r = c.post("/api/visitas", headers=H, json={"lista": "cero-compra", "codigo": "14409725", "hecho": True})
    assert r.status_code == 403 and "solo el TL" in r.get_json()["error"]
    r = c2.post("/api/visitas", headers=H, json={"lista": "cero-compra", "codigo": "14409725", "hecho": True}).get_json()
    assert r["ok"] and r["cuando"] and r["quien"] == "Manuel"
    assert c.get("/api/mapa").get_json()["listas"][0]["visitas"]["14409725"]["quien"] == "Manuel"
    assert c.post("/api/seguimientos/cero-compra/permiso", headers=H, json={"marca": "todos"}).status_code == 403
    assert c2.post("/api/seguimientos/cero-compra/permiso", headers=H, json={"marca": "todos"}).get_json()["marca"] == "todos"
    c2.post("/api/cargar", headers=H, json={"seguimientos": [lista]})               # recargar respeta el permiso elegido
    assert c.get("/api/mapa").get_json()["listas"][0]["marca"] == "todos"
    r = c.post("/api/visitas", headers=H, json={"lista": "cero-compra", "codigo": "14409725", "hecho": True}).get_json()
    assert r["ok"]
    sg = c.get("/api/cliente/14409725").get_json()["seguimientos"]
    assert sg[0]["nombre"] == "Cero compra" and sg[0]["visitado"]
    assert c.get("/api/mapa").get_json()["listas"][0]["visitas"]["14409725"]["rol"] == "equipo"
    assert c2.post("/api/seguimientos/cero-compra/permiso", headers=H, json={"marca": "nadie"}).status_code == 400
    c2.post("/api/cargar", headers=H, json={"seguimientos": [lista]})               # recargar el mismo mes no borra visitas
    assert "14409725" in c.get("/api/mapa").get_json()["listas"][0]["visitas"]
    c2.post("/api/cargar", headers=H, json={"seguimientos": [dict(lista, periodo="2027-01")]})   # mes nuevo: de cero
    assert c.get("/api/mapa").get_json()["listas"][0]["visitas"] == {}
    c.post("/api/visitas", headers=H, json={"lista": "cero-compra", "codigo": "14409725", "hecho": True})
    c.post("/api/visitas", headers=H, json={"lista": "cero-compra", "codigo": "14409725", "hecho": False})
    assert c.get("/api/mapa").get_json()["listas"][0]["visitas"] == {}
    assert c.post("/api/visitas", headers=H, json={"lista": "no-existe", "codigo": "1"}).status_code == 404
    assert c.post("/api/seguimientos/cero-compra/quitar", json={}, headers=H).status_code == 403
    assert c2.post("/api/seguimientos/cero-compra/quitar", json={}, headers=H).get_json()["ok"]
    assert c.get("/api/mapa").get_json()["listas"] == []
    # Las respuestas grandes viajan comprimidas
    gr = c.get("/api/mapa", headers={"Accept-Encoding": "gzip"})
    assert gr.status_code == 200

    h = c.get("/api/cliente/14409725").get_json()
    assert h["visita"] == ["L", 1, "TIENDA"] and h["ubic"] == [14.0333, -88.9333] and h["ruta_venta"] == "SP0170"

    # Volver a cargar la misma fecha la reemplaza
    otro = dict(PLAN, date="2026-12-08", stops=PLAN["stops"][:1])
    c2.post("/api/cargar", headers=H, json={"plans": [otro]})
    c2.post("/api/cargar", headers=H, json={"plans": [dict(otro, file="v2.xlsx")]})
    fechas = c.get("/api/datos").get_json()["fechas"]
    assert [f["fecha"] for f in fechas] == ["2026-12-08", "2026-12-07"] and fechas[0]["archivo"] == "v2.xlsx"
    assert c.get("/api/datos?fecha=2026-12-07").get_json()["plan"]["date"] == "2026-12-07"

    # Persistencia: una instancia nueva (como un nuevo despliegue) encuentra todo
    a2 = nueva(url)
    with a2.app_context():
        modulo.crear_esquema()                               # se ejecuta en cada arranque y no borra nada
    c3 = a2.test_client()
    entrar(c3, "clave-equipo")
    assert len(c3.get("/api/datos").get_json()["fechas"]) == 2

    # Quitar una fecha (solo TL)
    assert c.post("/api/planes/2026-12-08/quitar", json={}, headers=H).status_code == 403
    assert c2.post("/api/planes/2026-12-08/quitar", json={}, headers=H).get_json()["ok"]
    assert len(c.get("/api/datos").get_json()["fechas"]) == 1

    # Cambiar la clave en Railway cierra las sesiones abiertas
    a.config["CLAVE_EQUIPO"] = "nueva"
    assert c.get("/api/datos").status_code == 401
    print("OK ·", "PostgreSQL" if url.startswith("postgres") else "SQLite")


def probar_candado():
    """Publicada en Railway sin PostgreSQL, la app no arranca (así nunca usa un SQLite que se borra)."""
    os.environ["RAILWAY_ENVIRONMENT"] = "production"
    os.environ.pop("DATABASE_URL", None)
    os.environ["SECRET_KEY"] = "x" * 32
    try:
        try:
            modulo.create_app()
            raise AssertionError("debió fallar sin DATABASE_URL")
        except RuntimeError as e:
            assert "DATABASE_URL" in str(e) and "CLAVE_ADMIN" in str(e)   # avisa todo lo que falta de una vez
    finally:
        os.environ.pop("RAILWAY_ENVIRONMENT")
        os.environ.pop("SECRET_KEY")
    print("OK · candado de PostgreSQL")


def probar_llave(url):
    """Sin SECRET_KEY: la app genera una, la guarda en PostgreSQL y la reutiliza en cada arranque."""
    if url.startswith("postgres"):
        import psycopg
        with psycopg.connect(url) as cn:
            cn.execute("DROP TABLE IF EXISTS seg_config")
    k1 = modulo.llave_guardada(url)
    k2 = modulo.llave_guardada(url)
    assert k1 == k2 and len(k1) >= 48
    print("OK · SECRET_KEY guardada en la base")


if __name__ == "__main__":
    probar_candado()
    with tempfile.TemporaryDirectory() as tmp:
        probar("sqlite:///" + os.path.join(tmp, "p.db"))
    with tempfile.TemporaryDirectory() as tmp:
        probar_llave("sqlite:///" + os.path.join(tmp, "k.db"))
    if os.environ.get("TEST_DATABASE_URL"):
        probar(os.environ["TEST_DATABASE_URL"])
        probar_llave(os.environ["TEST_DATABASE_URL"])
