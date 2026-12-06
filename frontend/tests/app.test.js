const { test, describe } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

// --------------------------------------------------
// Minimal DOM implementation for dependency-free tests
// --------------------------------------------------

class TestNode {
    constructor(type, tagName = null, text = "") {
        this.type = type;
        this.tagName = tagName;
        this.text = text;
        this.childNodes = [];
        this.attributes = {};
    }

    appendChild(node) {
        if (node.type === "fragment") {
            this.childNodes.push(...node.childNodes);
            node.childNodes = [];
        } else {
            this.childNodes.push(node);
        }

        return node;
    }

    append(...nodes) {
        nodes.forEach(node => this.appendChild(node));
    }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }

    get textContent() {
        if (this.type === "text") {
            return this.text;
        }

        return this.childNodes
            .map(child => child.textContent)
            .join("");
    }

    set textContent(value) {
        this.childNodes = [];
        this.text = String(value);

        if (this.type !== "text" && this.text.length > 0) {
            this.childNodes.push(
                new TestNode("text", null, this.text)
            );
        }
    }
}

// --------------------------------------------------
// Mock document
// --------------------------------------------------

const documentMock = {
    createElement(tag) {
        return new TestNode("element", tag);
    },

    createTextNode(text) {
        return new TestNode("text", null, String(text));
    },

    createDocumentFragment() {
        return new TestNode("fragment");
    },

    getElementById() {
        return null;
    },

    querySelectorAll() {
        return [];
    }
};

// --------------------------------------------------
// Load actual parser from app.js
// --------------------------------------------------

const appPath = path.join(
    __dirname,
    "..",
    "js",
    "app.js"
);

const source = fs.readFileSync(appPath, "utf8");

const context = {
    document: documentMock,
    window: {
        addEventListener() { }
    },
    console,
    Intl,
    Date,
    String,
    Number,
    Array,
    Object,
    RegExp,
    URL
};

vm.createContext(context);

// Expose the actual functions only inside the test VM.
vm.runInContext(
    source + `
        globalThis.testExports = {
            parseMarkdown,
            splitTableRow,
            createPropertyCard,
            createLiveListingCard,
            createMatchSection,
            splitForSpeech,
            voiceErrorMessage,
            micErrorMessage,
            formatDuration
        };
    `,
    context
);

const {
    parseMarkdown,
    splitTableRow,
    createPropertyCard,
    createLiveListingCard,
    createMatchSection,
    splitForSpeech,
    voiceErrorMessage,
    micErrorMessage,
    formatDuration
} = context.testExports;

// --------------------------------------------------
// DOM inspection helpers
// --------------------------------------------------

function findElements(node, tagName) {
    const results = [];

    for (const child of node.childNodes || []) {
        if (child.tagName === tagName) {
            results.push(child);
        }

        results.push(
            ...findElements(child, tagName)
        );
    }

    return results;
}

// --------------------------------------------------
// Markdown rendering tests
// --------------------------------------------------

describe("RealtyVoice AI Markdown rendering", () => {

    test("renders bold text", () => {
        const result = parseMarkdown(
            "This is **bold** text."
        );

        const strong = findElements(result, "strong");

        assert.equal(strong.length, 1);
        assert.equal(strong[0].textContent, "bold");
    });

    test("renders italic text", () => {
        const result = parseMarkdown(
            "This is *italic* text."
        );

        const italic = findElements(result, "em");

        assert.equal(italic.length, 1);
        assert.equal(italic[0].textContent, "italic");
    });

    test("renders unordered lists", () => {
        const result = parseMarkdown(
            "- Chennai\n- Bangalore\n- Hyderabad"
        );

        const lists = findElements(result, "ul");
        const items = findElements(result, "li");

        assert.equal(lists.length, 1);
        assert.equal(items.length, 3);
        assert.equal(items[0].textContent, "Chennai");
    });

    test("renders ordered lists", () => {
        const result = parseMarkdown(
            "1. First\n2. Second\n3. Third"
        );

        const lists = findElements(result, "ol");
        const items = findElements(result, "li");

        assert.equal(lists.length, 1);
        assert.equal(items.length, 3);
    });

    test("renders Markdown tables", () => {
        const result = parseMarkdown(
            "| Property | Location |\n" +
            "|---|---|\n" +
            "| Residency | Chennai |\n" +
            "| Apartments | Bangalore |"
        );

        const tables = findElements(result, "table");
        const headers = findElements(result, "th");
        const cells = findElements(result, "td");

        assert.equal(tables.length, 1);
        assert.equal(headers.length, 2);
        assert.equal(cells.length, 4);
        assert.equal(cells[0].textContent, "Residency");
    });

    test("renders headings", () => {
        const result = parseMarkdown(
            "## Available Properties"
        );

        const headings = findElements(result, "h2");

        assert.equal(headings.length, 1);
        assert.equal(
            headings[0].textContent,
            "Available Properties"
        );
    });

    test("renders inline code", () => {
        const result = parseMarkdown(
            "Use `property_id` here."
        );

        const code = findElements(result, "code");

        assert.equal(code.length, 1);
        assert.equal(code[0].textContent, "property_id");
    });

    test("preserves line breaks", () => {
        const result = parseMarkdown(
            "First line\nSecond line"
        );

        const breaks = findElements(result, "br");

        assert.equal(breaks.length, 1);
    });

});

