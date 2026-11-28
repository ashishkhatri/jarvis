# Jarvis on your phone

Two pieces:

- **The Jarvis app**: a web app Jarvis serves himself (chat, hold-to-talk, today's agenda,
  one-tap trackers, approvals). On Android, Chrome installs it to your home screen.
- **Push notifications**: reminders, event heads-ups, the briefing and approval requests,
  through your own ntfy server and the ntfy Android app.

Both go through your existing Nginx Proxy Manager and Cloudflare.

## 1. Turn on the app

In `jarvis\.env`:

```
WEB_PASSWORD=<a long password>
WEB_PUBLIC_URL=https://jarvis.<your-domain>
```

Restart `talk.bat`. The log says `Phone app on http://0.0.0.0:8000`. The first time, Windows
Firewall asks about Python: allow it on **Private networks**, so Nginx Proxy Manager on the
server can reach the PC.

Check from another device on your Wi-Fi: `http://<PC's IP>:8000` should show the Jarvis sign-in.
(PC's IP: run `ipconfig` and use the IPv4 address.)

## 2. Publish it through Nginx Proxy Manager

1. Cloudflare DNS: add `jarvis` (A or CNAME, like your other sites), proxied (orange cloud).
2. Nginx Proxy Manager → Proxy Hosts → Add:
   - Domain: `jarvis.<your-domain>`
   - Forward to: `http`, `<PC's IP>`, port `8000`
   - SSL tab: your usual certificate, Force SSL on.

When Jarvis moves to the server, only the "Forward to" address changes.

## 3. Put Cloudflare Access in front (strongly recommended)

Jarvis can act for you (calendar, approvals, later locks), so add a second lock before his own
password:

Cloudflare dashboard → Zero Trust → Access → Applications → Add → Self-hosted:
- Domain: `jarvis.<your-domain>`
- Policy: Allow, Include → Emails → your email (and Julie's if she'll use it)
- Session duration: 1 month (so the phone doesn't ask often)

Opening the app then asks for a one-time code sent to your email, once a month.

## 4. Install on Android

Open `https://jarvis.<your-domain>` in Chrome → sign in → menu (⋮) → **Add to Home screen /
Install app**. It opens full screen like a normal app. Hold the mic button to talk; the first
time, allow the microphone.

## 5. Push notifications with ntfy

1. On the Proxmox host, install ntfy with the community script (`ntfy` on community-scripts.org).
2. In the ntfy container, edit `/etc/ntfy/server.yml`:
   ```yaml
   base-url: "https://ntfy.<your-domain>"
   behind-proxy: true
   auth-file: "/var/lib/ntfy/user.db"
   auth-default-access: "deny-all"
   ```
   then `systemctl restart ntfy`.
3. Create your login and a token for Jarvis:
   ```
   ntfy user add --role=admin ashish
   ntfy token add ashish
   ```
   Copy the token (starts with `tk_`).
4. Cloudflare DNS `ntfy` (proxied), and an Nginx Proxy Manager proxy host `ntfy.<your-domain>` →
   the ntfy container's IP, port 80, with **Websockets Support** switched on.
   Don't put Cloudflare Access in front of ntfy: the Android app can't get past it.
   ntfy's own login protects it.
5. In `jarvis\.env`:
   ```
   NTFY_URL=https://ntfy.<your-domain>
   NTFY_TOPIC=jarvis
   NTFY_TOKEN=tk_...
   ```
6. Phone: install **ntfy** from the Play Store → Settings → Default server
   `https://ntfy.<your-domain>`, add your user under Manage users → subscribe to the topic `jarvis`.
   Allow its "instant delivery" background service when asked, so notifications arrive straight away.

Restart `talk.bat`. Reminders are now spoken in the room *and* pushed to your phone; tapping one
opens the Jarvis app, and approval requests open the Approvals page.
