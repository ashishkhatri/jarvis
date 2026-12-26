# Jarvis

A private, local personal assistant for your home. You talk to him by voice or text; he
remembers what you tell him, keeps your calendar, reminds you, keeps track of things that
happen on a rhythm (a pet's medication, the AC filter), keeps you to what you said you'd do,
and briefs you each morning. Anything risky waits for your OK.

Everything runs on your own hardware: Jarvis lives in a Proxmox container, the language
model runs on your own GPU (any OpenAI-compatible server, such as LM Studio), and speech
recognition, his voice and his memory all stay at home. Nothing is sent to a cloud service.

---

## What you can use Jarvis for

Talk to him the way you'd talk to a person. The examples below are things you can actually
say; he understands other ways of putting them too.

### Your day at a glance

- *"What's on today?"* · *"What does tomorrow look like?"* · *"Anything on Friday?"*
- *"Give me my briefing"* · *"Brief me"* · *"Catch me up on my day"*

Every weekday morning he gives a short **briefing**: a greeting, the weather, today's
appointments and reminders, anything that came up overnight, and any promises still open.
Change it by asking: *"Move my briefing to 8"*, *"Do the briefing on weekends too"*, or turn it
off and on from the More page.

Before each timed appointment he gives you a **heads-up** (10 minutes by default), and after
something like a vet visit or an interview he may check in later: *"How did the vet go?"*

### The morning briefing

Say **"Good morning"** and Jarvis gives you the full rundown, as long as the day needs:

1. **While you slept:** anything held overnight, doors that opened, server problems.
2. **Local news** (Houston area), **national** and **international**, as straight headlines
   from sources you choose.
3. **Weather** for home, with any National Weather Service alerts (*"Freeze warning tonight"*).
4. **Major world events:** big earthquakes, active hurricanes, global disaster alerts.
5. **Sports:** last result and next game for the Texans, Astros, Rockets, Dynamo, Dash and
   Longhorns (whoever's in season), then the day's big headlines.
6. **Your interests:** prices for stocks and coins you follow, news for games and topics you
   care about.
7. **The house and servers** right now.
8. **Your day:** calendar, reminders, medicines and trackers due, promises to check on.

Afterwards: *"Tell me more about the Pearland council story"* · *"What else happened in
Houston?"* · *"How did the Astros do?"*

**Sources** are yours to curate on the More page: any news site, feed or podcast. Jarvis
works out how to read it, and **Preview** shows what he finds. **Interests** are learned from
what you talk about (*"I've been raiding in WoW all week"*, *"I bought some Nvidia"*) and
listed there too; say *"stop telling me about crypto"* to drop one.

Everything is gathered in parallel and prefetched early in the morning, so it starts quickly.

### Calendar

He keeps your calendar himself: events, repeats, exceptions.

- *"Put the dentist on Tuesday at 2"*
- *"I have a standup every weekday at 9:30 on Zoom"*
- *"Book Mom's birthday dinner on the 14th, 7 PM at Olive Garden"*
- *"Trash goes out every other Thursday"*
- *"Skip standup on Christmas Eve"* · *"Move the dentist to 3"* · *"Cancel the 1:1 this week"*
- *"When's my next appointment?"* · *"What time is the dentist?"*

Cancelling a whole repeating series asks for your OK first. To bring over a Google calendar,
see [Importing a calendar](#importing-a-google-calendar).

### Reminders

- *"Remind me at 6 to take the chicken out"*
- *"In 20 minutes, remind me to check the laundry"*
- *"Remind me every weekday at 8 to take my vitamins"*
- *"Remind me every Sunday evening to put the bins out, except holidays"*
- *"What reminders do I have?"* · *"Cancel the laundry reminder"*

Reminders are spoken in the room and pushed to your phone, so you get them even when you're
out. If you missed one, he'll tell you: *"what did you say earlier?"* works too.

### Trackers: things that happen on a rhythm

Trackers are for anything you do repeatedly where *when you last did it* matters:
medication (for people or pets), chores and upkeep.

- Set one up: *"Track the dog's medicine: every 6 hours, never early, no more than 4 a day"*,
  *"Remind me to change the AC filter every 90 days"*, *"Water the plants every 3 days"*
- Log it: *"I gave the dog her medicine"* · *"Changed the AC filter"* · *"Watered the plants"*
- Fix a slip: *"I actually gave it at 3:15"* · *"Undo the last one"*
- Ask: *"When did the dog last get her medicine?"* · *"When's the next dose?"* ·
  *"How long since I changed the filter?"*

When something is due, he reminds you. For medication marked *never early*, he warns you if
you log a dose before it's allowed. Everything is visible and editable on the Trackers page.

### Lists

- *"Add milk and eggs to the shopping list"* · *"Add bread"* (no list named means your
  shopping list)
- *"Start a packing list with sunscreen and chargers"*
- *"What's on the shopping list?"* · *"What lists do I have?"*
- *"Check off milk"* · *"Take eggs off the shopping list"*

Lists sync with the Lists page, so the person at the store sees what you added at home.

### Food in the house (the Pantry app)

- *"Do we have eggs?"* · *"What's in the freezer?"* · *"What should we use up?"*
- *"Add two cartons of milk to the fridge"* · *"We finished the milk"* · *"The spinach went bad"*
- *"What can I make for dinner?"*

Food that's about to go off is mentioned once, when it gets close to its date, and in the
morning briefing. Anything that runs out goes on the Shopping list, whether it ran out through
Jarvis or in the Pantry app.

### Directions (Jarvis Maps)

- *"How long to get to the Texas Medical Center?"* · *"How long to Julie's office if I leave at 8 tomorrow?"*
- *"Directions to H-E-B on Broadway"*: a summary out loud, and a link on your phone that opens
  your maps app for turn-by-turn.
- *"Home is 123 Main Street"* · *"Save Julie's office as 456 Oak Avenue"*

Calendar events with an address get a heads-up when it's time to leave ("Leave in 10 minutes
for the dentist: it's 24 minutes away"), worked out from the drive time from home.

Routes and address lookups run on your own map server, from OpenStreetMap data, so where you go
never leaves the house.

### Money (the Budget app)

- *"How much did we spend on groceries this month?"* · *"What did we spend at Amazon in November?"*
- *"Any bills coming up?"* · *"Anything unusual on the cards?"*
- *"That Costco charge was gifts"* · *"I paid $20 cash at the farmers market"*

Only voices Jarvis knows can ask; anyone else is told no. Unusual charges (a first charge of
$50 or more from a new merchant, or twice a merchant's usual and $25 more) go to your phone as
a notification, never aloud.

### Memory: things you tell him in passing

You don't need to ask him to remember. After each exchange, he quietly saves what's worth
keeping and updates what's changed.

- *"The furnace filter is 16 by 25 by 1"* → later: *"What size air filter do we need?"*
- *"The spare key is in the blue tin in the garage"* → *"Where's the spare key?"*
- *"The vet said to watch her left ear"* → *"What did the vet say last time?"*
- *"I moved the passport to the safe"* (the old note about the drawer is updated, not duplicated)
- *"My sister's name is spelled Aanya, with two A's"* (he spells names the way you teach him)

He finds notes by meaning, not just matching words, so *"travel documents"* finds the note
about the passport. **Key facts** (your household, pets, where you live) are things he always
has in mind. View, edit or delete anything on the More page, or tell him *"forget what I said
about the passport"* (deleting asks for your OK).

### Promises: what you said you'd do

When you say you'll do something, he keeps track and checks in.

- *"I need to email Julie the quote tomorrow"*
- *"I'll call the plumber back"*
- *"I owe Dave $20"*
- *"I have to renew the car registration by Friday at 5"*

If you named a time, he asks once at that time: *"You said you'd pay the plumber. Done, or
still on your list?"* A day without a time comes up in that day's morning briefing, and no
day at all comes up in the next one. Saying *"I sent Julie the quote"* closes it; *"ask me
tomorrow"* moves it; *"drop it"* removes it. Ask *"What do I still need to do?"* any time.
They're on the Today page too.

### Your home (Home Assistant)

With Home Assistant connected, he sees every room, device and sensor, live.

- *"Turn off the living room lights"* (a whole room) · *"Turn on the hall lamp"* (one device)
- *"Dim the bedroom to 30%"* · *"Set the thermostat to 72"* · *"Put the heat on"*
- *"Close the blinds"* · *"Lock the front door"* · *"Movie night"* (scenes and scripts)
- *"Is the garage door open?"* · *"What's the temperature in the office?"* ·
  *"Did I leave any lights on?"* · *"Is the back door locked?"*

**Unlocking a door, or opening a garage door or gate, waits for your OK.** If he isn't sure
which device you mean, he asks rather than guessing. He never switches on the whole house
because he didn't recognise a room.

### Your servers

He keeps an eye on the Proxmox server every few minutes:
- **ZFS pool health** and **disk health checks**
- **Storage** getting full
- **Containers or VMs** that stop
- **Backups** that fail
- **Web services** you list (Immich, Vaultwarden...) that stop answering

He speaks up when something goes wrong, and again when it's fixed: *"A problem with the
servers: the tankz ZFS pool is DEGRADED."* Critical problems are announced straight away,
even at night; lesser ones wait for the morning briefing during quiet hours.

- *"How's the server?"* · *"Did last night's backup work?"* · *"Is Immich up?"* ·
  *"How much space is left on tankz?"* · *"What's running?"*

### Weather

- *"What's the weather?"* · *"Do I need a jacket?"* · *"Is it going to rain tomorrow?"*

Tell him once where you live (*"I live in Pearland, Texas"*) and he remembers.

### Everyday questions

- *"What time is it?"* · *"What's the date?"* (answered instantly)
- General questions, explanations, help thinking something through or drafting a message.

### Safety: approvals

Anything hard to undo, such as deleting a list, forgetting notes or cancelling a whole
repeating series, waits for your OK. He asks out loud (*"yes"* or *"no"*), and the request also
shows on the More page and as a phone notification. Nothing destructive happens on a guess.

---

## Ways to talk to him

- **Hands-free in a room:** open the web app on any phone, tablet or computer, tap
  **Hands-free**, and say *"Hey Jarvis"*. You can interrupt him mid-sentence, and for 20
  seconds after he answers you can follow up without the wake word.
- **The web app** (phone and computer, installable on Android): Today (calendar,
  promises), Chat, Lists, Trackers and More (reminders, notes, key facts, approvals).
  Everything Jarvis manages can also be added, edited or deleted by hand.
- **Typed chat or hold-to-talk** in the app, from anywhere.
- **Push notifications** to your phone through your own ntfy server, optionally with his
  voice as an audio clip.
- **Room units**: ESPHome voice satellites such as a reSpeaker XVF3800 with a XIAO ESP32S3.
  The unit listens for "Hey Jarvis" itself; Jarvis connects to it directly over ESPHome's API
  (Home Assistant isn't involved), and streams his answer back sentence by sentence.
  Reminders and announcements play on every unit. Set `SATELLITES=office@192.168.1.50` and
  `SATELLITE_KEY=` (the unit's API encryption key) in `.env`. Don't add the unit to Home
  Assistant as well: only one system can run its voice. Setting one up, step by step:
  [ROOM-UNIT-SETUP.md](ROOM-UNIT-SETUP.md).
- **The Android app** (`android/`, Android 14+): the web app full screen, plus reminders
  that he speaks out loud the moment they arrive (unless the phone is on silent or Do Not
  Disturb), a home-screen widget (what's next, and a mic button), and a Quick Settings tile
  to talk to him. It connects to your ntfy server itself, so the ntfy app isn't needed.
  GitHub builds it on every change: install `jarvis.apk` from the latest
  *Jarvis for Android* release, then sign in with your Jarvis address and password.

### The conversation log

The **Chat** page is a complete record of everything you've said to Jarvis and everything he
said back, from every device, typed or spoken, with the time of each message.

- **Search** every conversation: *"plumber"*, *"filter"*, a name.
- **Jump to a date** with the calendar button, and filter to **Typed** or **Spoken**.
- **See what he did:** under each reply, tags show the actions behind it (*Logged the dog's
  medicine*, *Added to shopping list*, *Saved a note*). Tap a tag for the exact details.
  This is the place to check whenever you wonder "why does he think that?"

---

## Install on Proxmox

On the Proxmox host shell:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/ashishkhatri/jarvis/main/ct/jarvis.sh)"
```

It works like the community helper scripts: default or advanced settings, then a Debian 12
LXC (4 cores, 6 GB RAM, 16 GB disk by default) with Jarvis running as a service, and the web
app's address at the end. It's for fresh installs only; if anything fails, the unfinished
container is removed so you can simply run it again.

You'll also need:
- **A language model server** on a machine with a GPU, such as LM Studio with its server
  enabled, reachable from the container. Set its address and model in `.env`.
- **An embedding model** loaded alongside it (optional, for finding notes by meaning). LM
  Studio includes `text-embedding-nomic-embed-text-v1.5`; set `EMBED_MODEL` to it.
- For the phone, see [PHONE-SETUP.md](PHONE-SETUP.md): publishing the web app through a
  reverse proxy, installing it on Android, and ntfy push.

Settings live in `/opt/jarvis/.env` inside the container. After changing them, run
`systemctl restart jarvis`.

### Updating

From the Proxmox host:

```bash
pct exec <CTID> -- /usr/local/bin/jarvis-update
```

It shows the version you're moving to and a list of what's new, or "Already up to date".
Settings and memory are kept. Open copies of the web app reload themselves, and the
version is shown at the bottom of the More page.

### Backups

```bash
pct exec <CTID> -- /usr/local/bin/jarvis backup          # saves a zip of his memory (safe while running)
pct exec <CTID> -- /usr/local/bin/jarvis-restore <file>  # restores one
```

### Home Assistant

In Home Assistant: your profile → **Security** → **Long-lived access tokens** → **Create
token**. Then in `.env`:

```
HA_URL=http://<home-assistant-ip>:8123
HA_TOKEN=<the token>
```

Rooms come from Home Assistant's areas, so assign devices to areas there; names come from
each device's friendly name.

**Doorbell.** Jarvis says who's at the door when it rings (and, if you like, when someone walks
up), and your phone gets the picture. Any doorbell works: he watches Home Assistant entities and
looks at any camera Home Assistant has (or any camera snapshot URL). Find the entity IDs in Home
Assistant under Settings → Devices & services → Entities, then:

```
DOORBELL_CAMERA=camera.front_door
DOORBELL_RING=binary_sensor.front_door_button
DOORBELL_MOTION=binary_sensor.front_door_person
```

The ring entity can be a binary sensor, an event entity, or anything whose state changes on a
press. Motion is only mentioned when the model sees a person. Describing the picture needs a
model that can see images; if yours can't, set `DOORBELL_VISION_MODEL` to one loaded in LM Studio.
You can also ask "who's at the door?" any time.

### Pantry and Budget

Both apps run on your own server ([Pantry](https://github.com/ashishkhatri/pantry),
[Budget](https://github.com/ashishkhatri/budget)). Make a key in each: Pantry → Settings →
**API keys**; Budget → Settings → **Sign-in & API keys**. Then in `.env`:

```
PANTRY_URL=http://<pantry-ip>:8790
PANTRY_KEY=pk_...
BUDGET_URL=http://<budget-ip>:8765
BUDGET_KEY=bk_...
```

### Jarvis Maps

Directions need a map server of their own, made by one command in the Proxmox host's shell:

```
bash -c "$(curl -fsSL https://raw.githubusercontent.com/ashishkhatri/jarvis/main/ct/maps.sh)"
```

It asks which area to keep (Texas by default, from [Geofabrik](https://download.geofabrik.de)),
builds the road network for [Valhalla](https://github.com/valhalla/valhalla) and the address
database for [Nominatim](https://nominatim.org), and prints two lines for `.env`:

```
MAPS_ROUTING_URL=http://<maps-ip>:8002
MAPS_ADDRESS_URL=http://<maps-ip>:8088
```

It takes 1–3 hours for a state, mostly the address import, and wants about 8 GB of memory and
64 GB of disk. `maps-update` in that container gets newer map data later.

**Live traffic.** Drive times use normal road speeds until the map server has a free
[TomTom](https://developer.tomtom.com) key. Put it in the maps container's
`/etc/maps/traffic.env` as `TOMTOM_KEY=...` and run `systemctl restart maps-traffic` there. Every
15 minutes from 6 AM to 10 PM it downloads TomTom's area-wide traffic speeds for 30 km around
home (Jarvis tells it where home is) and writes them into Valhalla's live-traffic file; TomTom
never sees your trips. It stays under TomTom's free daily tiles, and `curl <maps-ip>:8003/status`
shows when it last refreshed. Settings (radius, hours, daily cap) are listed at the top of
`install/maps-traffic.py`.

### Web search

Jarvis can always search Google News and Wikipedia. For full web search (patch notes, how-tos,
opening hours), point him at your own [SearXNG](https://docs.searxng.org/), which asks Google,
Bing, DuckDuckGo and others for you. In SearXNG's `settings.yml`, allow JSON results:

```yaml
search:
  formats:
    - html
    - json
```

Then in `.env`:

```
SEARXNG_URL=http://<searxng-ip>:8080
```

### Server monitoring

Create a **read-only** Proxmox API token, on the Proxmox host:

```bash
pveum user add jarvis@pve --comment "Jarvis monitoring"
pveum aclmod / -user jarvis@pve -role PVEAuditor
pveum user token add jarvis@pve monitor --privsep 0
```

The last command prints the secret once. Then in `.env`:

```
PVE_URL=https://<proxmox-ip>:8006
PVE_TOKEN=jarvis@pve!monitor=<the secret>
WATCH_URLS=Immich=http://<ip>:2283, Vaultwarden=https://<ip>
```

PVEAuditor can only read: Jarvis can see the server's health but can't change anything.

### Importing a Google calendar

Export from Google Calendar (Settings → Import & export → Export), copy the zip to the
Proxmox host, then:

```bash
pct push <CTID> calendar.zip /root/calendar.zip
pct exec <CTID> -- /usr/local/bin/jarvis import-calendar /root/calendar.zip
```

---

## Troubleshooting

Everything is checked from the Proxmox host. Replace `<CTID>` with the container's ID.

| To see... | Run |
|---|---|
| What he heard, said and did, live | `pct exec <CTID> -- journalctl -u jarvis -f` |
| Just the conversation | `pct exec <CTID> -- journalctl -u jarvis -n 200 --no-pager \| grep -E "heard:\|reply in\|Memory\|Answered without"` |
| Whether the model link, thinking switch, tools and embeddings work | `pct exec <CTID> -- /usr/local/bin/jarvis check` |
| Where the time goes on a request | `pct exec <CTID> -- /usr/local/bin/jarvis bench --voice` |
| Anything waiting for approval | `pct exec <CTID> -- /usr/local/bin/jarvis approvals` |
| What he sent the model and what came back (last 5 calls; `--last 20`, `--full`) | `pct exec <CTID> -- /usr/local/bin/jarvis trace` |
| How his recent replies are spoken: what he wrote, and the exact words and pauses | `pct exec <CTID> -- /usr/local/bin/jarvis speak-check` |
| What one message sends to the model, part by part | `pct exec <CTID> -- /usr/local/bin/jarvis prompt-size --sort` |
| Behavior checks: real questions against the real model, in a sandbox copy (`--all` adds the briefing) | `pct exec <CTID> -- /usr/local/bin/jarvis eval` |
| Server checks and Home Assistant calls | `pct exec <CTID> -- journalctl -u jarvis -n 200 --no-pager \| grep -iE "monitor\|home assistant"` |

Each request logs its timing: speech-to-text, every model call (prompt size, thinking on or
off), every tool, and how long until his voice started. Common causes of slowness:
- **The model server is struggling**, for example a game using the GPU or the model not fully
  on the GPU. `jarvis bench` shows the model writing well under 40 tokens a second.
- **Another app keeps unloading the model** in LM Studio. Turn off "Only Keep Last JIT Loaded
  Model", or load the model yourself.

If he says something that seems wrong, open the **Chat** page, find the conversation, and
tap the tags under his reply to see exactly what he did.

---

## Development

```bash
uv sync --extra dev --extra voice
uv run pytest
uv run jarvis chat        # text chat in the terminal
uv run jarvis serve       # web app, reminders and push (what the server runs)
```

Layout: `jarvis/brain.py` (model loop, context, guards), `intents.py` (exact commands
answered without the model), `notebook.py` (notes saved after each exchange, search by
meaning), `promises.py`, `memory.py`, `events.py` (calendar), `routines.py`, `trackers.py`,
`lists.py`, `monitor.py` (server checks), `homeassistant.py`, `scheduler.py`, `web.py` + `static/` (the app), `voice/` (wake word, speech,
rooms), `ct/` and `install/` (Proxmox installer and updater).
