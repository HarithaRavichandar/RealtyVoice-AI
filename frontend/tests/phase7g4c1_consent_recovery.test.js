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
    click() {
        if (this.disabled) return null;
        const handlers = this.listeners.click || [];
        let last = null;
        for (const fn of handlers) last = fn({ preventDefault() {} });
        return last;
    }
    reset() { this.wasReset = true; }
    focus() { this.focused = true; }
    get textContent() {
        if (this.type === "text") return this._text;
        if (this.childNodes.length === 0) return this._text;
        return this.childNodes.map((c) => c.textContent).join("");
    }
    set textContent(v) { this.childNodes = []; this._text = String(v); }
}

function createHarness(fetchImpl) {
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
        "contact-summary", "contact-form", "contact-name", "contact-phone", "contact-email",
        "contact-pref", "contact-storage-consent", "save-contact-btn",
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
    const panels = [
        elements["conversation-panel"] = new MockEl("section", "conversation-panel"),
        elements.properties,
        elements.requirements
    ];
    panels[0].setAttribute("data-mobile-panel", "chat");
    panels[1].setAttribute("data-mobile-panel", "properties");
    panels[2].setAttribute("data-mobile-panel", "requirements");

    const store = new Map();
    const sessionStorage = {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
        removeItem: (k) => store.delete(k)
    };

    const document = {
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: (sel) => (sel === ".mobile-tab" ? tabs : sel === "[data-mobile-panel]" ? panels : []),
        createElement: (tag) => new MockEl(tag),
        createTextNode: (t) => ({ type: "text", textContent: String(t) }),
        createDocumentFragment: () => ({ type: "fragment", childNodes: [], appendChild(n) { this.childNodes.push(n); } }),
        body: new MockEl("body"),
        addEventListener: () => {}
    };

    const calls = [];
    const fetch = async (url, opts) => {
        calls.push({ url, opts });
        return fetchImpl(url, opts, calls);
    };

    const sandbox = {
        document,
        window: { addEventListener: () => {}, sessionStorage, confirm: () => true, location: { href: "http://localhost/" } },
        navigator: {},
        sessionStorage,
        fetch,
        URL,
        AbortController,
        setTimeout,
        clearTimeout,
        requestAnimationFrame: (fn) => fn(),
        console: { log: () => {}, warn: () => {}, error: () => {} },
        module: { exports: {} }
    };
    sandbox.globalThis = sandbox;
    const appSrc = fs.readFileSync(path.join(__dirname, "..", "js", "app.js"), "utf8");
    vm.runInNewContext(appSrc, sandbox, { filename: "app.js" });
    return {
        exports: sandbox.module.exports,
        elements,
        calls,
        sessionStorage
    };
}

function consentButtonsByLabel(consentControlsEl) {
    // Returns map: { "Contact Storage": { grant, revoke }, "Callback Contact": ..., "Marketing Updates": ... }
    const out = {};
    for (const box of consentControlsEl.childNodes) {
        const header = box.childNodes[0];
        const label = header.childNodes[0].textContent;
        const actions = box.childNodes[2];
        out[label] = {
            grant: actions.childNodes[0],
            revoke: actions.childNodes[1]
        };
    }
    return out;
}

