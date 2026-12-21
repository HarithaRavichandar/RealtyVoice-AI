const { test, describe } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class ClassList {
    constructor(el) { this.el = el; this.set = new Set(); }
    add(...cls) { cls.forEach((c) => this.set.add(c)); }
    remove(...cls) { cls.forEach((c) => this.set.delete(c)); }
    toggle(c, force) {
        if (force === undefined) {
            if (this.set.has(c)) { this.set.delete(c); return false; }
            this.set.add(c); return true;
        }
        if (force) this.set.add(c); else this.set.delete(c);
        return Boolean(force);
    }
    contains(c) { return this.set.has(c); }
}

class MockEl {
    constructor(tag = "div", id = null) {
        this.tagName = tag;
        this.id = id;
        this.childNodes = [];
        this.attributes = {};
        this.style = { setProperty() {}, removeProperty() {} };
        this.classList = new ClassList(this);
        this.className = "";
        this.hidden = false;
        this.disabled = false;
        this.checked = false;
        this.value = "";
        this.scrollTop = 0;
        this.scrollHeight = 100;
        this.parentNode = null;
        this.listeners = {};
        this._text = "";
    }
    get childElementCount() { return this.childNodes.filter((n) => n.tagName).length; }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return this.attributes[k] ?? null; }
    removeAttribute(k) { if (k === "hidden") this.hidden = false; delete this.attributes[k]; }
    appendChild(n) { n.parentNode = this; this.childNodes.push(n); return n; }
    replaceChildren(...nodes) { this.childNodes = []; nodes.forEach((n) => this.appendChild(n)); }
    remove() {
        if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter((c) => c !== this);
    }
    removeChild(n) { this.childNodes = this.childNodes.filter((c) => c !== n); return n; }
    addEventListener(evt, fn) {
        if (!this.listeners[evt]) this.listeners[evt] = [];
        this.listeners[evt].push(fn);
    }
    set textContent(v) { this._text = String(v); this.childNodes = []; }
    get textContent() { return this._text + this.childNodes.map((c) => c.textContent || c._text || "").join(""); }
    get children() { return this.childNodes.filter((n) => n.tagName); }
    querySelectorAll() { return []; }
    querySelector() { return null; }
    closest() { return null; }
    focus() {}
}

