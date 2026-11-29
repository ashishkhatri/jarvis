# Jarvis

A local, Jarvis-first personal assistant. You talk to him, he remembers, keeps your calendar,
reminds you, tracks the things that have a rhythm (medication, chores), briefs you in the
morning, and asks before doing anything risky. Home control is just one of his tools.

Everything runs at home: the language model on your own GPU (any OpenAI-compatible server,
e.g. LM Studio or Ollama), speech recognition (faster-whisper), his voice (Kokoro, "George"),
and his memory (one SQLite file).

## What he does

- **Conversation** by voice (wake word "Hey Jarvis", interruptible) or text
- **Memory**: key facts always in mind, searchable notes, names spelled the way you taught him
- **Calendar of record**: events, repeats, skips; import from Google (.ics/.zip)
- **Reminders and routines**, including a morning briefing with weather; holidays and
  include/exclude dates
- **Trackers**: "log it when it happens, tell me when it's due" (medication with a never-early
  rule and daily caps, filters every 90 days, plants every 3 days)
- **Approvals**: risky actions wait for your yes, by voice or from the app
- **Web app** for phone and any computer: chat, hold-to-talk, today, trackers, approvals
- **Push notifications** through your own ntfy server

## Install on Proxmox

On the Proxmox host shell:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/ashishkhatri/jarvis/main/ct/jarvis.sh)"
```

It works like the community helper scripts: default or advanced settings, then a Debian 12
LXC (4 cores, 6 GB RAM, 16 GB disk by default) with Jarvis installed as a service, and the web
app's address at the end. It's for fresh installs only; if anything fails, the unfinished
container is removed so you can just run it again.

To update to the latest version (settings and memory are kept), from the Proxmox host:

```bash
pct exec <CTID> -- /usr/local/bin/jarvis-update
```

Inside the container: settings in `/opt/jarvis/.env` (then `systemctl restart jarvis`), logs
with `journalctl -u jarvis -f`, and the CLI as `jarvis ...` (e.g. `jarvis facts`).

### Moving from a PC install

On the PC, run `windows\backup.bat` (makes `jarvis-backup.zip`, safe while running). Copy it
to the Proxmox host, then:

```bash
pct push <CTID> jarvis-backup.zip /root/jarvis-backup.zip
pct exec <CTID> -- /usr/local/bin/jarvis-restore /root/jarvis-backup.zip
```

Stop the PC's Jarvis afterwards so reminders aren't announced twice.

## Run on a Windows PC

See [PC-SETUP.md](PC-SETUP.md). The `windows/` folder has double-click launchers
(`setup`, `talk`, `check`, `backup`, `import-calendar`, `discord-check`).
PC-only extras: joining Zoom meetings, going quiet while another app uses the mic, and the
Discord mute check.

## Phone

See [PHONE-SETUP.md](PHONE-SETUP.md): publishing the web app through a reverse proxy,
Cloudflare Access, installing on Android, and ntfy push.

## Development

```bash
uv sync --extra dev --extra voice
uv run pytest
uv run jarvis chat        # text chat in the terminal
uv run jarvis voice       # PC microphone and speakers
uv run jarvis serve       # web app, reminders and push (what the server runs)
```

Layout: `jarvis/brain.py` (model loop, guards), `memory.py`, `events.py` (calendar),
`routines.py`, `trackers.py`, `scheduler.py`, `web.py` + `static/` (app), `voice/`
(wake word, speech, rooms), `ct/` and `install/` (Proxmox installer).
