import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

function loadMapSandbox() {
    const code = fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const statusEl = { hidden: true, textContent: "", dataset: {} };
    const summaryEl = {
        hidden: true,
        children: [],
        replaceChildren(...a) { this.children = [...a]; },
        appendChild(c) { this.children.push(c); },
    };
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        href: "",
        target: "",
        rel: "",
        children: [],
        appendChild(c) { this.children.push(c); return c; },
        addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });

    const markersAdded = [];
    const polylinesAdded = [];
    const fakeL = {
        map: () => ({ setView() { return this; }, fitBounds() {} }),
        tileLayer: () => ({ addTo() { return this; } }),
        layerGroup: () => ({ clearLayers() {}, addTo() { return this; } }),
        marker: (coords) => ({
            coords,
            bindPopup() { return this; },
            addTo() { markersAdded.push(coords); return this; },
        }),
        polyline: (geom) => ({
            addTo() { polylinesAdded.push(geom); return this; },
        }),
    };

    const sandbox = {
        window: { L: fakeL, addEventListener() {}, location: { search: "" } },
        document: {
            getElementById: (id) => {
                if (id === "property-map") return makeEl("div");
                if (id === "map-status") return statusEl;
                if (id === "map-route-summary") return summaryEl;
                return null;
            },
            createElement: (tag) => makeEl(tag),
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener() {},
        },
        navigator: {
            geolocation: {
                getCurrentPosition: (_ok, err) => err({ code: 1 }),
            },
        },
        URL,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        console,
        requestAnimationFrame: (fn) => fn(),
        setTimeout,
        clearTimeout,
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    return { sandbox, statusEl, markersAdded };
}

test("Batch 2 frontend renders map markers and handles geolocation permission denial", () => {
    const { sandbox, statusEl, markersAdded } = loadMapSandbox();
    const count = sandbox.renderMapMarkers([
        { property_id: 1, latitude: 12.97, longitude: 77.75, location_precision: "project" },
        { property_id: 2, latitude: null, longitude: null },
    ]);
    assert.equal(count, 1);
    assert.equal(markersAdded.length, 1);

    let errMsg = null;
    sandbox.requestCurrentLocation(null, (m) => { errMsg = m; });
    assert.match(errMsg, /permission denied/i);
    assert.equal(statusEl.dataset.state, "error");
});

test("Batch 2 switchView activates maps without redirecting to home and bare URLs are clickable", () => {
    const code = fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const mapPanel = { getAttribute: (k) => (k === "data-view-panel" ? "maps" : null), hidden: true, classList: { toggle() {} } };
    const homePanel = { getAttribute: (k) => (k === "data-view-panel" ? "home" : null), hidden: false, classList: { toggle() {} } };
    const mapBtn = { getAttribute: (k) => (k === "data-nav-view" ? "maps" : null), classList: { toggle() {} }, setAttribute() {}, removeAttribute() {} };
    let invalidated = false;
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        attrs: {},
        children: [],
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        appendChild(c) { this.children.push(c); return c; },
        append(...a) { a.forEach((x) => this.children.push(x)); },
        addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });
    const sandbox = {
        window: {
            L: {
                map: () => ({ setView() { return this; }, fitBounds() {}, invalidateSize() { invalidated = true; } }),
                tileLayer: () => ({ addTo() { return this; } }),
                layerGroup: () => ({ clearLayers() {}, addTo() { return this; } }),
            },
            addEventListener() {},
            location: { search: "" },
        },
        document: {
            getElementById: (id) => (id === "property-map" ? makeEl("div") : null),
            createElement: (tag) => makeEl(tag),
            createTextNode: (t) => ({ textContent: t }),
            createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
            querySelector: () => null,
            querySelectorAll: (sel) => (sel === "[data-view-panel]" ? [homePanel, mapPanel] : sel === "[data-nav-view]" ? [mapBtn] : []),
            addEventListener() {},
        },
        navigator: {},
        URL,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        console,
        setTimeout: (fn) => { fn(); return 1; },
        clearTimeout() {},
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);

    sandbox.switchView("maps");
    assert.equal(mapPanel.hidden, false);
    assert.equal(homePanel.hidden, true);
    assert.equal(invalidated, true);

    const rendered = sandbox.parseInline("Details: https://www.magicbricks.com/propertyDetails/2-BHK&id=123");
    const findLink = (n) => {
        if (!n) return null;
        if (n.tagName === "A") return n;
        for (const c of n.children || []) {
            const hit = findLink(c);
            if (hit) return hit;
        }
        return null;
    };
    const linkNode = findLink(rendered);
    assert.ok(linkNode);
    assert.equal(linkNode.attrs.href, "https://www.magicbricks.com/propertyDetails/2-BHK&id=123");
    assert.equal(linkNode.attrs.target, "_blank");
});

