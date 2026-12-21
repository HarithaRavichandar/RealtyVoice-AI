const { test, describe } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class ClassList {
    constructor(el) {
        this.el = el;
        this.set = new Set();
    }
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
    get childElementCount() {
        return this.childNodes.filter((n) => n.tagName).length;
    }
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
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
    removeChild(n) {
        this.childNodes = this.childNodes.filter((c) => c !== n);
        n.parentNode = null;
    }
    replaceChildren(...nodes) {
        this.childNodes = [];
        this.append(...nodes);
    }
    remove() {
        if (this.parentNode) this.parentNode.removeChild(this);
    }
    addEventListener(ev, fn) {
        (this.listeners[ev] ||= []).push(fn);
    }
    focus() { this.focused = true; }
    get textContent() {
        if (this.type === "text") return this._text;
        if (this.childNodes.length === 0) return this._text;
        return this.childNodes.map((c) => c.textContent).join("");
    }
    set textContent(v) {
        this.childNodes = [];
        this._text = String(v);
    }
}

function createHarness() {
    const ids = [
        "conn-status", "send-btn", "msg-input", "chat", "welcome",
        "requirements", "requirements-list", "requirements-empty", "edit-req-btn",
        "properties", "properties-list", "properties-empty", "properties-status", "properties-badge",
        "new-chat-btn", "session-banner", "session-banner-text", "session-retry-btn", "tab-properties-count",
        "mic-btn", "voice-status", "playback-controls", "playback-label",
        "pause-btn", "replay-btn", "stop-btn", "handsfree-toggle"
    ];
    const elements = Object.fromEntries(ids.map((id) => [id, new MockEl("div", id)]));
    const tabs = ["chat", "properties", "requirements"].map((p) => {
        const t = new MockEl("button", `tab-${p}`);
        t.setAttribute("data-panel", p);
        t.setAttribute("role", "tab");
        return t;
    });
    const panels = [elements["conversation-panel"] = new MockEl("section", "conversation-panel"), elements.properties, elements.requirements];
    panels[0].setAttribute("data-mobile-panel", "chat");
    panels[1].setAttribute("data-mobile-panel", "properties");
    panels[2].setAttribute("data-mobile-panel", "requirements");

    const store = new Map();
    const sessionStorage = {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
        removeItem: (k) => store.delete(k),
    };

    const documentMock = {
        body: new MockEl("body"),
        createElement: (tag) => new MockEl(tag),
        createTextNode: (t) => { const n = new MockEl(null); n.type = "text"; n._text = String(t); return n; },
        createDocumentFragment: () => { const f = new MockEl(null); f.type = "fragment"; return f; },
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: (sel) => {
            if (sel === ".mobile-tab") return tabs;
            if (sel === "[data-mobile-panel]") return panels;
            return [];
        },
    };

    let fetchImpl = async () => ({ ok: true, status: 200, json: async () => ({}) });
    let audioStopped = 0;
    class MockAudio {
        constructor() { this.paused = false; this.currentTime = 0; }
        pause() { this.paused = true; audioStopped += 1; }
        play() { return Promise.resolve(); }
        addEventListener() {}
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
        tabs,
        panels,
        sessionStorage,
        setFetch: (fn) => { fetchImpl = fn; },
        setConfirm: (fn) => { ctx.window.confirm = fn; },
        getAudioStopped: () => audioStopped,
        runInVm: (code) => vm.runInContext(code, ctx),
    };
}

function jsonResp(status, body) {
    return {
        ok: status >= 200 && status < 300,
        status,
        json: async () => body,
    };
}

