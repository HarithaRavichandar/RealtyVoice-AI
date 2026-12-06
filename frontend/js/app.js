/**
 * RealtyVoice AI
 * Frontend integration with FastAPI backend.
 *
 * Features:
 * - Backend health check
 * - Conversation creation and session restoration
 * - Agent message exchange
 * - Expired-session recovery with one retry
 * - Safe DOM rendering
 * - Customer requirements display
 * - Matched property cards
 * - Suggestion buttons
 * - Callback status cards (success / pending)
 * - Typing indicator while waiting for agent
 * - Error toast notifications
 * - Auto-resize textarea
 * - Enter / Shift+Enter keyboard handling
 * - Voice input/output via Sarvam AI (STT + TTS)
 */

// ==================================================
// 1. DOM REFERENCES
// ==================================================

const statusEl = document.getElementById("conn-status");
const sendBtn = document.getElementById("send-btn");
const msgInput = document.getElementById("msg-input");
const chatContainer = document.getElementById("chat");
const welcomeSection = document.getElementById("welcome");

const requirementsPanel = document.getElementById("requirements");
const requirementsList = document.getElementById("requirements-list");

const propertiesPanel = document.getElementById("properties");
const propertiesList = document.getElementById("properties-list");

const micBtn = document.getElementById("mic-btn");
const voiceStatusEl = document.getElementById("voice-status");
const playbackControls = document.getElementById("playback-controls");
const playbackLabel = document.getElementById("playback-label");
const pauseBtn = document.getElementById("pause-btn");
const replayBtn = document.getElementById("replay-btn");
const stopBtn = document.getElementById("stop-btn");
const handsFreeToggle = document.getElementById("handsfree-toggle");

const SESSION_STORAGE_KEY = "session_id";

// ==================================================
// 2. APPLICATION STATE
// ==================================================

let sessionId = null;
let busy = false;

// Voice state: "idle" | "listening" | "thinking" | "speaking"
let voiceState = "idle";
let mediaRecorder = null;
let audioChunks = [];
let currentAudio = null;

// Recording limits and timers.
const MAX_RECORDING_SECONDS = 60;
const MIN_RECORDING_SECONDS = 0.6;
let recordingTimer = null;
let recordingStopTimeout = null;
let recordingStartedAt = 0;

// Spoken replies are sent to text-to-speech in short segments.
const TTS_SEGMENT_CHARS = 450;
let playbackToken = 0;
let playbackState = "idle"; // "idle" | "loading" | "playing" | "paused"
let finishCurrentSegment = null;
let lastSpoken = null; // { text, language, blobs }

// Hands-free mode listens again after each spoken reply.
let handsFree = false;
let emptyTranscriptStreak = 0;
const MAX_EMPTY_TRANSCRIPTS = 3;

// ==================================================
// 3. FORMATTING HELPERS
// ==================================================

const inrFormatter = new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0
});

function formatPrice(value) {
    if (value === null || value === undefined || value === "") {
        return null;
    }

    const number = Number(value);

    if (!Number.isFinite(number)) {
        return String(value);
    }

    return inrFormatter.format(number);
}

function hasValue(value) {
    if (value === null || value === undefined || value === "") {
        return false;
    }

    if (Array.isArray(value)) {
        return value.length > 0;
    }

    if (typeof value === "string") {
        return value.trim().length > 0;
    }

    return true;
}

function formatDate(value) {
    if (!hasValue(value)) return null;

    const date = new Date(value);

    if (Number.isNaN(date.getTime())) {
        return String(value);
    }

    return new Intl.DateTimeFormat("en-IN", {
        day: "numeric",
        month: "short",
        year: "numeric"
    }).format(date);
}

// ==================================================
// 4. GENERAL UI HELPERS
// ==================================================

function setStatus(message, connected = false) {
    if (!statusEl) return;

    statusEl.textContent = message;
    statusEl.style.color = connected ? "#4caf50" : "#f44336";
}

function updateSendButton() {
    if (!sendBtn || !msgInput) return;

    const hasText = msgInput.value.trim().length > 0;

    sendBtn.disabled = busy || !sessionId || !hasText;
}

function showChat() {
    if (chatContainer) {
        chatContainer.hidden = false;
        chatContainer.removeAttribute("hidden");
    }

    if (welcomeSection) {
        welcomeSection.hidden = true;
        welcomeSection.classList.add("hidden");
    }
}

function createTextElement(tag, className, text) {
    const element = document.createElement(tag);

    if (className) {
        element.className = className;
    }

    element.textContent = String(text);

    return element;
}

// ==================================================
// 5. CHAT MESSAGE RENDERING
// ==================================================

function renderMessage(message, sender = "assistant") {
    if (!chatContainer || !hasValue(message)) return;

    showChat();

    const bubble = document.createElement("div");
    bubble.className = sender === "user" ? "bubble user" : "bubble assistant";

    if (sender === "assistant") {
        // Parse markdown safely without using innerHTML.
        const contentEl = parseMarkdown(message);
        bubble.appendChild(contentEl);
    } else {
        // User messages are plain text.
        bubble.textContent = String(message);
    }

    chatContainer.appendChild(bubble);
    chatContainer.scrollTop = chatContainer.scrollHeight;
}