test("Batch 2A.1 single-property map restore keeps full 5-item batch and selects target property", () => {
    const code = fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const propSelect = {
        value: "",
        children: [],
        replaceChildren(...a) { this.children = [...a]; },
        appendChild(c) { this.children.push(c); return c; },
    };
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        value: "",
        attrs: {},
        children: [],
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        appendChild(c) { this.children.push(c); return c; },
        append(...a) { a.forEach((x) => this.children.push(x)); },
        addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });
    const sandbox = {
        window: {
            L: {
                map: () => ({ setView() { return this; }, fitBounds() {}, invalidateSize() {} }),
                tileLayer: () => ({ addTo() { return this; } }),
                layerGroup: () => ({ clearLayers() {}, addTo() { return this; } }),
                marker: () => ({ bindPopup() { return this; }, addTo() { return this; } }),
                circle: () => ({ bindPopup() { return this; }, addTo() { return this; } }),
            },
            addEventListener() {},
            location: { search: "" },
        },
        document: {
            getElementById: (id) => {
                if (id === "property-map") return makeEl("div");
                if (id === "map-property-select") return propSelect;
                return null;
            },
            createElement: (tag) => makeEl(tag),
            createTextNode: (t) => ({ textContent: t }),
            createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener() {},
        },
        navigator: {},
        URL,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        console,
        requestAnimationFrame: (fn) => fn(),
        setTimeout,
        clearTimeout,
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);

    const fiveListings = [1, 2, 3, 4, 5].map((i) => ({
        inventory: "live",
        listing_id: `L${i}`,
        title: `Property ${i}`,
        latitude: i === 2 ? 12.9603892 : i === 5 ? 12.9776677 : null,
        longitude: i === 2 ? 77.748192 : i === 5 ? 77.7072956 : null,
        location_precision: i === 2 ? "project" : i === 5 ? "locality" : "unknown",
    }));

    sandbox.applyRecommendationState({
        search_outcome: { status: "ok", inventory: "live", referenceable: true },
        live_listings: fiveListings,
        matched_properties: [],
    });

    assert.equal(propSelect.children.length, 3); // default + L2 + L5
    assert.equal(propSelect.children[1].value, "1");
    assert.equal(propSelect.children[2].value, "4");
});

