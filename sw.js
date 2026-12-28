// Elective Travels: shows price-drop alerts. It caches nothing, so the site always loads fresh.
const API = new URL(location).searchParams.get('api') || '';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('push', e => e.waitUntil((async () => {
  let m = {title: 'A saved trip got cheaper', body: 'Open Elective Travels to see it.', url: './#/saved'};
  try {
    const s = await self.registration.pushManager.getSubscription();
    if (API && s) {
      const r = await fetch(API + '/push/msg', {method: 'POST', headers: {'Content-Type': 'text/plain'}, body: JSON.stringify({endpoint: s.endpoint})});
      if (r.ok) m = {...m, ...(await r.json())};
    }
  } catch (_) {}
  return self.registration.showNotification(m.title, {body: m.body, tag: m.tag || 'drop', icon: 'icon-192.png', badge: 'icon-192.png', data: {url: m.url}});
})()));
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || './', self.registration.scope).href;
  e.waitUntil((async () => {
    const all = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    for (const c of all) if (c.url.startsWith(self.registration.scope) && 'focus' in c) { await c.navigate?.(url).catch(() => {}); return c.focus(); }
    return self.clients.openWindow(url);
  })());
});
