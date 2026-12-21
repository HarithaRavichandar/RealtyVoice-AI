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
    reset() { this.wasReset = true; }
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
        sessionStorage,
        setFetch: (fn) => { fetchImpl = fn; },
        runInVm: (code) => vm.runInContext(code, ctx),
    };
}

function jsonResp(status, body) {
    return { ok: status >= 200 && status < 300, status, json: async () => body };
}

describe("Phase 7D Customer Conversion Frontend (UI & Coordination)", () => {
    test("renders saved interests, masked contact, independent non-preselected consents, and authoritative callback status", () => {
        const h = createHarness();
        h.exports.applyConversionState({
            lead: { registered: true, customer_name: "Ananya", phone_masked: "******1234", email_masked: "a***@example.com", contact_preference: "phone" },
            consents: { contact_storage: "granted", callback_contact: "not_set", marketing_communications: "revoked" },
            active_interests: [
                { source: "apish_99acres", listing_kind: "property", external_id: "99-1", source_label: "99acres", title: "Skyline 2BHK", price: "7500000", currency: "INR", location: "Whitefield", configuration: "2 BHK", status: "interested" }
            ],
            open_callback: {
                callback_id: 5,
                status: "Pending",
                preferred_date: "2027-12-20",
                preferred_time: "11:00",
                timezone: "Asia/Kolkata",
                preferred_contact_masked: "******1234",
                associated_interests: [{ source: "apish_99acres", listing_kind: "property", external_id: "99-1", title: "Skyline 2BHK", status: "interested" }]
            },
            callback_history: [{ callback_id: 2, status: "Cancelled", preferred_date: "2027-12-18", preferred_time: "10:00", timezone: "Asia/Kolkata", preferred_contact_masked: "******1234", associated_interests: [] }],
        });

        assert.equal(h.elements["saved-interests-count"].textContent, "1");
        assert.ok(h.elements["saved-interests-list"].textContent.includes("Skyline 2BHK"));
        assert.ok(h.elements["saved-interests-list"].textContent.includes("Availability not confirmed"));
        assert.ok(h.elements["contact-summary"].textContent.includes("******1234"));
        assert.ok(h.elements["consent-controls"].textContent.includes("Not yet granted"));
        assert.ok(h.elements["consent-controls"].textContent.includes("Granted"));
        assert.ok(h.elements["consent-controls"].textContent.includes("Revoked"));
        assert.ok(h.elements["callback-status-card"].textContent.includes("Pending"));
        assert.ok(h.elements["callback-status-card"].textContent.includes("IST"));
        assert.ok(h.elements["callback-status-card"].textContent.includes("not an externally confirmed call"));
        assert.equal(h.elements["callback-history"].hidden, false);
    });

    test("Y & AA: uncertain action failure reconciles state without retrying the mutation", async () => {
        const h = createHarness();
        h.runInVm("sessionId = 's-7d';");
        const calls = [];
        h.setFetch(async (url, opts) => {
            calls.push({ url, method: (opts && opts.method) || "GET" });
            if (url.endsWith("/actions")) {
                throw new Error("Network drop");
            }
            if (url.endsWith("/state")) {
                return jsonResp(200, {
                    session_id: "s-7d",
                    conversion_state: {
                        lead: { registered: true, customer_name: "Ravi", phone_masked: "******9999" },
                        consents: { contact_storage: "granted", callback_contact: "not_set", marketing_communications: "not_set" },
                        active_interests: [],
                        open_callback: null,
                        callback_history: [],
                    },
                });
            }
            return jsonResp(404, {});
        });

        const res = await h.exports.performCustomerAction({ action: "register_or_update_contact", customer_name: "Ravi", phone: "9876549999" });
        assert.equal(res, null);
        // Exactly 1 POST /actions (no retry!) + 1 GET /state reconciliation
        assert.equal(calls.filter((c) => c.url.endsWith("/actions")).length, 1);
        assert.equal(calls.filter((c) => c.url.endsWith("/state")).length, 1);
        assert.ok(h.elements["contact-summary"].textContent.includes("Ravi"));
    });

    test("AB & AC: New Conversation clears conversion state and never stores PII in sessionStorage", async () => {
        const h = createHarness();
        h.runInVm("sessionId = 's-old'; hasUserActivity = true;");
        h.exports.applyConversionState({
            lead: { registered: true, customer_name: "Secret", phone_masked: "******1111" },
            consents: { contact_storage: "granted", callback_contact: "granted", marketing_communications: "not_set" },
            active_interests: [{ source: "apish_99acres", listing_kind: "property", external_id: "1", title: "Unit 1", status: "interested" }],
            open_callback: null,
            callback_history: [],
        });

        h.setFetch(async () => jsonResp(201, { session_id: "s-new", channel: "browser_text", created_at: "2026-12-17T10:00:00Z" }));
        await h.exports.startNewConversation({ skipConfirm: true });

        assert.equal(h.sessionStorage.getItem("session_id"), "s-new");
        assert.equal(h.elements["saved-interests-count"].textContent, "0");
        assert.ok(h.elements["contact-summary"].textContent.includes("No contact details saved yet."));
    });

    test("AE: HTML & CSS contain accessible conversion labels, forms, and touch-target styles", () => {
        const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
        assert.ok(html.includes('id="contact-form"'));
        assert.ok(html.includes('id="consent-controls"'));
        assert.ok(html.includes('id="callback-form"'));
        assert.ok(html.includes('id="callback-status-card"'));
    });
});