// Safe, dependency-free Markdown renderer.
// All generated elements are created through DOM APIs; untrusted content is
// assigned only through textContent or text nodes. No innerHTML is used.
function parseMarkdown(markdown) {
    const container = document.createElement("div");
    const lines = String(markdown).split(/\r?\n/);

    let index = 0;

    while (index < lines.length) {
        const line = lines[index].trim();

        if (!line) {
            index += 1;
            continue;
        }

        // Markdown table: header row followed by a separator row.
        if (
            line.includes("|") &&
            index + 1 < lines.length &&
            /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[index + 1])
        ) {
            const table = document.createElement("table");
            const thead = document.createElement("thead");
            const tbody = document.createElement("tbody");
            const headerRow = document.createElement("tr");

            splitTableRow(line).forEach((cellText) => {
                const th = document.createElement("th");
                th.appendChild(parseInline(cellText));
                headerRow.appendChild(th);
            });

            thead.appendChild(headerRow);
            table.append(thead, tbody);
            index += 2;

            while (
                index < lines.length &&
                lines[index].includes("|") &&
                lines[index].trim()
            ) {
                const row = document.createElement("tr");

                splitTableRow(lines[index]).forEach((cellText) => {
                    const td = document.createElement("td");
                    td.appendChild(parseInline(cellText));
                    row.appendChild(td);
                });

                tbody.appendChild(row);
                index += 1;
            }

            container.appendChild(table);
            continue;
        }

        // Headings.
        const headingMatch = line.match(/^(#{1,6})\s+(.+)$/);

        if (headingMatch) {
            const heading = document.createElement(
                `h${headingMatch[1].length}`
            );

            heading.appendChild(parseInline(headingMatch[2]));
            container.appendChild(heading);
            index += 1;
            continue;
        }

        // Consecutive ordered or unordered list items.
        const unorderedMatch = line.match(/^[-*+]\s+(.+)$/);
        const orderedMatch = line.match(/^\d+[.)]\s+(.+)$/);

        if (unorderedMatch || orderedMatch) {
            const list = document.createElement(
                unorderedMatch ? "ul" : "ol"
            );

            while (index < lines.length) {
                const current = lines[index].trim();

                const itemMatch = unorderedMatch
                    ? current.match(/^[-*+]\s+(.+)$/)
                    : current.match(/^\d+[.)]\s+(.+)$/);

                if (!itemMatch) break;

                const item = document.createElement("li");
                item.appendChild(parseInline(itemMatch[1]));
                list.appendChild(item);
                index += 1;
            }

            container.appendChild(list);
            continue;
        }

        // Paragraph with soft line breaks preserved as <br>.
        const paragraph = document.createElement("p");
        let firstLine = true;

        while (index < lines.length && lines[index].trim()) {
            const current = lines[index].trim();

            if (
                /^(#{1,6})\s+/.test(current) ||
                /^[-*+]\s+/.test(current) ||
                /^\d+[.)]\s+/.test(current)
            ) {
                break;
            }

            if (
                current.includes("|") &&
                index + 1 < lines.length &&
                /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[index + 1])
            ) {
                break;
            }

            if (!firstLine) {
                paragraph.appendChild(document.createElement("br"));
            }

            paragraph.appendChild(parseInline(current));
            firstLine = false;
            index += 1;
        }

        if (paragraph.childNodes.length) {
            container.appendChild(paragraph);
        } else {
            // Defensive progress guard for malformed input.
            index += 1;
        }
    }

    return container;
}

function splitTableRow(row) {
    let value = row.trim();

    if (value.startsWith("|")) {
        value = value.slice(1);
    }

    if (value.endsWith("|")) {
        value = value.slice(0, -1);
    }

    return value.split("|").map((cell) => cell.trim());
}

// Parse a small safe subset of inline Markdown.
function parseInline(text) {
    const fragment = document.createDocumentFragment();
    const input = String(text);

    const tokenPattern =
        /(\*\*[^*]+\*\*|__[^_]+__|(?<!\*)\*[^*\n]+\*(?!\*)|(?<!_)_[^_\n]+_(?!_)|`[^`]+`|\[([^\]]+)\]\(([^)\s]+)\))/g;

    let lastIndex = 0;
    let match;

    while ((match = tokenPattern.exec(input)) !== null) {
        if (match.index > lastIndex) {
            fragment.appendChild(
                document.createTextNode(
                    input.slice(lastIndex, match.index)
                )
            );
        }

        const token = match[0];
        let element = null;

        if (token.startsWith("**") || token.startsWith("__")) {
            element = document.createElement("strong");
            element.textContent = token.slice(2, -2);

        } else if (
            (token.startsWith("*") && token.endsWith("*")) ||
            (token.startsWith("_") && token.endsWith("_"))
        ) {
            element = document.createElement("em");
            element.textContent = token.slice(1, -1);

        } else if (token.startsWith("`")) {
            element = document.createElement("code");
            element.textContent = token.slice(1, -1);

        } else if (token.startsWith("[")) {
            const label = match[2];
            const href = match[3];

            if (/^(https?:\/\/|mailto:)/i.test(href)) {
                element = document.createElement("a");
                element.textContent = label;
                element.setAttribute("href", href);
                element.setAttribute("target", "_blank");
                element.setAttribute("rel", "noopener noreferrer");
            } else {
                element = document.createTextNode(label);
            }
        }

        if (element) {
            fragment.appendChild(element);
        } else {
            fragment.appendChild(document.createTextNode(token));
        }

        lastIndex = tokenPattern.lastIndex;
    }

    if (lastIndex < input.length) {
        fragment.appendChild(
            document.createTextNode(input.slice(lastIndex))
        );
    }

    return fragment;
}

function showError(message) {
    renderMessage(message, "assistant");
}

// ==================================================
// 6. TYPING INDICATOR
// ==================================================

let typingBubble = null;

function showTypingIndicator() {
    if (!chatContainer) return;

    showChat();

    typingBubble = document.createElement("div");
    typingBubble.className = "bubble assistant typing-indicator";
    typingBubble.setAttribute("aria-label", "Assistant is typing");

    for (let i = 0; i < 3; i++) {
        const dot = document.createElement("span");
        dot.className = "typing-dot";
        typingBubble.appendChild(dot);
    }

    chatContainer.appendChild(typingBubble);
    chatContainer.scrollTop = chatContainer.scrollHeight;
}

function hideTypingIndicator() {
    if (typingBubble && typingBubble.parentNode) {
        typingBubble.parentNode.removeChild(typingBubble);
    }
    typingBubble = null;
}

// ==================================================
// 7. ERROR TOAST
// ==================================================