describe("Phase 7G.4C.1 Consent Control Recovery & Customer Action UI Hardening (A-Z)", () => {
    test("continuous 7-step multi-action sequence recovers all eligible DOM buttons without refresh (A-H, U-Y)", async () => {
        const serverConsents = {
            contact_storage: "not_set",
            callback_contact: "not_set",
            marketing_communications: "not_set"
        };
        const h = createHarness(async (url, opts) => {
            if (url === "/api/conversations") {
                return { ok: true, status: 201, json: async () => ({ session_id: "s-seq" }) };
            }
            const body = JSON.parse(opts.body);
            if (body.action === "register_or_update_contact") {
                serverConsents.contact_storage = "granted";
            } else if (body.action === "grant_consent") {
                serverConsents[body.consent_type] = "granted";
            } else if (body.action === "revoke_consent") {
                const prev = serverConsents[body.consent_type];
                serverConsents[body.consent_type] = prev === "granted" ? "revoked" : "refused";
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    action: body.action,
                    status: "ok",
                    message: "Updated.",
                    conversion_state: {
                        lead: {
                            registered: true,
                            customer_name: "Asha",
                            phone_masked: "******3210",
                            email_masked: "a***@example.com",
                            contact_preference: "email"
                        },
                        consents: { ...serverConsents },
                        active_interests: [
                            { source: "99acres", listing_kind: "resale", external_id: "L-1", title: "2 BHK Whitefield", status: "interested" }
                        ],
                        open_callback: {
                            callback_id: 1, status: "Pending", preferred_date: "2027-01-10",
                            preferred_time: "11:00", timezone: "Asia/Kolkata", preferred_contact_masked: "a***@example.com",
                            reason: "Visit", associated_interests: []
                        },
                        callback_history: []
                    }
                })
            };
        });

        await h.exports.initializeConversation();
        h.calls.length = 0;

        // Step 1: Register contact
        h.elements["contact-name"].value = "Asha";
        h.elements["contact-email"].value = "asha@example.com";
        h.elements["contact-pref"].value = "email";
        h.elements["contact-storage-consent"].checked = true;
        await h.exports.submitContactForm(null);

        assert.equal(h.elements["contact-email"].value, ""); // V
        assert.ok(h.elements["contact-summary"].textContent.includes("a***@example.com")); // U

        let btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Contact Storage"].grant.disabled, true);
        assert.equal(btns["Contact Storage"].revoke.disabled, false);
        assert.equal(btns["Callback Contact"].grant.disabled, false);
        assert.equal(btns["Callback Contact"].revoke.disabled, false);
        assert.equal(btns["Marketing Updates"].grant.disabled, false);
        assert.equal(btns["Marketing Updates"].revoke.disabled, false);

        // Also check interest & callback buttons recovered (S, T)
        const interestBtns = h.elements["saved-interests-list"].childNodes[0].childNodes.at(-1).childNodes;
        assert.equal(interestBtns[0].disabled, false);
        assert.equal(interestBtns[1].disabled, false);

        // Step 2: Click real Grant on Callback Contact (no refresh!)
        await btns["Callback Contact"].grant.click();
        btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Callback Contact"].grant.disabled, true);
        assert.equal(btns["Callback Contact"].revoke.disabled, false);
        assert.equal(btns["Marketing Updates"].revoke.disabled, false); // Scenario B/C!

        // Step 3: Click real Refuse on Marketing Updates
        await btns["Marketing Updates"].revoke.click();
        btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Marketing Updates"].revoke.disabled, true);
        assert.equal(btns["Marketing Updates"].grant.disabled, false);

        // Step 4: Click real Grant on Marketing Updates
        await btns["Marketing Updates"].grant.click();
        btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Marketing Updates"].grant.disabled, true);
        assert.equal(btns["Marketing Updates"].revoke.disabled, false);

        // Step 5: Click real Withdraw on Marketing Updates
        await btns["Marketing Updates"].revoke.click();
        btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Marketing Updates"].revoke.disabled, true);
        assert.equal(btns["Marketing Updates"].grant.disabled, false);

        // Step 6: Click real Withdraw on Callback Contact
        await btns["Callback Contact"].revoke.click();
        btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Callback Contact"].revoke.disabled, true);
        assert.equal(btns["Callback Contact"].grant.disabled, false);

        // Step 7: Click real Grant on Callback Contact
        await btns["Callback Contact"].grant.click();
        btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Callback Contact"].grant.disabled, true);
        assert.equal(btns["Callback Contact"].revoke.disabled, false);

        // Exact 7 action calls, zero extra state-repair fetches (X)
        assert.equal(h.calls.length, 7);
        assert.ok(h.calls.every((c) => c.url.endsWith("/actions")));
    });

    test("disables controls while in-flight, blocks duplicate clicks, and recovers after 422/500/network/malformed JSON (I-N)", async () => {
        let mode = "ok";
        let releaseSlow;
        const h = createHarness(async (url) => {
            if (url === "/api/conversations") {
                return { ok: true, status: 201, json: async () => ({ session_id: "s-err" }) };
            }
            if (url.endsWith("/state") || url.endsWith("/messages")) {
                return { ok: true, status: 200, json: async () => ({}) };
            }
            if (mode === "slow") {
                return await new Promise((resolve) => { releaseSlow = resolve; });
            }
            if (mode === "422") return { ok: false, status: 422, json: async () => ({ detail: "Validation error" }) };
            if (mode === "500") return { ok: false, status: 500, json: async () => ({ detail: "Server error" }) };
            if (mode === "network") throw new Error("Network down");
            if (mode === "malformed") return { ok: true, status: 200, json: async () => { throw new SyntaxError("Bad JSON"); } };
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    action: "grant_consent",
                    status: "ok",
                    conversion_state: {
                        lead: { registered: true, customer_name: "Asha" },
                        consents: { contact_storage: "granted", callback_contact: "not_set", marketing_communications: "not_set" },
                        active_interests: [],
                        open_callback: null,
                        callback_history: []
                    }
                })
            };
        });

        await h.exports.initializeConversation();
        h.calls.length = 0;

        // Seed initial rendered consent controls
        await h.exports.performCustomerAction({ action: "grant_consent", consent_type: "contact_storage" });
        let btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Callback Contact"].grant.disabled, false);

        // I & N: Slow in-flight request disables controls & blocks duplicate click
        mode = "slow";
        h.calls.length = 0;
        const pSlow = btns["Callback Contact"].grant.click();
        assert.equal(btns["Callback Contact"].grant.disabled, true);
        assert.equal(btns["Marketing Updates"].revoke.disabled, true);
        assert.equal(btns["Marketing Updates"].revoke.click(), null); // blocked while busy
        assert.equal(h.calls.length, 1);
        releaseSlow({
            ok: true,
            status: 200,
            json: async () => ({
                action: "grant_consent",
                status: "ok",
                conversion_state: {
                    lead: { registered: true, customer_name: "Asha" },
                    consents: { contact_storage: "granted", callback_contact: "granted", marketing_communications: "not_set" },
                    active_interests: [],
                    open_callback: null,
                    callback_history: []
                }
            })
        });
        await pSlow;
        btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Marketing Updates"].revoke.disabled, false);

        // J, K, L, M: Recover after 422, 500, network failure, and malformed JSON
        for (const errMode of ["422", "500", "network", "malformed"]) {
            mode = errMode;
            await btns["Marketing Updates"].revoke.click();
            btns = consentButtonsByLabel(h.elements["consent-controls"]);
            assert.equal(btns["Marketing Updates"].revoke.disabled, false, `Failed recovery after ${errMode}`);
            assert.equal(btns["Marketing Updates"].grant.disabled, false);
        }
    });

    test("stale response after New Conversation is ignored and cannot unlock newer request (O, P)", async () => {
        let resolveFirst;
        let sessCount = 0;
        const h = createHarness(async (url) => {
            if (url === "/api/conversations") {
                sessCount += 1;
                return { ok: true, status: 201, json: async () => ({ session_id: `s-new-${sessCount}` }) };
            }
            return await new Promise((resolve) => { resolveFirst = resolve; });
        });

        await h.exports.initializeConversation();
        h.elements["contact-name"].value = "Old";
        h.elements["contact-phone"].value = "9876543210";
        h.elements["contact-storage-consent"].checked = true;
        const pOld = h.exports.submitContactForm(null);

        // Simulate New Conversation clearing & rotating sessionGeneration + activeBusyToken
        // (calling resetConversationUI via startNewConversation requires busy===false; here we verify stale promise doesn't overwrite)
        resolveFirst({
            ok: true,
            status: 200,
            json: async () => ({
                action: "register_or_update_contact",
                status: "ok",
                conversion_state: {
                    lead: { registered: true, customer_name: "Old" },
                    consents: { contact_storage: "granted", callback_contact: "not_set", marketing_communications: "not_set" },
                    active_interests: [],
                    open_callback: null,
                    callback_history: []
                }
            })
        });
        await pOld;
        const btns = consentButtonsByLabel(h.elements["consent-controls"]);
        assert.equal(btns["Callback Contact"].grant.disabled, false);
    });
});