test("Batch 2A.2 map popups show live titles, formatted prices, unavailable list numbers, and retain selector sync", () => {
    const code = fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const propSelect = {
        value: "",
        children: [],
        replaceChildren(...a) { this.children = [...a]; },
        appendChild(c) { this.children.push(c); return c; },
        addEventListener() {},
    };
    const unavailEl = {
        hidden: true,
        children: [],
        replaceChildren(...a) { this.children = [...a]; },
        appendChild(c) { this.children.push(c); return c; },
    };
    const popups = [];
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        value: "",
        attrs: {},
        children: [],
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        appendChild(c) { this.children.push(c); return c; },
        append(...a) { a.forEach((x) => this.children.push(x)); },
        addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });
    const collectText = (node) => {
        if (!node) return "";
        return (node.textContent || "") + (node.children || []).map(collectText).join(" | ");
    };
    const sandbox = {
        window: {
            L: {
                map: () => ({ setView() { return this; }, fitBounds() {}, invalidateSize() {} }),
                tileLayer: () => ({ addTo() { return this; } }),
                layerGroup: () => ({ clearLayers() {}, addTo() { return this; } }),
                marker: () => ({
                    popup: null,
                    opened: false,
                    bindPopup(p) { this.popup = p; popups.push(p); return this; },
                    openPopup() { this.opened = true; },
                    addTo() { return this; },
                }),
                circle: () => ({
                    popup: null,
                    opened: false,
                    bindPopup(p) { this.popup = p; popups.push(p); return this; },
                    openPopup() { this.opened = true; },
                    addTo() { return this; },
                }),
            },
            addEventListener() {},
            location: { search: "" },
        },
        document: {
            getElementById: (id) => {
                if (id === "property-map") return makeEl("div");
                if (id === "map-property-select") return propSelect;
                if (id === "map-unavailable-list") return unavailEl;
                return null;
            },
            createElement: (tag) => makeEl(tag),
            createTextNode: (t) => ({ textContent: t }),
            createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener() {},
        },
        navigator: {},
        URL,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        console,
        setTimeout: (fn) => { fn(); return 1; },
        clearTimeout() {},
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);

    const fiveListings = [
        { inventory: "live", listing_id: "93832692", title: "2 BHK Flat in Whitefield, Bangalore", price_text: "₹1.46 crore", latitude: null, longitude: null },
        { inventory: "live", listing_id: "87551347", canonical_source: "magicbricks", title: "2BHK Multistorey Apartment for New Property in Incor Carmel Heights at Whitefield", price_text: "₹2.04 crore", latitude: 12.9603892, longitude: 77.748192, location_precision: "project" },
        { inventory: "live", listing_id: "8aa9", title: "2 BHK Flat In Ultra Codename Whitefield", price: 17500000, currency: "INR", latitude: null, longitude: null },
        { inventory: "live", listing_id: "94869686", title: "2 BHK Flat in Whitefield, Bangalore", price: 9660000, price_max: 10200000, currency: "INR", latitude: null, longitude: null },
        { inventory: "live", listing_id: "87831431", canonical_source: "magicbricks", title: "2BHK Multistorey Apartment for New Property in Sobha Habitech at Whitefield", price_text: "₹2.21 crore", latitude: 12.9776677, longitude: 77.7072956, location_precision: "locality" },
    ];

    // Simulate selection of 2nd property (#2 Incor Carmel Heights) before re-render
    vm.runInContext('selectedMapPropertyKey = "live:magicbricks:87551347";', sandbox);
    sandbox.renderMapMarkers(fiveListings);

    assert.equal(propSelect.value, "1");
    assert.match(propSelect.children[1].textContent, /^#2 2BHK Multistorey Apartment for New Property in Incor Carmel Heights at Whitefield \(project\)$/);
    assert.match(propSelect.children[2].textContent, /^#5 2BHK Multistorey Apartment for New Property in Sobha Habitech at Whitefield \(locality\)$/);

    const popupTexts = popups.map(collectText);
    assert.ok(popupTexts.some((t) => t.includes("#2 2BHK Multistorey Apartment for New Property in Incor Carmel Heights at Whitefield") && t.includes("₹2.04 crore")));
    assert.ok(popupTexts.some((t) => t.includes("#5 2BHK Multistorey Apartment for New Property in Sobha Habitech at Whitefield") && t.includes("₹2.21 crore")));
    assert.ok(popupTexts.every((t) => !t.includes("Price on request")));

    const unavailText = collectText(unavailEl);
    assert.match(unavailText, /#1 2 BHK Flat in Whitefield, Bangalore/);
    assert.match(unavailText, /#3 2 BHK Flat In Ultra Codename Whitefield/);
    assert.match(unavailText, /#4 2 BHK Flat in Whitefield, Bangalore/);

    // Re-rendering retains selector synchronization
    sandbox.renderMapMarkers(fiveListings);
    assert.equal(propSelect.value, "1");
});

test("Batch 2A.3 post-refresh initializeConversation restores same sessionId and sendMessage reuses it without creating a new conversation", async () => {
    const code = fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const restoredSid = "sess-restored-2a3";
    const fetchCalls = [];
    const sessStore = new Map(); // empty sessionStorage (e.g. new tab/refresh)
    const localStore = new Map([["session_id", restoredSid]]); // persisted in localStorage
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        value: "",
        hidden: false,
        disabled: false,
        attrs: {},
        children: [],
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        removeAttribute(k) { delete this.attrs[k]; },
        appendChild(c) { this.children.push(c); return c; },
        append(...a) { a.forEach((x) => this.children.push(x)); },
        replaceChildren(...a) { this.children = [...a]; },
        remove() {},
        addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });

    const fiveListings = [1, 2, 3, 4, 5].map((i) => ({
        inventory: "live",
        listing_id: `L${i}`,
        canonical_source: "magicbricks",
        title: `2 BHK Listing #${i}`,
        price_text: `₹${90 + i} lakh`,
        latitude: i === 2 ? 12.96 : null,
        longitude: i === 2 ? 77.74 : null,
        location_precision: i === 2 ? "project" : "unknown",
    }));

    const sandbox = {
        window: { addEventListener() {}, location: { search: "" } },
        document: {
            body: makeEl("body"),
            getElementById: () => null,
            createElement: (tag) => makeEl(tag),
            createTextNode: (t) => ({ textContent: t }),
            createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener() {},
        },
        navigator: {},
        URL,
        sessionStorage: {
            getItem: (k) => sessStore.get(k) ?? null,
            setItem: (k, v) => sessStore.set(k, v),
            removeItem: (k) => sessStore.delete(k),
        },
        localStorage: {
            getItem: (k) => localStore.get(k) ?? null,
            setItem: (k, v) => localStore.set(k, v),
            removeItem: (k) => localStore.delete(k),
        },
        fetch: async (url, opts = {}) => {
            fetchCalls.push({ url: String(url), method: opts.method || "GET", body: opts.body || null });
            if (String(url).endsWith(`/api/conversations/${restoredSid}/messages`)) {
                return { ok: true, status: 200, json: async () => ([{ turn_id: 1, role: "customer", content: "hi" }]) };
            }
            if (String(url).endsWith(`/api/conversations/${restoredSid}/state`)) {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: restoredSid,
                        channel: "browser_text",
                        created_at: "2026-12-23T09:00:00Z",
                        requirements: {},
                        matched_properties: [],
                        live_listings: fiveListings,
                        match_summaries: {},
                        search_outcome: { status: "ok", inventory: "live", referenceable: true },
                    }),
                };
            }
            if (String(url).endsWith("/api/agent/turn")) {
                const parsed = JSON.parse(opts.body);
                assert.equal(parsed.session_id, restoredSid);
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: restoredSid,
                        intent: "property_details",
                        reply: "ok",
                        next_action: { action: "await_user", message: "ok", property_ids: [] },
                        requirements: {},
                        matched_properties: [],
                        live_listings: [],
                    }),
                };
            }
            throw new Error(`Unexpected fetch: ${opts.method || "GET"} ${url}`);
        },
        console,
        requestAnimationFrame: (fn) => fn(),
        setTimeout,
        clearTimeout,
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);

    await sandbox.initializeConversation();
    assert.equal(sessStore.get("session_id"), restoredSid);
    await sandbox.sendMessage("Tell me more about the second property.");
    assert.ok(fetchCalls.every((c) => !c.url.endsWith("/api/conversations") || c.method !== "POST"));
    assert.ok(fetchCalls.some((c) => c.url.endsWith("/api/agent/turn") && JSON.parse(c.body).session_id === restoredSid));
});

