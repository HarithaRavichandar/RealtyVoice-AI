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
        this.dataset = {};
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
    remove() {
        if (this.parentNode && Array.isArray(this.parentNode.childNodes)) {
            this.parentNode.childNodes = this.parentNode.childNodes.filter((n) => n !== this);
        }
    }
    removeChild(n) {
        this.childNodes = this.childNodes.filter((c) => c !== n);
        return n;
    }
    get childElementCount() { return this.childNodes.filter((n) => n.tagName).length; }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return this.attributes[k] ?? null; }
    removeAttribute(k) { if (k === "hidden") this.hidden = false; delete this.attributes[k]; }
    appendChild(n) {
        if (n.type === "fragment") {
            n.childNodes.forEach((c) => this.appendChild(c));
            n.childNodes = [];
            return n;
        }
        n.parentNode = this;
        this.childNodes.push(n);
        return n;
    }
    replaceChildren(...nodes) {
        this.childNodes = [];
        nodes.forEach((n) => this.appendChild(n));
    }
    addEventListener(evt, fn) {
        if (!this.listeners[evt]) this.listeners[evt] = [];
        this.listeners[evt].push(fn);
    }
    dispatchEvent(evt) {
        (this.listeners[evt] || []).forEach((fn) => fn({ type: evt, target: this, preventDefault() {} }));
    }
    set textContent(v) { this._text = String(v); this.childNodes = []; }
    get textContent() { return this._text + this.childNodes.map((c) => c.textContent || c._text || "").join(""); }
    get children() { return this.childNodes.filter((n) => n.tagName); }
    querySelectorAll() { return []; }
    querySelector() { return null; }
    closest() { return null; }
    focus() {}
}

function findAll(root, pred, out = []) {
    if (!root || typeof root !== "object") return out;
    if (pred(root)) out.push(root);
    (root.childNodes || []).forEach((c) => findAll(c, pred, out));
    return out;
}

