/* Push-to-talk card for CloudEdge / Meari cameras.
 *
 *   type: custom:cloudplus-talk-card
 *   entity: camera.your_cloudplus_camera
 *   name: Praten            # optional
 *
 * Tap to talk, tap again to stop. Needs HTTPS (browsers block the microphone
 * otherwise) and a Home Assistant admin user.
 */
const RATE = 8000;
const CHUNK = 960; // 120 ms, a multiple of the 320-byte (40 ms) wire frame
const TEXT = {
  nl: {
    name: "Praten", idle: "Tik om te praten", connecting: "Verbinden\u2026",
    talking: "Je bent te horen \u2013 tik om te stoppen",
    https: "Open Home Assistant via https om te praten",
    mic: "Geen toegang tot de microfoon", admin: "Alleen voor beheerders",
  },
  en: {
    name: "Talk", idle: "Tap to talk", connecting: "Connecting\u2026",
    talking: "You can be heard \u2013 tap to stop",
    https: "Open Home Assistant over https to talk",
    mic: "No access to the microphone", admin: "Administrators only",
  },
};
const WORKLET = `registerProcessor("cloudplus-mic", class extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0][0];
    if (channel) this.port.postMessage(channel.slice(0));
    return true;
  }
});`;

function ulaw(sample) {
  let value = Math.max(-32768, Math.min(32767, Math.round(sample * 32767)));
  const sign = value < 0 ? 0x80 : 0;
  value = Math.min(Math.abs(value), 32635) + 132;
  let exponent = 7;
  for (let mask = 0x4000; exponent > 0 && !(value & mask); mask >>= 1) exponent -= 1;
  return ~(sign | (exponent << 4) | ((value >> (exponent + 3)) & 0x0f)) & 0xff;
}

/** Averages input samples down to 8 kHz, carrying the remainder across blocks. */
class Downsampler {
  constructor(inputRate) {
    this.step = inputRate / RATE;
    this.position = 0;
    this.sum = 0;
    this.count = 0;
  }

  push(block) {
    const out = [];
    for (const sample of block) {
      this.sum += sample;
      this.count += 1;
      this.position += 1;
      if (this.position >= this.step) {
        this.position -= this.step;
        out.push(ulaw(this.sum / this.count));
        this.sum = 0;
        this.count = 0;
      }
    }
    return out;
  }
}

class CloudplusTalkCard extends HTMLElement {
  setConfig(config) {
    if (!config.entity) throw new Error("entity is required");
    this._config = config;
    this._state = "idle";
    this._error = "";
    this._render();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._render();
  }

  get _text() {
    const language = this._hass?.locale?.language || navigator.language || "en";
    return language.startsWith("nl") || this._config.language === "nl" ? TEXT.nl : TEXT.en;
  }

  _render() {
    if (!this._config) return;
    if (!this._button) {
      this.attachShadow({ mode: "open" }).innerHTML = `
        <style>
          button { all: unset; box-sizing: border-box; width: 100%; height: 100%;
            display: flex; align-items: center; gap: 12px; padding: 10px 12px; cursor: pointer; }
          button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: -2px; }
          ha-icon { color: var(--state-icon-color, var(--primary-color)); }
          .name { font-weight: 500; }
          .status { font-size: 12px; color: var(--secondary-text-color); }
          ha-card { height: 100%; }
          .talking ha-icon, .error .status { color: var(--error-color); }
        </style>
        <ha-card><button type="button"><ha-icon></ha-icon>
          <span><div class="name"></div><div class="status" aria-live="polite"></div></span>
        </button></ha-card>`;
      this._button = this.shadowRoot.querySelector("button");
      this._button.addEventListener("click", () => this._toggle());
    }
    const text = this._text;
    this._button.className = this._error ? "error" : this._state;
    this._button.setAttribute("aria-pressed", String(this._state === "talking"));
    this.shadowRoot.querySelector("ha-icon").setAttribute(
      "icon", this._state === "idle" ? "mdi:microphone" : "mdi:microphone-message");
    this.shadowRoot.querySelector(".name").textContent = this._config.name || text.name;
    this.shadowRoot.querySelector(".status").textContent = this._error || text[this._state];
  }

  _set(state, error = "") {
    this._state = state;
    this._error = error;
    this._render();
  }

  _toggle() {
    if (this._state === "idle") this._start();
    else this._stop();
  }

  _send(type, extra = {}) {
    return this._hass.connection.sendMessagePromise(
      { type: `cloudplus/talk/${type}`, entity_id: this._config.entity, ...extra });
  }

  async _start() {
    const text = this._text;
    if (!navigator.mediaDevices?.getUserMedia) return this._set("idle", text.https);
    if (!this._hass.user?.is_admin) return this._set("idle", text.admin);
    const run = (this._run = {});
    this._set("connecting");
    try {
      run.context = new AudioContext(); // created inside the tap, as iOS requires
      run.stream = await navigator.mediaDevices.getUserMedia(
        { audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (err) {
      return this._finish(run, text.mic);
    }
    if (this._run !== run) return this._release(run);
    try {
      await run.context.resume();
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
      try {
        await run.context.audioWorklet.addModule(url);
      } finally {
        URL.revokeObjectURL(url);
      }
      await this._send("start");
    } catch (err) {
      return this._finish(run, err?.message || String(err));
    }
    if (this._run !== run) {
      this._send("stop").catch(() => {});
      return this._release(run);
    }
    const down = new Downsampler(run.context.sampleRate);
    let pending = [];
    run.node = new AudioWorkletNode(run.context, "cloudplus-mic");
    run.node.port.onmessage = ({ data }) => {
      if (this._run !== run) return;
      pending = pending.concat(down.push(data));
      while (pending.length >= CHUNK) {
        const audio = btoa(String.fromCharCode(...pending.slice(0, CHUNK)));
        pending = pending.slice(CHUNK);
        this._send("audio", { audio }).catch((err) => this._finish(run, err?.message || ""));
      }
    };
    run.context.createMediaStreamSource(run.stream).connect(run.node);
    run.node.connect(run.context.destination); // silent output; keeps the node running
    this._set("talking");
  }

  _stop() {
    const run = this._run;
    if (!run) return;
    this._send("stop").catch(() => {});
    this._finish(run, "");
  }

  _finish(run, error) {
    this._release(run);
    if (this._run !== run) return;
    this._run = null;
    this._set("idle", error);
  }

  _release(run) {
    run.stream?.getTracks().forEach((track) => track.stop());
    if (run.context && run.context.state !== "closed") run.context.close();
  }

  disconnectedCallback() {
    this._stop();
  }

  getCardSize() {
    return 1;
  }

  getGridOptions() {
    return { columns: 12, rows: 1, min_columns: 6 };
  }
}

if (!customElements.get("cloudplus-talk-card")) {
  customElements.define("cloudplus-talk-card", CloudplusTalkCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "cloudplus-talk-card",
    name: "CloudEdge / Meari talk",
    description: "Talk through the speaker of a CloudEdge / Meari camera",
  });
}