test("Batch 2A.4 strict-mode show_map execution, selector sync, immediate input clear, duplicate guard, and retry", async () => {
    const code = '"use strict";\n' + fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const sid = "sess-2a4";
    const propSelect = {
        value: "",
        children: [],
        replaceChildren(...a) { this.children = [...a]; },
        appendChild(c) { this.children.push(c); return c; },
        addEventListener() {},
    };
    const msgInput = {
        value: "Show me the second property on the map.",
        disabled: false,
        style: {},
        scrollHeight: 40,
        focus() {},
        addEventListener() {},
    };
    const chatContainer = {
        hidden: false,
        children: [],
        attrs: {},
        scrollHeight: 100,
        scrollTop: 0,
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        appendChild(c) { this.children.push(c); return c; },
        replaceChildren(...a) { this.children = [...a]; },
        querySelector: () => null,
        querySelectorAll: () => [],
    };
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        value: "",
        hidden: false,
        disabled: false,
        style: {},
        attrs: {},
        children: [],
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        removeAttribute(k) { delete this.attrs[k]; },
        appendChild(c) { this.children.push(c); return c; },
        append(...a) { a.forEach((x) => this.children.push(x)); },
        replaceChildren(...a) { this.children = [...a]; },
        remove() {},
        addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });

    const fiveListings = [1, 2, 3, 4, 5].map((i) => ({
        inventory: "live",
        listing_id: `L${i}`,
        canonical_source: "magicbricks",
        title: `2 BHK Listing #${i}`,
        price_text: `₹${90 + i} lakh`,
        latitude: i === 2 ? 12.9603892 : i === 5 ? 12.9776677 : null,
        longitude: i === 2 ? 77.748192 : i === 5 ? 77.7072956 : null,
        location_precision: i === 2 ? "project" : i === 5 ? "locality" : "unknown",
    }));

    let resolveDelayedTurn = null;
    let turnMode = "delayed_show_map";
    let agentTurnCalls = 0;
    const errorsLogged = [];

    const sandbox = {
        window: {
            L: {
                map: () => ({ setView() { return this; }, fitBounds() {}, invalidateSize() {} }),
                tileLayer: () => ({ addTo() { return this; } }),
                layerGroup: () => ({ clearLayers() {}, addTo() { return this; } }),
                marker: () => ({ bindPopup() { return this; }, openPopup() {}, on() { return this; }, addTo() { return this; } }),
                circle: () => ({ bindPopup() { return this; }, openPopup() {}, on() { return this; }, addTo() { return this; } }),
            },
            addEventListener() {},
            location: { search: "" },
        },
        document: {
            body: makeEl("body"),
            getElementById: (id) => {
                if (id === "msg-input") return msgInput;
                if (id === "chat-container") return chatContainer;
                if (id === "property-map") return makeEl("div");
                if (id === "map-property-select") return propSelect;
                return null;
            },
            createElement: (tag) => makeEl(tag),
            createTextNode: (t) => ({ textContent: t }),
            createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener() {},
        },
        navigator: {},
        URL,
        sessionStorage: { getItem: () => sid, setItem() {}, removeItem() {} },
        localStorage: { getItem: () => sid, setItem() {}, removeItem() {} },
        fetch: async (url) => {
            const u = String(url);
            if (u.endsWith(`/api/conversations/${sid}/messages`)) {
                return { ok: true, status: 200, json: async () => ([{ turn_id: 1, role: "customer", content: "Show me 2 BHK" }]) };
            }
            if (u.endsWith(`/api/conversations/${sid}/state`)) {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: sid,
                        channel: "browser_text",
                        created_at: "2026-12-24T10:00:00Z",
                        requirements: {},
                        matched_properties: [],
                        live_listings: fiveListings,
                        match_summaries: {},
                        search_outcome: { status: "ok", inventory: "live", referenceable: true },
                    }),
                };
            }
            if (u.endsWith("/api/agent/turn")) {
                agentTurnCalls += 1;
                if (turnMode === "delayed_show_map") {
                    return new Promise((resolve) => {
                        resolveDelayedTurn = () => resolve({
                            ok: true,
                            status: 200,
                            json: async () => ({
                                session_id: sid,
                                intent: "property_search",
                                reply: "Opening #2 on the map.",
                                next_action: { action: "show_map", message: "Opening #2 on the map.", property_ids: [] },
                                requirements: {},
                                matched_properties: [],
                                live_listings: [fiveListings[1]],
                            }),
                        });
                    });
                }
                if (turnMode === "fail_uncommitted") {
                    return { ok: false, status: 500, json: async () => ({ detail: "Server error" }) };
                }
            }
            throw new Error(`Unexpected fetch: ${u}`);
        },
        console: {
            ...console,
            error: (...args) => errorsLogged.push(args.map(String).join(" ")),
        },
        requestAnimationFrame: (fn) => fn(),
        setTimeout,
        clearTimeout,
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);

    await sandbox.initializeConversation();

    // 1. Trigger sendMessage with delayed backend response
    const pendingSend = sandbox.sendMessage(msgInput.value);
    // Input clears immediately while request is still in flight
    assert.equal(msgInput.value, "");
    assert.equal(msgInput.disabled, true);

    // 2. Duplicate submission while busy is ignored
    await sandbox.sendMessage("Duplicate attempt");
    assert.equal(agentTurnCalls, 1);

    // 3. Complete delayed show_map turn (strict mode catches any ReferenceError)
    resolveDelayedTurn();
    const res = await pendingSend;
    assert.ok(res && res.next_action && res.next_action.action === "show_map");
    assert.equal(errorsLogged.length, 0);
    assert.equal(msgInput.disabled, false);

    // 4. Dropdown synchronized to #2 (index 1) while all 5 properties remain available
    assert.equal(propSelect.value, "1");
    assert.equal(propSelect.children.length, 3); // default + L2 + L5

    // 5. Failed uncommitted turn restores text for retry when input is empty
    turnMode = "fail_uncommitted";
    msgInput.value = "Retry me";
    const failRes = await sandbox.sendMessage(msgInput.value);
    assert.equal(failRes, null);
    assert.equal(msgInput.value, "Retry me");
});

