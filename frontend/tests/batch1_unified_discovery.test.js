import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

function loadApp() {
    const html = fs.readFileSync(path.resolve("frontend/index.html"), "utf-8");
    const js = fs.readFileSync(path.resolve("frontend/js/app.js"), "utf-8");

    const elements = new Map();
    const createEl = (tag) => {
        const el = {
            tagName: String(tag).toUpperCase(),
            className: "",
            textContent: "",
            children: [],
            attributes: {},
            listeners: {},
            hidden: false,
            disabled: false,
            setAttribute(k, v) { this.attributes[k] = String(v); },
            getAttribute(k) { return this.attributes[k] ?? null; },
            appendChild(c) { if (c && typeof c === "object") c.parentNode = this; this.children.push(c); return c; },
            append(...cs) { cs.forEach((c) => this.children.push(c)); },
            replaceChildren(...cs) { this.children = [...cs]; },
            replaceChild(n, o) {
                const i = this.children.indexOf(o);
                if (i >= 0) this.children[i] = n;
            },
            addEventListener(evt, fn) {
                this.listeners[evt] = this.listeners[evt] || [];
                this.listeners[evt].push(fn);
            },
            click() {
                (this.listeners.click || []).forEach((fn) => fn({ stopPropagation() {} }));
            },
            focus() {},
        };
        return el;
    };

    const document = {
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, createEl("div"));
            return elements.get(id);
        },
        createElement: createEl,
        createTextNode(t) { return { textContent: String(t) }; },
        querySelectorAll() { return []; },
        querySelector() { return null; },
        addEventListener() {},
        body: createEl("body"),
    };

    const ctx = {
        window: {
            location: { href: "http://127.0.0.1:8000/" },
            addEventListener() {},
            matchMedia: () => ({ matches: false, addEventListener() {} }),
        },
        document,
        URL,
        Intl,
        navigator: {},
        sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        module: { exports: {} },
        console,
        setTimeout,
        clearTimeout,
    };
    ctx.window.document = document;
    vm.createContext(ctx);
    vm.runInContext(js, ctx);
    return { ctx, html };
}

test("Batch 1: gallery navigation, error placeholder, enriched demo card, and live listing link", () => {
    const { ctx } = loadApp();
    const { createPropertyImageGallery, createPropertyCard, createLiveListingCard } = ctx.module.exports;

    // 1. Gallery with 2 valid images + 1 invalid javascript URL
    const gallery = createPropertyImageGallery(
        ["https://img.example.com/1.jpg", "javascript:alert(1)", "https://img.example.com/2.jpg"],
        "Alpine Fiesta"
    );
    assert.equal(gallery.className, "property-gallery");
    const stage = gallery.children[0];
    const controls = gallery.children[1];
    const img = stage.children[0];
    assert.equal(img.src, "https://img.example.com/1.jpg");
    assert.equal(img.loading, "lazy");
    assert.equal(controls.children[1].textContent, "1 / 2");

    // Next button advances slide
    controls.children[2].click();
    assert.equal(img.src, "https://img.example.com/2.jpg");
    assert.equal(controls.children[1].textContent, "2 / 2");

    // Broken image triggers fallback placeholder
    (img.listeners.error || []).forEach((fn) => fn());
    assert.equal(stage.children[0].className, "property-media-fallback");

    // 2. Enriched demo property card
    const demoCard = createPropertyCard(
        {
            property_id: 16559,
            configuration: "2 BHK",
            property_type: "flat",
            location: "bangalore",
            locality: "whitefield",
            listing_price: 5200000,
            carpet_area_sqft: 936,
            furnishing: "unfurnished",
            bathrooms: 2,
            is_synthetic: false,
            source_name: "kaggle_house_price_india",
            price_conflict_status: "CALL_FOR_PRICE_CONFLICT",
            duplicate_group: { member_count: 3, classification: "observable_equivalence" },
        },
        null,
        1
    );
    const dumpTree = (node) => {
        if (!node || typeof node !== "object") return String(node || "");
        const attrs = node.href ? ` ${node.href}` : "";
        return [node.textContent || "", attrs, ...(node.children || []).map(dumpTree)].join(" ");
    };
    const textDump = dumpTree(demoCard);
    assert.match(textDump, /936 sq ft carpet/);
    assert.match(textDump, /unfurnished/i);
    assert.match(textDump, /2 bath/);
    assert.match(textDump, /3 equivalent historical records/);

    // 3. Live listing card shows View Original Listing link
    const liveCard = createLiveListingCard(
        {
            listing_id: "MB-101",
            listing_kind: "property",
            canonical_source: "magicbricks",
            source: "Magicbricks",
            title: "2 BHK in Whitefield",
            thumbnail_url: "https://img.magicbricks.com/thumb.jpg",
            url: "https://www.magicbricks.com/propertyDetails/MB-101",
            price: 7500000,
            currency: "INR",
        },
        1
    );
    const liveDump = dumpTree(liveCard);
    assert.match(liveDump, /View Original Listing/);
    assert.match(liveDump, /https:\/\/www\.magicbricks\.com\/propertyDetails\/MB-101/);
});
