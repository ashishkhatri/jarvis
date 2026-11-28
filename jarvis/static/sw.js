// Minimal service worker so Android offers "Install app". Always uses the network:
// Jarvis's data is live, so nothing is cached.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