function showToast(message, type = "error") {
    // Remove any existing toast.
    const existing = document.querySelector(".toast");
    if (existing) existing.remove();

    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    toast.setAttribute("role", "alert");
    toast.textContent = message;

    document.body.appendChild(toast);

    // Trigger the enter animation on the next frame.
    requestAnimationFrame(() => {
        toast.classList.add("toast-visible");
    });

    // Auto-dismiss after 5 seconds.
    setTimeout(() => {
        toast.classList.remove("toast-visible");
        toast.addEventListener("transitionend", () => toast.remove(), { once: true });
        // Fallback removal if transitionend doesn't fire.
        setTimeout(() => toast.remove(), 400);
    }, 5000);
}

// ==================================================
// 8. AUTO-RESIZE TEXTAREA
// ==================================================

function autoResizeInput() {
    if (!msgInput) return;

    // Reset to single-row height so scrollHeight reflects content.
    msgInput.style.height = "auto";

    // Cap at roughly 6 lines (~9rem).
    const maxHeight = 144;
    const newHeight = Math.min(msgInput.scrollHeight, maxHeight);

    msgInput.style.height = `${newHeight}px`;
}

// ==================================================
// 6. BACKEND HEALTH CHECK
// ==================================================

async function checkBackend() {
    try {
        const response = await fetch("/health");

        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }

        setStatus("Connected", true);
        return true;

    } catch (error) {
        console.error("Backend health check failed:", error);

        setStatus("Backend unavailable", false);
        return false;
    }
}

// ==================================================
// 7. CONVERSATION MANAGEMENT
// ==================================================

async function createConversation() {
    const response = await fetch("/api/conversations", {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify({
            channel: "browser_text"
        })
    });

    if (!response.ok) {
        throw new Error(
            `Conversation creation failed: HTTP ${response.status}`
        );
    }

    const data = await response.json();

    if (
        !data ||
        typeof data.session_id !== "string" ||
        !data.session_id.trim()
    ) {
        throw new Error(
            "Invalid conversation response: session_id missing"
        );
    }

    sessionId = data.session_id;

    sessionStorage.setItem(SESSION_STORAGE_KEY, sessionId);

    updateSendButton();

    return sessionId;
}

async function initializeConversation() {
    try {
        const storedSession = sessionStorage.getItem(
            SESSION_STORAGE_KEY
        );

        if (storedSession && storedSession.trim()) {
            sessionId = storedSession;
        } else {
            await createConversation();
        }

        updateSendButton();

    } catch (error) {
        console.error(
            "Conversation initialization failed:",
            error
        );

        sessionId = null;

        setStatus("Unable to start conversation", false);

        updateSendButton();
    }
}

// ==================================================
// 8. REQUIREMENTS RENDERING
// ==================================================

function clearRequirements() {
    if (requirementsList) {
        requirementsList.replaceChildren();
    }

    if (requirementsPanel) {
        requirementsPanel.hidden = true;
    }
}

function renderRequirements(requirements) {
    clearRequirements();

    if (
        !requirements ||
        typeof requirements !== "object" ||
        Array.isArray(requirements) ||
        !requirementsList ||
        !requirementsPanel
    ) {
        return;
    }

    const labels = {
        location: "Preferred Location",
        property_type: "Property Type",
        configuration: "Configuration",
        possession_before: "Possession Before",
        availability: "Availability"
    };

    const entries = [];

    // Combine available budget boundaries.
    const min = requirements.budget_min;
    const max = requirements.budget_max;

    if (hasValue(min) || hasValue(max)) {
        let budgetText;

        if (hasValue(min) && hasValue(max)) {
            budgetText =
                `${formatPrice(min)} - ${formatPrice(max)}`;

        } else if (hasValue(min)) {
            budgetText = `From ${formatPrice(min)}`;

        } else {
            budgetText = `Up to ${formatPrice(max)}`;
        }

        entries.push(["Budget", budgetText]);
    }

    // Render remaining supported requirement fields.
    Object.entries(labels).forEach(([key, label]) => {
        const value = requirements[key];

        if (!hasValue(value)) return;

        const displayValue =
            key === "possession_before"
                ? formatDate(value)
                : Array.isArray(value)
                    ? value.join(", ")
                    : String(value);

        entries.push([label, displayValue]);
    });

    if (entries.length === 0) {
        return;
    }

    entries.forEach(([label, value]) => {
        const item = document.createElement("li");

        const labelElement = createTextElement(
            "strong",
            "requirement-label",
            `${label}: `
        );

        const valueElement = createTextElement(
            "span",
            "requirement-value",
            value
        );

        item.append(labelElement, valueElement);

        requirementsList.appendChild(item);
    });

    requirementsPanel.hidden = false;
}

// ==================================================
// 9. PROPERTY CARD HELPERS
// ==================================================

function appendPropertyField(card, label, value) {
    if (!hasValue(value)) return;

    const field = document.createElement("p");

    const labelElement = createTextElement(
        "strong",
        "property-field-label",
        `${label}: `
    );

    const valueElement = createTextElement(
        "span",
        "property-field-value",
        Array.isArray(value) ? value.join(", ") : value
    );

    field.append(labelElement, valueElement);

    card.appendChild(field);
}

function getPropertyPrice(property) {
    const min = property.price_min;
    const max = property.price_max;
    const listing = property.listing_price;

    if (hasValue(min) && hasValue(max)) {
        if (Number(min) === Number(max)) {
            return formatPrice(min);
        }

        return `${formatPrice(min)} - ${formatPrice(max)}`;
    }

    if (hasValue(min)) {
        return `From ${formatPrice(min)}`;
    }

    if (hasValue(max)) {
        return `Up to ${formatPrice(max)}`;
    }

    if (hasValue(listing)) {
        return formatPrice(listing);
    }

    return null;
}

const MATCH_FILTER_LABELS = {
    location: "Location",
    property_type: "Type",
    configuration: "Configuration",
    availability: "Availability",
    possession_before: "Possession by",
    budget: "Budget"
};