test("Batch 2A.5 grouped locality circle popup lists all properties, supports explicit group selection, and shows result counts", () => {
    const code = fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const propSelect = {
        value: "",
        children: [],
        replaceChildren(...a) { this.children = [...a]; },
        appendChild(c) { this.children.push(c); return c; },
        addEventListener() {},
    };
    const statusEl = { hidden: true, textContent: "", dataset: {} };
    const popups = [];
    const circleHandlers = [];
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        type: "",
        value: "",
        attrs: {},
        children: [],
        listeners: {},
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        appendChild(c) { this.children.push(c); return c; },
        append(...a) { a.forEach((x) => this.children.push(x)); },
        addEventListener(ev, fn) { this.listeners[ev] = fn; },
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });
    const collectButtons = (node, out = []) => {
        if (!node) return out;
        if (node.tagName === "BUTTON") out.push(node);
        for (const c of node.children || []) collectButtons(c, out);
        return out;
    };
    const collectText = (node) => {
        if (!node) return "";
        return (node.textContent || "") + (node.children || []).map(collectText).join(" | ");
    };
    const sandbox = {
        window: {
            L: {
                map: () => ({ setView() { return this; }, fitBounds() {}, invalidateSize() {} }),
                tileLayer: () => ({ addTo() { return this; } }),
                layerGroup: () => ({ clearLayers() {}, addTo() { return this; } }),
                marker: () => ({ bindPopup(p) { popups.push(p); return this; }, on() { return this; }, addTo() { return this; } }),
                circle: () => ({
                    bindPopup(p) { popups.push(p); return this; },
                    on(ev, fn) { circleHandlers.push({ ev, fn }); return this; },
                    addTo() { return this; },
                }),
            },
            addEventListener() {},
            location: { search: "" },
        },
        document: {
            getElementById: (id) => {
                if (id === "property-map") return makeEl("div");
                if (id === "map-property-select") return propSelect;
                if (id === "map-status") return statusEl;
                return null;
            },
            createElement: (tag) => makeEl(tag),
            createTextNode: (t) => ({ textContent: t }),
            createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener() {},
        },
        navigator: {},
        URL,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        console,
        setTimeout,
        clearTimeout,
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);

    const fiveListings = [
        { inventory: "live", listing_id: "L1", canonical_source: "99acres", title: "Flat 1", price_text: "₹1.46 crore", latitude: 12.9696, longitude: 77.7497, location_precision: "locality" },
        { inventory: "live", listing_id: "L2", canonical_source: "magicbricks", title: "Incor Carmel Heights", price_text: "₹2.04 crore", latitude: 12.9603892, longitude: 77.748192, location_precision: "project" },
        { inventory: "live", listing_id: "L3", canonical_source: "nobroker", title: "Provident Botanico", price_text: "₹1.50 crore", latitude: 12.9696, longitude: 77.7497, location_precision: "locality" },
        { inventory: "live", listing_id: "L4", canonical_source: "99acres", title: "Anahata", price_text: "₹96.6 lakh", latitude: null, longitude: null, location_precision: "unknown" },
        { inventory: "live", listing_id: "L5", canonical_source: "magicbricks", title: "Sobha Habitech", price_text: "₹2.21 crore", latitude: 12.982578, longitude: 77.754409, location_precision: "project" },
    ];

    sandbox.renderMapMarkers(fiveListings);
    // Multi-property locality circle does not attach an ambiguous click-to-select handler
    assert.equal(circleHandlers.length, 0);
    // Group popup lists both #1 and #3 and provides explicit Select #1 / Select #3 buttons
    const groupPopup = popups.find((p) => collectText(p).includes("not a verified boundary"));
    assert.ok(groupPopup);
    assert.match(collectText(groupPopup), /#1 Flat 1/);
    assert.match(collectText(groupPopup), /#3 Provident Botanico/);
    const btns = collectButtons(groupPopup);
    assert.equal(btns.length, 2);
    btns[1].listeners.click();
    assert.equal(propSelect.value, "2");
    assert.match(statusEl.textContent, /Displayed: 5.*Property\/project: 2.*Approximate locality: 2.*Unavailable: 1/);
});

