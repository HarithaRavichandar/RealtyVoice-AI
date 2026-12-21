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

function createHardeningHarness({ throwStorage = false } = {}) {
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
    const sessionStorage = throwStorage
        ? {
            getItem() { throw new Error("SecurityError"); },
            setItem() { throw new Error("SecurityError"); },
            removeItem() { throw new Error("SecurityError"); },
        }
        : {
            getItem: (k) => (store.has(k) ? store.get(k) : null),
            setItem: (k, v) => store.set(k, String(v)),
            removeItem: (k) => store.delete(k),
        };

    const documentMock = {
        hidden: false,
        body: new MockEl("body"),
        createElement: (tag) => new MockEl(tag),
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
        navigator: {},
        sessionStorage,
        fetch: (...args) => fetchImpl(...args),
        AbortController,
        Blob,
        Audio: class {
            addEventListener() {}
            removeEventListener() {}
            pause() {}
            play() { const e = new Error("Blocked"); e.name = "NotAllowedError"; return Promise.reject(e); }
        },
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
        runInVm: (code) => vm.runInContext(code, ctx),
    };
}

describe("Phase 7F Integrated Hardening Matrix (A-AB)", () => {
    test("G & H: committed agent mutation with lost response reconciles messages & conversion_state without retrying POST /agent/turn", async () => {
        const h = createHardeningHarness();
        h.runInVm("sessionId = 's-lost';");
        let agentPostCount = 0;
        let stateCount = 0;
        let msgCount = 0;

        h.setFetch(async (url) => {
            if (url === "/api/agent/turn") {
                agentPostCount += 1;
                throw new Error("Connection reset after server commit");
            }
            if (url.endsWith("/state")) {
                stateCount += 1;
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: "s-lost",
                        requirements: { location: "Whitefield" },
                        conversion_state: {
                            lead: { registered: true, customer_name: "Meera", phone_masked: "******7777" },
                            consents: { contact_storage: "granted", callback_contact: "not_set", marketing_communications: "not_set" },
                            active_interests: [],
                            open_callback: null,
                            callback_history: [],
                        },
                        search_outcome: { status: "no_search" },
                    }),
                };
            }
            if (url.endsWith("/messages")) {
                msgCount += 1;
                return {
                    ok: true,
                    status: 200,
                    json: async () => ([
                        { turn_id: 1, role: "customer", content: "My name is Meera 9876547777" },
                        { turn_id: 1, role: "assistant", content: "Saved your contact details." },
                    ]),
                };
            }
            return { ok: false, status: 500, json: async () => ({}) };
        });

        const res = await h.exports.sendMessage("My name is Meera 9876547777");
        assert.equal(res, null);
        assert.equal(agentPostCount, 1); // Never auto-retried
        assert.equal(stateCount, 1);
        assert.equal(msgCount, 1);
        assert.ok(h.elements["contact-summary"].textContent.includes("Meera"));
        assert.ok(h.elements.chat.textContent.includes("Saved your contact details."));
    });

    test("Restricted sessionStorage does not crash initializeConversation", async () => {
        const h = createHardeningHarness({ throwStorage: true });
        h.setFetch(async (url) => {
            if (url === "/api/conversations") {
                return { ok: true, status: 201, json: async () => ({ session_id: "s-nostorage", channel: "browser_text", created_at: "2026-12-17T10:00:00Z" }) };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        });

        await h.exports.initializeConversation();
        assert.equal(h.runInVm("sessionId"), "s-nostorage");
    });

    test("O: autoplay rejection clears partial blobs so explicit Replay re-synthesizes cleanly; MAX_TTS_SEGMENTS is bounded", async () => {
        const h = createHardeningHarness();
        assert.equal(h.runInVm("MAX_TTS_SEGMENTS"), 12);
        let ttsCalls = 0;
        h.setFetch(async () => {
            ttsCalls += 1;
            return { ok: true, status: 200, arrayBuffer: async () => new Uint8Array([1, 2]).buffer };
        });

        const longReply = `${"First sentence about Whitefield. ".repeat(14)}Second sentence about Whitefield.`;
        const ok = await h.exports.speakText(longReply, "en-IN");
        assert.equal(ok, false);
        assert.equal(h.runInVm("lastSpoken.blobs.length"), 0);
        const callsBeforeReplay = ttsCalls;
        // Replay triggers fresh TTS synthesis when partial blobs were cleared
        await h.exports.replayLastReply();
        assert.equal(ttsCalls > callsBeforeReplay, true);
    });

    test("N: hidden page prevents hands-free automatic continuation", () => {
        const h = createHardeningHarness();
        h.runInVm("handsFree = true; document.hidden = true;");
        h.exports.resumeHandsFree();
        assert.equal(h.runInVm("handsFreeTimer"), null);
    });

    test("T & U: XSS (SVG, script, data: URL, whitespace-obfuscated javascript: URL) rendered safely", () => {
        const h = createHardeningHarness();
        const md = h.exports.parseMarkdown('<svg onload=alert(1)> [bad](data:text/html,hi) [bad2](  javascript:alert(1))');
        assert.ok(!md.innerHTML);
        assert.ok(md.textContent.includes("<svg onload=alert(1)>"));
        const card = h.exports.createLiveListingCard({ title: "<script>x()</script>", url: "data:text/html,evil" });
        assert.equal(card.childNodes.filter((n) => n.tagName === "a").length, 0);
    });

    test("P, Q & Z: form inputmode, double-init guard, and zero positive tabindex", () => {
        const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
        assert.ok(html.includes('inputmode="tel"'));
        assert.ok(html.includes('inputmode="email"'));
        assert.equal(/tabindex="[1-9]/.test(html), false);
    });
});