// --------------------------------------------------
// Markdown security tests
// --------------------------------------------------

describe("Markdown security", () => {

    test("does not create executable script elements", () => {
        const result = parseMarkdown(
            '<script>alert("XSS")</script>'
        );

        assert.equal(
            findElements(result, "script").length,
            0
        );

        assert.equal(
            result.textContent,
            '<script>alert("XSS")</script>'
        );
    });

    test("does not interpret raw HTML as DOM elements", () => {
        const result = parseMarkdown(
            '<img src=x onerror="alert(1)">'
        );

        assert.equal(
            findElements(result, "img").length,
            0
        );

        assert.equal(
            result.textContent,
            '<img src=x onerror="alert(1)">'
        );
    });

    test("rejects javascript URL links", () => {
        const result = parseMarkdown(
            "[Click](javascript:alert(1))"
        );

        assert.equal(
            findElements(result, "a").length,
            0
        );
    });

    test("allows HTTPS links safely", () => {
        const result = parseMarkdown(
            "[Visit](https://example.com)"
        );

        const links = findElements(result, "a");

        assert.equal(links.length, 1);

        assert.equal(
            links[0].attributes.href,
            "https://example.com"
        );

        assert.equal(
            links[0].attributes.rel,
            "noopener noreferrer"
        );
    });

});

// --------------------------------------------------
// Markdown table parsing tests
// --------------------------------------------------

test("splits Markdown table cells correctly", () => {
    const result = splitTableRow(
        "| Name | Location |"
    );

    assert.deepEqual(
        Array.from(result),
        [
            "Name",
            "Location"
        ]
    );
});
// --------------------------------------------------
// Property provenance and price-note tests
// --------------------------------------------------

describe("Property card provenance", () => {

    test("labels synthetic records correctly", () => {
        const card = createPropertyCard({
            property_id: 101,
            project_name: "Demo Apartment",
            location: "Delhi",
            property_type: "apartment",
            is_synthetic: true,
            source_name: "synthetic_demo"
        });

        assert.ok(
            card.textContent.includes("Synthetic Demo Record")
        );
    });

    test("labels records with missing provenance as unknown", () => {
        const card = createPropertyCard({
            property_id: 102,
            project_name: "Unknown Apartment",
            location: "Chennai",
            property_type: "apartment",
            is_synthetic: false,
            source_name: null
        });

        assert.ok(
            card.textContent.includes("Source / Verification Unknown")
        );
    });

    test("displays price_note when provided", () => {
        const card = createPropertyCard({
            property_id: 103,
            project_name: "Test Apartment",
            location: "Bangalore",
            property_type: "apartment",
            is_synthetic: false,
            source_name: "test_dataset",
            price_note: "Indicative price from historical dataset"
        });

        assert.ok(
            card.textContent.includes("Price Note")
        );

        assert.ok(
            card.textContent.includes(
                "Indicative price from historical dataset"
            )
        );
    });

});

describe("Live listing card", () => {

    test("labels the card as live and unconfirmed, with source", () => {
        const card = createLiveListingCard({
            title: "3 BHK in Pune",
            locality: "Baner",
            city: "Pune",
            price_text: "1.2 Cr",
            url: "https://www.99acres.com/x",
            source: "99acres listings fetched through the API.SH data service"
        });

        assert.ok(card.textContent.includes("Live listing"));
        assert.ok(card.textContent.includes("not confirmed"));
        assert.ok(card.textContent.includes("API.SH"));
        assert.ok(card.textContent.includes("Not stated"));
    });

    test("only http(s) links become anchors", () => {
        const bad = createLiveListingCard({
            title: "x",
            url: "javascript:alert(1)"
        });
        const good = createLiveListingCard({
            title: "x",
            url: "https://www.99acres.com/x"
        });

        assert.equal(findElements(bad, "a").length, 0);
        assert.equal(findElements(good, "a").length, 1);
    });

    test("displays covered area with covered label when carpet area is absent", () => {
        const viaText = createLiveListingCard({
            title: "2 BHK in Whitefield",
            area_text: "1310 sq ft covered"
        });
        const viaFallback = createLiveListingCard({
            title: "2 BHK in Whitefield",
            covered_area: 1310,
            covered_area_unit: "Sq-ft"
        });

        assert.ok(viaText.textContent.includes("1310 sq ft covered"));
        assert.ok(viaFallback.textContent.includes("1310 sq ft covered"));
    });

    test("does not render covered or plot area when unit is missing", () => {
        const missingCoveredUnit = createLiveListingCard({
            title: "2 BHK in Whitefield",
            covered_area: 1310,
            covered_area_unit: null
        });
        const missingPlotUnit = createLiveListingCard({
            title: "Plot in Whitefield",
            plot_area: 2400,
            plot_area_unit: "   "
        });

        assert.ok(!missingCoveredUnit.textContent.includes("Area:"));
        assert.ok(!missingCoveredUnit.textContent.includes("1310"));
        assert.ok(!missingPlotUnit.textContent.includes("Area:"));
        assert.ok(!missingPlotUnit.textContent.includes("2400"));
    });
});


