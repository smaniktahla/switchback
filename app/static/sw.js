// RideTribe service worker: exists only to receive Web Push "time to go!" departure reminders and show them
// as a system notification, and to route a tap on one back into the app. No caching, no offline mode -- this
// is deliberately the smallest service worker that can receive a push, not a PWA offline strategy.
// Author: Claude (Claude Code on AI1)

self.addEventListener("push", event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { /* ignore a malformed payload */ }
  event.waitUntil(
    self.registration.showNotification(data.title || "RideTribe", {
      body: data.body || "",
      icon: "/static/ridetribe-icons/app-192.png",
      badge: "/static/ridetribe-icons/notification-badge.png",
      data: {url: data.url || "/static/ridetribe.html"},
    })
  );
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/static/ridetribe.html";
  event.waitUntil(
    self.clients.matchAll({type: "window", includeUncontrolled: true}).then(clients => {
      for (const c of clients) if (c.url.includes("/static/ridetribe.html") && "focus" in c) return c.focus();
      return self.clients.openWindow(url);
    })
  );
});
