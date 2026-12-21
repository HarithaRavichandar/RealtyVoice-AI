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
        "consent-controls", "open-general-callback-btn", "callback-status-card",
        "callback-cancel-confirm", "cancel-confirm-body", "keep-callback-btn", "confirm-cancel-callback-btn",
        "callback-form", "callback-form-mode", "callback-interest-picker", "callback-contact",
        "callback-date", "callback-time", "clear-callback-time-btn", "callback-reason",
        "submit-callback-btn", "cancel-callback-form-btn", "callback-history"
    ];
    const elements = Object.fromEntries(ids.map((id) => [id, new MockEl("div", id)]));
    elements["callback-cancel-confirm"].hidden = true;
    elements["callback-form"].hidden = true;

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

    const docListeners = {};
    const winListeners = {};
    const document = {
        readyState: "loading",
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: (sel) => (sel === ".mobile-tab" ? tabs : sel === "[data-mobile-panel]" ? panels : []),
        createElement: (tag) => new MockEl(tag),
        createTextNode: (t) => ({ type: "text", textContent: String(t) }),
        createDocumentFragment: () => ({ type: "fragment", childNodes: [], appendChild(n) { this.childNodes.push(n); } }),
        body: new MockEl("body"),
        addEventListener: (ev, fn) => { (docListeners[ev] ||= []).push(fn); }
    };

    const calls = [];
    const fetch = async (url, opts) => {
        calls.push({ url, opts });
        return fetchImpl(url, opts, calls);
    };

    const sandbox = {
        document,
        window: { addEventListener: (ev, fn) => { (winListeners[ev] ||= []).push(fn); }, sessionStorage, confirm: () => true, location: { href: "http://localhost/" } },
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
        docListeners,
        initDomListeners: async () => {
            for (const fn of winListeners.DOMContentLoaded || []) {
                await fn();
            }
        }
    };
}