describe("Voice helpers (6.1, 6.3, 6.4)", () => {

    test("splits long replies into sentence segments under the limit", () => {
        const sentence = "This is a fairly long sentence about a property in Whitefield. ";
        const text = sentence.repeat(20);
        const segments = splitForSpeech(text, 200);

        assert.ok(segments.length > 1);
        assert.ok(segments.every((s) => s.length <= 200));
        assert.ok(segments.every((s) => s.endsWith(".")));
        assert.equal(
            segments.join(" ").replace(/\s+/g, " "),
            text.replace(/\s+/g, " ").trim()
        );
    });

    test("keeps a short reply as one segment and ignores empty text", () => {
        // Arrays come from another VM realm, so compare as JSON.
        const json = (value) => JSON.stringify(value);

        assert.equal(json(splitForSpeech("Hello there. How are you?", 450)),
            json(["Hello there. How are you?"]));
        assert.equal(json(splitForSpeech("   ")), "[]");
        assert.equal(json(splitForSpeech(null)), "[]");
    });

    test("splits one very long sentence without losing words", () => {
        const text = Array.from({ length: 120 }, (_, i) => `word${i}`).join(" ");
        const segments = splitForSpeech(text, 100);

        assert.ok(segments.every((s) => s.length <= 100));
        assert.equal(segments.join(" "), text);
    });

    test("handles Hindi sentence endings", () => {
        const text = "\u092f\u0939 \u090f\u0915 \u0918\u0930 \u0939\u0948\u0964 \u092f\u0939 \u0926\u0942\u0938\u0930\u093e \u0918\u0930 \u0939\u0948\u0964";
        assert.equal(splitForSpeech(text, 20).length, 2);
    });

    test("maps voice service statuses to clear messages", () => {
        assert.ok(voiceErrorMessage(400).includes("No audio"));
        assert.ok(voiceErrorMessage(413).includes("too long"));
        assert.ok(voiceErrorMessage(415).includes("format"));
        assert.ok(voiceErrorMessage(429).includes("busy"));
        assert.ok(voiceErrorMessage(504).includes("too long to respond"));
        assert.ok(voiceErrorMessage(503, "Voice services are not configured").includes("not set up"));
        assert.ok(voiceErrorMessage(503, "usage limit").includes("unavailable"));
        assert.ok(voiceErrorMessage(500).includes("failed"));
    });

    test("maps microphone errors to clear messages", () => {
        assert.ok(micErrorMessage({ name: "NotAllowedError" }).includes("blocked"));
        assert.ok(micErrorMessage({ name: "NotFoundError" }).includes("No microphone"));
        assert.ok(micErrorMessage({ name: "NotReadableError" }).includes("in use"));
        assert.ok(micErrorMessage({ name: "SecurityError" }).includes("https"));
        assert.ok(micErrorMessage({ name: "UnsupportedError" }).includes("not support"));
        assert.ok(micErrorMessage(null).includes("could not be started"));
    });

    test("formats recording time", () => {
        assert.equal(formatDuration(0), "0:00");
        assert.equal(formatDuration(5.9), "0:05");
        assert.equal(formatDuration(65), "1:05");
        assert.equal(formatDuration(-3), "0:00");
    });
});

describe("Why it matches (6.8)", () => {

    test("shows what was asked versus what the property has, plus cautions", () => {
        const section = createMatchSection({
            matched: [
                { filter: "location", requested: "Whitefield", actual: "Whitefield, Bengaluru" },
                { filter: "budget", requested: "5,000,000 to 9,000,000", actual: "6,000,000-9,500,000" }
            ],
            notes: [{ code: "price_range_above_budget", message: "Prices run up to 9,500,000, above the budget maximum." }]
        });

        assert.ok(section.textContent.includes("Why it matches"));
        assert.ok(section.textContent.includes("you asked for Whitefield"));
        assert.ok(section.textContent.includes("Budget"));
        assert.ok(section.textContent.includes("above the budget maximum"));
    });

    test("no section without a summary, and card shows it when given", () => {
        assert.equal(createMatchSection(null), null);
        assert.equal(createMatchSection({ matched: [], notes: [] }), null);

        const card = createPropertyCard(
            { property_id: 1, project_name: "X", is_synthetic: true, source_name: "s" },
            { matched: [{ filter: "location", requested: "A", actual: "A" }], notes: [] }
        );

        assert.ok(card.textContent.includes("Why it matches"));
    });
});
