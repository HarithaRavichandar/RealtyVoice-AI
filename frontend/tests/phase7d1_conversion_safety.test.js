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

function createHarness() {
    const ids = [
        "conn-status", "send-btn", "msg-input", "chat", "welcome",
        "requirements", "requirements-list", "requirements-empty", "edit-req-btn",
        "properties", "properties-list", "properties-empty", "properties-status",
        "properties-badge", "properties-batch-header", "provider-coverage",
        "compare-bar", "compare-status", "compare-selected-btn", "clear-compare-btn",
        "pagination-controls", "show-more-btn", "pagination-status",
        "new-chat-btn", "session-banner", "session-banner-text", "session-retry-btn", "tab-properties-count",
        "mic-btn", "voice-status", "playback-controls", "playback-label",
        "pause-btn", "replay-btn", "stop-btn", "handsfree-toggle",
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
    const documentMock = {
        body: new MockEl("body"),
        createElement: (tag) => {
            const el = new MockEl(tag);
            if (tag === "div") toasts.push(el);
            return el;
        },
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
        Audio: class { pause() {} play() { return Promise.resolve(); } addEventListener() {} },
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
        toasts,
        setFetch: (fn) => { fetchImpl = fn; },
        runInVm: (code) => vm.runInContext(code, ctx),
    };
}

describe("Phase 7D.1 Safety Verification (Frontend)", () => {
    test("live card without canonical_source disables persistent interest & callback buttons", () => {
        const h = createHarness();
        const card = h.exports.createLiveListingCard(
            { listing_id: "L-1", listing_kind: "property", source: "99acres listings fetched through API.SH", title: "No Canon" },
            1,
            { showActions: true, referenceable: true }
        );
        const btns = [];
        const walk = (n) => {
            if (n.tagName === "button") btns.push(n);
            (n.childNodes || []).forEach(walk);
        };
        walk(card);
        const interestBtn = btns.find((b) => b.textContent.includes("Interested"));
        assert.equal(interestBtn.disabled, true);
    });

    test("reconciliation failure communicates uncertain outcome, preserves state, and never retries", async () => {
        const h = createHarness();
        h.runInVm("sessionId = 's-rec';");
        h.exports.applyConversionState({
            lead: { registered: true, customer_name: "Priya", phone_masked: "******4321" },
            consents: { contact_storage: "granted", callback_contact: "not_set", marketing_communications: "not_set" },
            active_interests: [],
            open_callback: null,
            callback_history: [],
        });

        let actionCalls = 0;
        h.setFetch(async (url) => {
            if (url.endsWith("/actions")) {
                actionCalls += 1;
                throw new Error("Timeout");
            }
            return { ok: false, status: 503, json: async () => ({}) };
        });

        const res = await h.exports.performCustomerAction({ action: "grant_consent", consent_type: "callback_contact" });
        assert.equal(res, null);
        assert.equal(actionCalls, 1);
        assert.ok(h.elements["contact-summary"].textContent.includes("Priya"));
        assert.ok(h.toasts.some((t) => t.textContent.includes("could not be verified")));
    });

    test("stale response after sessionGeneration change is ignored and repeated click while busy is blocked", async () => {
        const h = createHarness();
        h.runInVm("sessionId = 's-old';");
        let resolveFirst;
        let actionCalls = 0;
        h.setFetch(async () => {
            actionCalls += 1;
            return new Promise((r) => { resolveFirst = r; });
        });

        const p1 = h.exports.performCustomerAction({ action: "grant_consent", consent_type: "contact_storage" });
        const p2 = await h.exports.performCustomerAction({ action: "grant_consent", consent_type: "callback_contact" });
        assert.equal(p2, null);
        assert.equal(actionCalls, 1);

        h.runInVm("sessionGeneration += 1;");
        resolveFirst({
            ok: true,
            status: 200,
            json: async () => ({
                session_id: "s-old",
                action: "grant_consent",
                status: "ok",
                message: "STALE_CONFIRM",
                conversion_state: { lead: { registered: true, customer_name: "STALE_LEAD" }, consents: {}, active_interests: [], open_callback: null, callback_history: [] },
            }),
        });
        await p1;
        assert.ok(!h.elements["contact-summary"].textContent.includes("STALE_LEAD"));
    });
});
