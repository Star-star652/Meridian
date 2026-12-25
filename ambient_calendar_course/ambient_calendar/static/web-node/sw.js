/* Cache the interface only. Credentials, API responses and user data stay out. */
const CACHE='meridian-web-shell-v37';
const SHELL=['/web-node/','/static/web-node/style.css?v=22','/static/web-node/core.js?v=32',
  '/static/web-node/share-finder.js?v=22','/static/web-node/app.js?v=36','/static/web-node/companion.js?v=37','/static/web-node/pwa.js','/static/web-node/character.js','/static/web-node/vision.js?v=36',
  '/static/web-node/brand.png','/static/web-node/manifest.webmanifest',
  '/static/web-node/vendor/pico.js','/static/web-node/vendor/facefinder',
  '/static/browser-audio.js?v=25','/static/audio-capture-worklet.js'];
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(SHELL))));
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith('meridian-web-shell-')&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',event=>{
  const url=new URL(event.request.url);
  if(event.request.method!=='GET'||url.origin!==self.location.origin||url.pathname.startsWith('/api/'))return;
  const demo=url.pathname==='/web-node/'&&url.searchParams.get('demo')==='1';
  const key=demo?url.pathname:url.pathname+url.search;
  if(!SHELL.includes(key))return;
  event.respondWith(fetch(event.request,{cache:'no-cache'}).then(async response=>{
    if(response.ok&&!demo){const copy=response.clone();await caches.open(CACHE).then(cache=>cache.put(key,copy));}
    return response;
  }).catch(()=>caches.match(key)));
});
