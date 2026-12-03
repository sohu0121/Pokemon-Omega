// Web Audio API Sound Effects Synthesizer (Zero external audio assets needed)

class SoundFX {
  constructor() {
    this.enabled = localStorage.getItem("ptcg_sound") !== "off";
    this.ctx = null;
  }

  _ensureCtx() {
    if (!this.enabled) return null;
    if (!this.ctx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) this.ctx = new AudioCtx();
    }
    if (this.ctx && this.ctx.state === "suspended") {
      this.ctx.resume().catch(() => {});
    }
    return this.ctx;
  }

  toggle() {
    this.enabled = !this.enabled;
    localStorage.setItem("ptcg_sound", this.enabled ? "on" : "off");
    return this.enabled;
  }

  _tone(freq, duration = 0.1, type = "sine", gainVal = 0.08, delay = 0) {
    const ctx = this._ensureCtx();
    if (!ctx) return;
    const now = ctx.currentTime + delay;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, now);
    gain.gain.setValueAtTime(gainVal, now);
    gain.gain.exponentialRampToValueAtTime(0.001, now + duration);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + duration);
  }

  click() {
    this._tone(620, 0.06, "triangle", 0.06);
  }

  cardPlay() {
    this._tone(440, 0.08, "triangle", 0.08, 0);
    this._tone(587, 0.1, "triangle", 0.07, 0.05);
  }

  energy() {
    this._tone(523, 0.09, "sine", 0.08, 0);
    this._tone(784, 0.14, "sine", 0.09, 0.06);
  }

  evolve() {
    [523, 659, 784, 1046].forEach((f, idx) => {
      this._tone(f, 0.14, "triangle", 0.09, idx * 0.07);
    });
  }

  attack(heavy = false) {
    this._tone(heavy ? 110 : 165, heavy ? 0.25 : 0.16, "sawtooth", 0.13, 0);
    this._tone(heavy ? 75 : 120, 0.22, "square", 0.1, 0.05);
  }

  ko() {
    [220, 175, 130, 92].forEach((f, idx) => {
      this._tone(f, 0.18, "sawtooth", 0.12, idx * 0.08);
    });
  }

  victory() {
    [523, 659, 784, 1046].forEach((f, idx) => {
      this._tone(f, 0.22, "triangle", 0.1, idx * 0.11);
    });
  }

  defeat() {
    [392, 349, 311, 261].forEach((f, idx) => {
      this._tone(f, 0.25, "sine", 0.09, idx * 0.13);
    });
  }
}

export const sfx = new SoundFX();
