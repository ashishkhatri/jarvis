// Hands-free mode: turns the microphone into 16 kHz, 16-bit frames of 1280 samples (80 ms),
// the format Jarvis's wake word and speech recognition use.
class JarvisMic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 16000; // input samples per output sample
    this.pos = 0; this.sum = 0; this.count = 0;
    this.out = new Int16Array(1280); this.n = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.sum += ch[i]; this.count++; this.pos += 1;
      if (this.pos >= this.step) {
        this.pos -= this.step;
        const v = Math.max(-1, Math.min(1, this.sum / this.count));
        this.sum = 0; this.count = 0;
        this.out[this.n++] = v * 32767;
        if (this.n === this.out.length) {
          this.port.postMessage(this.out.buffer, [this.out.buffer]);
          this.out = new Int16Array(1280); this.n = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor("jarvis-mic", JarvisMic);