function createHarness() {
    const ids = [
        "chat", "welcome-section", "message-input", "send-button",
        "mic-button", "hero-mic-btn", "mobile-bottom-mic-btn", "hands-free-toggle",
        "replay-btn", "pause-btn", "stop-btn", "voice-cancel-btn",
        "status-dot", "status-text", "voice-status", "voice-visualizer", "toast-container",
    ];
    const elements = {};
    ids.forEach((id) => { elements[id] = new MockEl("div", id); });
    elements["message-input"] = new MockEl("textarea", "message-input");

    const store = new Map();
    const sessionStorage = {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
        removeItem: (k) => store.delete(k),
    };

    const documentMock = {
        body: new MockEl("body"),
        hidden: false,
        createElement: (tag) => new MockEl(tag),
        createElementNS: (_ns, tag) => new MockEl(tag),
        createTextNode: (t) => { const n = new MockEl(null); n.type = "text"; n._text = String(t); return n; },
        createDocumentFragment: () => { const f = new MockEl(null); f.type = "fragment"; return f; },
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener() {},
    };

    let fetchImpl = async () => ({ ok: true, status: 200, json: async () => ({}) });
    let currentTimeDomainValue = 128;
    let recorderInstances = [];
    let audioPlayCount = 0;
    let fakeNowMs = 1_700_000_000_000;
    class FakeDate extends Date {
        constructor(...args) { super(...(args.length ? args : [fakeNowMs])); }
        static now() { return fakeNowMs; }
    }

    class MockAudio {
        constructor() { this.paused = false; this.currentTime = 0; this.listeners = {}; }
        pause() { this.paused = true; }
        play() {
            audioPlayCount += 1;
            queueMicrotask(() => { (this.listeners["ended"] || []).forEach((fn) => fn()); });
            return Promise.resolve();
        }
        addEventListener(e, fn) {
            if (!this.listeners[e]) this.listeners[e] = [];
            this.listeners[e].push(fn);
        }
    }

    class MockAudioContext {
        createMediaStreamSource() { return { connect() {} }; }
        createAnalyser() {
            return {
                fftSize: 256,
                frequencyBinCount: 128,
                getByteTimeDomainData(arr) { arr.fill(currentTimeDomainValue); },
                getByteFrequencyData(arr) { arr.fill(0); },
            };
        }
        close() { return Promise.resolve(); }
    }

    class MockMediaRecorder {
        constructor(stream, opts = {}) {
            this.stream = stream;
            this.mimeType = opts.mimeType || "audio/webm";
            this.state = "inactive";
            this.listeners = {};
            recorderInstances.push(this);
        }
        static isTypeSupported(t) { return t === "audio/webm"; }
        addEventListener(e, fn) {
            if (!this.listeners[e]) this.listeners[e] = [];
            this.listeners[e].push(fn);
        }
        start() {
            this.state = "recording";
            (this.listeners["dataavailable"] || []).forEach((fn) => fn({ data: new Blob(["audio"], { type: this.mimeType }) }));
        }
        stop() {
            if (this.state !== "recording") return;
            this.state = "inactive";
            (this.listeners["stop"] || []).forEach((fn) => fn());
        }
    }

    const appSource = fs.readFileSync(path.join(__dirname, "..", "js", "app.js"), "utf8");
    const ctx = {
        document: documentMock,
        window: {
            addEventListener() {},
            confirm: () => true,
            isSecureContext: true,
            AudioContext: MockAudioContext,
            matchMedia: () => ({ matches: true }),
        },
        navigator: {
            mediaDevices: {
                getUserMedia: async () => ({
                    getTracks: () => [{ stop() {} }],
                }),
            },
        },
        MediaRecorder: MockMediaRecorder,
        sessionStorage,
        fetch: (...args) => fetchImpl(...args),
        AbortController,
        Audio: MockAudio,
        Blob,
        FormData,
        URL: { createObjectURL: () => "blob:mock", revokeObjectURL() {} },
        requestAnimationFrame: (fn) => fn(),
        console,
        Intl, Date: FakeDate, String, Number, Array, Object, RegExp, Promise, Set, Map, Uint8Array, Float32Array,
        setTimeout, clearTimeout, setInterval, clearInterval,
        module: { exports: {} },
    };
    vm.createContext(ctx);
    vm.runInContext(appSource, ctx);

    return {
        exports: ctx.module.exports,
        elements,
        setFetch: (fn) => { fetchImpl = fn; },
        setAudioSampleValue: (v) => { currentTimeDomainValue = v; },
        advanceNow: (ms) => { fakeNowMs += ms; },
        getRecorders: () => recorderInstances,
        getAudioPlayCount: () => audioPlayCount,
    };
}

describe("Phase 7I.4.4 Local VAD & Continuous Hands-Free Interaction", () => {
    test("computeRmsEnergy and createVoiceActivityDetector detect speech onset, tolerate short pauses, and fire end-of-speech", () => {
        const h = createHarness();
        assert.equal(h.exports.computeRmsEnergy(new Uint8Array(64).fill(128)), 0);
        assert.ok(h.exports.computeRmsEnergy(new Uint8Array(64).fill(160)) > 0.2);

        let now = 0;
        let speechEvents = 0;
        let endEvents = 0;
        let inactivityEvents = 0;

        const vad = h.exports.createVoiceActivityDetector({
            nowFn: () => now,
            onSpeechDetected: () => { speechEvents += 1; },
            onEndOfSpeech: () => { endEvents += 1; },
            onInactivityTimeout: () => { inactivityEvents += 1; },
        });

        // 500ms initial silence
        for (let t = 0; t < 500; t += 50) { now = t; vad.processRms(0.004); }
        assert.equal(speechEvents, 0);

        // Brief 50ms transient click must NOT trigger speech onset
        now = 550; vad.processRms(0.20);
        now = 600; vad.processRms(0.004);
        assert.equal(speechEvents, 0);

        // Sustained speech (400ms) -> confirms onset & speech
        for (let t = 650; t <= 1050; t += 50) { now = t; vad.processRms(0.12); }
        assert.equal(speechEvents, 1);
        assert.equal(vad.getState().speechConfirmed, true);

        // Short 600ms pause -> must NOT trigger end-of-speech
        for (let t = 1100; t <= 1650; t += 50) { now = t; vad.processRms(0.004); }
        assert.equal(endEvents, 0);

        // Resume speech for 200ms
        for (let t = 1700; t <= 1900; t += 50) { now = t; vad.processRms(0.10); }
        assert.equal(endEvents, 0);

        // 1500ms sustained silence -> triggers end-of-speech ONCE
        for (let t = 1950; t <= 3500; t += 50) { now = t; vad.processRms(0.004); }
        assert.equal(endEvents, 1);
        assert.equal(inactivityEvents, 0);
    });

    test("inactivity timeout fires after 10s silence without calling STT", () => {
        const h = createHarness();
        let now = 0;
        let inactivity = 0;
        let ended = 0;
        const vad = h.exports.createVoiceActivityDetector({
            nowFn: () => now,
            onEndOfSpeech: () => { ended += 1; },
            onInactivityTimeout: () => { inactivity += 1; },
        });
        for (let t = 0; t <= 10100; t += 100) {
            now = t;
            vad.processRms(0.005);
        }
        assert.equal(inactivity, 1);
        assert.equal(ended, 0);
    });

    test("hands-free mode starts listening, auto-finalizes once on end-of-speech, and preserves single turn counts", async () => {
        const h = createHarness();
        let sttCount = 0;
        let agentCount = 0;

        h.setFetch(async (url) => {
            if (String(url).includes("/api/conversations") && !String(url).includes("/messages")) {
                return { ok: true, status: 201, json: async () => ({ session_id: "hf-1", channel: "browser_voice", created_at: "2026-12-21T00:00:00Z" }) };
            }
            if (String(url).includes("/api/voice/stt")) {
                sttCount += 1;
                return { ok: true, status: 200, json: async () => ({ transcript: "What hospitals are near Whitefield, Bengaluru?" }) };
            }
            if (String(url).includes("/api/agent/turn")) {
                agentCount += 1;
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: "hf-1",
                        turn_id: 1,
                        reply: "Hospitals list",
                        spoken_reply: "I found two hospitals.",
                        intent: "general_question",
                        requirements: {},
                        matched_properties: [],
                        live_listings: [],
                        match_summaries: {},
                        next_action: { action: "await_user", message: "ok" },
                        search_outcome: { status: "no_search" },
                    }),
                };
            }
            if (String(url).includes("/api/voice/tts")) {
                return { ok: true, status: 200, arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        });

        h.exports.handleMicClick();
        await new Promise((r) => setTimeout(r, 15));
        const rec = h.getRecorders()[0];
        assert.ok(rec);
        assert.equal(rec.state, "recording");

        // Advance clock past MIN_RECORDING_SECONDS and trigger simultaneous stops
        h.advanceNow(1200);
        h.exports.stopListening();
        rec.stop();

        // Allow async STT -> agent -> TTS pipeline to settle
        await new Promise((r) => setTimeout(r, 80));

        assert.equal(sttCount, 1);
        assert.equal(agentCount, 1);
        assert.equal(h.elements["chat"].children.length, 2);
        h.exports.cleanupVoiceResources();
    });
});
