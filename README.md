# Buscador de Ruta TL · Seguimiento de clientes (Ventas Chalatenango)

App web (celular y computadora) para saber **en qué ruta de reparto va un cliente** a partir de su código:
número de parada, ventana de llegada y salida, cajas, órdenes, vehículo y el RTI con WhatsApp. Incluye el
roadmap de cada ruta en orden de visita (con la hora actual marcada), la **sábana de cada BDR** (sus clientes
planificados, agrupados por la ruta de reparto que los lleva, con el teléfono de cada RTI y botón para enviársela por
WhatsApp) y el directorio de BDR y RTIs, y el **mapa de clientes** por ruta de venta, con filtro por día de visita
(L, M, R, J, V, S), subcanal y entrega del día, «Cómo llegar» en Google Maps o Waze y «Cerca de mí».

Misma base técnica que la Plataforma de Distribución (Roadmap 2.0), pero en su propio repositorio: Flask + PostgreSQL en Railway.

## Qué se carga

| Archivo | Cada cuánto | Cómo lo reconoce |
|---|---|---|
| `Bitacora_Detalle_*.xlsx` (planificación) | Diario | Encabezados `CLIENTE` y `Llegada` (las dos tablas lado a lado) |
| `BASE_RTIS_RUTAS_DISTRIBUCION_*.xlsx` | Cuando cambie | `RUTA`, `NOMBRE`, `TELEFONO` |
| `BASE_BDR_*.xlsx` | Cuando cambie | `Ruta_New_SAP`, `TITULARES` |
| `BASE_CH_*.xlsx` (base de clientes) | Cuando cambien las carteras | `Codigo` + `RUTA NVA` (SP…), y si vienen: `DIA NVO`, `Frec_New`, `SubCanal`, `direccion`, `CAJAS TOTALES 3M`. La usan **BDR** y **Mapa** |
| Coordenadas (cualquier Excel) | Una vez, y al agregar clientes | Código de cliente + `Latitud` + `Longitud` (o una columna `Coordenadas` con «lat, long»). Si vienen dentro de BASE_CH, también sirven |

Los Excel se leen en el navegador de quien los carga; el servidor guarda el resultado en PostgreSQL y todo el
equipo lo ve. Cargar otra vez la misma fecha la reemplaza. El historial de días queda guardado.

## Acceso

- `CLAVE_ADMIN`: Team Leader. Ve todo y carga archivos.
- `CLAVE_EQUIPO`: BDR y supervisores. Solo consulta.
- La sesión dura 30 días. Cambiar una clave en Railway cierra todas las sesiones abiertas con esa clave.

## Publicar en Railway (con la base que no se borra)

1. Railway › **New Project › Deploy from GitHub repo** › este repositorio (rama `main`).
   `railway.json` está en la raíz, así que Railway toma solo el comando de arranque y la revisión `/salud`.
2. En el mismo proyecto: **+ New › Database › Add PostgreSQL**.
3. En el servicio web › **Variables** (ver `variables_railway_ejemplo.txt`):
   - `DATABASE_URL` → **Add Reference › Postgres › DATABASE_URL** (queda `${{Postgres.DATABASE_URL}}`)
   - `CLAVE_ADMIN`, `CLAVE_EQUIPO` (`SECRET_KEY` es opcional: si falta, la app genera una y la guarda en la base)
4. **Settings › Networking › Generate Domain**.
5. Recomendado: en el servicio Postgres › **Backups**, activa los respaldos automáticos.

### Por qué los datos no se pierden

- Los datos viven en el servicio **PostgreSQL** de Railway, que tiene su propio volumen: los despliegues del
  servicio web no lo tocan.
- Si la app está en Railway y `DATABASE_URL` no apunta a PostgreSQL, **no arranca** (así nunca usa un SQLite
  dentro del contenedor, que se borraría en cada despliegue).
- Al arrancar solo se crean las tablas que falten (`CREATE TABLE IF NOT EXISTS`). Ningún comando borra datos.
- Las tablas llevan prefijo `seg_` para no chocar con otras apps si algún día comparten base.

## En local

```bash
pip install -r requirements.txt
flask --app wsgi run --debug        # SQLite en instance/; claves: admin / equipo
python tests/test_app.py            # pruebas (TEST_DATABASE_URL=postgresql://… para probar con PostgreSQL)
```
