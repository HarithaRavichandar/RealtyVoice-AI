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
        this.style = { removeProperty() {}, setProperty() {} };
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
    get children() { return this.childNodes.filter((n) => n.tagName); }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return this.attributes[k] ?? null; }
    removeAttribute(k) { if (k === "hidden") this.hidden = false; delete this.attributes[k]; }
    appendChild(n) {
        if (n && typeof n === "object") { n.parentNode = this; this.childNodes.push(n); }
        return n;
    }
    removeChild(n) {
        const idx = this.childNodes.indexOf(n);
        if (idx >= 0) this.childNodes.splice(idx, 1);
        return n;
    }
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
    replaceChildren(...nodes) { this.childNodes = []; nodes.forEach((n) => this.appendChild(n)); }
    addEventListener(evt, fn) { (this.listeners[evt] = this.listeners[evt] || []).push(fn); }
    dispatchEvent(evt) {
        (this.listeners[evt.type] || []).forEach((fn) => fn(evt));
    }
    set textContent(v) { this._text = String(v); this.childNodes = []; }
    get textContent() {
        return this._text + this.childNodes.map((n) => (typeof n === "string" ? n : n.textContent)).join("");
    }
    focus() {}
    scrollIntoView() {}
    querySelectorAll() { return []; }
    reset() {}
}

function createHarness() {
    const elements = {};
    const ids = [
        "conn-status", "send-btn", "msg-input", "chat", "welcome",
        "requirements", "requirements-list", "requirements-empty", "edit-req-btn",
        "properties", "properties-list", "properties-empty", "properties-status",
        "properties-badge", "properties-batch-header", "provider-coverage",
        "compare-bar", "compare-status", "compare-selected-btn", "compare-table-btn",
        "clear-compare-btn", "pagination-controls", "show-more-btn", "pagination-status",
        "toggle-sidebar-btn", "new-chat-btn", "session-banner", "session-banner-text",
        "session-retry-btn", "tab-properties-count", "saved-interests-count",
        "callback-saved-btn", "saved-interests-empty", "saved-interests-list",
        "contact-summary", "contact-form", "contact-name", "contact-phone",
        "contact-email", "contact-pref", "contact-storage-consent", "save-contact-btn",
        "consent-controls", "open-general-callback-btn", "callback-status-card",
        "callback-cancel-confirm", "cancel-confirm-body", "keep-callback-btn",
        "confirm-cancel-callback-btn", "callback-form", "callback-form-mode",
        "callback-interest-picker", "callback-contact", "callback-date",
        "callback-time", "clear-callback-time-btn", "callback-reason",
        "submit-callback-btn", "cancel-callback-form-btn", "callback-history",
        "mic-btn", "voice-status", "voice-visualizer", "voice-status-text",
        "voice-cancel-btn", "playback-controls", "playback-label", "pause-btn",
        "replay-btn", "stop-btn", "handsfree-toggle", "main-workspace",
        "app-shell", "mobile-menu-btn", "mobile-drawer", "mobile-drawer-close",
        "drawer-new-chat-btn", "home-new-chat-btn", "hero-mic-btn", "hero-mic-status",
        "home-composer-form", "home-msg-input", "home-send-btn",
        "recently-viewed-section", "recently-viewed-list", "nav-properties-count",
        "nav-compare-count", "assistant-view-properties-btn", "assistant-results-strip",
        "compare-view-empty", "compare-view-table-wrap", "compare-ask-ai-btn",
        "requirements-groups", "mobile-bottom-mic-btn",
        "properties-empty-title", "properties-empty-desc", "properties-start-search-btn",
        "callback-empty-state", "callback-empty-request-btn", "mobile-menu-btn",
        "comparison-modal", "comparison-modal-body", "close-comparison-modal-btn",
        "property-detail-modal", "property-detail-modal-body", "close-detail-modal-btn"
    ];
    ids.forEach((id) => { elements[id] = new MockEl("div", id); });
    elements["comparison-modal"].hidden = true;
    elements["property-detail-modal"].hidden = true;

    const docListeners = {};
    const document = {
        hidden: false,
        body: new MockEl("body", "body"),
        getElementById(id) { return elements[id] || null; },
        createElement(tag) { return new MockEl(tag); },
        createDocumentFragment() { return new MockEl("fragment"); },
        createTextNode(t) { return { textContent: String(t) }; },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        addEventListener(evt, fn) { (docListeners[evt] = docListeners[evt] || []).push(fn); }
    };

    const windowObj = {
        isSecureContext: true,
        location: { origin: "http://localhost:8000" },
        addEventListener() {}
    };

    const code = fs.readFileSync(path.join(__dirname, "..", "js", "app.js"), "utf8");
    const sandbox = {
        window: windowObj,
        document,
        navigator: {},
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        fetch: async () => ({ ok: true, json: async () => ({ status: "ok" }) }),
        setTimeout,
        clearTimeout,
        setInterval,
        clearInterval,
        requestAnimationFrame: (cb) => { cb(); return 1; },
        cancelAnimationFrame: () => {},
        URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} },
        console
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    return { sandbox, elements, document, docListeners };
}