test("Batch 2A.5.2 all-property show_map updates recommendationState so subsequent single-property map keeps upgraded coordinates", async () => {
    const code = '"use strict";\n' + fs.readFileSync(path.resolve("frontend/js/app.js"), "utf8");
    const sid = "sess-2a52";
    const statusEl = { hidden: true, textContent: "", dataset: {} };
    const propSelect = {
        value: "",
        children: [],
        replaceChildren(...a) { this.children = [...a]; },
        appendChild(c) { this.children.push(c); return c; },
        addEventListener() {},
    };
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        textContent: "",
        value: "",
        hidden: false,
        disabled: false,
        style: {},
        attrs: {},
        children: [],
        setAttribute(k, v) { this.attrs[k] = v; },
        getAttribute(k) { return this.attrs[k] ?? null; },
        removeAttribute(k) { delete this.attrs[k]; },
        appendChild(c) { this.children.push(c); return c; },
        append(...a) { a.forEach((x) => this.children.push(x)); },
        replaceChildren(...a) { this.children = [...a]; },
        remove() {},
        addEventListener() {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    });

    const staleFive = [
        { inventory: "live", listing_id: "L1", title: "Flat 1", latitude: null, longitude: null, location_precision: "unknown" },
        { inventory: "live", listing_id: "L2", title: "Incor Carmel Heights", latitude: 12.9603892, longitude: 77.748192, location_precision: "project" },
        { inventory: "live", listing_id: "L3", title: "Provident Botanico", latitude: null, longitude: null, location_precision: "unknown" },
        { inventory: "live", listing_id: "L4", title: "Anahata", latitude: null, longitude: null, location_precision: "unknown" },
        { inventory: "live", listing_id: "L5", title: "Sobha Habitech", latitude: 12.9776677, longitude: 77.7072956, location_precision: "locality" },
    ];
    const upgradedFive = [
        { inventory: "live", listing_id: "L1", title: "Flat 1", latitude: 12.9696365, longitude: 77.7497448, location_precision: "locality" },
        { inventory: "live", listing_id: "L2", title: "Incor Carmel Heights", latitude: 12.9603892, longitude: 77.748192, location_precision: "project" },
        { inventory: "live", listing_id: "L3", title: "Provident Botanico", latitude: 12.9696365, longitude: 77.7497448, location_precision: "locality" },
        { inventory: "live", listing_id: "L4", title: "Anahata", latitude: 12.9696365, longitude: 77.7497448, location_precision: "locality" },
        { inventory: "live", listing_id: "L5", title: "Sobha Habitech", latitude: 12.982578, longitude: 77.754409, location_precision: "project" },
    ];

    let step = 0;
    const sandbox = {
        window: {
            L: {
                map: () => ({ setView() { return this; }, fitBounds() {}, invalidateSize() {} }),
                tileLayer: () => ({ addTo() { return this; } }),
                layerGroup: () => ({ clearLayers() {}, addTo() { return this; } }),
                marker: () => ({ bindPopup() { return this; }, openPopup() {}, on() { return this; }, addTo() { return this; } }),
                circle: () => ({ bindPopup() { return this; }, openPopup() {}, on() { return this; }, addTo() { return this; } }),
            },
            addEventListener() {},
            location: { search: "" },
        },
        document: {
            body: makeEl("body"),
            getElementById: (id) => {
                if (id === "property-map") return makeEl("div");
                if (id === "map-property-select") return propSelect;
                if (id === "map-status") return statusEl;
                return null;
            },
            createElement: (tag) => makeEl(tag),
            createTextNode: (t) => ({ textContent: t }),
            createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener() {},
        },
        navigator: {},
        URL,
        sessionStorage: { getItem: () => sid, setItem() {}, removeItem() {} },
        localStorage: { getItem: () => sid, setItem() {}, removeItem() {} },
        fetch: async (url) => {
            const u = String(url);
            if (u.endsWith(`/api/conversations/${sid}/messages`)) {
                return { ok: true, status: 200, json: async () => ([{ turn_id: 1, role: "customer", content: "Search" }]) };
            }
            if (u.endsWith(`/api/conversations/${sid}/state`)) {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: sid,
                        channel: "browser_text",
                        created_at: "2026-12-24T10:00:00Z",
                        requirements: {},
                        matched_properties: [],
                        live_listings: staleFive,
                        match_summaries: {},
                        search_outcome: { status: "ok", inventory: "live", referenceable: true },
                    }),
                };
            }
            if (u.endsWith("/api/agent/turn")) {
                step += 1;
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        session_id: sid,
                        intent: "property_search",
                        reply: "Map opened",
                        next_action: { action: "show_map", message: "Map opened", property_ids: [] },
                        requirements: {},
                        matched_properties: [],
                        live_listings: step === 1 ? upgradedFive : [upgradedFive[2]],
                    }),
                };
            }
            throw new Error(`Unexpected fetch: ${u}`);
        },
        console,
        requestAnimationFrame: (fn) => fn(),
        setTimeout,
        clearTimeout,
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);

    await sandbox.initializeConversation();
    await sandbox.sendMessage("Show me all these properties on the map.");
    assert.match(statusEl.textContent, /Property\/project: 2.*Approximate locality: 3.*Unavailable: 0/);

    await sandbox.sendMessage("Show me the third property on the map.");
    assert.match(statusEl.textContent, /Property\/project: 2.*Approximate locality: 3.*Unavailable: 0/);
    assert.equal(propSelect.value, "2");
});