function createHarness() {
    const ids = [
        "chat", "welcome-section", "message-input", "send-button",
        "mic-button", "hero-mic-btn", "mobile-bottom-mic-btn", "hands-free-toggle",
        "replay-btn", "pause-btn", "stop-btn", "voice-cancel-btn",
        "status-dot", "status-text", "voice-status", "toast-container",
        "new-chat-btn", "session-banner", "session-retry-btn",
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
    let audioPlayCount = 0;

    class MockAudio {
        constructor() { this.paused = false; this.currentTime = 0; this.listeners = {}; }
        pause() { this.paused = true; }
        play() {
            audioPlayCount += 1;
            queueMicrotask(() => {
                (this.listeners["ended"] || []).forEach((fn) => fn());
            });
            return Promise.resolve();
        }
        addEventListener(e, fn) {
            if (!this.listeners[e]) this.listeners[e] = [];
            this.listeners[e].push(fn);
        }
    }

    const appSource = fs.readFileSync(path.join(__dirname, "..", "js", "app.js"), "utf8");
    const ctx = {
        document: documentMock,
        window: { addEventListener() {}, confirm: () => true, isSecureContext: true },
        navigator: {},
        sessionStorage,
        fetch: (...args) => fetchImpl(...args),
        AbortController,
        Audio: MockAudio,
        Blob,
        FormData,
        URL: { createObjectURL: () => "blob:mock", revokeObjectURL() {} },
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
        setFetch: (fn) => { fetchImpl = fn; },
        getAudioPlayCount: () => audioPlayCount,
    };
}

describe("Phase 7I.4.3 Voice Message Lifecycle & Structured Amenity Presentation", () => {
    test("two voice turns produce exactly 2 user bubbles, 2 assistant bubbles, and 2 agent submissions", async () => {
        const h = createHarness();
        let agentCalls = 0;
        let ttsCalls = 0;
        const transcripts = ["What hospitals are near Whitefield, Bengaluru?", "What about schools?"];
        let sttIdx = 0;

        h.setFetch(async (url) => {
            if (String(url).includes("/api/conversations") && !String(url).includes("/messages") && !String(url).includes("/state")) {
                return { ok: true, status: 201, json: async () => ({ session_id: "s-voice-1", channel: "browser_voice", created_at: "2026-12-21T00:00:00Z" }) };
            }
            if (String(url).includes("/api/voice/stt")) {
                const t = transcripts[sttIdx++];
                return { ok: true, status: 200, json: async () => ({ transcript: t }) };
            }
            if (String(url).includes("/api/agent/turn")) {
                agentCalls += 1;
                const isFirst = agentCalls === 1;
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: "s-voice-1",
                        turn_id: agentCalls,
                        reply: isFirst ? "Hospitals text" : "Schools text",
                        spoken_reply: isFirst ? "I found two hospitals around Whitefield." : "I found two schools around Whitefield.",
                        intent: "general_question",
                        requirements: {},
                        matched_properties: [],
                        live_listings: [],
                        match_summaries: {},
                        next_action: { action: "await_user", message: "ok" },
                        search_outcome: { status: "no_search" },
                        nearby_amenities: {
                            title: isFirst ? "Hospitals near Whitefield" : "Schools near Whitefield",
                            radius_label: "Within 3 km",
                            disclaimer: "Straight-line distances from the Whitefield reference point.",
                            attribution: "Location data: Geoapify & OpenStreetMap contributors.",
                            groups: [{
                                category: isFirst ? "hospitals" : "schools",
                                display_label: isFirst ? "Hospitals" : "Schools",
                                items: [{ name: isFirst ? "Pushpa Nursing Home" : "Sisa Academy", distance: "86 m", address: "Whitefield Main Rd" }],
                            }],
                        },
                    }),
                };
            }
            if (String(url).includes("/api/voice/tts")) {
                ttsCalls += 1;
                return {
                    ok: true,
                    status: 200,
                    arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer,
                    blob: async () => new Blob(["audio"], { type: "audio/mpeg" }),
                };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        });

        await h.exports.processVoiceInput(new Blob(["wav1"], { type: "audio/webm" }));
        await h.exports.processVoiceInput(new Blob(["wav2"], { type: "audio/webm" }));

        const chat = h.elements["chat"];
        const userBubbles = chat.children.filter((el) => el.className === "bubble user");
        const assistantBubbles = chat.children.filter((el) => el.className === "bubble assistant");

        assert.equal(agentCalls, 2);
        assert.equal(userBubbles.length, 2);
        assert.equal(assistantBubbles.length, 2);
        assert.equal(ttsCalls, 2);

        // Structured amenity card rendered instead of raw prose duplication
        const cards = findAll(chat, (el) => el.className === "amenity-card");
        assert.equal(cards.length, 2);
        assert.equal(chat.textContent.includes("Hospitals text"), false);
    });

    test("repeated history restore deduplicates by message_id and preserves single copy", async () => {
        const h = createHarness();
        h.setFetch(async (url) => {
            if (String(url).includes("/messages")) {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ([
                        { message_id: 1, turn_id: 1, role: "customer", content: "Hospitals?", created_at: "2026-12-21T00:00:00Z" },
                        { message_id: 2, turn_id: 1, role: "assistant", content: "Hospitals list", created_at: "2026-12-21T00:00:01Z" },
                    ]),
                };
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({ session_id: "s-rest", channel: "browser_text", created_at: "2026-12-21T00:00:00Z", requirements: {} }),
            };
        });

        await h.exports.restoreConversation("s-rest");
        await h.exports.restoreConversation("s-rest");
        assert.equal(h.elements["chat"].children.length, 2);
    });

    test("structured amenity card safely escapes untrusted names and toggles expandable address", () => {
        const h = createHarness();
        h.exports.renderMessage("fallback", "assistant", {
            nearbyAmenities: {
                title: "Hospitals near Whitefield",
                radius_label: "Within 3 km",
                disclaimer: "Straight-line distances from the Whitefield reference point.",
                attribution: "Location data: Geoapify & OpenStreetMap contributors.",
                groups: [{
                    category: "hospitals",
                    display_label: "Hospitals",
                    items: [{ name: "<script>alert(1)</script>", distance: "86 m", address: "284 Main Rd" }],
                }],
            },
        });
        const chat = h.elements["chat"];
        const scripts = findAll(chat, (el) => el.tagName === "script");
        assert.equal(scripts.length, 0);

        const toggles = findAll(chat, (el) => el.className === "amenity-address-toggle");
        const details = findAll(chat, (el) => el.className === "amenity-address-detail");
        assert.equal(toggles.length, 1);
        assert.equal(details[0].hidden, true);
        toggles[0].dispatchEvent("click");
        assert.equal(details[0].hidden, false);
        assert.equal(toggles[0].getAttribute("aria-expanded"), "true");
    });
});
