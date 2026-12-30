// Shows web push messages; keeps no cache.
self.addEventListener("push", (event) => {
  const message = event.data ? event.data.json() : {};
  event.waitUntil(self.registration.showNotification(message.title || "Wanger", { body: message.body || "", icon: "/icon.svg", data: { link: message.link } }));
});
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const link = event.notification.data && event.notification.data.link;
  event.waitUntil(self.clients.openWindow(/^https?:\/\//.test(link || "") ? link : "/notifications"));
});
