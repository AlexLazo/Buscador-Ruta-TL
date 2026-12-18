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
            cn.execute("DROP TABLE IF EXISTS seg_planes, seg_bases, seg_bitacora")
    a = nueva(url)
    with a.app_context():
        modulo.crear_esquema()
    return a


def entrar(c, clave):
    return c.post("/entrar", data={"clave": clave})


def probar(url):
    a = preparar(url)
    c = a.test_client()
    assert c.get("/salud").get_json()["ok"]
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
    entrar(c2, "clave-admin")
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
    assert c.get("/api/cliente/99999999").get_json() == {"visitas": [], "ruta_venta": "SP0170", "visita": None, "ubic": None}
    assert d["log"] == []                                    # la bitácora solo la ve el TL
    assert len(c2.get("/api/datos").get_json()["log"]) == 4

    # Historial: 13158156 llega antes (07:50), así que Betania es la parada 2
    v = c.get("/api/cliente/14409725").get_json()["visitas"]
    assert v == [{"fecha": "2026-12-07", "ruta": "DS0801", "k": 2, "tot": 2, "a": 481, "cj": 30}], v
    assert c.get("/api/cliente/abc").status_code == 400

    # Base completa y coordenadas para el mapa (las coordenadas fuera de El Salvador se descartan)
    r = c2.post("/api/cargar", headers=H, json={
        "clientes": {"name": "BASE_CH.xlsx", "list": [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5],
                                                       ["x", "malo"]]},
        "coords": {"name": "Coordenadas.xlsx", "map": {"14409725": [14.0333, -88.9333], "13158156": [40.4, -3.7]}}})
    assert r.status_code == 200, r.data
    m = c.get("/api/mapa").get_json()
    assert m["clientes"] == [["14409725", "SUPER TIENDA BETANIA", "SP0170", "L", 1, "TIENDA", "Calle", 12.5]]
    assert m["coords"] == {"14409725": [14.0333, -88.9333]}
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
