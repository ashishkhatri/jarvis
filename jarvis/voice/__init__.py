"""Voice: audio endpoints (PC mic/speakers now, room boards later) and the room session.

Every room is an AudioEndpoint. The RoomSession listens to one endpoint for the wake word,
records what you say, transcribes it, asks the Brain, and speaks the reply back to that
same endpoint. Adding the Wi-Fi mic boards means writing one more AudioEndpoint; nothing
else changes.
"""

SAMPLE_RATE = 16_000          # Hz, mono, 16-bit: what wake word and Whisper expect
FRAME_SAMPLES = 1_280         # 80 ms per frame (what openWakeWord wants)
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE
