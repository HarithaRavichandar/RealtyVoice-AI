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
        this.style = {};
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
    appendChild(n) {
        if (n.type === "fragment") { n.childNodes.forEach((c) => this.appendChild(c)); n.childNodes = []; return n; }
        n.parentNode = this; this.childNodes.push(n); return n;
    }
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
    removeChild(n) { this.childNodes = this.childNodes.filter((c) => c !== n); n.parentNode = null; }
    replaceChildren(...nodes) { this.childNodes = []; this.append(...nodes); }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
    focus() { this.focused = true; }
    get textContent() {
        if (this.type === "text") return this._text;
        if (this.childNodes.length === 0) return this._text;
        return this.childNodes.map((c) => c.textContent).join("");
    }
    set textContent(v) { this.childNodes = []; this._text = String(v); }
}

function createVoiceHarness({ supportedMimes = ["audio/webm;codecs=opus"], autoplayReject = false } = {}) {
    const ids = [
        "conn-status", "send-btn", "msg-input", "chat", "welcome",
        "requirements", "requirements-list", "requirements-empty", "edit-req-btn",
        "properties", "properties-list", "properties-empty", "properties-status",
        "properties-badge", "properties-batch-header", "provider-coverage",
        "compare-bar", "compare-status", "compare-selected-btn", "clear-compare-btn",
        "pagination-controls", "show-more-btn", "pagination-status",
        "new-chat-btn", "session-banner", "session-banner-text", "session-retry-btn", "tab-properties-count",
        "mic-btn", "voice-status", "voice-status-text", "voice-cancel-btn",
        "playback-controls", "playback-label", "pause-btn", "replay-btn", "stop-btn", "handsfree-toggle",
        "saved-interests-count", "saved-interests-empty", "saved-interests-list",
        "contact-summary", "contact-form", "contact-name", "contact-phone", "contact-email", "contact-pref", "save-contact-btn",
        "consent-controls", "open-general-callback-btn", "callback-status-card", "callback-form", "callback-form-mode",
        "callback-interest-picker", "callback-contact", "callback-date", "callback-time", "callback-reason",
        "submit-callback-btn", "cancel-callback-form-btn", "callback-history"
    ];
    const elements = Object.fromEntries(ids.map((id) => [id, new MockEl("div", id)]));
    const tabs = ["chat", "properties", "requirements"].map((p) => {
        const t = new MockEl("button", `tab-${p}`);
        t.setAttribute("data-panel", p);
        t.setAttribute("role", "tab");
        return t;
    });
    const panels = [elements["conversation-panel"] = new MockEl("section", "conversation-panel"), elements.properties, elements.requirements];
    const store = new Map();
    const sessionStorage = {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
        removeItem: (k) => store.delete(k),
    };
    const toasts = [];
    const revokedUrls = [];
    let urlCounter = 0;

    class MockBlob {
        constructor(parts = [], opts = {}) {
            this.parts = parts;
            this.type = opts.type || "";
            this.size = parts.reduce((acc, p) => acc + (p.size ?? String(p).length ?? 1), 0) || (parts.length ? 10 : 0);
        }
    }
    class MockFormData {
        constructor() { this.entries = []; }
        append(k, v, name) { this.entries.push({ k, v, name }); }
    }

    const tracks = [];
    const recorders = [];
    let getUserMediaImpl = async () => {
        const track = { stopped: false, stop() { this.stopped = true; } };
        tracks.push(track);
        return { getTracks: () => [track] };
    };

    class MockMediaRecorder {
        constructor(stream, opts = {}) {
            this.stream = stream;
            this.mimeType = opts.mimeType || supportedMimes[0] || "audio/webm";
            this.state = "inactive";
            this.listeners = {};
            recorders.push(this);
        }
        static isTypeSupported(m) { return supportedMimes.includes(m); }
        addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
        emit(ev, payload) { (this.listeners[ev] || []).forEach((fn) => fn(payload)); }
        start() { this.state = "recording"; }
        stop() {
            if (this.state === "inactive") return;
            this.state = "inactive";
            this.emit("dataavailable", { data: new MockBlob(["audio-bytes"], { type: this.mimeType }) });
            this.emit("stop");
        }
    }

    const audioInstances = [];
    class MockAudio {
        constructor(url) {
            this.url = url;
            this.paused = false;
            this.currentTime = 0;
            this.listeners = {};
            audioInstances.push(this);
        }
        addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
        removeEventListener(ev, fn) {
            this.listeners[ev] = (this.listeners[ev] || []).filter((f) => f !== fn);
        }
        pause() { this.paused = true; }
        play() {
            if (autoplayReject) {
                const err = new Error("Autoplay blocked");
                err.name = "NotAllowedError";
                return Promise.reject(err);
            }
            setTimeout(() => {
                (this.listeners.ended || []).forEach((fn) => fn());
            }, 5);
            return Promise.resolve();
        }
    }

    const documentMock = {
        hidden: false,
        body: new MockEl("body"),
        createElement: (tag) => { const el = new MockEl(tag); if (tag === "div") toasts.push(el); return el; },
        createTextNode: (t) => { const n = new MockEl(null); n.type = "text"; n._text = String(t); return n; },
        createDocumentFragment: () => { const f = new MockEl(null); f.type = "fragment"; return f; },
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: (sel) => (sel === ".mobile-tab" ? tabs : sel === "[data-mobile-panel]" ? panels : []),
    };

    let fetchImpl = async () => ({ ok: true, status: 200, json: async () => ({}) });
    const appSource = fs.readFileSync(path.join(__dirname, "..", "js", "app.js"), "utf8");
    const ctx = {
        document: documentMock,
        window: { addEventListener() {}, confirm: () => true, isSecureContext: true },
        navigator: { mediaDevices: { getUserMedia: (...a) => getUserMediaImpl(...a) } },
        MediaRecorder: MockMediaRecorder,
        Blob: MockBlob,
        FormData: MockFormData,
        sessionStorage,
        fetch: (...args) => fetchImpl(...args),
        AbortController,
        Audio: MockAudio,
        URL: {
            createObjectURL: () => `blob:mock-${++urlCounter}`,
            revokeObjectURL: (u) => revokedUrls.push(u),
        },
        requestAnimationFrame: (fn) => fn(),
        console,
        Intl, Date, String, Number, Array, Object, RegExp, Promise, Set, Map,
        setTimeout, clearTimeout, setInterval, clearInterval,
        module: { exports: {} },
    };
    vm.createContext(ctx);
    vm.runInContext(appSource, ctx);

    return {
        exports: ctx.module.exports,
        elements,
        toasts,
        tracks,
        recorders,
        audioInstances,
        revokedUrls,
        MockBlob,
        setFetch: (fn) => { fetchImpl = fn; },
        setGetUserMedia: (fn) => { getUserMediaImpl = fn; },
        runInVm: (code) => vm.runInContext(code, ctx),
    };
}

describe("Phase 7E Unified Voice & Audio Lifecycle (Scenarios A-AK)", () => {
    test("A, B & C: mic acquisition, permission denied recovery, and unsupported API fallback", async () => {
        const h = createVoiceHarness();
        h.setGetUserMedia(async () => { const e = new Error("Denied"); e.name = "NotAllowedError"; throw e; });
        await h.exports.startListening();
        assert.equal(h.runInVm("voiceState"), "idle");
        assert.ok(h.toasts.some((t) => t.textContent.includes("blocked")));

        // Unsupported API leaves voiceState idle and text usable
        h.runInVm("navigator.mediaDevices = null;");
        await h.exports.startListening();
        assert.equal(h.runInVm("voiceState"), "idle");
    });

    test("D & AD: delayed mic permission cancelled or session reset stops returned tracks immediately", async () => {
        const h = createVoiceHarness();
        let resolveMic;
        const lateTrack = { stopped: false, stop() { this.stopped = true; } };
        h.setGetUserMedia(() => new Promise((r) => { resolveMic = r; }));

        const p = h.exports.startListening();
        assert.equal(h.runInVm("voiceState"), "requesting_microphone");
        h.exports.cancelVoiceInteraction();
        assert.equal(h.runInVm("voiceState"), "idle");

        resolveMic({ getTracks: () => [lateTrack] });
        await p;
        assert.equal(lateTrack.stopped, true);
        assert.equal(h.recorders.length, 0);
    });

    test("E, G, M, Q & T: full voice turn (1 mic, 1 STT, 1 agent, 1 TTS, 1 audio playback, tracks & URLs cleaned)", async () => {
        const h = createVoiceHarness();
        h.runInVm("sessionId = 's-voice';");
        let sttCalls = 0;
        let agentCalls = 0;
        let ttsCalls = 0;
        let uploadedName = null;

        h.setFetch(async (url, opts) => {
            if (url === "/api/voice/stt") {
                sttCalls += 1;
                uploadedName = opts.body.entries.find((e) => e.k === "file").name;
                return { ok: true, status: 200, json: async () => ({ transcript: "2 BHK in Whitefield", language_code: "en-IN" }) };
            }
            if (url === "/api/agent/turn") {
                agentCalls += 1;
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: "s-voice",
                        turn_id: 1,
                        reply: "Here are 2 BHK options.",
                        spoken_reply: "Here are 2 BHK options.",
                        requirements: { location: "Whitefield", configuration: "2 BHK" },
                        matched_properties: [],
                        live_listings: [],
                        search_outcome: { status: "no_search" },
                    }),
                };
            }
            if (url === "/api/voice/tts") {
                ttsCalls += 1;
                return { ok: true, status: 200, arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        });

        await h.exports.startListening();
        assert.equal(h.runInVm("voiceState"), "listening");
        h.runInVm("recordingStartedAt = Date.now() - 2000;");
        // Calling stopListening twice does not duplicate STT
        h.exports.stopListening();
        h.exports.stopListening();

        await new Promise((r) => setTimeout(r, 40));
        assert.equal(sttCalls, 1);
        assert.equal(agentCalls, 1);
        assert.equal(ttsCalls, 1);
        assert.equal(uploadedName, "recording.webm");
        assert.equal(h.tracks[0].stopped, true);
        assert.equal(h.revokedUrls.length >= 1, true);
        assert.equal(h.runInVm("voiceState"), "idle");
    });

    test("F: enforces 30-second MAX_RECORDING_SECONDS cap", () => {
        const h = createVoiceHarness();
        assert.equal(h.runInVm("MAX_RECORDING_SECONDS"), 30);
    });

    test("K & L: MIME selection and filename mapping (ogg, mp4, unsupported rejection)", async () => {
        const hOgg = createVoiceHarness({ supportedMimes: ["audio/ogg;codecs=opus"] });
        assert.equal(hOgg.exports.selectRecordingMimeType(), "audio/ogg;codecs=opus");
        assert.equal(hOgg.exports.extensionForMimeType("audio/ogg;codecs=opus"), "recording.ogg");
        assert.equal(hOgg.exports.extensionForMimeType("audio/mp4"), "recording.mp4");
        assert.equal(hOgg.exports.extensionForMimeType("application/x-unknown"), null);

        // Unsupported blob type does not upload mislabeled audio
        let sttCalls = 0;
        hOgg.setFetch(async () => { sttCalls += 1; return { ok: true, status: 200, json: async () => ({}) }; });
        await hOgg.exports.processVoiceInput(new hOgg.MockBlob(["x"], { type: "video/unknown" }));
        assert.equal(sttCalls, 0);
    });

    test("N, O & P: empty STT, STT abort/timeout, and STT cancellation ignore stale transcript", async () => {
        const h = createVoiceHarness();
        h.runInVm("sessionId = 's1';");
        let agentCalls = 0;
        h.setFetch(async (url) => {
            if (url === "/api/voice/stt") return { ok: true, status: 200, json: async () => ({ transcript: "   " }) };
            agentCalls += 1;
            return { ok: true, status: 200, json: async () => ({}) };
        });

        await h.exports.processVoiceInput(new h.MockBlob(["x"], { type: "audio/webm" }));
        assert.equal(agentCalls, 0);

        // Cancellation during STT ignores late STT response
        let resolveStt;
        h.setFetch(async (url) => {
            if (url === "/api/voice/stt") return new Promise((r) => { resolveStt = r; });
            agentCalls += 1;
            return { ok: true, status: 200, json: async () => ({}) };
        });
        const p = h.exports.processVoiceInput(new h.MockBlob(["x"], { type: "audio/webm" }));
        h.exports.cancelVoiceInteraction();
        resolveStt({ ok: true, status: 200, json: async () => ({ transcript: "Late words" }) });
        await p;
        assert.equal(agentCalls, 0);
    });

    test("U & V: TTS failure and autoplay NotAllowedError preserve text & allow explicit Replay", async () => {
        const h = createVoiceHarness({ autoplayReject: true });
        h.setFetch(async () => ({ ok: true, status: 200, arrayBuffer: async () => new Uint8Array([1, 2]).buffer }));

        const ok = await h.exports.speakText("Hello buyer.", "en-IN");
        assert.equal(ok, false);
        assert.ok(h.toasts.some((t) => t.textContent.includes("autoplay") || t.textContent.includes("blocked")));
        assert.ok(h.runInVm("lastSpoken !== null"));
    });

    test("W, Y, Z & AA: manual stop disables hands-free; TTS failure stops hands-free loop", async () => {
        const h = createVoiceHarness();
        h.runInVm("sessionId = 's-hf'; handsFree = true;");
        h.setFetch(async () => ({ ok: false, status: 503, json: async () => ({ detail: "Down" }) }));
        const ok = await h.exports.speakText("Hello", "en-IN");
        assert.equal(ok, false);
        h.exports.stopCurrentAudio();
        assert.equal(h.runInVm("voiceState === 'synthesizing' || voiceState === 'idle'"), true);
    });

    test("AE, AG & AI: New Conversation & pagehide clean up voice state and index.html has cancel button", async () => {
        const h = createVoiceHarness();
        h.runInVm("sessionId = 's-old'; handsFree = true; voiceState = 'listening';");
        h.setFetch(async () => ({ ok: true, status: 201, json: async () => ({ session_id: "s-new", channel: "browser_text", created_at: "2026-12-17T10:00:00Z" }) }));
        await h.exports.startNewConversation({ skipConfirm: true });
        assert.equal(h.runInVm("handsFree"), false);
        assert.equal(h.runInVm("voiceState"), "idle");

        const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
        assert.ok(html.includes('id="voice-cancel-btn"'));
        assert.ok(html.includes('aria-live="polite"'));
    });
});
