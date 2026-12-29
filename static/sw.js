/* Seguimiento de clientes: funciona sin señal con lo último que se vio con señal */
const V='__VERSION__',APP='app-'+V,DATOS='datos-v1',TESELAS='teselas-v1',FUENTES='fuentes-v1',MAX_TESELAS=3000;
const BASE=['/','/static/leaflet/leaflet.js','/static/leaflet/leaflet.css','/manifest.webmanifest','/static/icono-192.png'];

self.addEventListener('install',e=>{e.waitUntil(caches.open(APP).then(c=>Promise.all(BASE.map(u=>
  fetch(u,{credentials:'same-origin'}).then(r=>{if(r.ok&&!r.redirected)return guardar(APP,u,r)}).catch(()=>{})))).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k.startsWith('app-')&&k!==APP).map(k=>caches.delete(k))))
  .then(()=>self.clients.claim()))});

/* se guarda una copia limpia (sin Content-Encoding) con la hora en que se guardó */
async function guardar(cache,clave,r){const b=await r.blob();
  const h=new Headers({'Content-Type':r.headers.get('Content-Type')||'application/octet-stream','X-Guardado':String(Date.now())});
  await (await caches.open(cache)).put(clave,new Response(b,{status:200,headers:h}))}

/* con señal: lo más nuevo (y se guarda); sin señal o si tarda demasiado: lo guardado */
function redPrimero(e,clave,cache,ms){
  const red=fetch(e.request).then(async r=>{if(r.ok&&!r.redirected&&r.type!=='opaqueredirect')await guardar(cache,clave,r.clone());return r});
  e.waitUntil(red.catch(()=>{}));
  return new Promise(ok=>{let listo=false;
    const guardado=()=>caches.match(clave,{cacheName:cache});
    const t=setTimeout(async()=>{const c=await guardado();if(c&&!listo){listo=true;ok(c)}},ms);
    red.then(r=>{if(!listo){listo=true;clearTimeout(t);ok(r)}}).catch(async()=>{clearTimeout(t);if(listo)return;const c=await guardado();listo=true;
      ok(c||(e.request.mode==='navigate'?sinSenal():new Response(JSON.stringify({error:'Sin conexión'}),{status:503,headers:{'Content-Type':'application/json','X-Sin-Senal':'1'}})))})})}
const sinSenal=()=>new Response('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Sin conexión</title><body style="font:16px system-ui;background:#141311;color:#e9e3d6;padding:32px"><h1 style="font-size:22px">Sin conexión</h1><p>Abre la app una vez con señal para que quede guardada en este teléfono.</p></body>',{headers:{'Content-Type':'text/html; charset=utf-8'}});

async function cacheo(e,cache,max){const c=await caches.open(cache),h=await c.match(e.request);if(h)return h;
  try{const r=await fetch(e.request);if(r.ok||r.type==='opaque'){await c.put(e.request,r.clone());if(max)recortar(c,max)}return r}catch(x){return new Response('',{status:504})}}
let puestas=0;async function recortar(c,max){if(++puestas%100)return;const ks=await c.keys();for(const k of ks.slice(0,Math.max(0,ks.length-max)))await c.delete(k)}

self.addEventListener('fetch',e=>{const q=e.request;if(q.method!=='GET')return;const u=new URL(q.url);
  if(u.hostname==='tile.openstreetmap.org')return e.respondWith(cacheo(e,TESELAS,MAX_TESELAS));   // solo las zonas que ya se vieron
  if(u.hostname==='fonts.googleapis.com'||u.hostname==='fonts.gstatic.com')return e.respondWith(cacheo(e,FUENTES));
  if(u.origin!==location.origin)return;
  if(q.mode==='navigate'&&u.pathname==='/')return e.respondWith(redPrimero(e,'/',APP,6000));
  if(u.pathname.startsWith('/static/')||u.pathname==='/manifest.webmanifest')return e.respondWith(cacheo(e,APP));
  if(/^\/api\/(datos|mapa|cliente\/)/.test(u.pathname))return e.respondWith(redPrimero(e,u.pathname+u.search,DATOS,9000));
});