describe("Phase 7G.5 / 7G.6 / 7H Consolidated Regression", () => {
    test("Phase 7G.5: Saved shortlist renders details, actions, multi-interest callback button, and modal", () => {
        const { sandbox, elements } = createHarness();
        sandbox.sessionId = "sess-7h-1";
        const interests = [
            {
                interest_id: 1,
                source: "99acres",
                listing_kind: "property",
                external_id: "99-1",
                source_label: "99acres",
                title: "2 BHK in Whitefield",
                url: "https://example.com/1",
                price: "9000000",
                currency: "INR",
                location: "Whitefield, Bangalore",
                configuration: "2 BHK",
                status: "interested"
            },
            {
                interest_id: 2,
                source: "housing",
                listing_kind: "property",
                external_id: "hg-2",
                source_label: "Housing.com",
                title: "3 BHK in Indiranagar",
                price: "14000000",
                currency: "INR",
                location: "Indiranagar, Bangalore",
                configuration: "3 BHK",
                status: "interested"
            }
        ];

        sandbox.applyConversionState({ active_interests: interests, lead: {}, consents: {} });
        assert.equal(elements["saved-interests-count"].textContent, "2");
        assert.equal(elements["callback-saved-btn"].hidden, false);
        assert.equal(elements["saved-interests-list"].childNodes.length, 2);

        const firstItemText = elements["saved-interests-list"].childNodes[0].textContent;
        assert.match(firstItemText, /2 BHK in Whitefield/);
        assert.match(firstItemText, /View Details/);
        assert.match(firstItemText, /Remove/);
        assert.match(firstItemText, /Request Callback/);

        sandbox.openSavedPropertyDetailModal(interests[0]);
        assert.equal(elements["property-detail-modal"].hidden, false);
        assert.match(elements["property-detail-modal-body"].textContent, /2 BHK in Whitefield/);
    });

    test("Phase 7G.5: Comparison modal renders factual attributes and never invents price per sq ft", () => {
        const { sandbox, elements } = createHarness();
        const entries = [
            {
                item: {
                    title: "Flat A",
                    price: 10000000,
                    currency: "INR",
                    carpet_area: 1000,
                    carpet_area_unit: "sqft",
                    locality: "Whitefield",
                    city: "Bangalore",
                    bedrooms: 2,
                    source: "99acres"
                },
                position: 1,
                identity: "99acres|property|1"
            },
            {
                item: {
                    title: "Flat B",
                    price: 12000000,
                    currency: "INR",
                    locality: "Sarjapur",
                    city: "Bangalore",
                    bedrooms: 3,
                    source: "Housing.com"
                },
                position: 2,
                identity: "housing|property|2"
            }
        ];

        sandbox.openComparisonModal(entries, "live");
        assert.equal(elements["comparison-modal"].hidden, false);
        const tableText = elements["comparison-modal-body"].textContent;
        assert.match(tableText, /Flat A/);
        assert.match(tableText, /Flat B/);
        assert.match(tableText, /10,000 \/ sq ft/);
        assert.match(tableText, /Not stated/);
    });

    test("Phase 7G.6: Voice state machine supports interrupted/error and visibilitychange releases mic", async () => {
        const { sandbox, document, docListeners, elements } = createHarness();
        await sandbox.init();
        sandbox.setVoiceState("listening", "Listening…");
        let micStopped = false;
        sandbox.markMicStopped = () => { micStopped = true; };

        sandbox.setVoiceState("listening", "Listening…");
        assert.equal(sandbox.transitionVoiceState("interrupted"), true);
        assert.equal(vm.runInContext("voiceState", sandbox), "interrupted");
        sandbox.setVoiceState("listening", "Listening…");
        assert.equal(sandbox.transitionVoiceState("error"), true);
        assert.equal(vm.runInContext("voiceState", sandbox), "error");

        sandbox.setVoiceState("listening", "Listening…");
        vm.runInContext(
            "activeStream = { getTracks: () => [{ stop: () => { markMicStopped(); } }] };",
            sandbox
        );
        document.hidden = true;
        (docListeners.visibilitychange || []).forEach((fn) => fn());
        assert.equal(micStopped, true);
        assert.equal(vm.runInContext("voiceState", sandbox), "idle");
        assert.equal(elements["mic-btn"].getAttribute("aria-pressed"), "false");
    });

    test("Phase 7H: HTML & CSS contain modernized design tokens, SVG icons, and zero external CDNs", () => {
        const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
        const css = fs.readFileSync(path.join(__dirname, "..", "css", "styles.css"), "utf8");

        assert.match(html, /Where would you like to live\?/);
        assert.match(html, /id="app-sidebar"/);
        assert.match(html, /id="hero-mic-btn"/);
        assert.match(html, /id="home-composer-form"/);
        assert.match(html, /id="mobile-bottom-nav"/);
        assert.match(html, /home-hero\.svg/);
        assert.match(html, /realtyvoice-icon\.svg/);
        assert.match(html, /id="toggle-sidebar-btn"/);
        assert.match(html, /id="voice-visualizer"/);
        assert.match(html, /id="comparison-modal"/);
        assert.match(html, /id="property-detail-modal"/);
        assert.doesNotMatch(html, /<link[^>]+https?:\/\//i);
        assert.doesNotMatch(html, /<script[^>]+https?:\/\//i);

        for (const token of ["#00856F", "#006D5B", "#0F172A", "#475569", "#64748B", "#D1FAE5", "#F8FAFC", "#FFFFFF", "#E2E8F0"]) {
            assert.ok(css.includes(token), `Missing design token ${token}`);
        }
        assert.match(css, /@media \(prefers-reduced-motion: reduce\)/);
        assert.match(css, /@media \(max-width: 768px\)/);
    });

    test("Phase 7H.2: Hands-free mode label, fit-content status, empty states, requirements groups, voice sync, and drawer", async () => {
        const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
        const css = fs.readFileSync(path.join(__dirname, "..", "css", "styles.css"), "utf8");
        assert.match(html, /Hands-free mode/);
        assert.match(html, /Discover your next home/);
        assert.match(html, /Your shortlist is empty/);
        assert.match(html, /Find the right home for you/);
        assert.match(html, /No callback requests yet/);
        assert.match(html, /Manage your contact details and privacy preferences\./);
        assert.match(css, /width:\s*fit-content/);

        const { sandbox, elements } = createHarness();
        await sandbox.init();
        sandbox.sessionId = "sess-preserve-7h2";

        // Navigation preserves sessionId
        sandbox.switchView("properties");
        sandbox.switchView("home");
        assert.equal(sandbox.sessionId, "sess-preserve-7h2");

        // Requirements renders 9 structured groups with "Not specified"
        assert.equal(elements["requirements-groups"].children.length, 9);
        assert.match(elements["requirements-groups"].textContent, /Not specified/);

        // Microphone synchronization across hero & mobile bottom mic
        sandbox.setVoiceState("listening", "Listening…");
        assert.equal(elements["hero-mic-btn"].getAttribute("aria-pressed"), "true");
        assert.equal(elements["mobile-bottom-mic-btn"].getAttribute("aria-pressed"), "true");
        assert.equal(elements["hero-mic-status"].textContent, "Listening…");

        // Mobile drawer opens, locks background, and closes cleanly
        sandbox.openMobileDrawer();
        assert.equal(elements["mobile-drawer"].hidden, false);
        assert.equal(elements["app-shell"].getAttribute("aria-hidden"), "true");
        sandbox.closeMobileDrawer();
        assert.equal(elements["mobile-drawer"].hidden, true);
        assert.equal(elements["app-shell"].getAttribute("aria-hidden"), null);

        // Callback empty state hides when open callback exists
        sandbox.renderCallbackSection({ open_callback: null, callback_history: [] });
        assert.equal(elements["callback-empty-state"].hidden, false);
        sandbox.renderCallbackSection({
            open_callback: {
                callback_id: 1, status: "Pending", preferred_date: "2026-12-25",
                preferred_time: "11:00", timezone: "Asia/Kolkata", preferred_contact_masked: "98******10"
            },
            callback_history: []
        });
        assert.equal(elements["callback-empty-state"].hidden, true);
    });

    test("Phase 7H.3: Locked Compare/View Details unlock after sendMessage, demo details modal, compact cards, INR formatting, and empty state preservation", async () => {
        const { sandbox, elements } = createHarness();
        await sandbox.init();
        vm.runInContext("sessionId = 'sess-7h3';", sandbox);

        // 1. Indian currency formatting
        assert.equal(sandbox.formatIndianCurrency(800000), "₹8 Lakh");
        assert.equal(sandbox.formatIndianCurrency(1950000), "₹19.5 Lakh");
        assert.equal(sandbox.formatIndianCurrency(10000000), "₹1 Crore");
        assert.equal(sandbox.formatIndianCurrency(12500000), "₹1.25 Crore");

        // 2. Meaningful compact card title
        assert.equal(
            sandbox.formatPropertyCardTitle({ configuration: "2 BHK", property_type: "flat", location: "bangalore" }),
            "2 BHK Apartment in bangalore"
        );

        // 3. clearProperties preserves structured empty state HTML
        sandbox.clearProperties();
        assert.equal(elements["properties-empty"].hidden, false);
        assert.equal(elements["properties-empty-title"].textContent, "Discover your next home");

        // 4. Simulate sendMessage rendering demo results while busy === true, then completing
        sandbox.fetch = async (url) => {
            if (String(url).includes("/agent/turn")) {
                return {
                    ok: true,
                    json: async () => ({
                        reply: "Found 2 properties.",
                        spoken_reply: "Found 2 properties.",
                        requirements: {},
                        matched_properties: [
                            { property_id: 15373, location: "bangalore", property_type: "flat", configuration: "2 BHK", listing_price: 800000, source_name: "hist", is_synthetic: false, description: "Flat in Kanakapura Road" },
                            { property_id: 15717, location: "bangalore", property_type: "flat", configuration: "2 BHK", listing_price: 1000000, source_name: "hist", is_synthetic: false, description: "Flat in 1st Block East" }
                        ],
                        match_summaries: {},
                        search_outcome: { status: "ok", inventory: "demo", referenceable: true }
                    })
                };
            }
            return { ok: true, json: async () => ({ status: "ok" }) };
        };

        await sandbox.sendMessage("Show me 2 BHK apartments in Bangalore under 1 crore");
        const cards = elements["properties-list"].children;
        assert.equal(cards.length, 2);

        // Verify View Details button and Compare checkbox are ENABLED after sendMessage completes!
        const firstCardActions = cards[0].children.find((c) => c.className === "card-actions");
        const detailsBtn = firstCardActions.children[0];
        const compareCheckbox = firstCardActions.children[1].children[0];
        assert.equal(detailsBtn.disabled, false);
        assert.equal(compareCheckbox.disabled, false);

        // Click View Details on demo card -> opens detail modal directly with factual info
        detailsBtn.dispatchEvent({ type: "click" });
        assert.equal(elements["property-detail-modal"].hidden, false);
        assert.match(elements["property-detail-modal-body"].textContent, /15373/);
        assert.match(elements["property-detail-modal-body"].textContent, /Kanakapura Road/);
    });
});