// "Why it matches": what was asked for versus what this property has,
// followed by any caution the search recorded (partial price fit, missing data).
function createMatchSection(match) {
    if (!match || typeof match !== "object") return null;

    const matched = Array.isArray(match.matched) ? match.matched : [];
    const notes = Array.isArray(match.notes) ? match.notes : [];

    if (matched.length === 0 && notes.length === 0) return null;

    const section = document.createElement("div");

    section.className = "match-section";

    if (matched.length > 0) {
        section.appendChild(
            createTextElement("p", "match-heading", "Why it matches")
        );

        const list = document.createElement("ul");

        list.className = "match-list";

        matched.forEach((entry) => {
            if (!entry || !hasValue(entry.filter)) return;

            const label = MATCH_FILTER_LABELS[entry.filter] || entry.filter;

            list.appendChild(
                createTextElement(
                    "li",
                    "match-item",
                    `${label}: you asked for ${entry.requested}; this has ${entry.actual}`
                )
            );
        });

        section.appendChild(list);
    }

    if (notes.length > 0) {
        const list = document.createElement("ul");

        list.className = "match-list match-notes";

        notes.forEach((note) => {
            if (note && hasValue(note.message)) {
                list.appendChild(
                    createTextElement("li", "match-note", note.message)
                );
            }
        });

        section.appendChild(list);
    }

    return section;
}

function createPropertyCard(property, match) {
    const card = document.createElement("article");

    card.className = "property-card";

    // Project name.
    const title = createTextElement(
        "h4",
        "property-title",
        hasValue(property.project_name)
            ? property.project_name
            : "Property Listing"
    );

    card.appendChild(title);

    // Property data provenance.
    // A non-synthetic flag alone does not establish that a record
    // is live or verified.
    let provenanceLabel = "Source / Verification Unknown";

    if (property.is_synthetic === true) {
        provenanceLabel = "Synthetic Demo Record";

    } else if (
        property.is_synthetic === false &&
        hasValue(property.source_name)
    ) {
        provenanceLabel = "Dataset Record — Not Live-Verified";
    }

    const provenanceBadge = createTextElement(
        "span",
        "provenance-badge",
        provenanceLabel
    );

    card.appendChild(provenanceBadge);

    // Basic property information.
    appendPropertyField(card, "Location", property.location);
    appendPropertyField(card, "Property Type", property.property_type);
    appendPropertyField(card, "Configuration", property.configuration);

    // Price.
    const price = getPropertyPrice(property);

    if (hasValue(price)) {
        appendPropertyField(card, "Price", price);
    }

    // Additional details.
    appendPropertyField(
        card,
        "Possession Date",
        formatDate(property.possession_date)
    );

    appendPropertyField(
        card,
        "Availability",
        property.availability_status
    );

    appendPropertyField(
        card,
        "Amenities",
        property.amenities
    );

    appendPropertyField(
        card,
        "Nearby Locations",
        property.nearby_locations
    );

    appendPropertyField(
        card,
        "Description",
        property.description
    );

    appendPropertyField(
        card,
        "Price Note",
        property.price_note
    );

    appendPropertyField(
        card,
        "Source",
        property.source_name
    );

    const matchSection = createMatchSection(match);

    if (matchSection) {
        card.appendChild(matchSection);
    }

    return card;
}

function safeListingUrl(value) {
    if (typeof value !== "string") return null;

    try {
        const parsed = new URL(value);

        return parsed.protocol === "https:" || parsed.protocol === "http:"
            ? parsed.href
            : null;
    } catch (error) {
        return null;
    }
}

function createLiveListingCard(listing) {
    const card = document.createElement("article");

    card.className = "property-card live-listing-card";

    card.appendChild(
        createTextElement(
            "h4",
            "property-title",
            hasValue(listing.title) ? listing.title : "Live Listing"
        )
    );

    // Live listings are a separate inventory from the demo records.
    card.appendChild(
        createTextElement(
            "span",
            "provenance-badge live-badge",
            "Live listing — availability not confirmed"
        )
    );

    appendPropertyField(
        card,
        "Location",
        [listing.locality, listing.city].filter(hasValue).join(", ")
    );
    appendPropertyField(card, "Type", listing.property_type_text);
    appendPropertyField(card, "Bedrooms", listing.bedrooms);

    const price = hasValue(listing.price_text)
        ? listing.price_text
        : formatPrice(listing.price);

    appendPropertyField(card, "Price", price);
    appendPropertyField(card, "Price note", listing.price_note);
    appendPropertyField(card, "Area", formatLiveArea(listing));
    appendPropertyField(card, "Status", listing.construction_status);
    appendPropertyField(card, "Furnishing", listing.furnishing);
    appendPropertyField(
        card,
        "Possession",
        hasValue(listing.possession_text)
            ? listing.possession_text
            : "Not stated"
    );
    appendPropertyField(card, "Source", listing.source);
    appendPropertyField(card, "Fetched", formatDateTime(listing.fetched_at));

    const href = safeListingUrl(listing.url);

    if (href) {
        const link = createTextElement(
            "a",
            "live-listing-link",
            "View listing"
        );

        link.href = href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        card.appendChild(link);
    }

    return card;
}

function formatLiveArea(listing) {
    if (hasValue(listing.area_text)) {
        return listing.area_text;
    }
    const formatUnit = raw => {
        if (!hasValue(raw)) return "";
        const compact = String(raw).trim().toLowerCase().replace(/[-\s.]/g, "");
        return compact === "sqft" ? "sq ft" : String(raw).trim();
    };
    if (hasValue(listing.covered_area)) {
        const unit = formatUnit(listing.covered_area_unit);
        if (hasValue(unit)) {
            return `${listing.covered_area} ${unit} covered`;
        }
    }
    if (hasValue(listing.plot_area)) {
        const unit = formatUnit(listing.plot_area_unit);
        if (hasValue(unit)) {
            return `${listing.plot_area} ${unit} plot`;
        }
    }
    return null;
}

