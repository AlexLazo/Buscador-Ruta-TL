# Buscador de Ruta TL · Seguimiento de clientes (Ventas Chalatenango)

App web (celular y computadora) para saber **en qué ruta de reparto va un cliente** a partir de su código:
número de parada, ventana de llegada y salida, cajas, órdenes, vehículo y el RTI con WhatsApp. Incluye el
roadmap de cada ruta en orden de visita (con la hora actual marcada), la **sábana de cada BDR** (sus clientes
planificados, agrupados por la ruta de reparto que los lleva, con el teléfono de cada RTI y botón para enviársela por
WhatsApp) y el directorio de BDR y RTIs, y el **mapa de clientes**: todos los BDR con su sector (o los que elijas), capas para las listas de seguimiento del
mes con avance de visitas por BDR (se marcan desde el mapa), filtros por día de visita, subcanal, entrega del día y
pendientes, búsqueda en el mapa, pantalla completa, «Cómo llegar» en Google Maps o Waze y «Cerca de mí».
Las coordenadas fuera de la zona del CD se marcan como dudosas y no se usan para llegar.

Misma base técnica que la Plataforma de Distribución (Roadmap 2.0), pero en su propio repositorio: Flask + PostgreSQL en Railway.

## Qué se carga

| Archivo | Cada cuánto | Cómo lo reconoce |
|---|---|---|
| `Bitacora_Detalle_*.xlsx` (planificación) | Diario | Encabezados `CLIENTE` y `Llegada` (las dos tablas lado a lado) |
| `BASE_RTIS_RUTAS_DISTRIBUCION_*.xlsx` | Cuando cambie | `RUTA`, `NOMBRE`, `TELEFONO` |
| `BASE_BDR_*.xlsx` | Cuando cambie | `Ruta_New_SAP`, `TITULARES` |
| `BASE_CH_*.xlsx` (base de clientes) | Cuando cambien las carteras | `Codigo` + `RUTA NVA` (SP…), y si vienen: `DIA NVO`, `Frec_New`, `SubCanal`, `direccion`, `CAJAS TOTALES 3M`, teléfono del cliente (`TELEFONO`, `TEL_CLIENTE`, `CELULAR`…). La usan **BDR** y **Mapa** |
| Coordenadas (cualquier Excel) | Una vez, y al agregar clientes | Código de cliente + `Latitud` + `Longitud` (o una columna `Coordenadas` con «lat, long»). Si vienen dentro de BASE_CH, también sirven |
| Tier (cualquier Excel) | Cuando cambie la clasificación | Código de cliente + columna `Tier` (o una columna como `TIPO` cuyos valores digan «Tier N») («Tier1», «TIER 2», «T3» o «3» quedan como «Tier N»). Puede venir dentro de BASE_CH o aparte; un archivo con 1,000+ clientes reemplaza los Tier, uno más corto solo actualiza a sus clientes. **Oculto por ahora**: se lee y se guarda, pero no se muestra; para mostrarlo, `VER_TIER=true` en templates/app.html |
| MORA_LA_dd-mm-aaaa.xlsx | Cada vez que llegue (diario) | `CODIGO`, `NEGOCIO`, `RUTA`, `DIA`, `SALDO EN MORA`, `DIAS DE FACTURA`… Entran solo los clientes con saldo vencido; cada archivo reemplaza al anterior. En el Mapa, vista «Mora»: rojo los que pasan de los días de alerta (15 por defecto, se cambia ahí mismo). Las visitas marcadas se mantienen durante el mes |
| Listas de seguimiento del mes (Cero compra, Foco ICE…) | Cada mes | Código de cliente + latitud/longitud + lo que traiga (ruta, día, equipo, cuota…). El nombre y el mes salen del archivo (`…0_COMPRA…`, `…ICE…`, fecha `18-12-2026`). Cargar otra vez el mismo mes la reemplaza sin perder las visitas marcadas; un mes nuevo empieza de cero |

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

Si un archivo con ruta de venta no trae todas las columnas de BASE_CH (por ejemplo el de coordenadas, sin subcanal, dirección ni cajas), la app conserva esos datos de la base guardada en vez de borrarlos.

**Tarjeta del cliente en el mapa.** Junta lo que hay de ese cliente en todas las bases: BDR, día y frecuencia de visita, días de despacho gratis, subcanal, dirección, volumen de los últimos 3 meses (total, al mes y cajas por visita estimadas = cajas 3M ÷ visitas en 13 semanas; si la base trae una columna `DROP SIZE`, se usa esa), Beer/Nabs, equipo de frío, entrega del día con su RTI (llamar o WhatsApp), Cero compra / ICE / Mora y botón para copiar los datos. Cualquier otra columna de BASE_CH que no conozca la app (por ejemplo un tipo de cooler) aparece en «Más datos de la base».

**Teléfono del cliente.** Si BASE_CH (o la base de mora, o una lista de seguimiento) trae una columna de teléfono del cliente (`TELEFONO`, `TEL_CLIENTE`, `TELEFONO 1`, `CELULAR`, `MOVIL`, `WHATSAPP`…; no las del BDR, RTI o TL), la tarjeta del cliente lo muestra con botones de Llamar y WhatsApp (WhatsApp solo para celulares: 6… o 7…). Acepta 8 dígitos con o sin 503 y hasta 3 números por cliente, celulares primero. Al cargar BASE_CH, la app dice cuántos clientes traen teléfono.
**Equipos de frío.** Se leen de cualquier Excel con código de cliente y `Denominación`/`Modelo` o `N° de Serie` (la lista Cero compra ya los trae). Una base de equipos completa (1,000+ filas) reemplaza a la anterior; una lista corta solo actualiza a sus clientes.

**Equipo frío (EQF).** La base de equipos (Cliente, División, N° de Serie, Puertas, Denominación, Capacidad en cajas, CjsReqGiro, Cajas Fisicas, Cumple, NoCumple, CeroVenta…) se sube en Cargar como cualquier archivo y reemplaza a la anterior. En el Mapa, vista «Equipo frío»: un punto por cliente con el número de equipos, en verde si cumple, naranja si no cumple la cuota del mes y rojo si es cero venta (el cliente toma el peor estado de sus equipos); filtros por estado y por Beer/Nabs; resumen por BDR y «Copiar para WhatsApp» con los que no cumplen. En esa base, «NombreNegocio» es el propietario: el nombre del negocio sale de BASE_CH.

**Sin señal.** La app se guarda en el teléfono (service worker `/sw.js`, se puede instalar desde el navegador con «Agregar a la pantalla principal»). Sin conexión muestra los datos de la última vez que hubo señal (plan, base, listas, fichas ya abiertas) y las partes del mapa que ya se vieron con señal (no se descargan zonas por adelantado: lo prohíben las reglas de uso de OpenStreetMap). Las visitas marcadas sin señal quedan en el teléfono y se envían solas al volver la señal, con la hora en que se marcaron. Cargar archivos necesita señal. Al tocar «Salir» se borran los datos guardados en ese teléfono.
**Tu ubicación.** Al abrir el mapa aparece tu punto azul sin mover el mapa (si el teléfono dio permiso). «Centrar en mí» centra, te sigue y muestra «Más cerca de ti»; «Apagar ubicación» la apaga y ya no se enciende sola hasta que vuelvas a tocar «Cerca de mí».
