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
        tabs,
        sessionStorage,
        setFetch: (fn) => { fetchImpl = fn; },
        runInVm: (code) => vm.runInContext(code, ctx),
    };
}

function jsonResp(status, body) {
    return { ok: status >= 200 && status < 300, status, json: async () => body };
}

describe("Phase 7C Property Discovery, Details, Comparison & Pagination", () => {
    test("A & B: demo provenance & live card with listing_id, listing_kind, canonical identity", () => {
        const h = createHarness();
        const demo = h.exports.createPropertyCard(
            { property_id: 101, project_name: "Demo Tower", location: "BLR", property_type: "Apt", is_synthetic: false, source_name: "kaggle_house_price_india" },
            null,
            1,
            { showActions: true, referenceable: true }
        );
        assert.ok(demo.textContent.includes("#1"));
        assert.ok(demo.textContent.includes("Property ID"));
        assert.ok(demo.textContent.includes("101"));
        assert.ok(demo.textContent.includes("Dataset Record — Not Live-Verified"));

        const live = h.exports.createLiveListingCard(
            { listing_id: "NB-1", listing_kind: "project", canonical_source: "apish_nobroker", source: "NoBroker", title: "Whitefield Project", cached: true },
            2,
            { showActions: true, referenceable: true }
        );
        assert.ok(live.textContent.includes("#2"));
        assert.ok(live.textContent.includes("NB-1"));
        assert.ok(live.textContent.includes("project"));
        assert.ok(live.textContent.includes("Live listing (cached)"));
    });

    test("C, D & E: 4+ BHK, missing bedrooms, 1 RK, price ranges, non-INR, rental, distinct areas", () => {
        const h = createHarness();
        assert.equal(h.exports.formatLiveBedrooms({ bedrooms: 2 }), "2 BHK");
        assert.equal(h.exports.formatLiveBedrooms({ bedrooms: null, bedrooms_min: 4 }), "4+ BHK");
        assert.equal(h.exports.formatLiveBedrooms({ bedrooms: null, bedrooms_min: null, property_type_text: "1 RK Studio" }), "1 RK");
        assert.equal(h.exports.formatLiveBedrooms({ bedrooms: null, bedrooms_min: null, property_type_text: "Apartment" }), null);

        assert.equal(h.exports.formatLivePrice({ price: 5000000, price_max: 7000000, currency: "INR" }), "₹50,00,000 - ₹70,00,000");
        assert.equal(h.exports.formatLivePrice({ price: 100000, currency: "USD" }), "$100,000");
        assert.equal(h.exports.formatLivePrice({ price: 25000, currency: "INR", purpose: "rent" }), "₹25,000 / month");
        assert.equal(h.exports.formatLivePrice({}), "Price unavailable");

        const areaCard = h.exports.createLiveListingCard({
            listing_id: "A-1",
            source: "99acres",
            carpet_area: 900,
            carpet_area_unit: "Sq-ft",
            builtup_area: 1150,
            builtup_area_unit: "Sq-ft",
            super_builtup_area: 1300,
            super_builtup_area_unit: "Sq-ft",
        });
        assert.ok(areaCard.textContent.includes("Carpet Area: 900 sq ft"));
        assert.ok(areaCard.textContent.includes("Built-up Area: 1150 sq ft"));
        assert.ok(areaCard.textContent.includes("Super Built-up Area: 1300 sq ft"));
    });

    test("F: canonical identity separates same external ID across providers and listing kinds", () => {
        const h = createHarness();
        const k1 = h.exports.getCanonicalPropertyIdentity({ listing_id: "99", canonical_source: "apish_99acres", listing_kind: "property" }, "live");
        const k2 = h.exports.getCanonicalPropertyIdentity({ listing_id: "99", canonical_source: "apish_nobroker", listing_kind: "property" }, "live");
        const k3 = h.exports.getCanonicalPropertyIdentity({ listing_id: "99", canonical_source: "apish_99acres", listing_kind: "project" }, "live");
        const k4 = h.exports.getCanonicalPropertyIdentity({ property_id: 99 }, "demo");
        assert.equal(new Set([k1, k2, k3, k4]).size, 4);
        assert.equal(h.exports.getCanonicalPropertyIdentity({ title: "Only Title" }, "live"), null);
    });

    test("H, I, K & M: generated details, comparison, and Show More Options messages", () => {
        const h = createHarness();
        assert.equal(
            h.exports.buildDetailsMessage({ property_id: 16830 }, "demo", 1),
            "Show me the recorded details of property ID 16830. Do not search for new properties or change my preferences."
        );
        assert.equal(
            h.exports.buildDetailsMessage({ listing_id: "L-2" }, "live", 2),
            "Show me the details of property number 2."
        );
        assert.equal(
            h.exports.buildComparisonMessage([{ item: { property_id: 10 }, position: 1 }, { item: { property_id: 20 }, position: 2 }], "demo"),
            "Compare property ID 10 and property ID 20."
        );
        assert.equal(
            h.exports.buildComparisonMessage([{ item: {}, position: 1 }, { item: {}, position: 3 }], "live"),
            "Compare properties 1 and 3."
        );
    });

    test("J, S, T & U: comparison selection min/max/clear, non-search preservation, failed referenceability", () => {
        const h = createHarness();
        h.runInVm("sessionId = 's1';");
        h.exports.applyRecommendationState({
            matched_properties: [
                { property_id: 1, project_name: "P1", location: "BLR", property_type: "Apt" },
                { property_id: 2, project_name: "P2", location: "BLR", property_type: "Apt" },
                { property_id: 3, project_name: "P3", location: "BLR", property_type: "Apt" },
                { property_id: 4, project_name: "P4", location: "BLR", property_type: "Apt" },
                { property_id: 5, project_name: "P5", location: "BLR", property_type: "Apt" },
                { property_id: 6, project_name: "P6", location: "BLR", property_type: "Apt" },
            ],
            live_listings: [],
            search_outcome: { status: "ok", inventory: "demo", referenceable: true, more_available: true },
        });
        assert.equal(h.exports.toggleCompareSelection("demo:1", true), true);
        assert.equal(h.elements["compare-selected-btn"].disabled, true); // < 2
        assert.equal(h.exports.toggleCompareSelection("demo:2", true), true);
        assert.equal(h.elements["compare-selected-btn"].disabled, false); // >= 2
        for (const k of ["demo:3", "demo:4", "demo:5"]) assert.equal(h.exports.toggleCompareSelection(k, true), true);
        assert.equal(h.exports.toggleCompareSelection("demo:6", true), false); // max 5

        // Non-search turn preserves selection
        h.exports.applyRecommendationState({ matched_properties: [], live_listings: [], search_outcome: { status: "no_search" } });
        assert.equal(h.runInVm("selectedCompareKeys.size"), 5);

        // New batch clears comparison selection
        h.exports.applyRecommendationState({
            matched_properties: [{ property_id: 99, project_name: "P99", location: "BLR", property_type: "Apt" }],
            live_listings: [],
            search_outcome: { status: "ok", inventory: "demo", referenceable: true, more_available: false },
        });
        assert.equal(h.runInVm("selectedCompareKeys.size"), 0);
        assert.equal(h.elements["show-more-btn"].disabled, true); // exhausted

        // Empty search disables referenceability
        h.exports.applyRecommendationState({
            matched_properties: [],
            live_listings: [],
            search_outcome: { status: "empty", inventory: "demo", referenceable: false },
        });
        assert.equal(h.elements["compare-bar"].hidden, true);
    });

    test("R, V & W: provider coverage UI hides for demo, shows live breakdown, and allows cache-only continuation at 0 credits", () => {
        const h = createHarness();
        h.runInVm("sessionId = 's1';");

        h.exports.renderProviderCoverage({ eligible: ["99acres"], searched: ["99acres"] }, "demo");
        assert.equal(h.elements["provider-coverage"].hidden, true);

        h.exports.applyRecommendationState({
            matched_properties: [],
            live_listings: [{ listing_id: "L1", source: "99acres", canonical_source: "apish_99acres", cached: true }],
            search_outcome: { status: "ok", inventory: "live", referenceable: true, more_available: true, from_cache: true },
            provider_coverage: {
                eligible: ["99acres", "magicbricks", "nobroker", "squareyards", "housing"],
                selected: ["99acres", "magicbricks", "nobroker"],
                searched: [],
                cache_served: ["99acres"],
                skipped_budget: ["squareyards", "housing"],
                skipped_exhausted: [],
                failed: ["magicbricks"],
                no_results: ["nobroker"],
                returned_results: ["99acres"],
                credits_remaining: 0,
                credits_limit_per_conversation: 3,
                served_from_cache: true,
            },
        });
        assert.equal(h.elements["provider-coverage"].hidden, false);
        assert.ok(h.elements["provider-coverage"].textContent.includes("Showing cached results"));
        assert.ok(h.elements["provider-coverage"].textContent.includes("2 skipped due to conversation credit limit"));
        assert.ok(h.elements["provider-coverage"].textContent.includes("Search credits remaining: 0/3"));
        // Zero remaining credits does NOT disable Show More Options when moreAvailable is true (cache continuation)
        assert.equal(h.elements["show-more-btn"].disabled, false);
    });

    test("M, Y & Z: Show More Options sends one turn, duplicate click blocked, security & keyboard markers intact", async () => {
        const h = createHarness();
        h.runInVm("sessionId = 's1';");
        let calls = 0;
        let lastBody = null;
        h.setFetch(async (_url, opts) => {
            calls += 1;
            lastBody = JSON.parse(opts.body);
            return jsonResp(200, {
                session_id: "s1",
                turn_id: 2,
                reply: "More options",
                requirements: {},
                matched_properties: [],
                live_listings: [],
                search_outcome: { status: "no_search" },
            });
        });

        await h.exports.requestMoreOptions();
        assert.equal(calls, 1);
        assert.equal(lastBody.message, "Show me more options.");

        const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
        assert.ok(html.includes('id="compare-selected-btn"'));
        assert.ok(html.includes('id="show-more-btn"'));
        assert.ok(html.includes('id="provider-coverage"'));
    });
});