function formatDateTime(value) {
    if (!hasValue(value)) return null;

    const date = new Date(value);

    if (Number.isNaN(date.getTime())) {
        return String(value);
    }

    return new Intl.DateTimeFormat("en-IN", {
        day: "numeric",
        month: "short",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit"
    }).format(date);
}

// ==================================================
// 10. CALLBACK STATUS RENDERING
// ==================================================

function createCallbackCard(data) {
    const card = document.createElement("div");
    card.className = "callback-card";

    const intent = data.intent;
    const nextAction = data.next_action || {};
    const toolResults = data._tool_results || [];

    // Determine callback state from intent and next_action.
    if (intent === "callback_request" && nextAction.action === "await_user") {
        // Callback was successfully created.
        card.classList.add("callback-success");

        const icon = createTextElement("span", "callback-icon", "✅");
        const heading = createTextElement("h4", "callback-heading", "Callback Scheduled");
        const detail = createTextElement(
            "p",
            "callback-detail",
            "Your callback request has been submitted. Our team will reach out to you at the preferred date and time."
        );

        card.append(icon, heading, detail);
        return card;
    }

    if (intent === "callback_request" && nextAction.action === "ask_clarification") {
        // Callback flow in progress — needs more info or consent.
        card.classList.add("callback-pending");

        const icon = createTextElement("span", "callback-icon", "\u{1F4DE}");
        const heading = createTextElement("h4", "callback-heading", "Callback Request");
        const detail = createTextElement(
            "p",
            "callback-detail",
            "Please provide the requested information to complete your callback request."
        );

        card.append(icon, heading, detail);
        return card;
    }

    // No callback-specific card needed.
    return null;
}

function renderCallbackStatus(data) {
    if (!chatContainer || !data) return;

    const card = createCallbackCard(data);
    if (!card) return;

    chatContainer.appendChild(card);
    chatContainer.scrollTop = chatContainer.scrollHeight;
}


// ==================================================
// 11. PROPERTY LIST RENDERING
// ==================================================

function clearProperties() {
    if (propertiesList) {
        propertiesList.replaceChildren();
    }

    if (propertiesPanel) {
        propertiesPanel.hidden = true;
    }
}

function renderProperties(properties, liveListings, matchSummaries) {
    clearProperties();

    if (!propertiesList || !propertiesPanel) {
        return;
    }

    (Array.isArray(liveListings) ? liveListings : []).forEach((listing) => {
        if (listing && typeof listing === "object" && !Array.isArray(listing)) {
            propertiesList.appendChild(createLiveListingCard(listing));
        }
    });

    (Array.isArray(properties) ? properties : []).forEach((property) => {
        if (
            !property ||
            typeof property !== "object" ||
            Array.isArray(property)
        ) {
            return;
        }

        const card = createPropertyCard(
            property,
            matchSummaries ? matchSummaries[String(property.property_id)] : null
        );

        propertiesList.appendChild(card);
    });

    if (propertiesList.childElementCount > 0) {
        propertiesPanel.hidden = false;
    }
}

// ==================================================
// 12. AGENT API REQUEST
// ==================================================

async function requestAgentResponse(message) {
    return fetch("/api/agent/turn", {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify({
            session_id: sessionId,
            message: message
        })
    });
}

// ==================================================
// 13. MESSAGE SENDING
// ==================================================

async function sendMessage(message) {
    const cleanMessage = message.trim();

    if (!cleanMessage || busy) return;

    busy = true;

    updateSendButton();

    if (msgInput) {
        msgInput.disabled = true;
    }

    // Display the user message once.
    renderMessage(cleanMessage, "user");

    // Show typing indicator while waiting.
    showTypingIndicator();

    try {
        if (!sessionId) {
            await createConversation();
        }

        // Initial request.
        let response = await requestAgentResponse(cleanMessage);

        // Recover from an expired or invalid session.
        if (response.status === 404) {
            console.warn(
                "Session expired. Creating a new conversation."
            );

            sessionStorage.removeItem(SESSION_STORAGE_KEY);

            sessionId = null;

            await createConversation();

            // Retry the original message exactly once.
            response = await requestAgentResponse(cleanMessage);
        }

        if (!response.ok) {
            let errorDetail = `HTTP ${response.status}`;

            try {
                const errorData = await response.json();

                if (errorData.detail) {
                    errorDetail = errorData.detail;
                }

            } catch {
                // Retain the HTTP status if the body is not JSON.
            }

            throw new Error(errorDetail);
        }

        const data = await response.json();

        if (!data || typeof data.reply !== "string") {
            throw new Error(
                "Invalid response received from the agent."
            );
        }

        // Remove typing indicator before showing the reply.
        hideTypingIndicator();

        // Assistant reply.
        renderMessage(data.reply, "assistant");

        // Callback status card (if applicable).
        renderCallbackStatus(data);

        // Structured customer requirements.
        renderRequirements(data.requirements);

        // Matched property cards.
        renderProperties(
            data.matched_properties,
            data.live_listings,
            data.match_summaries
        );

        // Clear input only after successful completion.
        if (msgInput) {
            msgInput.value = "";
            autoResizeInput();
        }

        setStatus("Connected", true);

        return data;

    } catch (error) {
        console.error("Message sending failed:", error);

        hideTypingIndicator();

        // Preserve the original message for retry.
        if (msgInput) {
            msgInput.value = cleanMessage;
        }

        showError(
            "I couldn't process your message. Please try again."
        );

        showToast(
            error.message || "Something went wrong. Please try again.",
            "error"
        );

        setStatus("Request failed", false);

        return null;

    } finally {
        busy = false;

        if (msgInput) {
            msgInput.disabled = false;
        }

        updateSendButton();

        if (msgInput) {
            msgInput.focus();
        }
    }
}

// ==================================================
// VOICE HELPERS (pure functions, covered by tests)
// ==================================================

