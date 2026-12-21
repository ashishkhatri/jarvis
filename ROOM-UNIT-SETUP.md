# Setting up a room unit

A room unit is a reSpeaker XVF3800 (with XIAO ESP32S3) plus a speaker. It listens for its
wake word itself; Jarvis connects to it over the network, hears what you say after the wake
word, and streams his answer back to its speaker. Home Assistant isn't involved.

Each unit takes about 20 minutes. You need a Windows PC with Chrome or Edge and a USB-C data
cable.

The board has **two USB-C ports**, and the steps use both:

- **The XIAO port** (on the small ESP32 board): power, and installing the unit's firmware.
- **The audio chip port** (next to the 3.5 mm jack): only for step 2.

## Once, on your PC

Make a folder (for example `C:\Users\you\Jarvis`) and put three things in it:

1. **The flashing script:** [`tools/room-unit/flash-audio-chip.bat`](tools/room-unit/flash-audio-chip.bat)
   from this repo.
2. **dfu-util for Windows:** `dfu-util-0.11-binaries.tar.xz` from
   [dfu-util.sourceforge.net](https://dfu-util.sourceforge.net/). Extract it completely: with
   7-Zip, extract the `.tar.xz`, then the `.tar` inside it, so there's a `...\win64\dfu-util.exe`.
3. **Seeed's audio chip firmware:**
   [github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY](https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY)
   → **Code** → **Download ZIP**, then extract it. (Download the whole ZIP: single files saved
   from GitHub can come out corrupted.)

You'll also need **Zadig** ([zadig.akeo.ie](https://zadig.akeo.ie/)) the first time, for a USB
driver. That's covered in step 2.

## For each unit

### 1. Connect the speaker

Plug the speaker into the JST speaker connector (not the 3.5 mm jack). A 4 Ω, 5 W speaker works.

### 2. Put the right firmware on the audio chip

The audio chip has to run Seeed's **I2S master, 48 kHz** firmware. With anything else, the
speaker and mics get no clock: the unit never hears its wake word, and its log fills with
`Partial DMA write (0 of 3840 bytes)`. Units can ship with the USB firmware, or with the I2S
*slave* firmware (both report a 1.0.x or 2.x version, so you can't tell which from the version).
Flash it to be sure.

1. Double-click `flash-audio-chip.bat`. It finds dfu-util and the right `.bin` itself.
2. Do what it says to put the chip in **recovery mode**: unplug everything, **hold Mute**, plug
   the PC into the **port next to the 3.5 mm jack** while still holding it, and let go when the
   **red LED blinks**. Then press a key.
3. **First time on this PC only:** it will say the chip isn't showing up
   (`LIBUSB_ERROR_NOT_SUPPORTED`). Install the driver with Zadig:
   - Right-click Zadig → **Run as administrator**.
   - **Options → List All Devices**, then pick **reSpeaker 3800** / **reSpeaker XVF3800 4-Mic Array**.
     Check the USB ID shows **2886 001A**.
   - With **WinUSB** selected, click **Install Driver** (or **Replace Driver**), and wait.
   - If it fails, try again (still as administrator, plugged straight into the PC); if it still
     fails, choose **libusbK** instead.
   - Unplug, put it in recovery mode again, and run the script again.
4. When it says **Done**, unplug it.

If the script says it can't find the chip although the driver is installed, the chip has
probably left recovery mode. Put it back in recovery mode and run the script again straight
away. The chip can't be bricked this way: recovery mode is always there.

### 3. Install the unit's firmware

1. Plug the PC into the **XIAO port**.
2. In Chrome or Edge open
   [formatbce.github.io/Respeaker-ESPHome-integration/xvf3800/](https://formatbce.github.io/Respeaker-ESPHome-integration/xvf3800/)
   → **Connect** → pick the port (something like "USB JTAG/serial") → **Install**.
3. **Wi-Fi:** wait about 2 minutes, then refresh the page, click **Connect** again and choose
   **Connect to Wi-Fi**. If that isn't offered, open [improv-wifi.com](https://www.improv-wifi.com/)
   in Chrome (on the PC or a phone), use the **Bluetooth** option, pick the reSpeaker, and press
   its **Mute** button when asked to authorize.
4. Leave it powered for a few minutes. On first boot it updates the audio chip to the version
   it wants (the ring shows blue while it does). **Don't unplug it then.** Afterwards the ring
   goes dark: that's normal, it's listening.

### 4. Give it a fixed address, and keep it out of Home Assistant

1. In your router, find the unit (named like `respeaker-xvf3800-xxxxxx`) and reserve its IP.
2. Home Assistant will show **"New device discovered"** for it. Click **Ignore**: only one
   system can run its voice, and that's Jarvis.

### 5. Tell Jarvis about it

On the Proxmox host:

```
pct exec <CTID> -- nano /opt/jarvis/.env
```

Add the unit to `SATELLITES`, as `room@address`, comma-separated:

```
SATELLITES=office@192.168.1.43, bedroom@192.168.1.44
SATELLITE_KEY=
```

The room name is what Jarvis calls it (its conversation is that room's own). `SATELLITE_KEY`
stays empty: firmware from the web installer has no encryption key. Then:

```
pct exec <CTID> -- systemctl restart jarvis
```

Jarvis sets up everything else himself when he connects: he picks the wake word set in
`SATELLITE_WAKE_WORD` (default Hey Jarvis), sets the speaker volume, and sends his answers in the
format the unit plays (FLAC).

**Which wake word.** The unit's built-in "Hey Jarvis" model misses higher-pitched voices
entirely, at any sensitivity (tested Dec 2026; others report it missing most tries).
"Okay Nabu" is its best-trained wake word and hears everyone. To use it, put
`SATELLITE_WAKE_WORD=nabu` in `.env` and restart Jarvis; it applies to every unit.

### 6. Check it

```
pct exec <CTID> -- journalctl -u jarvis --since "-2min" --no-pager | grep -iE "\[bedroom\]" | grep -v "Partial DMA"
```

You should see:

- `room unit connected: respeaker-xvf3800-… at 192.168.1.44`
- `wake word set to 'Okay Nabu'` (or whichever you chose)
- `the unit's speaker takes: flac …; sending flac`
- `speaker volume set to 90%`

Then say **"Okay Nabu, what time is it?"** (or your wake word)

## Using it

- **Wake word:** the one in `SATELLITE_WAKE_WORD`. Saying it while he's talking stops him and
  he listens for what you say next.
- **Stopping him:** say the wake word. It cuts him off at once, every time; then say nothing
  (or "stop") and he's done. The unit's own built-in "stop" word, the only thing listening while
  he talks, misses most of the time, so don't rely on it. The ring lights up when it hears it, while you talk and while he
  answers. Dark means it's idle and listening.
- **Ending a conversation:** "never mind", "stop", "that's all", "stop listening" or "goodbye",
  on their own, end it without an answer. That's useful after he asks you a question, since he
  keeps listening for your reply.
- **Who's talking:** say "learn my voice, I'm <name>" (with how to address you, if you're not
  the owner), then three sentences when he asks. After that he knows you on every unit and the
  phone: your own calendar, your own memory and conversation. A voice he doesn't know can't do
  anything that needs approval. `VOICE_MATCH` tunes how alike a voice must be.
- **Mic off:** the **Mute** button. The mics are cut in hardware until you press it again.

## Settings (in `.env`)

| Setting | What it does |
|---|---|
| `SATELLITES` | The units, `room@address`, comma-separated |
| `SATELLITE_KEY` | Their API encryption key; empty for web-installer firmware |
| `SATELLITE_VOLUME` | Speaker volume he sets on each unit when he connects, 0–100 (default 90; `-1` leaves it alone). He sets it again on every reconnect |
| `SATELLITE_AUDIO_BASE` | Where units fetch his voice; leave empty (this server's own address) |
| `SATELLITE_GLOW` | A dim blue glow while the unit hears talking, for firmware that reports speech (this firmware doesn't, so it does nothing) |

## When something's wrong

Jarvis passes the unit's own log into his, as `[room] unit: …`. Look for these:

| You see | What it means | Fix |
|---|---|---|
| Nothing from the unit at all | Jarvis can't reach it | Check the address in `SATELLITES`, and that the unit is on Wi-Fi |
| `Partial DMA write (0 of 3840 bytes)` over and over, and `respeaker_xvf3800 is marked FAILED` | The audio chip has the wrong firmware | Step 2 |
| `this firmware has no '…' wake word` | Different firmware, or a name it doesn't have | The line `wake words on the unit:` lists what it has; set `SATELLITE_WAKE_WORD` to one of them |
| No `[room] wake word` line when you say it | The unit isn't hearing it | Check it isn't muted (ring red), then the line above |
| `Could not determine audio file type from URL or Content-Type` | His answer is in a format the unit won't play | Should not happen (he reads what it takes); send the `speaker takes` line |
| He answers but it's quiet | Volume | Raise `SATELLITE_VOLUME` (up to 100) |
