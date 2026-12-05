/* Sahayak mic worklet.
 * Runs on the audio thread. Collects microphone samples and posts one frame
 * every 20 ms, resampled to 16 kHz, as Int16 samples plus the frame loudness.
 * Safari on iOS runs the AudioContext at 44.1 kHz or 48 kHz, so resampling
 * here keeps the rest of the app simple.
 */
class SahayakPcmProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    // "sampleRate" is the standard name; older Chrome called it globalSampleRate
    this.inRate = (typeof sampleRate === "number") ? sampleRate : globalSampleRate;
    this.frameIn = Math.round(this.inRate * 0.02);  // samples per 20 ms
    this.step = this.inRate / 16000;                // input samples per output sample
    this.buf = new Float32Array(this.frameIn);
    this.fill = 0;
  }

  process(inputs) {
    const input = inputs[0];
    const ch = input && input[0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.buf[this.fill++] = ch[i];
      if (this.fill === this.frameIn) {
        this.emit(this.buf);
        this.fill = 0;
      }
    }
    return true;   // keep alive even when the mic is silent
  }

  emit(frame) {
    const out = new Int16Array(320);                // 20 ms at 16 kHz
    let sum = 0;
    for (let k = 0; k < 320; k++) {
      const pos = k * this.step;
      const i0 = Math.min(Math.floor(pos), frame.length - 1);
      const i1 = Math.min(i0 + 1, frame.length - 1);
      let v = frame[i0] + (frame[i1] - frame[i0]) * (pos - i0);
      if (v > 1) v = 1; else if (v < -1) v = -1;
      out[k] = v < 0 ? v * 0x8000 : v * 0x7fff;
      sum += v * v;
    }
    this.port.postMessage({ pcm: out.buffer, rms: Math.sqrt(sum / 320) }, [out.buffer]);
  }
}

registerProcessor("sahayak-pcm", SahayakPcmProcessor);
