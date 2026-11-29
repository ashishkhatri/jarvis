# Jarvis on your phone

Two pieces:

- **The Jarvis app**: a web app Jarvis serves himself (chat, hold-to-talk, today's agenda,
  one-tap trackers, approvals). On Android, Chrome installs it to your home screen.
- **Push notifications**: reminders, event heads-ups, the briefing and approval requests,
  through your own ntfy server and the ntfy Android app.

Both go through your existing Nginx Proxy Manager and Cloudflare.

## 1. Publish the app through Nginx Proxy Manager

The Proxmox installer already set a web app password (in `/opt/jarvis/.env` inside the
container) and Jarvis listens on port 8000.

1. Cloudflare DNS: add `jarvis` (A or CNAME, like your other sites), proxied (orange cloud).
2. Nginx Proxy Manager → Proxy Hosts → Add:
   - Domain: `jarvis.<your-domain>`
   - Forward to: `http`, `<Jarvis container IP>`, port `8000`
   - SSL tab: your usual certificate, Force SSL on.
3. In the container's `/opt/jarvis/.env`, set `WEB_PUBLIC_URL=https://jarvis.<your-domain>`
   (so notification taps open the app), then `systemctl restart jarvis`.

## 2. Put Cloudflare Access in front (strongly recommended)

Jarvis can act for you (calendar, approvals, later locks), so add a second lock before his own
password:

Cloudflare dashboard → Zero Trust → Access → Applications → Add → Self-hosted:
- Domain: `jarvis.<your-domain>`
- Policy: Allow, Include → Emails → your email (and Julie's if she'll use it)
- Session duration: 1 month (so the phone doesn't ask often)

Opening the app then asks for a one-time code sent to your email, once a month.

## 3. Install on Android

Open `https://jarvis.<your-domain>` in Chrome → sign in → menu (⋮) → **Add to Home screen /
Install app**. It opens full screen like a normal app. Hold the mic button to talk; the first
time, allow the microphone.

## 4. Push notifications with ntfy

1. On the Proxmox host, install ntfy with the community script (`ntfy` on community-scripts.org).
2. In the ntfy container, edit `/etc/ntfy/server.yml`:
   ```yaml
   base-url: "https://ntfy.<your-domain>"
   behind-proxy: true
   auth-file: "/var/lib/ntfy/user.db"
   auth-default-access: "deny-all"
   attachment-cache-dir: "/var/cache/ntfy/attachments"
   ```
   The last line lets Jarvis attach a recording of George saying each reminder; tap it in the
   ntfy notification to listen. Create the folder first:
   `mkdir -p /var/cache/ntfy/attachments && chown ntfy:ntfy /var/cache/ntfy/attachments`.
   (Without it, notifications still arrive as text. To turn voice clips off: `NTFY_VOICE=false`.)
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
5. In the Jarvis container's `/opt/jarvis/.env`:
   ```
   NTFY_URL=https://ntfy.<your-domain>
   NTFY_TOPIC=jarvis
   NTFY_TOKEN=tk_...
   ```
6. Phone: install **ntfy** from the Play Store → Settings → Default server
   `https://ntfy.<your-domain>`, add your user under Manage users → subscribe to the topic `jarvis`.
   Allow its "instant delivery" background service when asked, so notifications arrive straight away.

Then `systemctl restart jarvis` in the container. Reminders now reach your phone; tapping one
opens the Jarvis app, and approval requests open the Approvals page.

## Hands-free mode

The 🎧 **Hands-free** button at the top of the app turns that tab into a room: it listens for
"Hey Jarvis", answers out loud, and speaks reminders and heads-ups as they happen. You can cut
him off mid-sentence with "Hey Jarvis". It needs the https address (browsers only allow the
microphone on secure sites) and works in any browser: leave a tab open on a desk computer or a
tablet in the kitchen. The browser cancels Jarvis's own voice, so speakers are fine, not just
headphones. It remembers the setting per device; after a reload, tap once to let audio start.

