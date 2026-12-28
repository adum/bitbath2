// @ts-check
// Sound effects for human play. Render each effect into a short Web Audio
// buffer on first use. Repeated orders only have to start a new source.
// There are no downloads, and at volume 0 nothing is set up.
"use strict";

const BitbathSounds = (() => {
  const KEY = "bitbath.volume";
  /** The slider's value for a new visitor, out of 100. */
  const DEFAULT = 50;
  /** Individual voices peak around 0.5, so full volume needs twice their level. */
  const MAX_GAIN = 2;

  function stored() {
    try {
      const text = localStorage.getItem(KEY);
      const n = text === null ? NaN : Number(text);
      return n >= 0 && n <= 100 ? n : DEFAULT;
    } catch (e) {
      // Storage can be turned off; the default still works.
      return DEFAULT;
    }
  }

  let current = stored();
  /** @type {AudioContext | null} */
  let ctx = null;
  /** @type {GainNode | null} */
  let master = null;

  /** The volume, from 0 to 100. */
  function volume() {
    return current;
  }

  /** Keep the old quiet curve through 50%, then smoothly add gain up to 100%. @param {number} n */
  function gainFor(n) {
    const level = n / 100;
    const upper = Math.max(0, 2 * level - 1);
    // The output stage applies MAX_GAIN, so feed it a level from 0 to 1.
    return (0.5 * level ** 2 + (MAX_GAIN - 0.5) * upper ** 2) / MAX_GAIN;
  }

  // A WaveShaper takes inputs from -1 to 1. Amplify the mix linearly up to
  // 0.8, then ease peaks toward 0.95 when several effects play at once.
  function outputCurve() {
    const curve = new Float32Array(2049);
    for (let i = 0; i < curve.length; i++) {
      const x = MAX_GAIN * (2 * i / (curve.length - 1) - 1);
      const peak = Math.abs(x);
      curve[i] = peak <= 0.8 ? x : Math.sign(x) * (0.8 + 0.15 * Math.tanh((peak - 0.8) / 0.15));
    }
    return curve;
  }

  /** @param {number} n from 0 to 100 */
  function setVolume(n) {
    current = Math.max(0, Math.min(100, Math.round(n)));
    if (master) master.gain.value = gainFor(current);
    try {
      localStorage.setItem(KEY, String(current));
    } catch (e) {
      // The volume still holds for this visit.
    }
  }

  /** The browser can require a gesture to start audio, so prepare it while
   * handling the order, before an online game waits for confirmation. */
  function audio() {
    if (!current) return null;
    const AC = typeof window === "undefined" ? null : window.AudioContext || /** @type {any} */ (window).webkitAudioContext;
    if (!AC) return null;
    if (!ctx) {
      try {
        ctx = /** @type {AudioContext} */ (new AC());
      } catch {
        // An unavailable audio device shouldn't prevent giving orders.
        return null;
      }
      master = ctx.createGain();
      master.gain.value = gainFor(current);
      const output = ctx.createWaveShaper();
      output.curve = outputCurve();
      master.connect(output).connect(ctx.destination);
    }
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    return ctx;
  }

  // Layer times are in milliseconds. A short attack and a tapered release
  // keep even very short impacts free of clicks at either buffer boundary.
  class Voice {
    /** @param {number} rate */
    constructor(rate) {
      this.rate = rate;
      this.samples = new Float32Array(rate); // Up to one second per effect.
      this.length = 0;
      this.seed = 17;
    }

    /** @param {number} at @param {number} ms @param {number} attack @param {number} level @param {() => number} sample */
    layer(at, ms, attack, level, sample) {
      const start = Math.round(at * this.rate / 1000);
      const n = Math.round(ms * this.rate / 1000);
      const rise = attack * this.rate / 1000;
      const decay = Math.exp(-5 / (n - rise));
      this.length = Math.max(this.length, start + n);
      for (let i = 0; i < n; i++) {
        if (i >= rise) level *= decay;
        this.samples[start + i] += sample() * level * Math.min(1, i / rise, (n - i) / (0.1 * n));
      }
    }

    // The pitch quickly settles from the initial strike to the resonant frequency.
    /** @param {number} at @param {number} hz @param {number} ms @param {number} level @param {number} [from] @param {number} [attack] */
    tone(at, hz, ms, level, from = hz, attack = 2) {
      const step = 2 * Math.PI / this.rate;
      const settle = Math.exp(-1 / (0.012 * this.rate));
      let bend = from - hz, phase = 0;
      this.layer(at, ms, attack, level, () => {
        phase += (hz + bend) * step;
        bend *= settle;
        return Math.sin(phase);
      });
    }

    // The difference of two low-pass filters isolates a band of noise.
    // Seed each effect locally so the texture and peak stay consistent.
    /** @param {number} at @param {number} ms @param {number} low @param {number} high @param {number} level @param {number} [attack] */
    noise(at, ms, low, high, level, attack = 2) {
      const slow = 1 - Math.exp(-2 * Math.PI * low / this.rate);
      const fast = 1 - Math.exp(-2 * Math.PI * high / this.rate);
      let a = 0, b = 0;
      this.layer(at, ms, attack, level * Math.sqrt(this.rate / 48000), () => {
        this.seed = (Math.imul(this.seed, 1664525) + 1013904223) >>> 0;
        const x = this.seed / 2147483648 - 1;
        a += fast * (x - a);
        b += slow * (x - b);
        return a - b;
      });
    }

    // A wooden piece touching the board, with a short, hollow overtone.
    /** @param {number} at @param {number} hz @param {number} level */
    knock(at, hz, level) {
      this.noise(at, 45, 850, 4900, 0.65 * level, 1);
      this.tone(at, hz, 133, level, 1.24 * hz);
      this.tone(at, hz * 2.68, 86, 0.36 * level);
      this.tone(at, hz * 4.17, 49, 0.16 * level);
    }

    // The same struck bell for the city, turn and result cues.
    /** @param {number} at @param {number} hz @param {number} ms @param {number} [level] */
    bell(at, hz, ms, level = 1) {
      this.tone(at, hz, ms, level, hz, 5);
      this.tone(at, hz * 2.004, ms * 0.62, 0.28 * level);
      this.tone(at, hz * 3.01, ms * 0.37, 0.13 * level);
      this.tone(at, hz * 5.41, 69, 0.08 * level);
      this.noise(at, 43, 920, 4300, 0.21 * level);
    }

    /** @param {AudioContext} a @param {number} peak */
    buffer(a, peak) {
      // Keep the attack centered. A few quiet early reflections give the
      // tail some width, with the direct sound intact on a mono speaker.
      const ms = this.rate / 1000;
      const buffer = a.createBuffer(2, this.length + Math.ceil(35 * ms), this.rate);
      let max = 0;
      for (let ch = 0; ch < 2; ch++) {
        const data = buffer.getChannelData(ch);
        const near = Math.round((ch ? 13 : 9) * ms);
        const far = Math.round((ch ? 29 : 34) * ms);
        for (let i = 0; i < this.length; i++) {
          const x = this.samples[i];
          data[i] += x;
          data[i + near] += 0.12 * x;
          data[i + far] += 0.065 * x;
        }
        for (let i = 0; i < data.length; i++) max = Math.max(max, Math.abs(data[i]));
      }
      const scale = peak / max;
      for (let ch = 0; ch < 2; ch++) {
        const data = buffer.getChannelData(ch);
        for (let i = 0; i < data.length; i++) data[i] *= scale;
      }
      return buffer;
    }
  }

  // A sharp metal strike above the weight of the impact.
  /** @param {Voice} s */
  function strike(s) {
    s.noise(0, 110, 470, 2950, 0.87, 24);
    s.noise(28, 168, 180, 2700, 1.25);
    s.tone(28, 89, 255, 0.88, 283);
    s.tone(30, 196, 145, 0.3, 368);
    s.tone(28, 943, 357, 0.25, 983);
    s.tone(28, 1538, 294, 0.18);
    s.tone(29, 2520, 192, 0.13);
  }

  /** @type {Record<string, {peak: number, vary?: boolean, draw: (s: Voice) => void}>} */
  const SOUNDS = {
    move: { peak: 0.32, vary: true, draw(s) {
      s.noise(0, 72, 350, 2200, 0.49, 12);
      s.knock(16, 336, 0.8);
      s.tone(18, 154, 160, 0.42, 235);
    } },
    gallop: { peak: 0.33, vary: true, draw(s) {
      s.knock(0, 305, 0.57);
      s.knock(42, 237, 0.83);
      s.tone(43, 108, 160, 0.7, 155);
      s.knock(119, 276, 0.65);
      s.tone(119, 112, 174, 0.47, 163);
    } },
    sail: { peak: 0.27, vary: true, draw(s) {
      s.noise(0, 397, 75, 1020, 1.18, 39);
      s.noise(56, 318, 650, 2870, 0.25, 65);
      s.tone(14, 124, 213, 0.41, 248, 9);
      s.tone(27, 410, 152, 0.19, 205);
      s.tone(52, 613, 101, 0.18, 320);
      s.tone(93, 498, 94, 0.15, 221);
      s.tone(135, 915, 88, 0.12, 442);
      s.tone(181, 1190, 77, 0.061, 672);
    } },
    wagon: { peak: 0.32, vary: true, draw(s) {
      s.noise(0, 230, 190, 1800, 0.77, 23);
      s.knock(0, 212, 0.66);
      s.knock(66, 254, 0.86);
      s.knock(105, 517, 0.18);
    } },
    carry: { peak: 0.31, vary: true, draw(s) {
      s.knock(0, 219, 0.81);
      s.knock(73, 390, 0.59);
      s.tone(74, 1510, 164, 0.17);
    } },
    unload: { peak: 0.31, vary: true, draw(s) {
      s.knock(0, 390, 0.56);
      s.noise(10, 160, 500, 2700, 0.54, 37);
      s.knock(80, 219, 0.86);
      s.tone(81, 120, 165, 0.49, 226);
    } },
    attack: { peak: 0.4, vary: true, draw: strike },
    arrow: { peak: 0.39, vary: true, draw(s) {
      // String release, flight and the shaft striking home.
      s.tone(0, 278, 159, 0.48, 618);
      s.tone(0, 562, 117, 0.36, 1220);
      s.noise(7, 149, 1000, 5800, 0.57, 41);
      s.knock(105, 263, 0.82);
      s.tone(105, 107, 209, 0.82, 245);
    } },
    kill: { peak: 0.45, vary: true, draw(s) {
      strike(s);
      s.noise(72, 456, 85, 1450, 1.62, 36);
      s.tone(89, 62, 447, 0.72, 178, 6);
      s.knock(126, 417, 0.43);
      s.knock(181, 283, 0.36);
      s.knock(222, 184, 0.31);
      s.knock(299, 149, 0.19);
    } },
    hit: { peak: 0.4, vary: true, draw(s) {
      s.noise(0, 285, 120, 1750, 1.45);
      s.tone(0, 95, 301, 0.91, 230);
      s.tone(0, 248, 154, 0.32, 356);
      s.knock(58, 171, 0.39);
    } },
    build: { peak: 0.31, vary: true, draw(s) {
      s.knock(0, 297, 0.6);
      s.knock(46, 314, 0.37);
      s.knock(122, 441, 0.77);
      s.noise(122, 108, 970, 5300, 0.6);
      s.tone(122, 1323, 397, 0.38);
      s.tone(122, 2115, 273, 0.15);
    } },
    capture: { peak: 0.28, draw(s) {
      s.bell(0, 523, 188, 0.8);
      s.bell(80, 659, 263);
    } },
    captured: { peak: 0.31, draw(s) {
      s.bell(0, 523, 310, 0.84);
      s.bell(90, 659, 310, 0.92);
      s.bell(180, 784, 470);
      s.bell(180, 392, 373, 0.42);
    } },
    error: { peak: 0.24, draw(s) {
      s.knock(0, 184, 1);
      s.knock(83, 139, 0.9);
    } },
    end: { peak: 0.22, draw(s) {
      s.bell(0, 440, 192, 0.85);
      s.bell(77, 330, 250);
    } },
    turn: { peak: 0.24, draw(s) {
      s.bell(0, 660, 462);
      s.bell(34, 1320, 307, 0.21);
    } },
    win: { peak: 0.31, draw(s) {
      [523, 659, 784, 1047].forEach((f, i) => s.bell(i * 120, f, i === 3 ? 545 : 380));
    } },
    lose: { peak: 0.29, draw(s) {
      [392, 330, 262].forEach((f, i) => s.bell(i * 160, f, 490));
    } },
    draw: { peak: 0.27, draw(s) {
      s.bell(0, 440, 300);
      s.bell(160, 440, 400);
    } },
  };

  // A little variation for repeated physical actions. Keep notification
  // pitches fixed, and don't consume any of the game's randomness.
  const rates = [1, 0.964, 1.032, 0.983, 1.015];
  /** @type {Map<string, {buffer: AudioBuffer, variation: number}>} */
  const cache = new Map();

  /**
   * @param {string} name one of SOUNDS @param {number} [delay] how long to wait first, in seconds
   */
  function play(name, delay = 0) {
    const effect = SOUNDS[name];
    if (!effect) return;
    const a = audio();
    if (!a || !master) return;
    let clip = cache.get(name);
    if (!clip) {
      const s = new Voice(Math.min(48000, a.sampleRate));
      effect.draw(s);
      clip = { buffer: s.buffer(a, effect.peak), variation: 0 };
      cache.set(name, clip);
    }
    const source = a.createBufferSource();
    source.buffer = clip.buffer;
    if (effect.vary) {
      source.playbackRate.value = rates[clip.variation];
      clip.variation = (clip.variation + 1) % rates.length;
    }
    source.connect(master);
    source.start(a.currentTime + 0.005 + delay);
  }

  // The volume slider of the settings dialog.

  if (typeof document !== "undefined") {
    const slider = /** @type {HTMLInputElement | null} */ (document.getElementById("volume"));
    const shown = document.getElementById("volume-value");
    if (slider) {
      const show = () => {
        slider.value = String(current);
        const label = current ? current + "%" : "Off";
        slider.setAttribute("aria-valuetext", label);
        if (shown) shown.textContent = label;
      };
      slider.oninput = () => {
        setVolume(Number(slider.value));
        show();
      };
      // On letting go, a sample at the new volume.
      slider.onchange = () => play("capture");
      show();
    }
  }

  return { volume, setVolume, prepare: audio, play, names: Object.keys(SOUNDS) };
})();

if (typeof module !== "undefined") module.exports = BitbathSounds;