function formatDuration(totalSeconds) {
    const seconds = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    const minutes = Math.floor(seconds / 60);

    return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

// Splits a reply into pieces for text-to-speech: whole sentences where
// possible, never longer than maxChars, so audio can start sooner and
// long replies are not cut off.
function splitForSpeech(text, maxChars = TTS_SEGMENT_CHARS) {
    const clean = String(text || "").replace(/\s+/g, " ").trim();

    if (!clean) return [];

    const sentences = clean.match(/[^.!?।॥]+[.!?।॥]*\s*/g) || [clean];
    const segments = [];
    let current = "";

    const flush = () => {
        if (current.trim()) segments.push(current.trim());
        current = "";
    };

    const addLongPiece = (piece) => {
        // A single sentence longer than the limit: split at commas, then spaces.
        let rest = piece.trim();

        while (rest.length > maxChars) {
            let cut = rest.lastIndexOf(",", maxChars);

            if (cut < maxChars / 2) cut = rest.lastIndexOf(" ", maxChars);
            if (cut < 1) cut = maxChars;

            segments.push(rest.slice(0, cut + 1).trim());
            rest = rest.slice(cut + 1).trim();
        }

        current = rest;
    };

    for (const sentence of sentences) {
        if (sentence.length > maxChars) {
            flush();
            addLongPiece(sentence);
            continue;
        }

        if ((current + sentence).length > maxChars) flush();

        current += sentence;
    }

    flush();

    return segments.filter((segment) => segment.length > 0);
}

// Clear customer-facing messages for voice service failures.
function voiceErrorMessage(status, detail = "") {
    const text = String(detail || "").toLowerCase();

    switch (Number(status)) {
        case 400:
            return "No audio was detected. Please check your microphone and try again.";
        case 413:
            return "That recording is too long. Please keep it shorter and try again.";
        case 415:
            return "This browser's audio format is not supported. Please try another browser or type your message.";
        case 429:
            return "The voice service is busy. Please wait a moment and try again.";
        case 503:
            return text.includes("not configured")
                ? "Voice is not set up on this server. You can keep typing."
                : "The voice service is unavailable right now. You can keep typing.";
        case 504:
            return "The voice service took too long to respond. Please try again.";
        case 502:
            return "The voice service had a problem. Please try again or type your message.";
        default:
            return "Voice processing failed. Please try again or type your message.";
    }
}

// Clear messages for microphone permission and device problems.
function micErrorMessage(error) {
    const name = error && error.name ? error.name : "";

    switch (name) {
        case "NotAllowedError":
        case "PermissionDeniedError":
            return "Microphone access is blocked. Allow it in your browser's site settings and try again.";
        case "NotFoundError":
        case "DevicesNotFoundError":
            return "No microphone was found. Connect one and try again.";
        case "NotReadableError":
        case "TrackStartError":
            return "The microphone is in use by another app. Close it and try again.";
        case "SecurityError":
            return "Voice input needs a secure (https) connection.";
        case "UnsupportedError":
            return "This browser does not support voice recording. Please type your message.";
        default:
            return "The microphone could not be started. Please try again.";
    }
}

// ==================================================
// 14. VOICE MODULE
// ==================================================

function setVoiceState(state, detail = "") {
    voiceState = state;

    if (micBtn) {
        micBtn.classList.remove("listening", "thinking", "speaking");
        if (state !== "idle") {
            micBtn.classList.add(state);
        }

        micBtn.setAttribute("aria-pressed", state === "listening" ? "true" : "false");
        micBtn.setAttribute(
            "aria-label",
            {
                idle: "Start voice input",
                listening: "Stop recording",
                thinking: "Processing voice input",
                speaking: "Stop speaking"
            }[state]
        );
        micBtn.title = {
            idle: "Tap to speak",
            listening: "Tap to stop",
            thinking: "Processing…",
            speaking: "Tap to stop speaking"
        }[state];
    }

    if (voiceStatusEl) {
        voiceStatusEl.classList.remove("active", "listening", "thinking", "speaking");

        const labels = {
            listening: "Listening…",
            thinking: "Processing…",
            speaking: "Speaking…"
        };

        if (labels[state]) {
            voiceStatusEl.textContent = detail || labels[state];
            voiceStatusEl.classList.add("active", state);
        }
    }
}

// --------------------------------------------------
// Playback controls (pause / resume / replay / stop)
// --------------------------------------------------

function updatePlaybackControls() {
    if (!playbackControls) return;

    const canReplay = Boolean(lastSpoken);
    const active = playbackState !== "idle";

    playbackControls.hidden = !(active || canReplay);

    if (playbackLabel) {
        playbackLabel.textContent = {
            idle: "Reply audio",
            loading: "Generating audio…",
            playing: "Playing reply",
            paused: "Paused"
        }[playbackState];
    }

    if (pauseBtn) {
        pauseBtn.disabled = playbackState !== "playing" && playbackState !== "paused";
        pauseBtn.textContent = playbackState === "paused" ? "Resume" : "Pause";
    }

    if (stopBtn) {
        stopBtn.disabled = !active;
    }

    if (replayBtn) {
        replayBtn.disabled = !canReplay || playbackState === "loading";
    }
}

function setPlaybackState(state) {
    playbackState = state;
    updatePlaybackControls();
}

function stopCurrentAudio() {
    // Invalidate any playback in progress so queued segments do not start.
    playbackToken += 1;

    if (currentAudio) {
        currentAudio.pause();
        currentAudio.currentTime = 0;
        currentAudio = null;
    }

    if (finishCurrentSegment) {
        const finish = finishCurrentSegment;
        finishCurrentSegment = null;
        finish();
    }

    setPlaybackState("idle");
}

function togglePause() {
    if (!currentAudio) return;

    if (playbackState === "playing") {
        currentAudio.pause();
        setPlaybackState("paused");
        setVoiceState("speaking", "Paused");
    } else if (playbackState === "paused") {
        currentAudio.play().catch(() => {});
        setPlaybackState("playing");
        setVoiceState("speaking");
    }
}

function playBlob(blob, token) {
    return new Promise((resolve) => {
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        const done = () => {
            URL.revokeObjectURL(url);

            if (currentAudio === audio) currentAudio = null;
            if (finishCurrentSegment === done) finishCurrentSegment = null;

            resolve();
        };

        finishCurrentSegment = done;
        currentAudio = audio;

        audio.addEventListener("ended", done);
        audio.addEventListener("error", done);

        if (token !== playbackToken) {
            done();
            return;
        }

        audio.play().catch(done);
    });
}

async function fetchSpeechSegment(text, languageCode) {
    const ttsLang = languageCode && languageCode.includes("-")
        ? languageCode
        : "en-IN";

    const response = await fetch("/api/voice/tts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, language_code: ttsLang })
    });

    if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        const error = new Error(voiceErrorMessage(response.status, errorData.detail));

        error.status = response.status;
        throw error;
    }

    return new Blob([await response.arrayBuffer()], { type: "audio/mpeg" });
}