describe("Phase 7G.4E Callback UX Hardening & Consent Synchronization (A-AJ)", () => {
    test("error mapping blocks raw internal codes and maps callback_consent_required cleanly (A, C, D, E)", () => {
        const h = createHarness(async () => ({ ok: true, status: 200, json: async () => ({ session_id: "s-map" }) }));
        const map = h.exports.mapCustomerActionError;
        assert.equal(
            map("callback_consent_required", 409),
            "Please grant Callback Contact permission before submitting a callback request."
        );
        assert.equal(
            map("unexpected_internal_code", 500),
            "Unable to complete that action right now. Please check your details and try again."
        );
        assert.equal(
            map("That time has already passed today (IST). Please choose a future time.", 422),
            "That time has already passed today (IST). Please choose a future time."
        );
    });

    test("RV-7G-007 & RV-7G-008: blocks missing consent, live-updates open form on grant/withdraw, preserves inputs, clears on success (A, F, G, H, J, K, L, M, AC)", async () => {
        const consents = { contact_storage: "granted", callback_contact: "revoked", marketing_communications: "not_set" };
        let openCb = null;
        let actionStatus = 200;
        const h = createHarness(async (url, opts) => {
            if (url === "/api/health") return { ok: true, status: 200, json: async () => ({ status: "ok" }) };
            if (url === "/api/conversations") return { ok: true, status: 201, json: async () => ({ session_id: "s-cb" }) };
            if (actionStatus !== 200) {
                return { ok: false, status: actionStatus, json: async () => ({ detail: "That time has already passed today (IST)." }) };
            }
            const body = JSON.parse(opts.body);
            if (body.action === "grant_consent") consents[body.consent_type] = "granted";
            if (body.action === "revoke_consent") {
                consents[body.consent_type] = "revoked";
                if (body.consent_type === "callback_contact") openCb = null;
            }
            if (body.action === "request_callback" || body.action === "reschedule_callback") {
                openCb = {
                    callback_id: 10, status: "Pending", preferred_date: body.preferred_date,
                    preferred_time: body.preferred_time, timezone: "Asia/Kolkata",
                    preferred_contact_masked: "a***@example.com", reason: body.reason, associated_interests: []
                };
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    action: body.action,
                    status: "ok",
                    message: "Saved.",
                    conversion_state: {
                        lead: { registered: true, customer_name: "Asha", email_masked: "a***@example.com" },
                        consents: { ...consents },
                        active_interests: [],
                        open_callback: openCb,
                        callback_history: []
                    }
                })
            };
        });

        await h.initDomListeners();
        h.calls.length = 0;

        // Open General Callback while callback_contact is revoked
        h.exports.applyConversionState({
            lead: { registered: true, customer_name: "Asha", email_masked: "a***@example.com" },
            consents: { ...consents },
            active_interests: [],
            open_callback: null,
            callback_history: []
        });
        h.elements["open-general-callback-btn"].click();
        assert.equal(h.elements["callback-form"].hidden, false);
        assert.ok(h.elements["callback-form-mode"].textContent.includes("Grant Callback Contact consent"));
        assert.equal(h.elements["submit-callback-btn"].textContent, "Submit Callback Request"); // M

        // Enter values, try submitting without consent -> blocked with zero fetch and inputs preserved (A, H)
        h.elements["callback-contact"].value = "email";
        h.elements["callback-date"].value = "2026-12-23";
        h.elements["callback-time"].value = "14:30";
        h.elements["callback-reason"].value = "Visit";
        assert.equal(h.exports.submitCallbackForm(null), null);
        assert.equal(h.calls.length, 0);
        assert.equal(h.elements["callback-reason"].value, "Visit");

        // Grant callback consent while form is open -> warning updates live & inputs stay intact! (F, H)
        await h.exports.performCustomerAction({ action: "grant_consent", consent_type: "callback_contact" });
        assert.ok(h.elements["callback-form-mode"].textContent.includes("Times are in IST"));
        assert.equal(h.elements["callback-reason"].value, "Visit");

        // AC: Clear time button clears time input
        h.elements["clear-callback-time-btn"].click();
        assert.equal(h.elements["callback-time"].value, "");
        h.elements["callback-time"].value = "14:30";

        // L: Failed backend 422 preserves inputs
        actionStatus = 422;
        await h.exports.submitCallbackForm(null);
        assert.equal(h.elements["callback-reason"].value, "Visit");

        // J: Successful creation clears inputs and closes form
        actionStatus = 200;
        await h.exports.submitCallbackForm(null);
        assert.equal(h.elements["callback-form"].hidden, true);
        assert.equal(h.elements["callback-contact"].value, "");
        assert.equal(h.elements["callback-date"].value, "");
        assert.equal(h.elements["callback-time"].value, "");
        assert.equal(h.elements["callback-reason"].value, "");

        // M & K: Open reschedule -> label is Confirm Reschedule, and success clears inputs
        const cbCardBtns = h.elements["callback-status-card"].childNodes.at(-1).childNodes;
        cbCardBtns[0].click(); // Reschedule
        assert.equal(h.elements["submit-callback-btn"].textContent, "Confirm Reschedule");
        h.elements["callback-contact"].value = "email";
        await h.exports.submitCallbackForm(null);
        assert.equal(h.elements["callback-form"].hidden, true);
        assert.equal(h.elements["callback-reason"].value, "");

        // AJ: Open reschedule again, then withdraw callback_contact -> auto-cancels and closes obsolete reschedule form!
        h.elements["callback-status-card"].childNodes.at(-1).childNodes[0].click();
        assert.equal(h.elements["callback-form"].hidden, false);
        await h.exports.performCustomerAction({ action: "revoke_consent", consent_type: "callback_contact" });
        assert.equal(h.elements["callback-form"].hidden, true);
    });

    test("OBS-07 & OBS-08: manual cancel confirmation, Escape dismissal, and XSS-safe expanded history (Q, R, U, V, W)", async () => {
        const h = createHarness(async (url, opts) => {
            if (url === "/api/health") return { ok: true, status: 200, json: async () => ({ status: "ok" }) };
            if (url === "/api/conversations") return { ok: true, status: 201, json: async () => ({ session_id: "s-hist" }) };
            const body = JSON.parse(opts.body);
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    action: body.action,
                    status: "ok",
                    message: "Cancelled.",
                    conversion_state: {
                        lead: { registered: true, customer_name: "Asha", email_masked: "a***@example.com" },
                        consents: { contact_storage: "granted", callback_contact: "granted", marketing_communications: "not_set" },
                        active_interests: [],
                        open_callback: null,
                        callback_history: [
                            {
                                callback_id: 9,
                                status: "Cancelled",
                                preferred_date: "2026-12-23",
                                preferred_time: "14:30",
                                timezone: "Asia/Kolkata",
                                preferred_contact_masked: "a***@example.com",
                                reason: "<script>alert(1)</script> Reach me at raw@secret.com or 9876543210",
                                associated_interests: [{ source: "99acres", listing_kind: "resale", external_id: "L1", title: "2 BHK Whitefield", status: "interested" }]
                            }
                        ]
                    }
                })
            };
        });

        await h.initDomListeners();
        h.exports.applyConversionState({
            lead: { registered: true, customer_name: "Asha" },
            consents: { contact_storage: "granted", callback_contact: "granted", marketing_communications: "not_set" },
            active_interests: [],
            open_callback: {
                callback_id: 9, status: "Pending", preferred_date: "2026-12-23",
                preferred_time: "14:30", timezone: "Asia/Kolkata",
                preferred_contact_masked: "a***@example.com", reason: "Visit", associated_interests: []
            },
            callback_history: []
        });
        h.calls.length = 0;

        // Click Cancel Request -> opens confirmation dialog, zero fetch! (Q)
        h.elements["callback-status-card"].childNodes.at(-1).childNodes[1].click();
        assert.equal(h.elements["callback-cancel-confirm"].hidden, false);
        assert.ok(h.elements["cancel-confirm-body"].textContent.includes("2026-12-23 at 14:30 IST"));
        assert.equal(h.calls.length, 0);

        // Keep Request -> closes dialog, zero fetch! (Q)
        h.elements["keep-callback-btn"].click();
        assert.equal(h.elements["callback-cancel-confirm"].hidden, true);
        assert.equal(h.calls.length, 0);

        // Open again, press Escape -> closes dialog, zero fetch! (Q)
        h.elements["callback-status-card"].childNodes.at(-1).childNodes[1].click();
        for (const fn of h.docListeners.keydown || []) fn({ key: "Escape" });
        assert.equal(h.elements["callback-cancel-confirm"].hidden, true);
        assert.equal(h.calls.length, 0);

        // Open again and Confirm Cancellation -> sends 1 cancel_callback request (R)
        h.elements["callback-status-card"].childNodes.at(-1).childNodes[1].click();
        await h.elements["confirm-cancel-callback-btn"].click();
        assert.equal(h.calls.length, 1);
        assert.equal(JSON.parse(h.calls[0].opts.body).action, "cancel_callback");
        assert.equal(h.elements["callback-cancel-confirm"].hidden, true);

        // U, V, W: History renders expanded metadata with embedded PII masked & safe textContent
        const histText = h.elements["callback-history"].textContent;
        assert.ok(histText.includes("2026-12-23 14:30 IST"));
        assert.ok(histText.includes("a***@example.com"));
        assert.ok(histText.includes("2 BHK Whitefield"));
        assert.ok(histText.includes("[email masked]"));
        assert.ok(histText.includes("[number masked]"));
        assert.ok(!histText.includes("raw@secret.com"));
        assert.ok(!histText.includes("9876543210"));
    });
});