describe("Phase 7B Workspace & Session Lifecycle (Scenarios A-P)", () => {
    test("A: fresh conversation creates one session and keeps welcome state", async () => {
        const h = createHarness();
        const calls = [];
        h.setFetch(async (url, opts) => {
            calls.push({ url, method: (opts && opts.method) || "GET" });
            return jsonResp(201, { session_id: "sess-a", channel: "browser_text", created_at: "2026-12-17T10:00:00Z" });
        });

        await h.exports.initializeConversation();
        assert.equal(h.sessionStorage.getItem("session_id"), "sess-a");
        assert.equal(calls.length, 1);
        assert.equal(calls[0].url, "/api/conversations");
        assert.equal(h.elements.welcome.hidden, false);
    });

    test("B: existing session restores visible messages, requirements, and latest batch without agent/provider calls", async () => {
        const h = createHarness();
        h.sessionStorage.setItem("session_id", "sess-b");
        const calls = [];
        h.setFetch(async (url) => {
            calls.push(url);
            if (url.endsWith("/messages")) {
                return jsonResp(200, [
                    { turn_id: 1, role: "customer", content: "2 BHK in Whitefield", created_at: "2026-12-17T10:00:00Z" },
                    { turn_id: 1, role: "tool", content: "{\"secret\":\"audit\"}", created_at: "2026-12-17T10:00:01Z" },
                    { turn_id: 1, role: "assistant", content: "Here are 2 BHK options.", created_at: "2026-12-17T10:00:02Z" },
                ]);
            }
            if (url.endsWith("/state")) {
                return jsonResp(200, {
                    session_id: "sess-b",
                    channel: "browser_text",
                    created_at: "2026-12-17T10:00:00Z",
                    requirements: { location: "Whitefield", configuration: "2 BHK", budget_max: 9000000 },
                    matched_properties: [{ property_id: 11, project_name: "Restored Tower", location: "Whitefield", property_type: "Apartment", is_synthetic: true, source_name: "synthetic", created_at: "2026-12-17T10:00:00Z", updated_at: "2026-12-17T10:00:00Z" }],
                    live_listings: [],
                    match_summaries: {},
                    search_outcome: { status: "ok", inventory: "demo", turn_id: 1, is_previous: false, referenceable: true },
                });
            }
            throw new Error(`Unexpected call: ${url}`);
        });

        await h.exports.initializeConversation();
        assert.equal(calls.some((u) => u.includes("/agent/turn")), false);
        assert.equal(h.elements.chat.childElementCount, 2);
        assert.ok(!h.elements.chat.textContent.includes("audit"));
        assert.ok(h.elements["requirements-list"].textContent.includes("Whitefield"));
        assert.ok(h.elements["properties-list"].textContent.includes("Restored Tower"));
    });

    test("C: invalid stored session (404) clears storage and creates fresh conversation", async () => {
        const h = createHarness();
        h.sessionStorage.setItem("session_id", "stale-404");
        h.setFetch(async (url, opts) => {
            if (url.includes("/messages") || url.includes("/state")) return jsonResp(404, { detail: "Not found" });
            if (url === "/api/conversations" && opts.method === "POST") {
                return jsonResp(201, { session_id: "fresh-1", channel: "browser_text", created_at: "2026-12-17T10:00:00Z" });
            }
            return jsonResp(500, {});
        });

        await h.exports.initializeConversation();
        assert.equal(h.sessionStorage.getItem("session_id"), "fresh-1");
        assert.equal(h.elements.welcome.hidden, false);
    });

    test("D: transient restoration failure preserves sessionId and shows retry banner", async () => {
        const h = createHarness();
        h.sessionStorage.setItem("session_id", "keep-me");
        h.setFetch(async () => jsonResp(503, { detail: "Temporary error" }));

        await h.exports.initializeConversation();
        assert.equal(h.sessionStorage.getItem("session_id"), "keep-me");
        assert.equal(h.elements["session-banner"].hidden, false);
        assert.ok(h.elements["conn-status"].textContent.includes("Reconnect"));
    });

    test("E & F: New Conversation clears UI on success and preserves session on failure", async () => {
        const h = createHarness();
        h.sessionStorage.setItem("session_id", "orig-1");
        h.setFetch(async (url) => {
            if (url.endsWith("/messages")) return jsonResp(200, [{ turn_id: 1, role: "customer", content: "Hi", created_at: "2026-12-17T10:00:00Z" }]);
            if (url.endsWith("/state")) return jsonResp(200, { session_id: "orig-1", channel: "browser_text", created_at: "2026-12-17T10:00:00Z", requirements: { location: "Delhi" }, matched_properties: [], live_listings: [], match_summaries: {}, search_outcome: { status: "no_search" } });
            return jsonResp(500, {});
        });
        await h.exports.initializeConversation();

        // F: creation fails -> preserve orig-1
        const failed = await h.exports.startNewConversation({ skipConfirm: true });
        assert.equal(failed, false);
        assert.equal(h.sessionStorage.getItem("session_id"), "orig-1");
        assert.equal(h.elements.chat.childElementCount, 1);

        // E: creation succeeds -> clear UI, set new-2
        h.setFetch(async () => jsonResp(201, { session_id: "new-2", channel: "browser_text", created_at: "2026-12-17T10:00:00Z" }));
        const ok = await h.exports.startNewConversation({ skipConfirm: true });
        assert.equal(ok, true);
        assert.equal(h.sessionStorage.getItem("session_id"), "new-2");
        assert.equal(h.elements.chat.childElementCount, 0);
        assert.equal(h.elements.welcome.hidden, false);
    });

    test("G: stale asynchronous response from previous session cannot mutate new session", async () => {
        const h = createHarness();
        let resolveTurn;
        h.setFetch(async (url) => {
            if (url === "/api/conversations") return jsonResp(201, { session_id: "s1", channel: "browser_text", created_at: "2026-12-17T10:00:00Z" });
            return new Promise((r) => { resolveTurn = r; });
        });
        await h.exports.initializeConversation();
        const pending = h.exports.sendMessage("Old query");
        h.runInVm("busy = false; sessionGeneration += 1; resetConversationUI();");
        resolveTurn(jsonResp(200, { session_id: "s1", turn_id: 1, reply: "STALE REPLY", requirements: {}, matched_properties: [], live_listings: [], search_outcome: { status: "no_search" } }));
        await pending;
        assert.ok(!h.elements.chat.textContent.includes("STALE REPLY"));
    });

    test("H, I & J: property preservation on non-search, empty/failed handling, and cache-first replacement", () => {
        const h = createHarness();
        // J / initial search
        h.exports.applyRecommendationState({
            matched_properties: [{ property_id: 1, project_name: "Alpha", location: "BLR", property_type: "Apt", is_synthetic: true, source_name: "synthetic" }],
            live_listings: [],
            search_outcome: { status: "ok", inventory: "demo", is_previous: false },
        });
        assert.ok(h.elements["properties-list"].textContent.includes("Alpha"));

        // H: non-search follow-up preserves Alpha
        h.exports.applyRecommendationState({
            matched_properties: [],
            live_listings: [],
            search_outcome: { status: "no_search" },
        });
        assert.ok(h.elements["properties-list"].textContent.includes("Alpha"));

        // I (failed): keeps Alpha with previous-results banner
        h.exports.applyRecommendationState({
            matched_properties: [],
            live_listings: [],
            search_outcome: { status: "failed", inventory: "demo", is_previous: true, message: "Timeout" },
        });
        assert.ok(h.elements["properties-list"].textContent.includes("Alpha"));
        assert.equal(h.elements["properties-status"].hidden, false);
        assert.ok(h.elements["properties-status"].textContent.includes("previous"));

        // I (empty): clears Alpha and shows accurate empty message
        h.exports.applyRecommendationState({
            matched_properties: [],
            live_listings: [],
            search_outcome: { status: "empty", inventory: "demo", message: "No properties matched." },
        });
        assert.equal(h.elements["properties-list"].childElementCount, 0);
        assert.ok(h.elements["properties-empty"].textContent.includes("No properties matched."));
    });

    test("K & L: renders all 10 requirements fields with INR and suppresses misleading callback card", () => {
        const h = createHarness();
        h.exports.renderRequirements({
            location: "Whitefield",
            property_type: "Apartment",
            configuration: "2 BHK",
            budget_min: 5000000,
            budget_max: 9000000,
            possession_before: "2027-06-01",
            availability: "available",
            purchase_timeline: "within_3_months",
            visit_readiness: "ready_this_week",
            contact_preference: "phone",
        });
        const text = h.elements["requirements-list"].textContent;
        assert.ok(text.includes("Whitefield"));
        assert.ok(text.includes("within_3_months"));
        assert.ok(text.includes("ready_this_week"));
        assert.ok(text.includes("phone"));
        assert.ok(text.includes("₹"));

        // L: callback card suppressed
        assert.equal(h.exports.createCallbackCard({ intent: "callback_request", next_action: { action: "await_user" } }), null);
    });

    test("M & N: blocks duplicate/overlapping submissions and coordinates voice playback", async () => {
        const h = createHarness();
        h.runInVm("sessionId = 's1'; currentAudio = new Audio(); playbackState = 'playing';");
        let turnCalls = 0;
        let resolveSlow;
        h.setFetch(async (url) => {
            if (url === "/api/agent/turn") {
                turnCalls += 1;
                return new Promise((r) => { resolveSlow = r; });
            }
            return jsonResp(503, {});
        });

        const first = h.exports.sendMessage("First");
        const second = await h.exports.sendMessage("Duplicate");
        assert.equal(second, null);
        assert.equal(turnCalls, 1);
        assert.equal(h.getAudioStopped() >= 1, true);

        // N: cannot start listening while busy
        await h.exports.startListening();
        assert.equal(h.runInVm("voiceState"), "idle");

        resolveSlow(jsonResp(502, { detail: "Down" }));
        await first;
        // 502 is not retried automatically
        assert.equal(turnCalls, 1);
    });

    test("O & P: XSS safety, mobile tab switching, and CSS accessibility markers", () => {
        const h = createHarness();
        const card = h.exports.createLiveListingCard({
            title: "<img src=x onerror=alert(1)>",
            url: "javascript:alert(2)",
        });
        assert.ok(card.textContent.includes("<img src=x onerror=alert(1)>"));
        assert.equal(card.childNodes.filter((n) => n.tagName === "a").length, 0);

        h.exports.switchMobilePanel("properties");
        assert.equal(h.tabs[1].getAttribute("aria-selected"), "true");
        assert.equal(h.tabs[0].getAttribute("aria-selected"), "false");

        const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
        const css = fs.readFileSync(path.join(__dirname, "..", "css", "styles.css"), "utf8");
        assert.ok(html.includes('class="skip-link"'));
        assert.ok(html.includes('role="tablist"'));
        assert.ok(css.includes("prefers-reduced-motion"));
        assert.ok(css.includes("--color-teal-deep"));
    });
});
