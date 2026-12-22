// The installed app's service worker (ADR 0035): notifications, and a readable page when the PC cannot be reached.
// It caches nothing, so an update of Surplus is live at once.
const OFFLINE = `<!doctype html><meta name="viewport" content="width=device-width"><meta name="color-scheme" content="dark light">
<title>Surplus</title><body style="font-family:system-ui;padding:2rem"><h1>Surplus cannot be reached</h1>
<p>Check that your PC is on and awake, and that Tailscale is connected on this phone.</p>
<button onclick="location.reload()" style="font-size:1rem;padding:.6rem 1rem">Try again</button>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return;
  e.respondWith(
    fetch(e.request).catch(() => new Response(OFFLINE, { status: 503, headers: { "content-type": "text/html; charset=utf-8" } })),
  );
});

self.addEventListener("push", (e) => {
  let d = {};
  try {
    d = e.data.json();
  } catch {
    // A push always has to show something.
  }
  e.waitUntil(
    self.registration.showNotification(d.title || "Surplus", {
      body: d.body || "",
      icon: "/icon-192.png",
      data: { url: d.url || "/" },
    }),
  );
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "/", self.location.origin).href;
  e.waitUntil(
    (async () => {
      const [open] = await self.clients.matchAll({ type: "window" });
      if (!open) return self.clients.openWindow(url);
      try {
        await open.focus();
        await open.navigate(url);
      } catch {
        await self.clients.openWindow(url);
      }
    })(),
  );
});