// Plays a list of audio blobs in order. Returns true if every one finished.
async function playBlobs(blobPromises, token) {
    for (let index = 0; index < blobPromises.length; index += 1) {
        if (token !== playbackToken) return false;

        const blob = await blobPromises[index];

        if (token !== playbackToken) return false;

        setPlaybackState("playing");
        setVoiceState("speaking");

        await playBlob(blob, token);
    }

    return token === playbackToken;
}

// Speaks a reply: split into segments, fetch the next while one plays.
async function speakText(text, languageCode) {
    const segments = splitForSpeech(text);

    if (segments.length === 0) return false;

    stopCurrentAudio();

    const token = playbackToken;
    const blobs = [];

    setPlaybackState("loading");
    setVoiceState("speaking", "Generating audio…");

    // Each segment starts fetching once the previous one has been requested,
    // so playback of segment 1 overlaps fetching of segment 2.
    const promises = [];
    let chain = Promise.resolve();

    segments.forEach((segment, index) => {
        const request = chain.then(() => {
            if (token !== playbackToken) return null;

            return fetchSpeechSegment(segment, languageCode);
        });

        const stored = request.then((blob) => {
            if (blob) blobs[index] = blob;

            return blob;
        });

        // A failed segment stops the later ones from being requested.
        stored.catch(() => {});
        promises.push(stored);
        chain = stored;
    });

    let completed = false;

    try {
        const ready = promises.map((promise) => {
            const next = promise.then((blob) => blob || new Blob());

            // Later segments fail too once one has failed; only the first
            // failure is reported, so the rest must not be left unhandled.
            next.catch(() => {});

            return next;
        });

        completed = await playBlobs(ready, token);
    } catch (error) {
        console.warn("TTS playback failed:", error);
        showToast(error.message || voiceErrorMessage(0), "error");
    }

    if (token === playbackToken) {
        if (completed && blobs.length === segments.length) {
            lastSpoken = { text, language: languageCode, blobs: blobs.slice() };
        }

        setPlaybackState("idle");
    }

    return completed && token === playbackToken;
}

async function replayLastReply() {
    if (!lastSpoken || playbackState === "loading") return;

    const { blobs, text, language } = lastSpoken;

    if (!blobs || blobs.length === 0) {
        await speakText(text, language);
        return;
    }

    stopCurrentAudio();

    const token = playbackToken;

    setVoiceState("speaking");

    await playBlobs(blobs.map((blob) => Promise.resolve(blob)), token);

    if (token === playbackToken) {
        setPlaybackState("idle");
        setVoiceState("idle");
    }
}

// --------------------------------------------------
// Recording
// --------------------------------------------------

function clearRecordingTimers() {
    if (recordingTimer) {
        clearInterval(recordingTimer);
        recordingTimer = null;
    }

    if (recordingStopTimeout) {
        clearTimeout(recordingStopTimeout);
        recordingStopTimeout = null;
    }
}

function stopHandsFree(reason) {
    if (!handsFree) return;

    handsFree = false;
    emptyTranscriptStreak = 0;

    if (handsFreeToggle) handsFreeToggle.checked = false;

    if (reason) showToast(reason, "info");
}

async function startListening() {
    if (
        !navigator.mediaDevices ||
        typeof navigator.mediaDevices.getUserMedia !== "function" ||
        typeof MediaRecorder === "undefined"
    ) {
        const unsupported = new Error("Voice recording is not supported");

        unsupported.name = window.isSecureContext === false
            ? "SecurityError"
            : "UnsupportedError";

        showToast(micErrorMessage(unsupported), "error");
        stopHandsFree();
        setVoiceState("idle");
        return;
    }

    try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });

        audioChunks = [];

        // Prefer webm/opus; fall back to whatever the browser supports.
        const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
            ? "audio/webm;codecs=opus"
            : "";

        mediaRecorder = new MediaRecorder(stream, mimeType ? { mimeType } : {});

        mediaRecorder.addEventListener("dataavailable", (event) => {
            if (event.data.size > 0) {
                audioChunks.push(event.data);
            }
        });

        mediaRecorder.addEventListener("stop", () => {
            // Release the microphone.
            stream.getTracks().forEach((track) => track.stop());
            clearRecordingTimers();

            const seconds = (Date.now() - recordingStartedAt) / 1000;
            const audioBlob = new Blob(audioChunks, {
                type: mediaRecorder.mimeType || "audio/webm"
            });

            if (audioBlob.size > 0 && seconds >= MIN_RECORDING_SECONDS) {
                processVoiceInput(audioBlob);
            } else {
                showToast(voiceErrorMessage(400), "error");
                handleEmptyTranscript();
                setVoiceState("idle");
            }
        });

        stopCurrentAudio();

        recordingStartedAt = Date.now();
        mediaRecorder.start();
        setVoiceState("listening");

        recordingTimer = setInterval(() => {
            const elapsed = (Date.now() - recordingStartedAt) / 1000;

            if (voiceState === "listening") {
                setVoiceState(
                    "listening",
                    `Listening… ${formatDuration(elapsed)} — tap to stop`
                );
            }
        }, 250);

        recordingStopTimeout = setTimeout(() => {
            if (voiceState === "listening") {
                showToast(
                    `Recording stopped after ${MAX_RECORDING_SECONDS} seconds.`,
                    "info"
                );
                stopListening();
            }
        }, MAX_RECORDING_SECONDS * 1000);

    } catch (error) {
        console.error("Microphone access failed:", error);
        showToast(micErrorMessage(error), "error");
        stopHandsFree();
        setVoiceState("idle");
    }
}

