import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

function loadAppHelpers() {
    const appPath = path.resolve("frontend/js/app.js");
    const code = fs.readFileSync(appPath, "utf8");
    const elements = new Map();
    const makeEl = (tag = "div") => ({
        tagName: tag.toUpperCase(),
        className: "",
        textContent: "",
        hidden: false,
        dataset: {},
        style: {},
        children: [],
        attributes: {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        appendChild(c) { this.children.push(c); return c; },
        append(...args) { args.forEach((a) => this.children.push(a)); },
        replaceChildren(...args) { this.children = [...args]; },
        addEventListener() {},
        setAttribute(k, v) { this.attributes[k] = v; },
        getAttribute(k) { return this.attributes[k] ?? null; },
        querySelector() { return null; },
        querySelectorAll() { return []; },
    });
    const reqList = makeEl("ul");
    const reqGroups = makeEl("div");
    const reqEmpty = makeEl("p");
    elements.set("requirements-list", reqList);
    elements.set("requirements-groups", reqGroups);
    elements.set("requirements-empty", reqEmpty);

    const sandbox = {
        window: { addEventListener() {}, location: { search: "" } },
        document: {
            getElementById: (id) => elements.get(id) || null,
            createElement: (tag) => makeEl(tag),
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
    return { sandbox, reqList, reqGroups };
}

function collectText(node) {
    if (!node) return "";
    if (typeof node === "string") return node;
    const own = node.textContent || "";
    const kids = Array.isArray(node.children) ? node.children.map(collectText).join(" ") : "";
    return `${own} ${kids}`.trim();
}

test("Batch 1 frontend renders enriched card titles, specs, and advanced requirements", () => {
    const { sandbox, reqList, reqGroups } = loadAppHelpers();

    const titleWithProject = sandbox.formatPropertyCardTitle({
        property_id: 18189,
        project_name_normalized: "Ravoos Rainbow",
        location: "bangalore",
        locality: "Whitefield",
        sub_locality: "Vinayaka Layout",
        configuration: "2 BHK",
        property_type: "flat",
    });
    assert.equal(titleWithProject, "Ravoos Rainbow");

    const titleWithLocality = sandbox.formatPropertyCardTitle({
        property_id: 16589,
        location: "bangalore",
        locality: "Whitefield",
        configuration: "2 BHK",
        property_type: "flat",
    });
    assert.equal(titleWithLocality, "2 BHK Apartment in Whitefield");

    const card = sandbox.createPropertyCard(
        {
            property_id: 16589,
            location: "bangalore",
            locality: "Whitefield",
            configuration: "2 BHK",
            property_type: "flat",
            listing_price: 4880000,
            furnishing: "unfurnished",
            bathrooms: 2,
            balconies: 1,
            carpet_area_sqft: 921,
            floor_number: 2,
            total_floors: 3,
            facing: "east",
            is_synthetic: false,
            source_name: "kaggle_house_price_india",
        },
        null,
        2,
        {}
    );
    const cardText = collectText(card);
    assert.match(cardText, /921 sq ft carpet/);
    assert.match(cardText, /Unfurnished/);
    assert.match(cardText, /2 bath/);
    assert.match(cardText, /Floor 2\/3/);

    sandbox.renderRequirements({
        location: "Whitefield, Bangalore",
        configuration: "2 BHK",
        furnishing: "semi_furnished",
        min_bathrooms: 2,
        min_carpet_area_sqft: 900,
        area: "Min 900 sq ft carpet",
    });
    const listText = collectText(reqList);
    const groupsText = collectText(reqGroups);
    assert.match(listText, /Semi Furnished/);
    assert.match(listText, /Min 900 sq ft carpet/);
    assert.match(groupsText, /Semi Furnished/);
    assert.match(groupsText, /Min 2/);
});