function stopListening() {
    if (mediaRecorder && mediaRecorder.state === "recording") {
        mediaRecorder.stop();
    }
}

function handleEmptyTranscript() {
    if (!handsFree) return;

    emptyTranscriptStreak += 1;

    if (emptyTranscriptStreak >= MAX_EMPTY_TRANSCRIPTS) {
        stopHandsFree("Hands-free stopped because no speech was heard.");
    }
}

function resumeHandsFree() {
    if (!handsFree || voiceState !== "idle") return;

    setTimeout(() => {
        if (handsFree && voiceState === "idle" && !busy) {
            startListening();
        }
    }, 500);
}

async function processVoiceInput(audioBlob) {
    setVoiceState("thinking");

    try {
        // Step 1: Speech-to-text.
        const formData = new FormData();
        formData.append("file", audioBlob, "recording.webm");
        formData.append("language", "unknown"); // Auto-detect language.

        const sttResponse = await fetch("/api/voice/stt", {
            method: "POST",
            body: formData
        });

        if (!sttResponse.ok) {
            const errorData = await sttResponse.json().catch(() => ({}));
            const error = new Error(
                voiceErrorMessage(sttResponse.status, errorData.detail)
            );

            error.fatal = true;
            throw error;
        }

        const sttResult = await sttResponse.json();
        const transcript = sttResult.transcript;

        if (!transcript || !transcript.trim()) {
            showToast(
                "I could not hear any speech. Please try again, closer to the microphone.",
                "error"
            );
            handleEmptyTranscript();
            setVoiceState("idle");
            resumeHandsFree();
            return;
        }

        emptyTranscriptStreak = 0;

        // Step 2: Send transcript to the agent (reuse sendMessage).
        const agentData = await sendMessage(transcript);

        if (!agentData) {
            stopHandsFree();
            setVoiceState("idle");
            return;
        }

        // Step 3: Text-to-speech on the spoken_reply (or reply fallback).
        const spokenText = agentData.spoken_reply || agentData.reply;
        const detectedLang = sttResult.language_code || "en-IN";

        const finished = await speakText(spokenText, detectedLang);

        setVoiceState("idle");

        if (finished) {
            resumeHandsFree();
        } else if (playbackState === "idle" && !lastSpoken) {
            // Audio failed: the reply is still shown as text.
            stopHandsFree();
        }

    } catch (error) {
        console.error("Voice processing failed:", error);
        showToast(error.message || voiceErrorMessage(0), "error");
        stopHandsFree();
        setVoiceState("idle");
    }
}

function handleMicClick() {
    switch (voiceState) {
        case "idle":
            startListening();
            break;

        case "listening":
            stopListening();
            break;

        case "speaking":
            // Barge-in: stop playback and return to idle.
            stopHandsFree();
            stopCurrentAudio();
            setVoiceState("idle");
            break;

        case "thinking":
            // Ignore clicks while processing.
            break;
    }
}

// ==================================================
// 15. EVENT HANDLERS
// ==================================================

function handleSendClick() {
    if (!msgInput) return;

    const message = msgInput.value.trim();

    if (message) {
        sendMessage(message);
    }
}

function handleInputKeydown(event) {
    if (
        event.key === "Enter" &&
        !event.shiftKey &&
        !event.isComposing
    ) {
        event.preventDefault();

        handleSendClick();
    }
}

function initializeSuggestionButtons() {
    document.querySelectorAll(".suggest-btn").forEach((button) => {
        button.addEventListener("click", () => {
            if (busy || !msgInput) return;

            const prompt = button.textContent.trim();

            if (!prompt) return;

            msgInput.value = prompt;

            updateSendButton();

            sendMessage(prompt);
        });
    });
}

// ==================================================
// 16. APPLICATION INITIALIZATION
// ==================================================

async function init() {
    updateSendButton();

    // Send button.
    if (sendBtn) {
        sendBtn.addEventListener("click", handleSendClick);
    }

    // Text input.
    if (msgInput) {
        msgInput.addEventListener("input", () => {
            updateSendButton();
            autoResizeInput();
        });

        msgInput.addEventListener(
            "keydown",
            handleInputKeydown
        );
    }

    // Microphone button.
    if (micBtn) {
        micBtn.addEventListener("click", handleMicClick);
    }

    // Spoken reply controls and hands-free mode.
    if (pauseBtn) pauseBtn.addEventListener("click", togglePause);
    if (replayBtn) replayBtn.addEventListener("click", replayLastReply);
    if (stopBtn) {
        stopBtn.addEventListener("click", () => {
            stopHandsFree();
            stopCurrentAudio();
            setVoiceState("idle");
        });
    }

    if (handsFreeToggle) {
        handsFreeToggle.addEventListener("change", () => {
            handsFree = handsFreeToggle.checked;
            emptyTranscriptStreak = 0;
        });
    }

    updatePlaybackControls();

    // Suggested prompts.
    initializeSuggestionButtons();

    // Backend health.
    await checkBackend();

    // Restore or create conversation.
    await initializeConversation();

    updateSendButton();
}

// ==================================================
// 17. DOM READY
// ==================================================

window.addEventListener("DOMContentLoaded", init);
// Export selected functions for Node.js tests.
// This does not affect normal browser execution.
if (typeof module !== "undefined" && module.exports) {
    module.exports = {
        parseMarkdown,
        splitTableRow,
        createPropertyCard,
        createCallbackCard,
        createMatchSection,
        splitForSpeech,
        voiceErrorMessage,
        micErrorMessage,
        formatDuration,
    };
}
