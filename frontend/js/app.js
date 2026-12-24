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
const requirementsEmpty = document.getElementById("requirements-empty");
const editReqBtn = document.getElementById("edit-req-btn");

const propertiesPanel = document.getElementById("properties");
const propertiesList = document.getElementById("properties-list");
const propertiesEmpty = document.getElementById("properties-empty");
const propertiesStatusEl = document.getElementById("properties-status");
const propertiesBadgeEl = document.getElementById("properties-badge");
const propertiesBatchHeader = document.getElementById("properties-batch-header");
const providerCoverageEl = document.getElementById("provider-coverage");
const compareBar = document.getElementById("compare-bar");
const compareStatusEl = document.getElementById("compare-status");
const compareSelectedBtn = document.getElementById("compare-selected-btn");
const compareTableBtn = document.getElementById("compare-table-btn");
const clearCompareBtn = document.getElementById("clear-compare-btn");
const paginationControls = document.getElementById("pagination-controls");
const showMoreBtn = document.getElementById("show-more-btn");
const paginationStatusEl = document.getElementById("pagination-status");

const toggleSidebarBtn = document.getElementById("toggle-sidebar-btn");
const newChatBtn = document.getElementById("new-chat-btn");
const sessionBanner = document.getElementById("session-banner");
const sessionBannerText = document.getElementById("session-banner-text");
const sessionRetryBtn = document.getElementById("session-retry-btn");
const tabPropertiesCount = document.getElementById("tab-properties-count");

const savedInterestsCountEl = document.getElementById("saved-interests-count");
const callbackSavedBtn = document.getElementById("callback-saved-btn");
const savedInterestsEmptyEl = document.getElementById("saved-interests-empty");
const savedInterestsListEl = document.getElementById("saved-interests-list");
const contactSummaryEl = document.getElementById("contact-summary");
const contactFormEl = document.getElementById("contact-form");
const contactNameInput = document.getElementById("contact-name");
const contactPhoneInput = document.getElementById("contact-phone");
const contactEmailInput = document.getElementById("contact-email");
const contactPrefSelect = document.getElementById("contact-pref");
const contactStorageConsentInput = document.getElementById("contact-storage-consent");
const saveContactBtn = document.getElementById("save-contact-btn");
const consentControlsEl = document.getElementById("consent-controls");
const openGeneralCallbackBtn = document.getElementById("open-general-callback-btn");
const callbackStatusCardEl = document.getElementById("callback-status-card");
const callbackCancelConfirmEl = document.getElementById("callback-cancel-confirm");
const cancelConfirmBodyEl = document.getElementById("cancel-confirm-body");
const keepCallbackBtn = document.getElementById("keep-callback-btn");
const confirmCancelCallbackBtn = document.getElementById("confirm-cancel-callback-btn");
const callbackFormEl = document.getElementById("callback-form");
const callbackFormModeEl = document.getElementById("callback-form-mode");
const callbackInterestPickerEl = document.getElementById("callback-interest-picker");
const callbackContactInput = document.getElementById("callback-contact");
const callbackDateInput = document.getElementById("callback-date");
const callbackTimeInput = document.getElementById("callback-time");
const clearCallbackTimeBtn = document.getElementById("clear-callback-time-btn");
const callbackReasonInput = document.getElementById("callback-reason");
const submitCallbackBtn = document.getElementById("submit-callback-btn");
const cancelCallbackFormBtn = document.getElementById("cancel-callback-form-btn");
const callbackHistoryEl = document.getElementById("callback-history");

const micBtn = document.getElementById("mic-btn");
const voiceStatusEl = document.getElementById("voice-status");
const voiceVisualizerEl = document.getElementById("voice-visualizer");
const voiceStatusTextEl = document.getElementById("voice-status-text");
const voiceCancelBtn = document.getElementById("voice-cancel-btn");
const comparisonModalEl = document.getElementById("comparison-modal");
const comparisonModalBodyEl = document.getElementById("comparison-modal-body");
const closeComparisonModalBtn = document.getElementById("close-comparison-modal-btn");
const propertyDetailModalEl = document.getElementById("property-detail-modal");
const propertyDetailModalBodyEl = document.getElementById("property-detail-modal-body");
const closeDetailModalBtn = document.getElementById("close-detail-modal-btn");
const appShell = document.getElementById("app-shell");
const mobileMenuBtn = document.getElementById("mobile-menu-btn");
const mobileDrawer = document.getElementById("mobile-drawer");
const mobileDrawerClose = document.getElementById("mobile-drawer-close");
const drawerNewChatBtn = document.getElementById("drawer-new-chat-btn");
const homeNewChatBtn = document.getElementById("home-new-chat-btn");
const heroMicBtn = document.getElementById("hero-mic-btn");
const heroMicStatusEl = document.getElementById("hero-mic-status");
const homeComposerForm = document.getElementById("home-composer-form");
const homeMsgInput = document.getElementById("home-msg-input");
const homeSendBtn = document.getElementById("home-send-btn");
const recentlyViewedSection = document.getElementById("recently-viewed-section");
const recentlyViewedList = document.getElementById("recently-viewed-list");
const navPropertiesCount = document.getElementById("nav-properties-count");
const navCompareCount = document.getElementById("nav-compare-count");
const assistantViewPropertiesBtn = document.getElementById("assistant-view-properties-btn");
const assistantResultsStrip = document.getElementById("assistant-results-strip");
const compareViewEmpty = document.getElementById("compare-view-empty");
const compareViewTableWrap = document.getElementById("compare-view-table-wrap");
const compareAskAiBtn = document.getElementById("compare-ask-ai-btn");
const requirementsGroupsEl = document.getElementById("requirements-groups");
const mobileBottomMicBtn = document.getElementById("mobile-bottom-mic-btn");
const propertiesEmptyTitleEl = document.getElementById("properties-empty-title");
const propertiesEmptyDescEl = document.getElementById("properties-empty-desc");
const propertiesStartSearchBtn = document.getElementById("properties-start-search-btn");
const callbackEmptyStateEl = document.getElementById("callback-empty-state");
const callbackEmptyRequestBtn = document.getElementById("callback-empty-request-btn");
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
let sessionGeneration = 0;
let hasUserActivity = false;
let busy = false;
let activeBusyToken = 0;
let consentButtonEntries = [];
let interestButtonEntries = [];
let callbackButtonEntries = [];
let cardActionEntries = [];
let pendingCancelCallback = null;
let appInitialized = false;
let activeView = "home";
let recentlyViewed = [];
let lastFocusedBeforeDrawer = null;

const AGENT_TIMEOUT_MS = 45000;
const MAX_TTS_SEGMENTS = 12;

let initPromise = null;

function safeSessionGet(key) {
    try {
        const sVal = typeof sessionStorage !== "undefined" ? sessionStorage.getItem(key) : null;
        if (sVal && String(sVal).trim()) return sVal;
    } catch {
        // Ignore restricted storage
    }
    try {
        const lVal = typeof localStorage !== "undefined" ? localStorage.getItem(key) : null;
        if (lVal && String(lVal).trim()) {
            if (typeof sessionStorage !== "undefined") {
                try { sessionStorage.setItem(key, lVal); } catch {}
            }
            return lVal;
        }
    } catch {
        // Ignore restricted storage
    }
    return null;
}

function safeSessionSet(key, val) {
    try {
        if (typeof sessionStorage !== "undefined") sessionStorage.setItem(key, val);
    } catch {
        // Ignore restricted storage
    }
    try {
        if (typeof localStorage !== "undefined") localStorage.setItem(key, val);
    } catch {
        // Ignore restricted storage
    }
}

function safeSessionRemove(key) {
    try {
        if (typeof sessionStorage !== "undefined") sessionStorage.removeItem(key);
    } catch {
        // Ignore restricted storage
    }
    try {
        if (typeof localStorage !== "undefined") localStorage.removeItem(key);
    } catch {
        // Ignore restricted storage
    }
}
let recommendationState = {
    matchedProperties: [],
    liveListings: [],
    matchSummaries: {},
    inventory: null,
    batchNumber: 0,
    isPrevious: false,
    referenceable: true,
    moreAvailable: null,
    fromCache: false,
    exploratory: false,
    providerCoverage: null,
    emptyMessage: null
};
const selectedCompareKeys = new Set();
const MIN_COMPARE_ITEMS = 2;
const MAX_COMPARE_ITEMS = 5;

function emptyConversionState() {
    return {
        lead: { registered: false, customer_name: null, phone_masked: null, email_masked: null, contact_preference: null },
        consents: { contact_storage: "not_set", callback_contact: "not_set", marketing_communications: "not_set" },
        active_interests: [],
        open_callback: null,
        callback_history: []
    };
}
let conversionState = emptyConversionState();
let callbackFormContext = { mode: "request", associationMode: "preserve", preselected: [] };

const READ_TIMEOUT_MS = 8000;

// Unified voice state:
// "idle" | "requesting_microphone" | "listening" | "transcribing" | "processing" | "synthesizing" | "speaking"
let voiceState = "idle";
let voiceOpToken = 0;
let mediaRecorder = null;
let activeStream = null;
let audioChunks = [];
let currentAudio = null;
let activeAudioUrl = null;
let discardCurrentRecording = false;
let sttAbortController = null;
let ttsAbortController = null;
let handsFreeTimer = null;

// Recording limits and timers (30s cap per utterance matches Sarvam REST limit).
const MAX_RECORDING_SECONDS = 30;
const MIN_RECORDING_SECONDS = 0.6;
const STT_TIMEOUT_MS = 30000;
const TTS_TIMEOUT_MS = 30000;
const SPEECH_START_CONFIRM_MS = 150;
const MIN_SPEECH_MS = 300;
const END_OF_SPEECH_SILENCE_MS = 1500;
const INITIAL_INACTIVITY_TIMEOUT_MS = 10000;
const PLAYBACK_COOLDOWN_MS = 600;
const VAD_POLL_INTERVAL_MS = 50;
let recordingTimer = null;
let recordingStopTimeout = null;
let recordingStartedAt = 0;
let vadPollTimer = null;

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

function formatIndianCurrency(value) {
    if (value === null || value === undefined || value === "") return null;
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value);
    const abs = Math.abs(number);
    const sign = number < 0 ? "-" : "";
    if (abs >= 10_000_000) {
        const cr = abs / 10_000_000;
        const text = Number.isInteger(cr) ? String(cr) : String(Number(cr.toFixed(2)));
        return `${sign}₹${text} Crore`;
    }
    if (abs >= 100_000) {
        const lk = abs / 100_000;
        const text = Number.isInteger(lk) ? String(lk) : String(Number(lk.toFixed(2)));
        return `${sign}₹${text} Lakh`;
    }
    return inrFormatter.format(number);
}

function formatPrice(value) {
    return formatMoney(value, "INR");
}

function formatMoney(value, currency = "INR") {
    if (value === null || value === undefined || value === "") {
        return null;
    }

    const number = Number(value);

    if (!Number.isFinite(number)) {
        return String(value);
    }

    const code = hasValue(currency) ? String(currency).trim().toUpperCase() : "INR";
    if (code === "INR") {
        return inrFormatter.format(number);
    }
    try {
        return new Intl.NumberFormat("en-US", {
            style: "currency",
            currency: code,
            maximumFractionDigits: 0
        }).format(number);
    } catch {
        return `${code} ${number.toLocaleString("en-US")}`;
    }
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
    statusEl.classList.remove("status-connected", "status-disconnected");
    statusEl.classList.add(connected ? "status-connected" : "status-disconnected");
}

function updateSendButton() {
    if (sendBtn && msgInput) {
        const hasText = msgInput.value.trim().length > 0;
        sendBtn.disabled = busy || !sessionId || !hasText || voiceState === "listening";
    }
    if (homeNewChatBtn) {
        homeNewChatBtn.disabled = busy;
    }
    if (homeSendBtn && homeMsgInput) {
        homeSendBtn.disabled = busy || !sessionId || voiceState === "listening";
    }
    if (newChatBtn) {
        newChatBtn.disabled = busy;
    }
    if (showMoreBtn) {
        const exhausted = recommendationState.moreAvailable === false;
        showMoreBtn.disabled = busy || !sessionId || exhausted || voiceState === "listening";
    }
    if (compareSelectedBtn) {
        compareSelectedBtn.disabled =
            busy ||
            !sessionId ||
            !recommendationState.referenceable ||
            selectedCompareKeys.size < MIN_COMPARE_ITEMS ||
            voiceState === "listening";
    }
    if (compareTableBtn) {
        compareTableBtn.disabled =
            busy ||
            !sessionId ||
            !recommendationState.referenceable ||
            selectedCompareKeys.size < MIN_COMPARE_ITEMS ||
            voiceState === "listening";
    }
    if (clearCompareBtn) {
        clearCompareBtn.disabled = busy || selectedCompareKeys.size === 0;
    }
    if (callbackSavedBtn) {
        callbackSavedBtn.disabled = busy || !sessionId || voiceState === "listening";
    }
    if (saveContactBtn) {
        saveContactBtn.disabled = busy || !sessionId || voiceState === "listening";
    }
    if (submitCallbackBtn) {
        submitCallbackBtn.disabled = busy || !sessionId || voiceState === "listening";
    }
    if (openGeneralCallbackBtn) {
        openGeneralCallbackBtn.disabled = busy || !sessionId || voiceState === "listening";
    }
    const actionLocked = busy || !sessionId || voiceState === "listening";
    consentButtonEntries.forEach(({ btn, ineligible }) => {
        btn.disabled = actionLocked || ineligible;
    });
    interestButtonEntries.forEach(({ btn }) => {
        btn.disabled = actionLocked;
    });
    callbackButtonEntries.forEach(({ btn }) => {
        btn.disabled = actionLocked;
    });
    cardActionEntries.forEach(({ el, canAct }) => {
        el.disabled = !canAct || actionLocked;
    });
    if (keepCallbackBtn) {
        keepCallbackBtn.disabled = actionLocked;
    }
    if (confirmCancelCallbackBtn) {
        confirmCancelCallbackBtn.disabled = actionLocked;
    }
    if (clearCallbackTimeBtn) {
        clearCallbackTimeBtn.disabled = actionLocked;
    }
}

async function fetchWithTimeout(url, options = {}, timeoutMs = READ_TIMEOUT_MS) {
    if (typeof AbortController === "undefined") {
        return fetch(url, options);
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        return await fetch(url, { ...options, signal: controller.signal });
    } finally {
        clearTimeout(timer);
    }
}

function showSessionBanner(message) {
    if (sessionBannerText) {
        sessionBannerText.textContent = message;
    }
    if (sessionBanner) {
        sessionBanner.hidden = false;
    }
}

function hideSessionBanner() {
    if (sessionBanner) {
        sessionBanner.hidden = true;
    }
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

const renderedMessageIds = new Set();

function resetRenderedMessages() {
    renderedMessageIds.clear();
    if (chatContainer) {
        chatContainer.replaceChildren();
    }
}

function createAmenityCategoryIcon(category) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "16");
    svg.setAttribute("height", "16");
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("amenity-icon-svg");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("fill", "currentColor");
    const cat = String(category || "").toLowerCase();
    if (cat.includes("hospital") || cat.includes("clinic") || cat.includes("pharmac")) {
        path.setAttribute("d", "M19 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V5a2 2 0 0 0-2-2zm-2 10h-4v4h-2v-4H7v-2h4V7h2v4h4v2z");
    } else if (cat.includes("school") || cat.includes("college") || cat.includes("universit")) {
        path.setAttribute("d", "M12 3L1 9l4 2.18v6L12 21l7-3.82v-6l2-1.09V17h2V9L12 3zm6.82 6L12 12.72 5.18 9 12 5.28 18.82 9zM17 15.99l-5 2.73-5-2.73v-3.72L12 15l5-2.73v3.72z");
    } else if (cat.includes("metro") || cat.includes("rail") || cat.includes("bus")) {
        path.setAttribute("d", "M12 2c-4 0-8 .5-8 4v9.5A3.5 3.5 0 0 0 7.5 19L6 20.5v.5h2l2-2h4l2 2h2v-.5L16.5 19a3.5 3.5 0 0 0 3.5-3.5V6c0-3.5-4-4-8-4zM7.5 17a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3zm3.5-7H6V6h5v4zm5.5 7a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3zm1.5-7h-5V6h5v4z");
    } else if (cat.includes("park")) {
        path.setAttribute("d", "M17 12h2L12 2 5 12h2l-3 5h7v5h2v-5h7l-3-5z");
    } else {
        path.setAttribute("d", "M12 2C8.13 2 5 5.13 5 9c0 5.25 7 13 7 13s7-7.75 7-13c0-3.87-3.13-7-7-7zm0 9.5A2.5 2.5 0 1 1 12 6.5a2.5 2.5 0 0 1 0 5z");
    }
    svg.appendChild(path);
    return svg;
}

function renderStructuredAmenityCard(payload) {
    const card = document.createElement("div");
    card.className = "amenity-card";

    const header = document.createElement("div");
    header.className = "amenity-header";
    const title = document.createElement("div");
    title.className = "amenity-title";
    title.textContent = payload.title || "Nearby amenities";
    header.appendChild(title);
    if (payload.radius_label) {
        const radius = document.createElement("span");
        radius.className = "amenity-radius";
        radius.textContent = payload.radius_label;
        header.appendChild(radius);
    }
    card.appendChild(header);

    const groups = Array.isArray(payload.groups) ? payload.groups : [];
    groups.forEach((group) => {
        const groupEl = document.createElement("div");
        groupEl.className = "amenity-group";

        if (groups.length > 1 && group.display_label) {
            const label = document.createElement("div");
            label.className = "amenity-group-label";
            label.textContent = group.display_label;
            groupEl.appendChild(label);
        }

        if (group.error) {
            const errEl = document.createElement("div");
            errEl.className = "amenity-empty";
            errEl.textContent = group.error;
            groupEl.appendChild(errEl);
            card.appendChild(groupEl);
            return;
        }

        const items = Array.isArray(group.items) ? group.items : [];
        if (items.length === 0) {
            const emptyEl = document.createElement("div");
            emptyEl.className = "amenity-empty";
            emptyEl.textContent = `No matching ${(group.display_label || "places").toLowerCase()} found.`;
            groupEl.appendChild(emptyEl);
            card.appendChild(groupEl);
            return;
        }

        const list = document.createElement("ul");
        list.className = "amenity-list";
        items.forEach((item) => {
            const li = document.createElement("li");
            li.className = "amenity-row";

            const main = document.createElement("div");
            main.className = "amenity-row-main";

            const left = document.createElement("div");
            left.className = "amenity-left";
            const iconWrap = document.createElement("span");
            iconWrap.className = "amenity-icon";
            iconWrap.appendChild(createAmenityCategoryIcon(group.category));
            left.appendChild(iconWrap);

            const nameEl = document.createElement("span");
            nameEl.className = "amenity-name";
            nameEl.textContent = item.name || "Place";
            left.appendChild(nameEl);

            main.appendChild(left);

            const right = document.createElement("div");
            right.className = "amenity-right";
            const distEl = document.createElement("span");
            distEl.className = "amenity-distance";
            distEl.textContent = item.distance || "";
            right.appendChild(distEl);

            if (item.address) {
                const toggle = document.createElement("button");
                toggle.type = "button";
                toggle.className = "amenity-address-toggle";
                toggle.setAttribute("aria-expanded", "false");
                toggle.textContent = "Address";

                const detail = document.createElement("div");
                detail.className = "amenity-address-detail";
                detail.hidden = true;
                detail.textContent = item.address;

                toggle.addEventListener("click", () => {
                    const expanded = toggle.getAttribute("aria-expanded") === "true";
                    toggle.setAttribute("aria-expanded", expanded ? "false" : "true");
                    detail.hidden = expanded;
                    toggle.textContent = expanded ? "Address" : "Hide";
                });

                right.appendChild(toggle);
                main.appendChild(right);
                li.appendChild(main);
                li.appendChild(detail);
            } else {
                main.appendChild(right);
                li.appendChild(main);
            }

            list.appendChild(li);
        });
        groupEl.appendChild(list);
        card.appendChild(groupEl);
    });

    if (payload.disclaimer || payload.attribution) {
        const footer = document.createElement("div");
        footer.className = "amenity-footer";
        if (payload.disclaimer) {
            const disc = document.createElement("div");
            disc.className = "amenity-disclaimer";
            disc.textContent = payload.disclaimer;
            footer.appendChild(disc);
        }
        if (payload.attribution) {
            const attr = document.createElement("div");
            attr.className = "amenity-attribution";
            attr.textContent = payload.attribution;
            footer.appendChild(attr);
        }
        card.appendChild(footer);
    }

    return card;
}

function parseStructuredAmenityFromText(text) {
    if (typeof text !== "string" || !text.startsWith("Nearby amenities around ")) return null;
    const lines = text.split(/\r?\n/);
    const headerMatch = lines[0].match(/^Nearby amenities around (.+?) \(within ([^)]+)\):$/);
    if (!headerMatch) return null;
    const originLabel = headerMatch[1].trim();
    const radiusLabel = `Within ${headerMatch[2].trim()}`;
    const groups = [];
    let currentGroup = null;
    let disclaimer = "";
    let attribution = "";

    for (let i = 1; i < lines.length; i++) {
        const line = lines[i].trim();
        if (!line) continue;
        const catMatch = line.match(/^\*\*([^*]+)\*\*:$/);
        if (catMatch) {
            currentGroup = { category: catMatch[1].toLowerCase().replace(/\s+/g, "_"), display_label: catMatch[1], items: [] };
            groups.push(currentGroup);
            continue;
        }
        const itemMatch = line.match(/^\d+\.\s+(.+?)\s+—\s+([^\s(]+(?:\s+[^\s(]+)?)(?:\s+\((.+)\))?$/);
        if (itemMatch && currentGroup) {
            currentGroup.items.push({
                name: itemMatch[1].trim(),
                distance: itemMatch[2].trim(),
                address: (itemMatch[3] || "").trim(),
            });
            continue;
        }
        if (line.startsWith("Straight-line distances")) {
            disclaimer = line;
        } else if (line.startsWith("Location data:")) {
            attribution = line;
        }
    }
    if (groups.length === 0) return null;
    const title = groups.length === 1 ? `${groups[0].display_label} near ${originLabel}` : `Nearby amenities around ${originLabel}`;
    return { title, radius_label: radiusLabel, disclaimer, attribution, groups };
}

function renderMessage(message, sender = "assistant", options = {}) {
    if (!chatContainer) return;
    const nearbyAmenities = (options && options.nearbyAmenities)
        || (sender === "assistant" ? parseStructuredAmenityFromText(message) : null);
    if (!hasValue(message) && !nearbyAmenities) return;

    const msgKey = options && options.dedupeKey ? String(options.dedupeKey) : null;
    if (msgKey && renderedMessageIds.has(msgKey)) {
        return;
    }
    if (msgKey) {
        renderedMessageIds.add(msgKey);
    }

    showChat();

    const bubble = document.createElement("div");
    bubble.className = sender === "user" ? "bubble user" : "bubble assistant";
    if (msgKey) {
        bubble.setAttribute("data-message-key", msgKey);
    }

    if (sender === "assistant" && nearbyAmenities && Array.isArray(nearbyAmenities.groups)) {
        bubble.appendChild(renderStructuredAmenityCard(nearbyAmenities));
    } else if (sender === "assistant") {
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
        /(\*\*[^*]+\*\*|__[^_]+__|(?<!\*)\*[^*\n]+\*(?!\*)|(?<!_)_[^_\n]+_(?!_)|`[^`]+`|\[([^\]]+)\]\(([^)\s]+)\)|(https?:\/\/[^\s<>"')\]]+))/g;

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
        } else if (match[4]) {
            const rawUrl = match[4].replace(/[.,;!?]+$/, "");
            const trailing = match[4].slice(rawUrl.length);
            const safe = safeListingUrl(rawUrl);
            if (safe) {
                element = document.createElement("a");
                element.textContent = rawUrl;
                element.setAttribute("href", safe);
                element.setAttribute("target", "_blank");
                element.setAttribute("rel", "noopener noreferrer");
                if (trailing) {
                    const frag = document.createDocumentFragment();
                    frag.appendChild(element);
                    frag.appendChild(document.createTextNode(trailing));
                    element = frag;
                }
            } else {
                element = document.createTextNode(match[4]);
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
        const response = await fetchWithTimeout("/health");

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
    const response = await fetchWithTimeout("/api/conversations", {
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
    hasUserActivity = false;

    safeSessionSet(SESSION_STORAGE_KEY, sessionId);
    hideSessionBanner();
    updateSendButton();

    return sessionId;
}

function clearContactFormInputs() {
    if (contactNameInput) contactNameInput.value = "";
    if (contactPhoneInput) contactPhoneInput.value = "";
    if (contactEmailInput) contactEmailInput.value = "";
    if (contactPrefSelect) contactPrefSelect.value = "";
    if (contactStorageConsentInput) contactStorageConsentInput.checked = false;
}

function resetConversationUI() {
    activeBusyToken += 1;
    busy = false;
    resetRenderedMessages();
    if (chatContainer) {
        chatContainer.hidden = true;
    }
    if (welcomeSection) {
        welcomeSection.hidden = false;
        welcomeSection.classList.remove("hidden");
    }
    clearRequirements();
    recommendationState = {
        matchedProperties: [],
        liveListings: [],
        matchSummaries: {},
        inventory: null,
        batchNumber: 0,
        isPrevious: false,
        referenceable: true,
        moreAvailable: null,
        fromCache: false,
        exploratory: false,
        providerCoverage: null,
        emptyMessage: null
    };
    selectedCompareKeys.clear();
    recentlyViewed = [];
    renderRecentlyViewed();
    clearProperties();
    applyConversionState(emptyConversionState());
    if (contactFormEl && typeof contactFormEl.reset === "function") {
        contactFormEl.reset();
    }
    clearContactFormInputs();
    if (callbackFormEl) {
        callbackFormEl.hidden = true;
        if (typeof callbackFormEl.reset === "function") callbackFormEl.reset();
    }
    clearCallbackFormInputs();
    closeCancelCallbackConfirm();
    if (submitCallbackBtn) {
        submitCallbackBtn.textContent = "Submit Callback Request";
        submitCallbackBtn.setAttribute("aria-label", "Submit Callback Request");
    }
    hasUserActivity = false;
    hideSessionBanner();
}

async function restoreConversation(storedSession) {
    const gen = sessionGeneration;
    const [msgResp, stateResp] = await Promise.all([
        fetchWithTimeout(`/api/conversations/${encodeURIComponent(storedSession)}/messages`),
        fetchWithTimeout(`/api/conversations/${encodeURIComponent(storedSession)}/state`)
    ]);

    if (gen !== sessionGeneration) return false;

    if (msgResp.status === 404 || stateResp.status === 404) {
        return "not_found";
    }

    if (!msgResp.ok || !stateResp.ok) {
        throw new Error(`Restore failed: HTTP ${!msgResp.ok ? msgResp.status : stateResp.status}`);
    }

    const messages = await msgResp.json();
    const state = await stateResp.json();

    if (gen !== sessionGeneration) return false;

    sessionId = state.session_id || storedSession;
    safeSessionSet(SESSION_STORAGE_KEY, sessionId);
    hideSessionBanner();

    resetRenderedMessages();

    const visibleMessages = Array.isArray(messages)
        ? messages.filter((m) => m && (m.role === "customer" || m.role === "assistant"))
        : [];

    if (visibleMessages.length > 0) {
        visibleMessages.forEach((m) => {
            renderMessage(m.content, m.role === "customer" ? "user" : "assistant", {
                dedupeKey: m.turn_id !== undefined && m.turn_id !== null ? `${m.turn_id}:${m.role}` : null,
                nearbyAmenities: m.nearby_amenities,
            });
        });
        hasUserActivity = true;
    } else if (welcomeSection) {
        welcomeSection.hidden = false;
        welcomeSection.classList.remove("hidden");
        if (chatContainer) chatContainer.hidden = true;
        hasUserActivity = false;
    }

    renderRequirements(state.requirements);
    applyConversionState(state.conversion_state || emptyConversionState());
    if (state.map_state && state.map_state.scope === "single" && (state.map_state.selected_listing_id || state.map_state.selected_property_id != null)) {
        selectedMapPropertyKey = state.map_state.selected_listing_id
            ? `live:${state.map_state.selected_listing_id}`
            : `demo:${state.map_state.selected_property_id}`;
    } else {
        selectedMapPropertyKey = null;
    }
    applyRecommendationState(state);
    setStatus("Connected", true);
    updateSendButton();
    return "restored";
}

async function initializeConversation() {
    const gen = sessionGeneration;
    try {
        const storedSession = safeSessionGet(SESSION_STORAGE_KEY);

        if (storedSession && storedSession.trim()) {
            sessionId = storedSession.trim();
            const outcome = await restoreConversation(sessionId);
            if (gen !== sessionGeneration) return;
            if (outcome === "not_found") {
                safeSessionRemove(SESSION_STORAGE_KEY);
                sessionId = null;
                resetConversationUI();
                await createConversation();
            }
        } else {
            resetConversationUI();
            await createConversation();
        }

        updateSendButton();

    } catch (error) {
        if (gen !== sessionGeneration) return;
        console.error("Conversation initialization failed:", error);

        if (sessionId) {
            setStatus("Reconnect needed", false);
            showSessionBanner("Could not restore your previous conversation. Your session is preserved — please retry.");
        } else {
            setStatus("Unable to start conversation", false);
            showSessionBanner("Unable to start a conversation. Please retry.");
        }

        updateSendButton();
    }
}

async function startNewConversation({ skipConfirm = false } = {}) {
    if (busy) {
        showToast("Please wait for the current response to finish.", "info");
        return false;
    }

    if (
        !skipConfirm &&
        hasUserActivity &&
        typeof window !== "undefined" &&
        typeof window.confirm === "function"
    ) {
        const ok = window.confirm(
            "Start a new conversation? This clears the current chat view (saved leads and callbacks remain preserved)."
        );
        if (!ok) return false;
    }

    cleanupVoiceResources();

    const prevSessionId = sessionId;
    const prevStorage = safeSessionGet(SESSION_STORAGE_KEY);

    try {
        const newSessionId = await createConversationWithCheck();
        if (!newSessionId) return false;
        sessionGeneration += 1;
        resetConversationUI();
        setStatus("Connected", true);
        updateSendButton();
        return true;
    } catch (error) {
        console.error("New conversation creation failed:", error);
        sessionId = prevSessionId;
        if (prevStorage) {
            safeSessionSet(SESSION_STORAGE_KEY, prevStorage);
        }
        updateSendButton();
        showToast("Could not start a new conversation. Your current session is preserved.", "error");
        return false;
    }
}

async function createConversationWithCheck() {
    const response = await fetchWithTimeout("/api/conversations", {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify({
            channel: "browser_text"
        })
    });

    if (!response.ok) {
        throw new Error(`Conversation creation failed: HTTP ${response.status}`);
    }

    const data = await response.json();
    if (!data || typeof data.session_id !== "string" || !data.session_id.trim()) {
        throw new Error("Invalid conversation response: session_id missing");
    }

    sessionId = data.session_id;
    safeSessionSet(SESSION_STORAGE_KEY, sessionId);
    return sessionId;
}

// ==================================================
// 8. REQUIREMENTS RENDERING
// ==================================================

function renderRequirementsGroups(entryMap = {}) {
    if (!requirementsGroupsEl) return;
    const groups = [
        ["Location", [["Preferred Location", entryMap["Preferred Location"]]]],
        ["Budget", [["Budget", entryMap["Budget"]]]],
        ["Property type", [["Property Type", entryMap["Property Type"]]]],
        ["Configuration", [["Configuration", entryMap["Configuration"]]]],
        ["Furnishing", [["Furnishing", entryMap["Furnishing"]]]],
        ["Area", [
            ["Area", entryMap["Area"]],
            ["Bathrooms", entryMap["Bathrooms"]],
            ["Balconies", entryMap["Balconies"]],
            ["Floor", entryMap["Floor"]],
            ["Facing", entryMap["Facing"]],
        ]],
        ["Amenities", [
            ["Amenities", entryMap["Amenities"]],
            ["Parking", entryMap["Parking"]],
            ["Transaction Type", entryMap["Transaction Type"]],
        ]],
        ["Purchase timeline", [["Purchase Timeline", entryMap["Purchase Timeline"]], ["Possession Before", entryMap["Possession Before"]]]],
        ["Visit readiness", [["Visit Readiness", entryMap["Visit Readiness"]], ["Availability", entryMap["Availability"]]]]
    ];
    requirementsGroupsEl.replaceChildren();
    groups.forEach(([groupTitle, items]) => {
        const card = document.createElement("div");
        card.className = "req-group-card";
        card.appendChild(createTextElement("h3", "req-group-title", groupTitle));
        const chips = document.createElement("div");
        chips.className = "req-group-chips";
        items.forEach(([k, v]) => {
            const chip = document.createElement("div");
            chip.className = hasValue(v) ? "req-chip" : "req-chip is-empty";
            chip.appendChild(createTextElement("span", "req-chip-label", k));
            chip.appendChild(createTextElement("span", "req-chip-value", hasValue(v) ? v : "Not specified"));
            chips.appendChild(chip);
        });
        card.appendChild(chips);
        requirementsGroupsEl.appendChild(card);
    });
    requirementsGroupsEl.hidden = false;
}

function clearRequirements() {
    if (requirementsList) {
        requirementsList.replaceChildren();
        requirementsList.hidden = true;
    }
    if (requirementsEmpty) {
        requirementsEmpty.hidden = Boolean(requirementsGroupsEl);
    }
    renderRequirementsGroups({});
}

function renderRequirements(requirements) {
    clearRequirements();

    if (
        !requirements ||
        typeof requirements !== "object" ||
        Array.isArray(requirements) ||
        !requirementsList
    ) {
        return;
    }

    const fieldOrder = [
        ["location", "Preferred Location"],
        ["property_type", "Property Type"],
        ["configuration", "Configuration"],
        ["possession_before", "Possession Before"],
        ["availability", "Availability"],
        ["purchase_timeline", "Purchase Timeline"],
        ["visit_readiness", "Visit Readiness"],
        ["contact_preference", "Contact Preference"]
    ];

    const entries = [];

    const min = requirements.budget_min;
    const max = requirements.budget_max;
    let budgetText = null;
    if (hasValue(min) && hasValue(max)) {
        budgetText = `${formatPrice(min)} - ${formatPrice(max)}`;
    } else if (hasValue(min)) {
        budgetText = `From ${formatPrice(min)}`;
    } else if (hasValue(max)) {
        budgetText = `Up to ${formatPrice(max)}`;
    }
    entries.push(["Budget", budgetText]);

    let hasAnyValue = hasValue(budgetText);

    fieldOrder.forEach(([key, label]) => {
        const value = requirements[key];
        if (!hasValue(value)) {
            entries.push([label, null]);
            return;
        }
        hasAnyValue = true;
        const displayValue =
            key === "possession_before"
                ? formatDate(value)
                : Array.isArray(value)
                    ? value.join(", ")
                    : String(value);
        entries.push([label, displayValue]);
    });

    if (!hasAnyValue) {
        return;
    }

    entries.forEach(([label, value]) => {
        const item = document.createElement("li");
        const labelElement = createTextElement("strong", "requirement-label", label);
        const valueElement = hasValue(value)
            ? createTextElement("span", "requirement-value", value)
            : createTextElement("span", "requirement-value requirement-missing", "Not specified");

        item.append(labelElement, valueElement);
        requirementsList.appendChild(item);
    });

    requirementsList.hidden = false;
    if (requirementsEmpty) {
        requirementsEmpty.hidden = true;
    }
    const entryMap = Object.fromEntries(entries);
    const fmtToken = (v) => String(v).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
    if (hasValue(requirements.furnishing)) entryMap["Furnishing"] = fmtToken(requirements.furnishing);
    if (hasValue(requirements.area)) {
        entryMap["Area"] = String(requirements.area);
    } else {
        const areaParts = [];
        if (hasValue(requirements.min_carpet_area_sqft)) areaParts.push(`Min ${requirements.min_carpet_area_sqft} sq ft carpet`);
        if (hasValue(requirements.min_super_area_sqft)) areaParts.push(`Min ${requirements.min_super_area_sqft} sq ft super`);
        if (areaParts.length) entryMap["Area"] = areaParts.join(", ");
    }
    if (hasValue(requirements.min_bathrooms)) entryMap["Bathrooms"] = `Min ${requirements.min_bathrooms}`;
    if (hasValue(requirements.min_balconies)) entryMap["Balconies"] = `Min ${requirements.min_balconies}`;
    if (hasValue(requirements.floor_preference)) entryMap["Floor"] = fmtToken(requirements.floor_preference);
    if (hasValue(requirements.facing)) entryMap["Facing"] = fmtToken(requirements.facing);
    if (requirements.parking_required === true) entryMap["Parking"] = "Required";
    if (hasValue(requirements.transaction_type)) entryMap["Transaction Type"] = fmtToken(requirements.transaction_type);
    if (hasValue(requirements.amenities)) {
        entryMap["Amenities"] = Array.isArray(requirements.amenities) ? requirements.amenities.join(", ") : String(requirements.amenities);
    }
    // Also append active advanced requirements into requirementsList so text list and groups stay in sync
    const advListEntries = [
        ["Furnishing", entryMap["Furnishing"]],
        ["Area", entryMap["Area"]],
        ["Bathrooms", entryMap["Bathrooms"]],
        ["Balconies", entryMap["Balconies"]],
        ["Floor", entryMap["Floor"]],
        ["Facing", entryMap["Facing"]],
        ["Parking", entryMap["Parking"]],
        ["Transaction Type", entryMap["Transaction Type"]],
    ];
    advListEntries.forEach(([label, value]) => {
        if (!hasValue(value)) return;
        const item = document.createElement("li");
        item.append(
            createTextElement("strong", "requirement-label", label),
            createTextElement("span", "requirement-value", value)
        );
        requirementsList.appendChild(item);
    });
    renderRequirementsGroups(entryMap);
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
            if (entry.filter === "budget") {
                const fmtToken = (raw) => {
                    const num = Number(String(raw || "").replace(/,/g, "").trim());
                    return Number.isFinite(num) && num > 0 ? formatIndianCurrency(num) : raw;
                };
                const reqText = String(entry.requested || "");
                const actText = String(entry.actual || "");
                const reqParts = reqText.split(/\s+to\s+/i);
                let readableReq = reqText;
                if (reqParts.length === 2) {
                    const lo = reqParts[0].toLowerCase() === "any" ? null : fmtToken(reqParts[0]);
                    const hi = reqParts[1].toLowerCase() === "any" ? null : fmtToken(reqParts[1]);
                    if (!lo && hi) readableReq = `Up to ${hi}`;
                    else if (lo && !hi) readableReq = `From ${lo}`;
                    else if (lo && hi) readableReq = `${lo} to ${hi}`;
                }
                const actParts = actText.split("-");
                const readableAct = actParts.map((p) => fmtToken(p)).join("–");
                list.appendChild(
                    createTextElement(
                        "li",
                        "match-item",
                        `${label}: ${readableAct} (${readableReq})`
                    )
                );
                return;
            }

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

function getCanonicalPropertyIdentity(item, inventory) {
    if (!item || typeof item !== "object") return null;
    if (inventory === "demo") {
        const pid = Number(item.property_id);
        if (!Number.isInteger(pid) || pid <= 0) return null;
        return `demo:${pid}`;
    }
    if (inventory === "live") {
        const src = hasValue(item.canonical_source)
            ? String(item.canonical_source).trim()
            : (hasValue(item.source) ? String(item.source).trim() : "");
        const lid = hasValue(item.listing_id)
            ? String(item.listing_id).trim()
            : (hasValue(item.external_id) ? String(item.external_id).trim() : "");
        if (!src || !lid) return null;
        const kind = hasValue(item.listing_kind) ? String(item.listing_kind).trim().toLowerCase() : "property";
        return `live:${src}:${kind}:${lid}`;
    }
    return null;
}

function formatLiveBedrooms(listing) {
    if (typeof listing.bedrooms === "number" && Number.isFinite(listing.bedrooms)) {
        return `${listing.bedrooms} BHK`;
    }
    if (typeof listing.bedrooms_min === "number" && Number.isFinite(listing.bedrooms_min)) {
        return `${listing.bedrooms_min}+ BHK`;
    }
    if (hasValue(listing.property_type_text) && /\b1\s*rk\b/i.test(String(listing.property_type_text))) {
        return "1 RK";
    }
    return null;
}

function formatLivePrice(listing) {
    const currency = hasValue(listing.currency) ? String(listing.currency).trim().toUpperCase() : "INR";
    const isRent = hasValue(listing.purpose) && String(listing.purpose).trim().toLowerCase() === "rent";
    let priceStr = null;

    if (hasValue(listing.price_text)) {
        priceStr = String(listing.price_text).trim();
    } else if (hasValue(listing.price) && hasValue(listing.price_max) && Number(listing.price) !== Number(listing.price_max)) {
        priceStr = `${formatMoney(listing.price, currency)} - ${formatMoney(listing.price_max, currency)}`;
    } else if (hasValue(listing.price)) {
        priceStr = formatMoney(listing.price, currency);
    } else if (hasValue(listing.price_max)) {
        priceStr = `Up to ${formatMoney(listing.price_max, currency)}`;
    }

    if (!priceStr) {
        return "Price unavailable";
    }
    if (isRent && !/\/\s*(?:mo|month)|per\s+month/i.test(priceStr)) {
        priceStr = `${priceStr} / month`;
    }
    return priceStr;
}

function buildDetailsMessage(item, inventory, position) {
    if (inventory === "demo") {
        const pid = Number(item && item.property_id);
        if (!Number.isInteger(pid) || pid <= 0) return null;
        return `Show me the recorded details of property ID ${pid}. Do not search for new properties or change my preferences.`;
    }
    if (inventory === "live") {
        const pos = Number(position);
        if (!Number.isInteger(pos) || pos <= 0) return null;
        return `Show me the details of property number ${pos}.`;
    }
    return null;
}

function buildComparisonMessage(selectedEntries, inventory) {
    if (!Array.isArray(selectedEntries) || selectedEntries.length < MIN_COMPARE_ITEMS) {
        return null;
    }
    if (inventory === "demo") {
        const ids = selectedEntries.map((e) => Number(e.item.property_id)).filter((n) => Number.isInteger(n) && n > 0);
        if (ids.length < MIN_COMPARE_ITEMS) return null;
        if (ids.length === 2) {
            return `Compare property ID ${ids[0]} and property ID ${ids[1]}.`;
        }
        return `Compare property IDs ${ids.join(", ")}.`;
    }
    if (inventory === "live") {
        const positions = selectedEntries.map((e) => Number(e.position)).filter((n) => Number.isInteger(n) && n > 0);
        if (positions.length < MIN_COMPARE_ITEMS) return null;
        if (positions.length === 2) {
            return `Compare properties ${positions[0]} and ${positions[1]}.`;
        }
        return `Compare properties ${positions.slice(0, -1).join(", ")} and ${positions[positions.length - 1]}.`;
    }
    return null;
}

function appendCardActions(card, item, inventory, position, options = {}) {
    if (!options || !options.showActions) return;

    const identity = getCanonicalPropertyIdentity(item, inventory);
    const referenceable = options.referenceable !== false;
    const canAct = Boolean(identity && referenceable);

    const actions = document.createElement("div");
    actions.className = "card-actions";

    const detailsBtn = createTextElement("button", "card-btn", "View Details");
    detailsBtn.type = "button";
    detailsBtn.setAttribute("aria-label", `View details for property ${position || ""}`.trim());
    detailsBtn.disabled = !canAct || busy;
    if (!canAct) {
        detailsBtn.title = "Details unavailable for non-referenceable results";
    }
    detailsBtn.addEventListener("click", async () => {
        if (busy || !canAct) return;
        recordRecentlyViewed(item, inventory);
        if (inventory === "demo" && propertyDetailModalEl && propertyDetailModalBodyEl) {
            openDemoPropertyDetailModal(item, options && options.match ? options.match : null, position);
            return;
        }
        const msg = buildDetailsMessage(item, inventory, position);
        if (!msg) return;
        const res = await sendMessage(msg);
        if (res) switchView("assistant");
    });

    const compareLabel = document.createElement("label");
    compareLabel.className = "compare-checkbox-label";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = Boolean(identity && selectedCompareKeys.has(identity));
    checkbox.disabled = !canAct || busy;
    checkbox.setAttribute("aria-label", `Select property ${position || ""} for comparison`.trim());
    if (!canAct) {
        compareLabel.title = "Comparison unavailable for non-referenceable results";
    }
    if (checkbox.checked) {
        card.classList.add("is-selected");
    }
    checkbox.addEventListener("change", () => {
        toggleCompareSelection(identity, checkbox.checked, card, checkbox);
    });
    compareLabel.append(checkbox, document.createTextNode("Compare"));

    cardActionEntries.push({ el: detailsBtn, canAct }, { el: checkbox, canAct });
    actions.append(detailsBtn, compareLabel);

    if (inventory === "live") {
        const canonSrc = hasValue(item.canonical_source)
            ? String(item.canonical_source).trim()
            : "";
        const kind = hasValue(item.listing_kind) ? String(item.listing_kind).trim() : "";
        const extId = hasValue(item.listing_id) ? String(item.listing_id).trim() : "";
        const hasTrustedIdentity = Boolean(canonSrc && kind && extId && referenceable);
        const interested = hasTrustedIdentity && isLiveListingInterested(canonSrc, kind, extId);

        const interestBtn = createTextElement(
            "button",
            interested ? "card-btn card-btn-primary" : "card-btn",
            interested ? "Interest Saved (Withdraw)" : "I'm Interested"
        );
        interestBtn.type = "button";
        interestBtn.disabled = !hasTrustedIdentity || busy;
        interestBtn.setAttribute(
            "aria-label",
            `${interested ? "Withdraw interest in" : "Save interest in"} property ${position || ""}`.trim()
        );
        interestBtn.addEventListener("click", async () => {
            if (busy || !hasTrustedIdentity) return;
            await performCustomerAction({
                action: interested ? "withdraw_interest" : "save_interest",
                source: canonSrc,
                listing_kind: kind,
                external_id: extId,
                position: interested ? undefined : position
            });
        });

        const cbBtn = createTextElement("button", "card-btn", "Request Callback");
        cbBtn.type = "button";
        cbBtn.disabled = !hasTrustedIdentity || busy;
        cbBtn.setAttribute("aria-label", `Request callback for property ${position || ""}`.trim());
        cbBtn.addEventListener("click", async () => {
            if (busy || !hasTrustedIdentity) return;
            if (!interested) {
                const saved = await performCustomerAction({
                    action: "save_interest",
                    source: canonSrc,
                    listing_kind: kind,
                    external_id: extId,
                    position
                });
                if (!saved) return;
            }
            openCallbackForm({
                mode: "request",
                associationMode: "replace",
                preselected: [{ source: canonSrc, listing_kind: kind, external_id: extId }]
            });
        });

        actions.append(interestBtn, cbBtn);
    }

    card.appendChild(actions);
}

function createPropertyMediaPlaceholder(imageUrl, label = "Property image", heartOpt = null) {
    const media = document.createElement("div");
    media.className = "property-media";
    const safeImg = safeListingUrl(imageUrl);
    if (safeImg) {
        const img = document.createElement("img");
        img.className = "property-media-img";
        img.src = safeImg;
        img.alt = label || "Property image";
        img.loading = "lazy";
        img.addEventListener("error", () => {
            if (img.parentNode === media) {
                const fallback = document.createElement("div");
                fallback.className = "property-media-fallback";
                fallback.setAttribute("aria-hidden", "true");
                media.replaceChild(fallback, img);
            }
        });
        media.appendChild(img);
    } else {
        const fallback = document.createElement("div");
        fallback.className = "property-media-fallback";
        fallback.setAttribute("aria-hidden", "true");
        media.appendChild(fallback);
    }
    if (heartOpt && typeof heartOpt.onToggle === "function") {
        const heartBtn = document.createElement("button");
        heartBtn.type = "button";
        heartBtn.className = heartOpt.saved ? "card-heart-btn is-saved" : "card-heart-btn";
        heartBtn.disabled = Boolean(heartOpt.disabled);
        heartBtn.setAttribute("aria-pressed", heartOpt.saved ? "true" : "false");
        heartBtn.setAttribute("aria-label", heartOpt.saved ? "Remove from saved" : "Save property");
        heartBtn.textContent = heartOpt.saved ? "♥" : "♡";
        heartBtn.addEventListener("click", (e) => {
            if (e && typeof e.stopPropagation === "function") e.stopPropagation();
            heartOpt.onToggle();
        });
        media.appendChild(heartBtn);
    }
    return media;
}

function formatPropertyCardTitle(property) {
    const projectName = property && (property.project_name_normalized || property.project_name);
    if (hasValue(projectName)) {
        return String(projectName).trim();
    }
    const cfg = hasValue(property && property.configuration) ? String(property.configuration).trim() : "";
    const ptype = hasValue(property && property.property_type) ? String(property.property_type).trim() : "";
    const locParts = [
        property && property.sub_locality,
        property && property.locality,
    ].filter(hasValue).map((s) => String(s).trim());
    const loc = locParts.length
        ? [...new Set(locParts)].join(", ")
        : (hasValue(property && property.location) ? String(property.location).trim() : "");
    const typeLabel = ptype ? (ptype.toLowerCase() === "flat" ? "Apartment" : ptype) : "Property";
    const head = [cfg, typeLabel].filter(Boolean).join(" ");
    if (head && loc) return `${head} in ${loc}`;
    if (head) return head;
    return "Property Listing";
}

function createPropertyImageGallery(imageUrls, label = "Property image", fallbackImageUrl = null) {
    const rawList = Array.isArray(imageUrls) ? imageUrls : [];
    const safeList = [];
    const seen = new Set();
    [...rawList, fallbackImageUrl].forEach((u) => {
        const safe = safeListingUrl(u);
        if (safe && !seen.has(safe)) {
            seen.add(safe);
            safeList.push(safe);
        }
    });
    if (safeList.length <= 1) {
        return createPropertyMediaPlaceholder(safeList[0] || null, label);
    }

    const wrapper = document.createElement("div");
    wrapper.className = "property-gallery";
    let idx = 0;

    const stage = document.createElement("div");
    stage.className = "property-media property-gallery-stage";
    const img = document.createElement("img");
    img.className = "property-media-img";
    img.loading = "lazy";
    stage.appendChild(img);

    const controls = document.createElement("div");
    controls.className = "property-gallery-controls";
    const prevBtn = createTextElement("button", "card-btn gallery-nav-btn", "Previous");
    prevBtn.type = "button";
    prevBtn.setAttribute("aria-label", "Previous image");
    const counter = createTextElement("span", "gallery-counter", "");
    const nextBtn = createTextElement("button", "card-btn gallery-nav-btn", "Next");
    nextBtn.type = "button";
    nextBtn.setAttribute("aria-label", "Next image");
    const fullLink = createTextElement("a", "gallery-full-link", "Full image");
    fullLink.target = "_blank";
    fullLink.rel = "noopener noreferrer";

    const renderSlide = () => {
        const currentUrl = safeList[idx];
        stage.replaceChildren(img);
        img.src = currentUrl;
        img.alt = `${label || "Property image"} (${idx + 1} of ${safeList.length})`;
        counter.textContent = `${idx + 1} / ${safeList.length}`;
        fullLink.href = currentUrl;
    };

    img.addEventListener("error", () => {
        if (img.parentNode === stage) {
            const fallback = document.createElement("div");
            fallback.className = "property-media-fallback";
            fallback.setAttribute("aria-hidden", "true");
            stage.replaceChild(fallback, img);
        }
    });

    prevBtn.addEventListener("click", () => {
        idx = (idx - 1 + safeList.length) % safeList.length;
        renderSlide();
    });
    nextBtn.addEventListener("click", () => {
        idx = (idx + 1) % safeList.length;
        renderSlide();
    });

    renderSlide();
    controls.append(prevBtn, counter, nextBtn, fullLink);
    wrapper.append(stage, controls);
    return wrapper;
}

function openDemoPropertyDetailModal(property, match = null, position = null) {
    if (!propertyDetailModalEl || !propertyDetailModalBodyEl || !property) return;
    propertyDetailModalBodyEl.replaceChildren();
    const titleText = formatPropertyCardTitle(property);
    propertyDetailModalBodyEl.appendChild(
        createPropertyImageGallery(property.gallery_urls, titleText, property.thumbnail_url || property.image_url)
    );
    propertyDetailModalBodyEl.appendChild(createTextElement("h4", "modal-property-title", titleText));

    let provLabel = "Source / Verification Unknown";
    if (property.is_synthetic === true) {
        provLabel = "Synthetic Demo Record";
    } else if (property.is_synthetic === false && hasValue(property.source_name)) {
        provLabel = "Dataset Record — Not Live-Verified";
    }
    propertyDetailModalBodyEl.appendChild(createTextElement("span", "provenance-badge", provLabel));

    const grid = document.createElement("dl");
    grid.className = "detail-spec-grid";
    const addSpec = (label, val) => {
        if (!hasValue(val)) return;
        grid.append(createTextElement("dt", "", label), createTextElement("dd", "", String(val)));
    };
    addSpec("Price", getPropertyPrice(property) || "Not recorded");
    addSpec("Project", property.project_name_normalized || property.project_name);
    addSpec("Locality", [property.sub_locality, property.locality].filter(hasValue).join(", "));
    addSpec("Location", property.location);
    addSpec("Property Type", property.property_type);
    addSpec("Configuration", property.configuration);
    addSpec("Carpet Area", hasValue(property.carpet_area_sqft) ? `${property.carpet_area_sqft} sq ft` : null);
    addSpec("Super Area", hasValue(property.super_area_sqft) ? `${property.super_area_sqft} sq ft` : null);
    addSpec("Area", property.area_text);
    addSpec("Furnishing", property.furnishing);
    addSpec("Bathrooms", property.bathrooms);
    addSpec("Balconies", property.balconies);
    addSpec(
        "Floor",
        hasValue(property.floor_number)
            ? (hasValue(property.total_floors) ? `${property.floor_number} of ${property.total_floors}` : String(property.floor_number))
            : null
    );
    addSpec(
        "Parking",
        hasValue(property.parking_type)
            ? (hasValue(property.parking_count) ? `${property.parking_count} ${property.parking_type}` : String(property.parking_type))
            : null
    );
    addSpec("Facing", property.facing);
    addSpec("Ownership", property.ownership);
    addSpec("Transaction Type", property.transaction_type);
    addSpec("Historical Possession", property.historical_possession_status);
    addSpec("Amenities", property.amenities);
    addSpec("Nearby Locations", property.nearby_locations);
    addSpec("Availability", property.availability_status || "Not recorded (unverified)");
    addSpec("Possession", formatDate(property.possession_date) || "Not recorded");
    addSpec("Listing Source", property.source_name || "Historical dataset");
    addSpec("Property ID", property.property_id);
    if (property.price_conflict_status && property.price_conflict_status !== "NONE") {
        addSpec("Price Notice", String(property.price_conflict_status).replace(/_/g, " "));
    }
    if (property.duplicate_group && hasValue(property.duplicate_group.member_count)) {
        addSpec(
            "Listing Group",
            `${property.duplicate_group.classification} (${property.duplicate_group.member_count} records)`
        );
    }
    propertyDetailModalBodyEl.appendChild(grid);

    if (hasValue(property.description)) {
        const descBox = document.createElement("div");
        descBox.className = "modal-description-box";
        descBox.appendChild(createTextElement("strong", "", "Description"));
        descBox.appendChild(createTextElement("p", "", String(property.description)));
        propertyDetailModalBodyEl.appendChild(descBox);
    }

    const matchSection = createMatchSection(match);
    if (matchSection) {
        propertyDetailModalBodyEl.appendChild(matchSection);
    }

    propertyDetailModalBodyEl.appendChild(
        createTextElement("p", "modal-limitation-note", "Historical record — current prices and availability have not been verified.")
    );
    propertyDetailModalEl.hidden = false;
    if (closeDetailModalBtn && typeof closeDetailModalBtn.focus === "function") {
        closeDetailModalBtn.focus();
    }
}

function createPropertyCard(property, match, position = null, options = {}) {
    const card = document.createElement("article");

    card.className = "property-card compact-property-card";
    const titleText = formatPropertyCardTitle(property);
    card.appendChild(createPropertyMediaPlaceholder(property && (property.thumbnail_url || property.image_url), titleText));

    const headerRow = document.createElement("div");
    headerRow.className = "card-header-row";
    headerRow.appendChild(createTextElement("h4", "property-title", titleText));
    if (Number.isInteger(position) && position > 0) {
        headerRow.appendChild(createTextElement("span", "batch-position-pill", `#${position}`));
    }
    card.appendChild(headerRow);

    const rawPrice = getPropertyPrice(property);
    const displayPrice = Number.isFinite(Number(property.listing_price))
        ? formatIndianCurrency(property.listing_price)
        : (Number.isFinite(Number(property.price_min)) && Number.isFinite(Number(property.price_max))
            ? `${formatIndianCurrency(property.price_min)} – ${formatIndianCurrency(property.price_max)}`
            : rawPrice);
    if (hasValue(displayPrice)) {
        card.appendChild(createTextElement("div", "card-price-hero", displayPrice));
    }

    let provenanceLabel = "Source / Verification Unknown";
    if (property.is_synthetic === true) {
        provenanceLabel = "Synthetic Demo Record";
    } else if (property.is_synthetic === false && hasValue(property.source_name)) {
        provenanceLabel = "Dataset Record — Not Live-Verified";
    }
    const badgeRow = document.createElement("div");
    badgeRow.className = "card-badge-row";
    badgeRow.appendChild(createTextElement("span", "provenance-badge", provenanceLabel));
    if (hasValue(property.property_id)) {
        badgeRow.appendChild(createTextElement("span", "card-id-pill", `Property ID ${property.property_id}`));
    }
    card.appendChild(badgeRow);

    const areaSummary = hasValue(property.carpet_area_sqft)
        ? `${property.carpet_area_sqft} sq ft carpet`
        : (hasValue(property.super_area_sqft) ? `${property.super_area_sqft} sq ft super` : property.area_text);
    const locSummary = [...new Set(
        [property.sub_locality, property.locality, property.location].filter(hasValue).map((s) => String(s).trim())
    )].join(", ");
    const furnSummary = hasValue(property.furnishing)
        ? String(property.furnishing).replace(/_/g, "-").replace(/\b\w/g, (c) => c.toUpperCase())
        : null;
    const summaryLine = [
        property.configuration,
        locSummary,
        areaSummary,
        furnSummary,
        hasValue(property.bathrooms) ? `${property.bathrooms} bath` : null,
        hasValue(property.balconies) ? `${property.balconies} balcony` : null,
        hasValue(property.floor_number)
            ? (hasValue(property.total_floors) ? `Floor ${property.floor_number}/${property.total_floors}` : `Floor ${property.floor_number}`)
            : null,
        hasValue(property.facing) ? `${String(property.facing).replace(/_/g, "-")} facing` : null,
    ]
        .filter(hasValue)
        .join(" · ");
    if (summaryLine) {
        card.appendChild(createTextElement("p", "card-summary-meta", summaryLine));
    }
    if (property.price_conflict_status && property.price_conflict_status !== "NONE") {
        appendPropertyField(card, "Price Caution", "Historical description price conflict flagged");
    }
    if (property.duplicate_group && Number(property.duplicate_group.member_count) > 1) {
        appendPropertyField(
            card,
            "Grouped Records",
            `${property.duplicate_group.member_count} equivalent historical records`
        );
    }
    if (hasValue(property.price_note)) {
        appendPropertyField(card, "Price Note", property.price_note);
    }

    const matchSection = createMatchSection(match);
    if (matchSection) {
        const details = document.createElement("details");
        details.className = "card-match-details";
        details.appendChild(createTextElement("summary", "", "Why it matches"));
        details.appendChild(matchSection);
        card.appendChild(details);
    }

    appendCardActions(card, property, "demo", position, { ...options, match });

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

function appendLiveAreas(card, listing) {
    const fmt = (raw) => {
        if (!hasValue(raw)) return "";
        const compact = String(raw).trim().toLowerCase().replace(/[-\s.]/g, "");
        return compact === "sqft" ? "sq ft" : String(raw).trim();
    };
    let hasTyped = false;
    const typed = [
        ["Carpet Area", listing.carpet_area, listing.carpet_area_unit, ""],
        ["Built-up Area", listing.builtup_area, listing.builtup_area_unit, ""],
        ["Super Built-up Area", listing.super_builtup_area, listing.super_builtup_area_unit, ""],
        ["Covered Area", listing.covered_area, listing.covered_area_unit, " covered"],
        ["Plot Area", listing.plot_area, listing.plot_area_unit, " plot"]
    ];
    typed.forEach(([label, val, unitRaw, suffix]) => {
        if (hasValue(val) && hasValue(fmt(unitRaw))) {
            appendPropertyField(card, label, `${val} ${fmt(unitRaw)}${suffix}`);
            hasTyped = true;
        }
    });
    if (!hasTyped) {
        appendPropertyField(card, "Area", formatLiveArea(listing));
    }
}

function createLiveListingCard(listing, position = null, options = {}) {
    const card = document.createElement("article");

    card.className = "property-card live-listing-card";

    const canonSrc = hasValue(listing.canonical_source) ? String(listing.canonical_source).trim() : "";
    const kind = hasValue(listing.listing_kind) ? String(listing.listing_kind).trim() : "";
    const extId = hasValue(listing.listing_id) ? String(listing.listing_id).trim() : "";
    const referenceable = options && options.referenceable !== false;
    const hasTrustedIdentity = Boolean(canonSrc && kind && extId && referenceable);
    const isSaved = Boolean(hasTrustedIdentity && isLiveListingInterested(canonSrc, kind, extId));
    if (isSaved) {
        card.classList.add("is-saved-interest");
    }

    card.appendChild(
        createPropertyMediaPlaceholder(
            listing && (listing.thumbnail_url || listing.image_url),
            hasValue(listing && listing.title) ? listing.title : "Live listing",
            hasTrustedIdentity
                ? {
                    saved: isSaved,
                    disabled: busy,
                    onToggle: async () => {
                        if (busy) return;
                        await performCustomerAction({
                            action: isSaved ? "withdraw_interest" : "save_interest",
                            source: canonSrc,
                            listing_kind: kind,
                            external_id: extId,
                            position: isSaved ? undefined : position
                        });
                    }
                }
                : null
        )
    );

    const headerRow = document.createElement("div");
    headerRow.className = "card-header-row";
    headerRow.appendChild(
        createTextElement(
            "h4",
            "property-title",
            hasValue(listing.title) ? listing.title : "Live Listing"
        )
    );
    if (Number.isInteger(position) && position > 0) {
        headerRow.appendChild(createTextElement("span", "batch-position-pill", `#${position}`));
    }
    card.appendChild(headerRow);

    // Live listings are a separate inventory from the demo records.
    const badgeRow = document.createElement("div");
    badgeRow.className = "card-badge-row";
    badgeRow.appendChild(
        createTextElement(
            "span",
            "provenance-badge live-badge",
            listing.cached === true
                ? "Live listing (cached) — availability not confirmed"
                : "Live listing — availability not confirmed"
        )
    );
    if (isSaved) {
        badgeRow.appendChild(createTextElement("span", "saved-interest-badge", "Saved"));
    }
    card.appendChild(badgeRow);

    appendPropertyField(card, "Listing ID", listing.listing_id);
    appendPropertyField(card, "Listing Kind", listing.listing_kind);
    appendPropertyField(
        card,
        "Location",
        [listing.locality, listing.city].filter(hasValue).join(", ")
    );
    appendPropertyField(card, "Type", listing.property_type_text);
    appendPropertyField(card, "Bedrooms", formatLiveBedrooms(listing));
    appendPropertyField(card, "Price", formatLivePrice(listing));
    appendPropertyField(card, "Currency", listing.currency);
    appendPropertyField(card, "Purpose", listing.purpose);
    appendPropertyField(card, "Price note", listing.price_note);
    appendLiveAreas(card, listing);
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
            "View Original Listing"
        );

        link.href = href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        card.appendChild(link);
    }

    appendCardActions(card, listing, "live", position, options);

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

function isLiveListingInterested(source, kind, externalId) {
    return (conversionState.active_interests || []).some(
        (it) => it.source === source && it.listing_kind === kind && it.external_id === externalId && it.status === "interested"
    );
}

async function reconcileSessionState({ includeMessages = false } = {}) {
    if (!sessionId) return { ok: false };
    const gen = sessionGeneration;
    try {
        const requests = [
            fetchWithTimeout(`/api/conversations/${encodeURIComponent(sessionId)}/state`)
        ];
        if (includeMessages) {
            requests.push(fetchWithTimeout(`/api/conversations/${encodeURIComponent(sessionId)}/messages`));
        }
        const [resp, msgResp] = await Promise.all(requests);
        if (gen !== sessionGeneration || !resp.ok) return { ok: false };
        const state = await resp.json();
        if (gen !== sessionGeneration) return { ok: false };

        let latestCustomerContent = null;
        if (includeMessages && msgResp && msgResp.ok) {
            const messages = await msgResp.json();
            if (gen !== sessionGeneration) return { ok: false };
            if (Array.isArray(messages)) {
                const custMsgs = messages.filter((m) => m && m.role === "customer");
                if (custMsgs.length > 0) {
                    latestCustomerContent = String(custMsgs[custMsgs.length - 1].content || "").trim();
                }
            }
            if (chatContainer && Array.isArray(messages)) {
                resetRenderedMessages();
                messages
                    .filter((m) => m && (m.role === "customer" || m.role === "assistant"))
                    .forEach((m) => {
                        renderMessage(m.content, m.role === "customer" ? "user" : "assistant", {
                            dedupeKey: m.turn_id !== undefined && m.turn_id !== null ? `${m.turn_id}:${m.role}` : null,
                            nearbyAmenities: m.nearby_amenities,
                        });
                    });
            }
        }

        if (state.requirements) {
            renderRequirements(state.requirements);
        }
        if (state.conversion_state) {
            applyConversionState(state.conversion_state);
        }
        if (state.search_outcome && state.search_outcome.status !== "no_search") {
            applyRecommendationState(state);
        } else if (recommendationState.inventory === "live" && recommendationState.liveListings.length > 0) {
            renderProperties(
                recommendationState.matchedProperties,
                recommendationState.liveListings,
                recommendationState.matchSummaries,
                recommendationState
            );
        }
        return { ok: true, state, latestCustomerContent };
    } catch {
        return { ok: false };
    }
}

function mapCustomerActionError(detail, status) {
    if (typeof detail !== "string" || !detail.trim()) {
        return `Action failed (HTTP ${status})`;
    }
    const trimmed = detail.trim();
    const known = {
        callback_consent_required: "Please grant Callback Contact permission before submitting a callback request.",
        lead_required: "Please save your contact details first.",
        contact_storage_consent_required: "Please grant contact storage permission before saving your contact details.",
        invalid_contact_preference: "Please provide matching contact details for your selected contact preference."
    };
    if (known[trimmed]) {
        return known[trimmed];
    }
    if (/^[a-z0-9_]{3,}$/.test(trimmed) || /traceback|exception|sql|stack|</i.test(trimmed)) {
        return "Unable to complete that action right now. Please check your details and try again.";
    }
    return trimmed;
}

async function performCustomerAction(payload) {
    if (!sessionId || busy) return null;
    if (voiceState === "listening") {
        showToast("Stop recording before performing this action.", "info");
        return null;
    }

    stopCurrentAudio();
    if (voiceState === "speaking") {
        setVoiceState("idle");
    }

    if (sendMessage && activeView === "home") {
        switchView("assistant");
    }

    const requestGen = sessionGeneration;
    const clientRequestId = generateClientRequestId();
    const myBusyToken = ++activeBusyToken;
    busy = true;
    updateSendButton();

    const idemKey = payload.idempotency_key || `ui-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;

    try {
        const response = await fetch(`/api/conversations/${encodeURIComponent(sessionId)}/actions`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...payload, idempotency_key: idemKey })
        });

        if (requestGen !== sessionGeneration) return null;

        if (!response.ok) {
            const errBody = await response.json().catch(() => ({}));
            const detail = mapCustomerActionError(errBody.detail, response.status);
            if (response.status >= 500) {
                const rec = await reconcileSessionState();
                showToast(
                    rec.ok
                        ? `${detail} Reconciled with saved session state.`
                        : `${detail} Could not verify saved state; please refresh before retrying.`,
                    "error"
                );
                return null;
            }
            showToast(detail, "error");
            return null;
        }

        const data = await response.json();
        if (requestGen !== sessionGeneration) return null;

        if (data.conversion_state) {
            applyConversionState(data.conversion_state);
        }
        if (payload.action === "register_or_update_contact") {
            clearContactFormInputs();
            if (contactFormEl && typeof contactFormEl.reset === "function") {
                contactFormEl.reset();
            }
        }
        if (payload.action === "request_callback" || payload.action === "reschedule_callback") {
            clearCallbackFormInputs();
            closeCallbackForm();
        }
        if (payload.action === "cancel_callback") {
            closeCancelCallbackConfirm();
        }
        if (hasValue(data.message)) {
            renderMessage(data.message, "assistant");
            hasUserActivity = true;
        }
        if (recommendationState.inventory === "live" && recommendationState.liveListings.length > 0) {
            renderProperties(
                recommendationState.matchedProperties,
                recommendationState.liveListings,
                recommendationState.matchSummaries,
                recommendationState
            );
        }
        return data;
    } catch (error) {
        if (requestGen !== sessionGeneration) return null;
        console.error("Customer action failed:", error);
        const rec = await reconcileSessionState();
        showToast(
            rec.ok
                ? "Network issue occurred; reconciled with saved session state."
                : "Action outcome is uncertain and saved state could not be verified. Please refresh before retrying.",
            "error"
        );
        return null;
    } finally {
        if (myBusyToken === activeBusyToken) {
            busy = false;
            updateSendButton();
        }
    }
}

function applyConversionState(nextState) {
    conversionState = nextState && typeof nextState === "object"
        ? { ...emptyConversionState(), ...nextState }
        : emptyConversionState();
    renderSavedInterests(conversionState.active_interests || []);
    renderContactSummary(conversionState.lead || {});
    renderConsentControls(conversionState.consents || {});
    renderCallbackSection(conversionState);
    syncOpenCallbackFormState();
    if (recommendationState.inventory === "live" && recommendationState.liveListings.length > 0) {
        renderProperties(
            recommendationState.matchedProperties,
            recommendationState.liveListings,
            recommendationState.matchSummaries,
            recommendationState
        );
    }
    if (pendingCancelCallback) {
        const currentCb = conversionState.open_callback;
        if (!currentCb || currentCb.callback_id !== pendingCancelCallback.callbackId || pendingCancelCallback.sessionId !== sessionId) {
            closeCancelCallbackConfirm();
        }
    }
}

function findLiveListingForInterest(interest) {
    if (!interest || !Array.isArray(recommendationState.liveListings)) return null;
    const targetSrc = String(interest.source || "").trim();
    const targetKind = String(interest.listing_kind || "").trim();
    const targetId = String(interest.external_id || "").trim();
    for (let idx = 0; idx < recommendationState.liveListings.length; idx += 1) {
        const item = recommendationState.liveListings[idx];
        if (!item || typeof item !== "object") continue;
        const src = String(item.canonical_source || "").trim();
        const kind = String(item.listing_kind || "").trim();
        const extId = String(item.listing_id || "").trim();
        if (src === targetSrc && kind === targetKind && extId === targetId) {
            return { item, position: idx + 1 };
        }
    }
    return null;
}

function closePropertyDetailModal() {
    if (propertyDetailModalEl) propertyDetailModalEl.hidden = true;
}

function openSavedPropertyDetailModal(interest) {
    if (!propertyDetailModalEl || !propertyDetailModalBodyEl || !interest) return;
    const matched = findLiveListingForInterest(interest);
    const live = matched ? matched.item : null;

    propertyDetailModalBodyEl.replaceChildren();
    propertyDetailModalBodyEl.appendChild(
        createPropertyImageGallery(
            live && live.gallery_urls,
            interest.title || "Saved Property",
            (live && (live.thumbnail_url || live.image_url)) || interest.image_url
        )
    );
    propertyDetailModalBodyEl.appendChild(
        createTextElement("h4", "modal-property-title", interest.title || "Live Listing")
    );
    propertyDetailModalBodyEl.appendChild(
        createTextElement(
            "span",
            "provenance-badge live-badge",
            interest.cached === true
                ? "Live listing (cached) — availability not confirmed"
                : "Live listing — availability not confirmed"
        )
    );

    const grid = document.createElement("dl");
    grid.className = "detail-spec-grid";
    const addSpec = (label, val) => {
        if (!hasValue(val)) return;
        const dt = createTextElement("dt", "", label);
        const dd = createTextElement("dd", "", String(val));
        grid.append(dt, dd);
    };
    addSpec("Price", formatLivePrice(live || interest));
    addSpec("Location", (live && [live.locality, live.city].filter(hasValue).join(", ")) || interest.location);
    addSpec("Configuration", (live && formatLiveBedrooms(live)) || interest.configuration);
    addSpec("Property Type", live && live.property_type_text);
    addSpec("Area", live ? formatLiveArea(live) : null);
    addSpec("Furnishing", live && live.furnishing);
    addSpec("Possession", live && (hasValue(live.possession_text) ? live.possession_text : "Not stated"));
    addSpec("Listing Source", interest.source_label || interest.source);
    addSpec("Snapshot", hasValue(interest.fetched_at) ? formatDateTime(interest.fetched_at) : null);
    propertyDetailModalBodyEl.appendChild(grid);

    const href = safeListingUrl((live && live.url) || interest.url);
    const actionsRow = document.createElement("div");
    actionsRow.className = "modal-actions-row";
    if (href) {
        const link = createTextElement("a", "card-btn", "Open Original Listing");
        link.href = href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        actionsRow.appendChild(link);
    }
    const cbBtn = createTextElement("button", "card-btn card-btn-primary", "Request Callback");
    cbBtn.type = "button";
    cbBtn.disabled = busy;
    cbBtn.addEventListener("click", () => {
        closePropertyDetailModal();
        openCallbackForm({
            mode: "request",
            associationMode: "replace",
            preselected: [{ source: interest.source, listing_kind: interest.listing_kind, external_id: interest.external_id }]
        });
    });
    actionsRow.appendChild(cbBtn);
    propertyDetailModalBodyEl.appendChild(actionsRow);
    propertyDetailModalEl.hidden = false;
}

function renderSavedInterests(interests) {
    const list = Array.isArray(interests) ? interests : [];
    if (savedInterestsCountEl) {
        savedInterestsCountEl.textContent = String(list.length);
    }
    if (callbackSavedBtn) {
        callbackSavedBtn.hidden = list.length < 2;
    }
    if (!savedInterestsListEl || !savedInterestsEmptyEl) return;
    interestButtonEntries = [];
    savedInterestsListEl.replaceChildren();
    if (list.length === 0) {
        savedInterestsListEl.hidden = true;
        savedInterestsEmptyEl.hidden = false;
        return;
    }
    savedInterestsEmptyEl.hidden = true;
    savedInterestsListEl.hidden = false;

    list.forEach((it) => {
        const matched = findLiveListingForInterest(it);
        const live = matched ? matched.item : null;
        const li = document.createElement("li");
        li.className = "saved-interest-item";
        li.appendChild(createPropertyMediaPlaceholder(live && live.image_url, it.title || "Saved property"));
        li.appendChild(createTextElement("strong", "saved-interest-title", it.title || "Live Listing"));

        const metaList = document.createElement("div");
        metaList.className = "saved-interest-meta";
        metaList.appendChild(createTextElement("span", "", `Source: ${it.source_label || it.source}`));
        metaList.appendChild(createTextElement("span", "saved-interest-price", `Price: ${formatLivePrice(it)}`));
        if (hasValue(it.location)) metaList.appendChild(createTextElement("span", "", `Location: ${it.location}`));
        if (hasValue(it.configuration)) metaList.appendChild(createTextElement("span", "", `Config: ${it.configuration}`));
        const areaText = live ? formatLiveArea(live) : null;
        if (hasValue(areaText)) metaList.appendChild(createTextElement("span", "", `Area: ${areaText}`));
        if (hasValue(it.fetched_at)) metaList.appendChild(createTextElement("span", "", `Snapshot: ${formatDateTime(it.fetched_at)}`));
        if (it.cached === true) metaList.appendChild(createTextElement("span", "", "Cached snapshot"));
        metaList.appendChild(createTextElement("span", "saved-interest-note", "Availability not confirmed"));
        li.appendChild(metaList);

        const btnRow = document.createElement("div");
        btnRow.className = "conversion-form-actions";

        const detailsBtn = createTextElement("button", "card-btn", "View Details");
        detailsBtn.type = "button";
        detailsBtn.disabled = busy;
        detailsBtn.addEventListener("click", () => {
            if (matched && recommendationState.referenceable && propertyDetailModalEl === null) {
                const msg = buildDetailsMessage(matched.item, "live", matched.position);
                if (msg) sendMessage(msg);
                return;
            }
            if (propertyDetailModalEl) {
                openSavedPropertyDetailModal(it);
            } else if (matched && recommendationState.referenceable) {
                const msg = buildDetailsMessage(matched.item, "live", matched.position);
                if (msg) sendMessage(msg);
            }
        });

        const withdrawBtn = createTextElement("button", "card-btn", "Remove");
        withdrawBtn.type = "button";
        withdrawBtn.disabled = busy;
        withdrawBtn.addEventListener("click", () => {
            performCustomerAction({
                action: "withdraw_interest",
                source: it.source,
                listing_kind: it.listing_kind,
                external_id: it.external_id
            });
        });

        const cbBtn = createTextElement("button", "card-btn card-btn-primary", "Request Callback");
        cbBtn.type = "button";
        cbBtn.disabled = busy;
        cbBtn.addEventListener("click", () => {
            openCallbackForm({
                mode: "request",
                associationMode: "replace",
                preselected: [{ source: it.source, listing_kind: it.listing_kind, external_id: it.external_id }]
            });
        });

        btnRow.append(detailsBtn, withdrawBtn, cbBtn);
        interestButtonEntries.push({ btn: detailsBtn }, { btn: withdrawBtn }, { btn: cbBtn });
        li.appendChild(btnRow);
        savedInterestsListEl.appendChild(li);
    });
}

function renderContactSummary(lead) {
    if (!contactSummaryEl) return;
    if (!lead || !lead.registered) {
        contactSummaryEl.textContent = "No contact details saved yet.";
        return;
    }
    const parts = [
        lead.customer_name ? `Name: ${lead.customer_name}` : null,
        lead.phone_masked ? `Phone: ${lead.phone_masked}` : null,
        lead.email_masked ? `Email: ${lead.email_masked}` : null,
        lead.contact_preference ? `Preferred: ${lead.contact_preference}` : null
    ].filter(Boolean);
    contactSummaryEl.textContent = parts.join(" · ") || "Contact registered";
}

function renderConsentControls(consents) {
    if (!consentControlsEl) return;
    consentButtonEntries = [];
    consentControlsEl.replaceChildren();

    const items = [
        ["contact_storage", "Contact Storage", "Allow storing your name, phone, or email for this inquiry."],
        ["callback_contact", "Callback Contact", "Allow our team to contact you for a requested callback."],
        ["marketing_communications", "Marketing Updates", "Allow receiving optional property updates and offers."]
    ];
    const statusLabels = {
        not_set: "Not yet granted",
        granted: "Granted",
        refused: "Refused",
        revoked: "Revoked"
    };

    items.forEach(([type, label, desc]) => {
        const st = (consents && consents[type]) || "not_set";
        const box = document.createElement("div");
        box.className = "consent-item";

        const header = document.createElement("div");
        header.className = "consent-item-header";
        header.appendChild(createTextElement("strong", "", label));
        const pill = createTextElement("span", `consent-status-pill is-${st}`, statusLabels[st] || st);
        header.appendChild(pill);

        box.append(header, createTextElement("p", "", desc));

        const actions = document.createElement("div");
        actions.className = "conversion-form-actions";

        const grantIneligible = st === "granted";
        const grantBtn = createTextElement("button", "card-btn card-btn-primary", grantIneligible ? "Granted" : "Grant");
        grantBtn.type = "button";
        grantBtn.disabled = busy || !sessionId || voiceState === "listening" || grantIneligible;
        grantBtn.addEventListener("click", () => performCustomerAction({ action: "grant_consent", consent_type: type }));

        const revokeIneligible = st === "refused" || st === "revoked";
        const revokeBtn = createTextElement("button", "card-btn", st === "granted" ? "Withdraw" : "Refuse");
        revokeBtn.type = "button";
        revokeBtn.disabled = busy || !sessionId || voiceState === "listening" || revokeIneligible;
        revokeBtn.addEventListener("click", () => performCustomerAction({ action: "revoke_consent", consent_type: type }));

        consentButtonEntries.push(
            { btn: grantBtn, ineligible: grantIneligible },
            { btn: revokeBtn, ineligible: revokeIneligible }
        );

        actions.append(grantBtn, revokeBtn);
        box.appendChild(actions);
        consentControlsEl.appendChild(box);
    });
}

function renderCallbackSection(convState) {
    if (callbackEmptyStateEl) {
        const hasOpen = Boolean(convState && convState.open_callback);
        const hasHist = Boolean(convState && Array.isArray(convState.callback_history) && convState.callback_history.length > 0);
        const formOpen = Boolean(callbackFormEl && !callbackFormEl.hidden);
        callbackEmptyStateEl.hidden = hasOpen || hasHist || formOpen;
    }
    if (callbackStatusCardEl) {
        callbackButtonEntries = [];
        callbackStatusCardEl.replaceChildren();
        const cb = convState && convState.open_callback;
        if (!cb) {
            callbackStatusCardEl.hidden = true;
        } else {
            callbackStatusCardEl.hidden = false;
            callbackStatusCardEl.appendChild(
                createTextElement("strong", "", `Callback Request (${cb.status})`)
            );
            callbackStatusCardEl.appendChild(
                createTextElement("p", "", "Your preferred callback request has been recorded (not an externally confirmed call).")
            );
            callbackStatusCardEl.appendChild(
                createTextElement("p", "", `Preferred slot: ${cb.preferred_date} at ${cb.preferred_time} IST (${cb.timezone})`)
            );
            callbackStatusCardEl.appendChild(
                createTextElement("p", "", `Contact: ${cb.preferred_contact_masked}`)
            );
            const assoc = Array.isArray(cb.associated_interests) ? cb.associated_interests : [];
            if (assoc.length > 0) {
                callbackStatusCardEl.appendChild(
                    createTextElement("p", "", `Properties: ${assoc.map((a) => a.title || a.external_id).join(", ")}`)
                );
            } else {
                callbackStatusCardEl.appendChild(createTextElement("p", "", "Scope: General callback request"));
            }

            const btnRow = document.createElement("div");
            btnRow.className = "conversion-form-actions";

            const reschedBtn = createTextElement("button", "card-btn", "Reschedule");
            reschedBtn.type = "button";
            reschedBtn.disabled = busy;
            reschedBtn.addEventListener("click", () => {
                openCallbackForm({
                    mode: "reschedule",
                    associationMode: "preserve",
                    preselected: assoc.map((a) => ({ source: a.source, listing_kind: a.listing_kind, external_id: a.external_id })),
                    existing: cb
                });
            });

            const cancelBtn = createTextElement("button", "card-btn", "Cancel Request");
            cancelBtn.type = "button";
            cancelBtn.disabled = busy;
            cancelBtn.addEventListener("click", () => {
                openCancelCallbackConfirm(cb);
            });

            btnRow.append(reschedBtn, cancelBtn);
            callbackButtonEntries.push({ btn: reschedBtn }, { btn: cancelBtn });
            callbackStatusCardEl.appendChild(btnRow);
        }
    }

    if (callbackHistoryEl) {
        callbackHistoryEl.replaceChildren();
        const hist = (convState && Array.isArray(convState.callback_history)) ? convState.callback_history : [];
        if (hist.length === 0) {
            callbackHistoryEl.hidden = true;
        } else {
            callbackHistoryEl.hidden = false;
            const det = document.createElement("details");
            det.appendChild(createTextElement("summary", "", `Past Callback Requests (${hist.length})`));
            hist.forEach((h) => {
                const entry = document.createElement("div");
                entry.className = "callback-history-entry";
                const tz = h.timezone || "Asia/Kolkata";
                entry.appendChild(
                    createTextElement("p", "", `${h.preferred_date || "Date N/A"} ${h.preferred_time || "Time N/A"} IST (${tz}) — ${h.status || "Unknown"}`)
                );
                if (hasValue(h.preferred_contact_masked)) {
                    entry.appendChild(createTextElement("p", "", `Contact: ${h.preferred_contact_masked}`));
                }
                const assoc = Array.isArray(h.associated_interests) ? h.associated_interests : [];
                entry.appendChild(
                    createTextElement(
                        "p",
                        "",
                        assoc.length > 0
                            ? `Properties: ${assoc.map((a) => a.title || a.external_id).join(", ")}`
                            : "Scope: General callback request"
                    )
                );
                if (hasValue(h.reason)) {
                    entry.appendChild(createTextElement("p", "", `Reason: ${maskEmbeddedContact(h.reason)}`));
                }
                det.appendChild(entry);
            });
            callbackHistoryEl.appendChild(det);
        }
    }
}

function maskEmbeddedContact(text) {
    if (typeof text !== "string") return "";
    return text
        .replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "[email masked]")
        .replace(/(?:\+?\d[\d\s\-]{7,}\d)/g, "[number masked]");
}

function clearCallbackFormInputs() {
    if (callbackContactInput) callbackContactInput.value = "";
    if (callbackDateInput) callbackDateInput.value = "";
    if (callbackTimeInput) callbackTimeInput.value = "";
    if (callbackReasonInput) callbackReasonInput.value = "";
}

function closeCallbackForm() {
    if (callbackFormEl) callbackFormEl.hidden = true;
    callbackFormContext = { mode: "request", associationMode: "preserve", preselected: [] };
    if (submitCallbackBtn) {
        submitCallbackBtn.textContent = "Submit Callback Request";
        submitCallbackBtn.setAttribute("aria-label", "Submit Callback Request");
    }
}

function openCancelCallbackConfirm(cb) {
    if (!cb || !callbackCancelConfirmEl) return;
    pendingCancelCallback = { sessionId, callbackId: cb.callback_id };
    if (cancelConfirmBodyEl) {
        cancelConfirmBodyEl.textContent =
            `Your callback request for ${cb.preferred_date} at ${cb.preferred_time} IST will be cancelled. ` +
            "Your contact permissions will remain unchanged.";
    }
    callbackCancelConfirmEl.hidden = false;
    if (keepCallbackBtn && typeof keepCallbackBtn.focus === "function") {
        keepCallbackBtn.focus();
    }
}

function closeCancelCallbackConfirm() {
    pendingCancelCallback = null;
    if (callbackCancelConfirmEl) {
        callbackCancelConfirmEl.hidden = true;
    }
}

function syncOpenCallbackFormState() {
    if (!callbackFormEl || callbackFormEl.hidden) return;
    if (callbackFormContext.mode === "reschedule" && (!conversionState || !conversionState.open_callback)) {
        clearCallbackFormInputs();
        closeCallbackForm();
        return;
    }
    if (callbackFormModeEl) {
        const consentOk = conversionState.consents && conversionState.consents.callback_contact === "granted";
        const leadOk = conversionState.lead && conversionState.lead.registered;
        const warn = !leadOk
            ? "Save contact details and grant Callback Contact consent before submitting."
            : (!consentOk ? "Grant Callback Contact consent above before submitting." : "Times are in IST (Asia/Kolkata).");
        callbackFormModeEl.textContent = `${callbackFormContext.mode === "reschedule" ? "Reschedule Callback" : "New Callback Request"} — ${warn}`;
    }
    if (submitCallbackBtn) {
        const label = callbackFormContext.mode === "reschedule" ? "Confirm Reschedule" : "Submit Callback Request";
        submitCallbackBtn.textContent = label;
        submitCallbackBtn.setAttribute("aria-label", label);
    }
}

function openCallbackForm({ mode = "request", associationMode = "preserve", preselected = [], existing = null } = {}) {
    if (!callbackFormEl) return;
    callbackFormContext = { mode, associationMode, preselected };
    if (mode !== "reschedule") {
        clearCallbackFormInputs();
    }
    callbackFormEl.hidden = false;
    syncOpenCallbackFormState();
    if (callbackInterestPickerEl) {
        callbackInterestPickerEl.replaceChildren();
        const active = conversionState.active_interests || [];
        if (active.length > 0 && associationMode !== "general") {
            callbackInterestPickerEl.hidden = false;
            callbackInterestPickerEl.appendChild(createTextElement("strong", "", "Associate saved properties (optional):"));
            const preKeys = new Set(preselected.map((p) => `${p.source}:${p.listing_kind}:${p.external_id}`));
            active.forEach((it) => {
                const lbl = document.createElement("label");
                lbl.className = "compare-checkbox-label";
                const cb = document.createElement("input");
                cb.type = "checkbox";
                cb.setAttribute("data-interest-key", `${it.source}|${it.listing_kind}|${it.external_id}`);
                cb.checked = preKeys.has(`${it.source}:${it.listing_kind}:${it.external_id}`);
                lbl.append(cb, document.createTextNode(it.title || it.external_id));
                callbackInterestPickerEl.appendChild(lbl);
            });
        } else {
            callbackInterestPickerEl.hidden = true;
        }
    }
    if (existing) {
        if (callbackContactInput) callbackContactInput.value = "";
        if (callbackDateInput) callbackDateInput.value = existing.preferred_date || "";
        if (callbackTimeInput) callbackTimeInput.value = existing.preferred_time || "";
        if (callbackReasonInput) callbackReasonInput.value = existing.reason || "";
    }
    switchView("callbacks");
}

function submitContactForm(event) {
    if (event && typeof event.preventDefault === "function") event.preventDefault();
    const name = contactNameInput ? contactNameInput.value.trim() : "";
    const phone = contactPhoneInput ? contactPhoneInput.value.trim() : "";
    const email = contactEmailInput ? contactEmailInput.value.trim() : "";
    const pref = contactPrefSelect ? contactPrefSelect.value.trim() : "";
    if (!name && !phone && !email) {
        showToast("Please enter at least your name, phone number, or email address.", "error");
        return null;
    }

    const existingLead = conversionState && conversionState.lead ? conversionState.lead : null;
    const hasPhone = Boolean(phone || (existingLead && existingLead.phone_masked));
    const hasEmail = Boolean(email || (existingLead && existingLead.email_masked));
    const prefLower = pref.toLowerCase();
    if ((prefLower === "phone" || prefLower === "phone_call" || prefLower === "whatsapp" || prefLower === "sms") && !hasPhone) {
        showToast("Please provide a valid phone number for your selected contact method.", "error");
        return null;
    }
    if (prefLower === "email" && !hasEmail) {
        showToast("Please provide a valid email address for your selected contact method.", "error");
        return null;
    }

    const storageGranted = Boolean(
        conversionState && conversionState.consents && conversionState.consents.contact_storage === "granted"
    );
    const storageChecked = Boolean(contactStorageConsentInput && contactStorageConsentInput.checked);
    if (!storageGranted && !storageChecked) {
        showToast("Please grant contact storage permission before saving your contact details.", "error");
        return null;
    }

    return performCustomerAction({
        action: "register_or_update_contact",
        customer_name: name || null,
        phone: phone || null,
        email: email || null,
        contact_preference: pref || null,
        contact_storage_consent: storageChecked ? true : null
    });
}

function submitCallbackForm(event) {
    if (event && typeof event.preventDefault === "function") event.preventDefault();
    const consentOk = Boolean(
        conversionState && conversionState.consents && conversionState.consents.callback_contact === "granted"
    );
    if (!consentOk) {
        showToast("Please grant Callback Contact permission before submitting a callback request.", "error");
        return null;
    }
    const preferredContact = callbackContactInput ? callbackContactInput.value.trim() : "";
    const preferredDate = callbackDateInput ? callbackDateInput.value.trim() : "";
    const preferredTime = callbackTimeInput ? callbackTimeInput.value.trim() : "";
    const reason = callbackReasonInput ? callbackReasonInput.value.trim() : "";
    if (!preferredContact || !preferredDate || !preferredTime || !reason) {
        showToast("Please fill in contact method, future IST date, time, and reason.", "error");
        return null;
    }
    if (preferredContact.includes("*")) {
        showToast("Please enter 'phone', 'email', or your full saved contact rather than a masked value.", "error");
        return null;
    }

    let selectedIdentities = [];
    if (callbackInterestPickerEl && !callbackInterestPickerEl.hidden && typeof callbackInterestPickerEl.querySelectorAll === "function") {
        callbackInterestPickerEl.querySelectorAll("input[type='checkbox']").forEach((cb) => {
            if (cb.checked) {
                const raw = cb.getAttribute("data-interest-key") || "";
                const [source, listing_kind, external_id] = raw.split("|");
                if (source && listing_kind && external_id) {
                    selectedIdentities.push({ source, listing_kind, external_id });
                }
            }
        });
    }

    let assocMode = callbackFormContext.associationMode || "preserve";
    if (selectedIdentities.length > 0) {
        assocMode = "replace";
    } else if ((conversionState.active_interests || []).length > 0 && assocMode === "preserve" && callbackFormContext.mode === "request") {
        assocMode = "general";
    }

    return performCustomerAction({
        action: callbackFormContext.mode === "reschedule" ? "reschedule_callback" : "request_callback",
        preferred_contact: preferredContact,
        preferred_date: preferredDate,
        preferred_time: preferredTime,
        reason,
        timezone: "Asia/Kolkata",
        association_mode: assocMode,
        interest_identities: selectedIdentities.length > 0 ? selectedIdentities : null
    });
}

function createCallbackCard(_data) {
    // Phase 7B: Do not infer external callback scheduling from intent/next_action
    // or nonexistent _tool_results. Structured callback state belongs to Phase 7D.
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

function updateCompareUI() {
    const count = selectedCompareKeys.size;
    if (compareBar) {
        const hasCards = Boolean(propertiesList && propertiesList.childElementCount > 0);
        compareBar.hidden = !hasCards || !recommendationState.referenceable;
    }
    if (compareStatusEl) {
        compareStatusEl.textContent = count === 0
            ? "Select 2–5 properties to compare"
            : `${count} of ${MAX_COMPARE_ITEMS} selected for comparison`;
    }
    if (navCompareCount) {
        navCompareCount.textContent = String(count);
        navCompareCount.hidden = count === 0;
    }
    renderCompareView();
    updateSendButton();
}

function toggleCompareSelection(identity, checked, card = null, checkbox = null) {
    if (!identity || !recommendationState.referenceable) {
        if (checkbox) checkbox.checked = false;
        return false;
    }
    if (checked) {
        if (!selectedCompareKeys.has(identity) && selectedCompareKeys.size >= MAX_COMPARE_ITEMS) {
            if (checkbox) checkbox.checked = false;
            showToast(`You can compare up to ${MAX_COMPARE_ITEMS} properties at a time.`, "info");
            return false;
        }
        selectedCompareKeys.add(identity);
        if (card) card.classList.add("is-selected");
    } else {
        selectedCompareKeys.delete(identity);
        if (card) card.classList.remove("is-selected");
    }
    updateCompareUI();
    return true;
}

function clearCompareSelection() {
    selectedCompareKeys.clear();
    if (propertiesList && propertiesList.childNodes) {
        propertiesList.childNodes.forEach((card) => {
            if (card && card.classList) card.classList.remove("is-selected");
        });
    }
    if (typeof document.querySelectorAll === "function") {
        document.querySelectorAll(".compare-checkbox-label input").forEach((cb) => {
            cb.checked = false;
        });
    }
    updateCompareUI();
}

function getSelectedCompareEntries() {
    const inv = recommendationState.inventory;
    const list = inv === "live" ? recommendationState.liveListings : recommendationState.matchedProperties;
    const entries = [];
    (Array.isArray(list) ? list : []).forEach((item, idx) => {
        const id = getCanonicalPropertyIdentity(item, inv);
        if (id && selectedCompareKeys.has(id)) {
            entries.push({ item, position: idx + 1, identity: id });
        }
    });
    return entries;
}

function extractComparisonField(entry, inventory) {
    const item = entry && entry.item ? entry.item : entry;
    const isLive = inventory === "live";
    const priceNum = Number(item && item.price);
    const areaNum = Number(
        (item && (item.carpet_area || item.builtup_area || item.super_builtup_area || item.covered_area || item.area_sqft)) || 0
    );
    const pricePerSqft = (Number.isFinite(priceNum) && priceNum > 0 && Number.isFinite(areaNum) && areaNum > 0)
        ? `₹${Math.round(priceNum / areaNum).toLocaleString("en-IN")} / sq ft`
        : "Not stated";

    if (isLive) {
        return {
            title: item.title || "Live Listing",
            price: formatLivePrice(item),
            pricePerSqft,
            location: [item.locality, item.city].filter(hasValue).join(", ") || item.location || "Not stated",
            propertyType: item.property_type_text || "Not stated",
            configuration: formatLiveBedrooms(item) || item.configuration || "Not stated",
            area: formatLiveArea(item) || "Not stated",
            furnishing: item.furnishing || "Not stated",
            availability: hasValue(item.possession_text) ? item.possession_text : (item.construction_status || "Not stated"),
            amenities: Array.isArray(item.amenities) && item.amenities.length > 0 ? item.amenities.join(", ") : "Not stated",
            source: item.source_label || item.source || "Not stated"
        };
    }

    return {
        title: item.project_name || "Property Listing",
        price: hasValue(item.price_display) ? item.price_display : (hasValue(item.price) ? String(item.price) : "Not stated"),
        pricePerSqft,
        location: item.location || "Not stated",
        propertyType: item.property_type || "Not stated",
        configuration: item.configuration || "Not stated",
        area: hasValue(item.area_sqft) ? `${item.area_sqft} sq ft` : "Not stated",
        furnishing: item.furnishing || "Not stated",
        availability: item.possession_status || item.availability || "Not stated",
        amenities: Array.isArray(item.amenities) && item.amenities.length > 0 ? item.amenities.join(", ") : "Not stated",
        source: item.source_name || (item.is_synthetic ? "Demo Inventory" : "Dataset Record")
    };
}

function closeComparisonModal() {
    if (comparisonModalEl) comparisonModalEl.hidden = true;
}

function buildComparisonTableElement(list, inventory, { allowRemove = false } = {}) {
    const specs = list.map((e) => ({ ...extractComparisonField(e, inventory), identity: e.identity }));
    const rows = [
        ["Price", (s) => s.price],
        ["Price / sq ft", (s) => s.pricePerSqft],
        ["Location", (s) => s.location],
        ["Property Type", (s) => s.propertyType],
        ["Configuration", (s) => s.configuration],
        ["Area", (s) => s.area],
        ["Furnishing", (s) => s.furnishing],
        ["Availability", (s) => s.availability],
        ["Amenities", (s) => s.amenities],
        ["Listing Source", (s) => s.source]
    ];

    const wrap = document.createElement("div");
    wrap.className = "comparison-table-wrap";
    const table = document.createElement("table");
    table.className = "comparison-table";

    const thead = document.createElement("thead");
    const headTr = document.createElement("tr");
    headTr.appendChild(createTextElement("th", "", "Attribute"));
    specs.forEach((s) => {
        const th = document.createElement("th");
        th.appendChild(createTextElement("div", "compare-col-title", s.title));
        if (allowRemove && s.identity) {
            const rm = createTextElement("button", "card-btn compare-remove-btn", "Remove");
            rm.type = "button";
            rm.addEventListener("click", () => {
                toggleCompareSelection(s.identity, false);
                if (typeof document.querySelectorAll === "function") {
                    document.querySelectorAll(".compare-checkbox-label input").forEach((cb) => {
                        if (cb && cb.checked && selectedCompareKeys && !selectedCompareKeys.has(s.identity)) {
                            // Keep checkbox state synced via re-render if needed
                        }
                    });
                }
                if (recommendationState.matchedProperties.length > 0 || recommendationState.liveListings.length > 0) {
                    renderProperties(
                        recommendationState.matchedProperties,
                        recommendationState.liveListings,
                        recommendationState.matchSummaries,
                        recommendationState
                    );
                }
            });
            th.appendChild(rm);
        }
        headTr.appendChild(th);
    });
    thead.appendChild(headTr);

    const tbody = document.createElement("tbody");
    rows.forEach(([label, getter]) => {
        const tr = document.createElement("tr");
        tr.appendChild(createTextElement("th", "", label));
        specs.forEach((s) => tr.appendChild(createTextElement("td", "", getter(s))));
        tbody.appendChild(tr);
    });

    table.append(thead, tbody);
    wrap.appendChild(table);
    return wrap;
}

function renderCompareView() {
    if (!compareViewEmpty || !compareViewTableWrap) return;
    const entries = getSelectedCompareEntries();
    compareViewTableWrap.replaceChildren();
    if (entries.length < MIN_COMPARE_ITEMS) {
        compareViewEmpty.hidden = false;
        compareViewTableWrap.hidden = true;
        if (compareAskAiBtn) compareAskAiBtn.hidden = true;
        return;
    }
    compareViewEmpty.hidden = true;
    compareViewTableWrap.hidden = false;
    if (compareAskAiBtn) compareAskAiBtn.hidden = false;
    compareViewTableWrap.appendChild(
        buildComparisonTableElement(entries, recommendationState.inventory, { allowRemove: true })
    );
}

function openComparisonModal(entries, inventory) {
    if (!comparisonModalEl || !comparisonModalBodyEl) return;
    const list = Array.isArray(entries) ? entries : [];
    if (list.length < MIN_COMPARE_ITEMS) {
        showToast(`Select at least ${MIN_COMPARE_ITEMS} properties to compare.`, "info");
        return;
    }
    comparisonModalBodyEl.replaceChildren();
    comparisonModalBodyEl.appendChild(buildComparisonTableElement(list, inventory));
    comparisonModalEl.hidden = false;
}

async function executeComparison() {
    if (busy || !recommendationState.referenceable) return null;
    const entries = getSelectedCompareEntries();
    if (entries.length < MIN_COMPARE_ITEMS) {
        showToast(`Select at least ${MIN_COMPARE_ITEMS} properties to compare.`, "info");
        return null;
    }
    const msg = buildComparisonMessage(entries, recommendationState.inventory);
    if (!msg) return null;
    const res = await sendMessage(msg);
    if (res) switchMobilePanel("chat");
    return res;
}

async function requestMoreOptions() {
    if (busy || recommendationState.moreAvailable === false) return null;
    const res = await sendMessage("Show me more options.");
    return res;
}

function renderProviderCoverage(coverage, inventory) {
    if (!providerCoverageEl) return;
    providerCoverageEl.replaceChildren();
    if (inventory !== "live" || !coverage || typeof coverage !== "object") {
        providerCoverageEl.hidden = true;
        return;
    }

    const eligible = Array.isArray(coverage.eligible) ? coverage.eligible : [];
    const searched = Array.isArray(coverage.searched) ? coverage.searched : [];
    const cacheServed = Array.isArray(coverage.cache_served) ? coverage.cache_served : [];
    const skippedBudget = Array.isArray(coverage.skipped_budget) ? coverage.skipped_budget : [];
    const failed = Array.isArray(coverage.failed) ? coverage.failed : [];
    const noResults = Array.isArray(coverage.no_results) ? coverage.no_results : [];

    const parts = [];
    if (coverage.served_from_cache && searched.length === 0) {
        parts.push("Showing cached results; no additional search credits used.");
    } else if (eligible.length > 0) {
        parts.push(`${searched.length} of ${eligible.length} eligible providers searched.`);
    }
    if (skippedBudget.length > 0) {
        parts.push(`${skippedBudget.length} skipped due to conversation credit limit.`);
    }
    if (noResults.length > 0) {
        parts.push(`${noResults.length} returned no matching results.`);
    }
    if (failed.length > 0) {
        parts.push(`${failed.length} could not complete the search.`);
    }
    if (typeof coverage.credits_remaining === "number" && typeof coverage.credits_limit_per_conversation === "number") {
        parts.push(`Search credits remaining: ${coverage.credits_remaining}/${coverage.credits_limit_per_conversation}.`);
    }

    if (parts.length === 0) {
        providerCoverageEl.hidden = true;
        return;
    }

    providerCoverageEl.appendChild(createTextElement("p", "coverage-summary", parts.join(" ")));

    const details = document.createElement("details");
    const summary = createTextElement("summary", "", "Provider details");
    const list = document.createElement("ul");
    list.className = "coverage-details-list";

    const addGroup = (label, arr) => {
        if (arr.length > 0) {
            list.appendChild(createTextElement("li", "", `${label}: ${arr.join(", ")}`));
        }
    };
    addGroup("Returned results", Array.isArray(coverage.returned_results) ? coverage.returned_results : []);
    addGroup("Cached", cacheServed);
    addGroup("No results", noResults);
    addGroup("Skipped (credit limit)", skippedBudget);
    addGroup("Skipped (exhausted)", Array.isArray(coverage.skipped_exhausted) ? coverage.skipped_exhausted : []);
    addGroup("Failed", failed);

    if (list.childElementCount > 0) {
        details.append(summary, list);
        providerCoverageEl.appendChild(details);
    }

    providerCoverageEl.hidden = false;
}

function clearProperties() {
    cardActionEntries = [];
    if (propertiesList) {
        propertiesList.replaceChildren();
    }

    if (propertiesStatusEl) {
        propertiesStatusEl.textContent = "";
        propertiesStatusEl.hidden = true;
        propertiesStatusEl.classList.remove("status-info");
    }

    if (propertiesBadgeEl) {
        propertiesBadgeEl.textContent = "";
        propertiesBadgeEl.hidden = true;
    }

    if (propertiesBatchHeader) {
        propertiesBatchHeader.replaceChildren();
        propertiesBatchHeader.hidden = true;
    }

    if (providerCoverageEl) {
        providerCoverageEl.replaceChildren();
        providerCoverageEl.hidden = true;
    }

    if (compareBar) {
        compareBar.hidden = true;
    }

    if (paginationControls) {
        paginationControls.hidden = true;
    }

    if (propertiesEmpty) {
        if (propertiesEmptyTitleEl && propertiesEmptyDescEl) {
            propertiesEmptyTitleEl.textContent = "Discover your next home";
            propertiesEmptyDescEl.textContent = "Tell us where you'd like to live, your budget and the kind of home you're looking for.";
            if (propertiesStartSearchBtn) propertiesStartSearchBtn.textContent = "Start Property Search";
        } else {
            propertiesEmpty.textContent = "Property matches will appear here once you search.";
        }
        propertiesEmpty.hidden = false;
    }

    if (tabPropertiesCount) {
        tabPropertiesCount.textContent = "0";
        tabPropertiesCount.hidden = true;
    }
}

function applyRecommendationState(data) {
    if (!data || typeof data !== "object") return;
    if (data.next_action && data.next_action.action === "show_map") {
        // Map navigation turns must preserve the existing search-result snapshot.
        return;
    }

    const outcome = data.search_outcome && typeof data.search_outcome === "object"
        ? data.search_outcome
        : null;
    const hasIncomingLive = Array.isArray(data.live_listings) && data.live_listings.length > 0;
    const hasIncomingDemo = Array.isArray(data.matched_properties) && data.matched_properties.length > 0;

    let status = outcome ? outcome.status : null;
    if (!status) {
        status = (hasIncomingLive || hasIncomingDemo) ? "ok" : "no_search";
    }

    if (status === "no_search") {
        // Preserve existing recommendation batch and valid comparison selections.
        return;
    }

    // Any search outcome (ok, empty, or failed) resets temporary comparison selections.
    selectedCompareKeys.clear();

    if (status === "ok") {
        const nextInv = (outcome && outcome.inventory) || (hasIncomingLive ? "live" : "demo");
        recommendationState = {
            matchedProperties: Array.isArray(data.matched_properties) ? data.matched_properties : [],
            liveListings: Array.isArray(data.live_listings) ? data.live_listings : [],
            matchSummaries: data.match_summaries || {},
            inventory: nextInv,
            batchNumber: (recommendationState.batchNumber || 0) + 1,
            isPrevious: Boolean(outcome && outcome.is_previous),
            referenceable: outcome && typeof outcome.referenceable === "boolean" ? outcome.referenceable : true,
            moreAvailable: outcome && typeof outcome.more_available === "boolean" ? outcome.more_available : null,
            fromCache: Boolean(outcome && outcome.from_cache),
            exploratory: Boolean(outcome && outcome.exploratory),
            providerCoverage: data.provider_coverage || null,
            emptyMessage: null
        };
    } else if (status === "empty") {
        recommendationState = {
            matchedProperties: [],
            liveListings: [],
            matchSummaries: {},
            inventory: outcome ? outcome.inventory : null,
            batchNumber: recommendationState.batchNumber || 0,
            isPrevious: false,
            referenceable: false,
            moreAvailable: outcome && typeof outcome.more_available === "boolean" ? outcome.more_available : false,
            fromCache: Boolean(outcome && outcome.from_cache),
            exploratory: Boolean(outcome && outcome.exploratory),
            providerCoverage: data.provider_coverage || null,
            emptyMessage: (outcome && outcome.message) || "No properties matched your latest search."
        };
    } else if (status === "failed") {
        const fallbackLive = hasIncomingLive ? data.live_listings : recommendationState.liveListings;
        const fallbackDemo = hasIncomingDemo ? data.matched_properties : recommendationState.matchedProperties;
        const fallbackSummaries = hasIncomingDemo ? (data.match_summaries || {}) : recommendationState.matchSummaries;
        const hasFallback = fallbackLive.length > 0 || fallbackDemo.length > 0;
        const nextInv = (outcome && outcome.inventory) || recommendationState.inventory || (fallbackLive.length > 0 ? "live" : "demo");
        recommendationState = {
            matchedProperties: fallbackDemo,
            liveListings: fallbackLive,
            matchSummaries: fallbackSummaries,
            inventory: nextInv,
            batchNumber: recommendationState.batchNumber || (hasFallback ? 1 : 0),
            isPrevious: hasFallback,
            referenceable: hasFallback && (outcome && typeof outcome.referenceable === "boolean" ? outcome.referenceable : true),
            moreAvailable: outcome && typeof outcome.more_available === "boolean" ? outcome.more_available : recommendationState.moreAvailable,
            fromCache: Boolean(outcome && outcome.from_cache),
            exploratory: Boolean(outcome && outcome.exploratory),
            providerCoverage: data.provider_coverage || recommendationState.providerCoverage,
            emptyMessage: (outcome && outcome.message) || "The latest search could not be completed."
        };
    }

    renderProperties(
        recommendationState.matchedProperties,
        recommendationState.liveListings,
        recommendationState.matchSummaries,
        recommendationState
    );
}

function renderProperties(properties, liveListings, matchSummaries, meta = {}) {
    clearProperties();
    if (typeof renderMapMarkers === "function") {
        renderMapMarkers([...(Array.isArray(properties) ? properties : []), ...(Array.isArray(liveListings) ? liveListings : [])]);
    }

    if (!propertiesList) {
        return;
    }

    const liveArr = Array.isArray(liveListings) ? liveListings : [];
    const demoArr = Array.isArray(properties) ? properties : [];
    const isLive = meta.inventory === "live" || liveArr.length > 0;
    const cardOpts = {
        showActions: true,
        referenceable: meta.referenceable !== false
    };

    liveArr.forEach((listing, idx) => {
        if (listing && typeof listing === "object" && !Array.isArray(listing)) {
            propertiesList.appendChild(createLiveListingCard(listing, idx + 1, cardOpts));
        }
    });

    demoArr.forEach((property, idx) => {
        if (
            !property ||
            typeof property !== "object" ||
            Array.isArray(property)
        ) {
            return;
        }

        const card = createPropertyCard(
            property,
            matchSummaries ? matchSummaries[String(property.property_id)] : null,
            idx + 1,
            cardOpts
        );

        propertiesList.appendChild(card);
    });

    const count = propertiesList.childElementCount;

    if (tabPropertiesCount) {
        tabPropertiesCount.textContent = String(count);
        tabPropertiesCount.hidden = count === 0;
    }
    if (navPropertiesCount) {
        navPropertiesCount.textContent = String(count);
        navPropertiesCount.hidden = count === 0;
    }
    if (assistantViewPropertiesBtn) {
        assistantViewPropertiesBtn.hidden = count === 0;
    }
    if (assistantResultsStrip) {
        assistantResultsStrip.replaceChildren();
        if (count > 0) {
            const summary = createTextElement(
                "span",
                "assistant-strip-text",
                `${count} matching ${count === 1 ? "property" : "properties"} ready.`
            );
            const openBtn = createTextElement("button", "card-btn card-btn-primary", "Open Properties");
            openBtn.type = "button";
            openBtn.addEventListener("click", () => switchView("properties"));
            assistantResultsStrip.append(summary, openBtn);
            assistantResultsStrip.hidden = false;
        } else {
            assistantResultsStrip.hidden = true;
        }
    }

    if (propertiesBadgeEl && count > 0) {
        propertiesBadgeEl.textContent = isLive ? "Live Listings" : "Demo / Historical";
        propertiesBadgeEl.hidden = false;
    }

    if (propertiesBatchHeader && count > 0) {
        const headerParts = [
            isLive ? "Live Batch" : "Demo Batch",
            meta.batchNumber ? `#${meta.batchNumber}` : null,
            `${count} ${count === 1 ? "property" : "properties"}`,
            meta.fromCache ? "Cached" : null,
            meta.exploratory ? "Exploratory" : null,
            meta.isPrevious ? "Previous Results" : null
        ].filter(Boolean);
        propertiesBatchHeader.textContent = headerParts.join(" · ");
        propertiesBatchHeader.hidden = false;
    }

    renderProviderCoverage(meta.providerCoverage, isLive ? "live" : "demo");

    if (propertiesStatusEl && meta.isPrevious && count > 0) {
        propertiesStatusEl.textContent = meta.emptyMessage
            ? `Showing previous results — ${meta.emptyMessage}`
            : "Showing previous search results.";
        propertiesStatusEl.hidden = false;
    }

    if (paginationControls && count > 0) {
        paginationControls.hidden = false;
        if (paginationStatusEl) {
            if (meta.moreAvailable === false) {
                paginationStatusEl.textContent = "No more options available for this search.";
            } else if (meta.moreAvailable === true) {
                paginationStatusEl.textContent = "More options available.";
            } else {
                paginationStatusEl.textContent = "";
            }
        }
    }

    if (propertiesEmpty) {
        if (count > 0) {
            propertiesEmpty.hidden = true;
        } else {
            if (propertiesEmptyTitleEl && propertiesEmptyDescEl) {
                if (meta.emptyMessage) {
                    propertiesEmptyTitleEl.textContent = "No matching properties found";
                    propertiesEmptyDescEl.textContent = meta.emptyMessage;
                    if (propertiesStartSearchBtn) propertiesStartSearchBtn.textContent = "Refine Search";
                } else {
                    propertiesEmptyTitleEl.textContent = "Discover your next home";
                    propertiesEmptyDescEl.textContent = "Tell us where you'd like to live, your budget and the kind of home you're looking for.";
                    if (propertiesStartSearchBtn) propertiesStartSearchBtn.textContent = "Start Property Search";
                }
            } else {
                propertiesEmpty.textContent = meta.emptyMessage || "Property matches will appear here once you search.";
            }
            propertiesEmpty.hidden = false;
        }
    }

    updateCompareUI();
}

// ==================================================
// 12. AGENT API REQUEST
// ==================================================

function generateClientRequestId() {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
        return crypto.randomUUID();
    }
    return `turn-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

async function requestAgentResponse(message, clientRequestId = null) {
    const payload = {
        session_id: sessionId,
        message: message
    };
    if (clientRequestId) {
        payload.client_request_id = clientRequestId;
    }
    return fetchWithTimeout("/api/agent/turn", {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify(payload)
    }, AGENT_TIMEOUT_MS);
}

// ==================================================
// 13. MESSAGE SENDING
// ==================================================

async function sendMessage(message, { fromVoice = false } = {}) {
    const cleanMessage = message.trim();

    if (!cleanMessage || busy) return null;
    if (!fromVoice && voiceState === "listening") {
        showToast("Stop recording before sending a text message.", "info");
        return null;
    }

    if (!fromVoice) {
        stopCurrentAudio();
        if (voiceState === "speaking") {
            setVoiceState("idle");
        }
    }

    if (sendMessage && activeView === "home") {
        switchView("assistant");
    }

    const requestGen = sessionGeneration;
    const clientRequestId = generateClientRequestId();
    const myBusyToken = ++activeBusyToken;
    busy = true;

    updateSendButton();

    if (msgInput) {
        if (!fromVoice) {
            msgInput.value = "";
            autoResizeInput();
        }
        msgInput.disabled = true;
    }
    updateSendButton();
    if (chatContainer) {
        chatContainer.setAttribute("aria-busy", "true");
    }

    // Display the user message once.
    renderMessage(cleanMessage, "user");
    hasUserActivity = true;

    // Show typing indicator while waiting.
    showTypingIndicator();

    try {
        if (initPromise) {
            await initPromise;
        }
        if (requestGen !== sessionGeneration) return null;

        if (!sessionId) {
            await createConversation();
        }

        if (requestGen !== sessionGeneration) return null;

        // Initial request.
        let response = await requestAgentResponse(cleanMessage, clientRequestId);

        if (requestGen !== sessionGeneration) return null;

        // Recover only from a definitive 404 (session not found before execution).
        if (response.status === 404) {
            console.warn(
                "Session expired. Creating a new conversation."
            );

            safeSessionRemove(SESSION_STORAGE_KEY);

            sessionId = null;
            resetConversationUI();
            showToast("Previous conversation expired; started a fresh conversation.", "info");

            await createConversation();

            if (requestGen !== sessionGeneration) return null;

            // Retry the original message exactly once.
            response = await requestAgentResponse(cleanMessage, clientRequestId);
        }

        if (requestGen !== sessionGeneration) return null;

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

        if (requestGen !== sessionGeneration) return null;

        if (!data || typeof data.reply !== "string") {
            throw new Error(
                "Invalid response received from the agent."
            );
        }

        // Remove typing indicator before showing the reply.
        hideTypingIndicator();

        // Assistant reply.
        const nearbyPayload = (data.search_outcome && data.search_outcome.nearby_amenities)
            || data.nearby_amenities
            || null;
        renderMessage(data.reply, "assistant", {
            nearbyAmenities: nearbyPayload,
        });

        // Callback status card (if applicable).
        renderCallbackStatus(data);
        if (data && data.next_action && data.next_action.action === "show_map") {
            const mapItems = [
                ...(Array.isArray(data.matched_properties) ? data.matched_properties : []),
                ...(Array.isArray(data.live_listings) ? data.live_listings : []),
            ];
            const existingBatch = [
                ...(Array.isArray(recommendationState.matchedProperties) ? recommendationState.matchedProperties : []),
                ...(Array.isArray(recommendationState.liveListings) ? recommendationState.liveListings : []),
            ];
            let selectedTarget = null;
            if (mapItems.length === 1) {
                selectedTarget = mapItems[0];
                selectedMapPropertyKey = getMapItemKey(selectedTarget);
            } else {
                selectedMapPropertyKey = null;
            }
            if (mapItems.length === 1 && existingBatch.length > 1) {
                const tLid = selectedTarget && selectedTarget.listing_id ? String(selectedTarget.listing_id) : null;
                const tPid = selectedTarget && selectedTarget.property_id != null ? String(selectedTarget.property_id) : null;
                const mergeTarget = (it) => {
                    const sameLid = tLid && it && it.listing_id && String(it.listing_id) === tLid;
                    const samePid = tPid && it && it.property_id != null && String(it.property_id) === tPid;
                    return (sameLid || samePid) ? { ...it, ...selectedTarget } : it;
                };
                lastMappedItems = existingBatch.map(mergeTarget);
                if (Array.isArray(recommendationState.liveListings) && recommendationState.liveListings.length > 0) {
                    recommendationState.liveListings = recommendationState.liveListings.map(mergeTarget);
                }
                if (Array.isArray(recommendationState.matchedProperties) && recommendationState.matchedProperties.length > 0) {
                    recommendationState.matchedProperties = recommendationState.matchedProperties.map(mergeTarget);
                }
            } else if (mapItems.length > 0) {
                lastMappedItems = mapItems;
                if (Array.isArray(recommendationState.liveListings) && recommendationState.liveListings.length > 0) {
                    recommendationState.liveListings = recommendationState.liveListings.map((it) => {
                        const hit = mapItems.find((m) => m && it && m.listing_id && it.listing_id && String(m.listing_id) === String(it.listing_id));
                        return hit ? { ...it, ...hit } : it;
                    });
                }
                if (Array.isArray(recommendationState.matchedProperties) && recommendationState.matchedProperties.length > 0) {
                    recommendationState.matchedProperties = recommendationState.matchedProperties.map((it) => {
                        const hit = mapItems.find((m) => m && it && m.property_id != null && it.property_id != null && String(m.property_id) === String(it.property_id));
                        return hit ? { ...it, ...hit } : it;
                    });
                }
            }
            switchView("maps");
            if (lastMappedItems.length > 0) {
                renderMapMarkers(lastMappedItems);
            }
        }

        // Structured customer requirements.
        renderRequirements(data.requirements);

        // Structured conversion state (interests, lead, consents, callbacks).
        if (data.conversion_state) {
            applyConversionState(data.conversion_state);
        }

        // Matched property cards (preserving previous batch on non-search turns).
        applyRecommendationState(data);

        setStatus("Connected", true);

        return data;

    } catch (error) {
        if (requestGen !== sessionGeneration) return null;

        console.error("Message sending failed:", error);

        hideTypingIndicator();

        const rec = sessionId ? await reconcileSessionState({ includeMessages: true }) : { ok: false };
        if (requestGen !== sessionGeneration) return null;

        const alreadyCommitted = Boolean(rec.ok && rec.latestCustomerContent === cleanMessage);
        // Preserve the original message for retry only if it was not already committed and no newer draft exists.
        if (msgInput && !fromVoice && !alreadyCommitted && !msgInput.value.trim()) {
            msgInput.value = cleanMessage;
            autoResizeInput();
        }

        const errMsg = rec.ok
            ? "The response was interrupted, so I refreshed your saved conversation state. Check above before resending."
            : "I couldn't verify whether your message was processed. Please check your connection or retry.";

        showError(errMsg);

        showToast(
            (error && error.name === "AbortError" ? "Request timed out." : error.message) || "Something went wrong.",
            "error"
        );

        setStatus(rec.ok ? "Connected" : "Request failed", rec.ok);

        return null;

    } finally {
        if (myBusyToken === activeBusyToken) {
            busy = false;

            if (chatContainer) {
                chatContainer.setAttribute("aria-busy", "false");
            }

            if (msgInput) {
                msgInput.disabled = false;
            }

            updateSendButton();

            if (msgInput && !fromVoice && typeof msgInput.focus === "function") {
                msgInput.focus();
            }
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

const VOICE_TRANSITIONS = {
    idle: new Set(["idle", "requesting_microphone", "synthesizing", "speaking", "error"]),
    requesting_microphone: new Set(["listening", "idle", "interrupted", "error"]),
    listening: new Set(["listening", "transcribing", "idle", "interrupted", "error"]),
    transcribing: new Set(["processing", "idle", "interrupted", "error"]),
    processing: new Set(["synthesizing", "idle", "interrupted", "error"]),
    synthesizing: new Set(["speaking", "idle", "interrupted", "error"]),
    speaking: new Set(["speaking", "idle", "requesting_microphone", "interrupted", "error"]),
    interrupted: new Set(["idle", "requesting_microphone"]),
    error: new Set(["idle", "requesting_microphone"])
};

function transitionVoiceState(nextState, detail = "") {
    const allowed = VOICE_TRANSITIONS[voiceState];
    if (!allowed || !allowed.has(nextState)) {
        return false;
    }
    setVoiceState(nextState, detail);
    return true;
}

function setVoiceState(state, detail = "") {
    voiceState = state;

    const visualClass = {
        idle: null,
        requesting_microphone: "thinking",
        listening: "listening",
        transcribing: "thinking",
        processing: "thinking",
        synthesizing: "thinking",
        speaking: "speaking",
        interrupted: null,
        error: "error"
    }[state];

    if (micBtn) {
        micBtn.classList.remove("listening", "thinking", "speaking", "error");
        if (visualClass) {
            micBtn.classList.add(visualClass);
        }

        micBtn.setAttribute("aria-pressed", state === "listening" ? "true" : "false");
        micBtn.setAttribute(
            "aria-label",
            {
                idle: "Start voice input",
                requesting_microphone: "Cancel microphone request",
                listening: "Stop recording and send",
                transcribing: "Transcribing voice input",
                processing: "Processing voice message",
                synthesizing: "Preparing voice reply",
                speaking: "Stop speaking",
                interrupted: "Voice interaction interrupted",
                error: "Voice error — tap to try again"
            }[state] || "Voice input"
        );
        micBtn.title = {
            idle: "Tap to speak",
            requesting_microphone: "Requesting microphone… tap to cancel",
            listening: "Tap to stop and send",
            transcribing: "Transcribing…",
            processing: "Processing…",
            synthesizing: "Preparing voice…",
            speaking: "Tap to stop speaking",
            interrupted: "Interrupted",
            error: "Tap to try again"
        }[state] || "Tap to speak";
    }

    if (voiceStatusEl) {
        voiceStatusEl.classList.remove("active", "listening", "thinking", "speaking", "error");

        const labels = {
            requesting_microphone: "Requesting microphone permission…",
            listening: "Listening…",
            transcribing: "Transcribing…",
            processing: "Processing…",
            synthesizing: "Preparing voice response…",
            speaking: "Speaking…",
            interrupted: "Stopped.",
            error: "Voice issue — you can keep typing."
        };

        if (labels[state] || detail) {
            const msg = detail || labels[state] || "Ready to speak";
            if (voiceStatusTextEl) {
                voiceStatusTextEl.textContent = msg;
            } else {
                voiceStatusEl.textContent = msg;
            }
            if (visualClass) {
                voiceStatusEl.classList.add("active", visualClass);
            }
            voiceStatusEl.hidden = false;
        } else {
            if (voiceStatusTextEl) {
                voiceStatusTextEl.textContent = "";
            } else {
                voiceStatusEl.textContent = "";
            }
            voiceStatusEl.hidden = true;
        }
    }

    if (voiceCancelBtn) {
        const cancellable = state === "requesting_microphone" || state === "listening" || state === "transcribing" || state === "synthesizing";
        voiceCancelBtn.hidden = !cancellable;
    }

    const syncVoiceBtn = (btn) => {
        if (!btn) return;
        btn.classList.remove("listening", "thinking", "speaking", "error");
        if (visualClass) btn.classList.add(visualClass);
        btn.setAttribute("aria-pressed", state === "listening" ? "true" : "false");
    };
    syncVoiceBtn(heroMicBtn);
    syncVoiceBtn(mobileBottomMicBtn);
    if (heroMicStatusEl) {
        const heroLabels = {
            idle: "Tap to speak",
            requesting_microphone: "Requesting microphone…",
            listening: detail || "Listening… tap to stop",
            transcribing: "Transcribing…",
            processing: "Thinking…",
            synthesizing: "Preparing voice…",
            speaking: "Speaking… tap to stop",
            interrupted: "Tap to speak",
            error: detail || "Voice issue — tap to try again"
        };
        heroMicStatusEl.textContent = heroLabels[state] || "Tap to speak";
    }

    updateSendButton();
}

const RECORDING_MIME_CANDIDATES = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/ogg;codecs=opus",
    "audio/ogg",
    "audio/mp4",
    "audio/aac"
];

function selectRecordingMimeType() {
    if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") {
        return "";
    }
    for (const candidate of RECORDING_MIME_CANDIDATES) {
        if (MediaRecorder.isTypeSupported(candidate)) {
            return candidate;
        }
    }
    return "";
}

function extensionForMimeType(mimeType) {
    const base = String(mimeType || "").split(";")[0].trim().toLowerCase();
    switch (base) {
        case "audio/webm":
            return "recording.webm";
        case "audio/ogg":
            return "recording.ogg";
        case "audio/mp4":
        case "audio/m4a":
            return "recording.mp4";
        case "audio/aac":
            return "recording.aac";
        case "audio/wav":
        case "audio/x-wav":
            return "recording.wav";
        case "audio/mpeg":
        case "audio/mp3":
            return "recording.mp3";
        default:
            return null;
    }
}

let voiceAudioCtx = null;
let voiceAnalyser = null;
let voiceVisualizerRaf = null;

function computeRmsEnergy(samples) {
    if (!samples || !samples.length) return 0;
    let sumSq = 0;
    const isFloat = samples instanceof Float32Array;
    for (let i = 0; i < samples.length; i += 1) {
        const normalized = isFloat ? samples[i] : (samples[i] - 128) / 128;
        sumSq += normalized * normalized;
    }
    return Math.sqrt(sumSq / samples.length);
}

function createVoiceActivityDetector({
    speechStartConfirmMs = SPEECH_START_CONFIRM_MS,
    minSpeechMs = MIN_SPEECH_MS,
    endOfSpeechSilenceMs = END_OF_SPEECH_SILENCE_MS,
    inactivityTimeoutMs = INITIAL_INACTIVITY_TIMEOUT_MS,
    nowFn = () => (typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now()),
    onSpeechDetected = null,
    onEndOfSpeech = null,
    onInactivityTimeout = null,
} = {}) {
    const startedAt = nowFn();
    let noiseFloor = 0.008;
    let frameCount = 0;
    let onsetCandidateAt = null;
    let speechActive = false;
    let speechStartedAt = null;
    let lastSpeechAt = null;
    let speechConfirmed = false;
    let completed = false;

    return {
        processRms(rms) {
            if (completed) return { state: "completed", rms };
            const now = nowFn();
            const val = Number.isFinite(rms) && rms >= 0 ? rms : 0;

            const onsetThreshold = Math.max(0.018, noiseFloor * 2.4 + 0.008);
            const releaseThreshold = Math.max(0.012, noiseFloor * 1.6 + 0.004);

            if (!speechActive) {
                // Adapt ambient noise floor during pre-speech frames.
                if (val < onsetThreshold || frameCount < 5) {
                    const alpha = frameCount < 5 ? 0.3 : 0.08;
                    noiseFloor = noiseFloor * (1 - alpha) + val * alpha;
                }
                frameCount += 1;

                if (val >= onsetThreshold) {
                    if (onsetCandidateAt === null) onsetCandidateAt = now;
                    if (now - onsetCandidateAt >= speechStartConfirmMs) {
                        speechActive = true;
                        speechStartedAt = onsetCandidateAt;
                        lastSpeechAt = now;
                        if (typeof onSpeechDetected === "function") {
                            onSpeechDetected({ rms: val, noiseFloor });
                        }
                    }
                } else {
                    onsetCandidateAt = null;
                    if (now - startedAt >= inactivityTimeoutMs) {
                        completed = true;
                        if (typeof onInactivityTimeout === "function") {
                            onInactivityTimeout();
                        }
                        return { state: "inactivity_timeout", rms: val, noiseFloor };
                    }
                }
            } else {
                if (val >= releaseThreshold) {
                    lastSpeechAt = now;
                }
                if (!speechConfirmed && speechStartedAt !== null && lastSpeechAt !== null) {
                    if (lastSpeechAt - speechStartedAt >= minSpeechMs) {
                        speechConfirmed = true;
                    }
                }
                if (speechConfirmed && lastSpeechAt !== null && now - lastSpeechAt >= endOfSpeechSilenceMs) {
                    completed = true;
                    if (typeof onEndOfSpeech === "function") {
                        onEndOfSpeech({ rms: val, noiseFloor });
                    }
                    return { state: "end_of_speech", rms: val, noiseFloor };
                }
                if (!speechConfirmed && lastSpeechAt !== null && now - lastSpeechAt >= endOfSpeechSilenceMs) {
                    // Brief transient noise that never reached MIN_SPEECH_MS: reset to pre-speech.
                    speechActive = false;
                    onsetCandidateAt = null;
                    speechStartedAt = null;
                    lastSpeechAt = null;
                }
            }

            return {
                state: speechConfirmed ? "speaking" : (speechActive ? "onset" : "silence"),
                rms: val,
                noiseFloor,
                speechConfirmed,
            };
        },
        getState() {
            return { speechActive, speechConfirmed, completed, noiseFloor };
        },
        reset() {
            completed = true;
        },
    };
}

function stopAudioVisualizer() {
    if (vadPollTimer !== null) {
        clearInterval(vadPollTimer);
        vadPollTimer = null;
    }
    if (voiceVisualizerRaf !== null && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(voiceVisualizerRaf);
    }
    voiceVisualizerRaf = null;
    voiceAnalyser = null;
    if (voiceAudioCtx && typeof voiceAudioCtx.close === "function") {
        voiceAudioCtx.close().catch(() => {});
    }
    voiceAudioCtx = null;
    if (voiceVisualizerEl && voiceVisualizerEl.children) {
        Array.from(voiceVisualizerEl.children).forEach((bar) => {
            if (bar && bar.style) bar.style.removeProperty("--bar-level");
        });
    }
}

function startAudioVisualizer(stream, vadDetector = null) {
    stopAudioVisualizer();
    if (!stream) return;
    if (typeof window === "undefined") return;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (typeof AudioCtx !== "function") return;
    try {
        voiceAudioCtx = new AudioCtx();
        const source = voiceAudioCtx.createMediaStreamSource(stream);
        voiceAnalyser = voiceAudioCtx.createAnalyser();
        voiceAnalyser.fftSize = 256;
        source.connect(voiceAnalyser);

        if (vadDetector) {
            const timeSamples = new Uint8Array(voiceAnalyser.fftSize);
            vadPollTimer = setInterval(() => {
                if (!voiceAnalyser || voiceState !== "listening") {
                    if (vadPollTimer !== null) {
                        clearInterval(vadPollTimer);
                        vadPollTimer = null;
                    }
                    return;
                }
                if (typeof voiceAnalyser.getByteTimeDomainData === "function") {
                    voiceAnalyser.getByteTimeDomainData(timeSamples);
                    vadDetector.processRms(computeRmsEnergy(timeSamples));
                }
            }, VAD_POLL_INTERVAL_MS);
        }

        const reducedMotion = typeof window.matchMedia === "function"
            && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        if (!reducedMotion && voiceVisualizerEl && typeof requestAnimationFrame === "function") {
            const data = new Uint8Array(voiceAnalyser.frequencyBinCount);
            const bars = Array.from(voiceVisualizerEl.children || []);
            const tick = () => {
                if (!voiceAnalyser || voiceState !== "listening") {
                    if (voiceVisualizerRaf !== null) {
                        cancelAnimationFrame(voiceVisualizerRaf);
                        voiceVisualizerRaf = null;
                    }
                    return;
                }
                voiceAnalyser.getByteFrequencyData(data);
                bars.forEach((bar, i) => {
                    const sample = data[(i * 2) % data.length] || 0;
                    const level = Math.max(0.2, Math.min(1, sample / 180));
                    if (bar && bar.style) bar.style.setProperty("--bar-level", level.toFixed(2));
                });
                voiceVisualizerRaf = requestAnimationFrame(tick);
            };
            voiceVisualizerRaf = requestAnimationFrame(tick);
        }
    } catch {
        stopAudioVisualizer();
    }
}

function releaseActiveStream() {
    stopAudioVisualizer();
    if (activeStream && typeof activeStream.getTracks === "function") {
        activeStream.getTracks().forEach((track) => {
            if (track && typeof track.stop === "function") track.stop();
        });
    }
    activeStream = null;
}

function abortVoiceRequests() {
    if (sttAbortController) {
        sttAbortController.abort();
        sttAbortController = null;
    }
    if (ttsAbortController) {
        ttsAbortController.abort();
        ttsAbortController = null;
    }
}

function cleanupVoiceResources(detail = "") {
    voiceOpToken += 1;
    discardCurrentRecording = true;
    stopHandsFree();
    clearRecordingTimers();
    abortVoiceRequests();
    if (mediaRecorder && mediaRecorder.state === "recording") {
        try {
            mediaRecorder.stop();
        } catch {
            // ignore stop errors during cleanup
        }
    }
    mediaRecorder = null;
    audioChunks = [];
    releaseActiveStream();
    stopCurrentAudio();
    setVoiceState("idle", detail);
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
    if (activeAudioUrl) {
        URL.revokeObjectURL(activeAudioUrl);
        activeAudioUrl = null;
    }

    if (finishCurrentSegment) {
        const finish = finishCurrentSegment;
        finishCurrentSegment = null;
        finish("stopped");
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
        activeAudioUrl = url;
        const audio = new Audio(url);
        let settled = false;
        const done = (outcome = "ended") => {
            if (settled) return;
            settled = true;
            if (typeof audio.removeEventListener === "function") {
                audio.removeEventListener("ended", onEnded);
                audio.removeEventListener("error", onError);
            }
            if (activeAudioUrl === url) {
                URL.revokeObjectURL(url);
                activeAudioUrl = null;
            } else {
                URL.revokeObjectURL(url);
            }

            if (currentAudio === audio) currentAudio = null;
            if (finishCurrentSegment === done) finishCurrentSegment = null;

            resolve(outcome);
        };
        const onEnded = () => done("ended");
        const onError = () => done("error");

        finishCurrentSegment = done;
        currentAudio = audio;

        audio.addEventListener("ended", onEnded);
        audio.addEventListener("error", onError);

        if (token !== playbackToken) {
            done("stopped");
            return;
        }

        const playPromise = audio.play();
        if (playPromise && typeof playPromise.then === "function") {
            playPromise.then(
                () => {
                    if (token === playbackToken) {
                        setPlaybackState("playing");
                        setVoiceState("speaking");
                    }
                },
                (err) => {
                    const blocked = err && err.name === "NotAllowedError";
                    done(blocked ? "autoplay_blocked" : "error");
                }
            );
        }
    });
}

async function fetchSpeechSegment(text, languageCode, opToken, gen) {
    const ttsLang = languageCode && languageCode.includes("-")
        ? languageCode
        : "en-IN";

    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    ttsAbortController = controller;
    const timer = controller ? setTimeout(() => controller.abort(), TTS_TIMEOUT_MS) : null;

    try {
        const response = await fetch("/api/voice/tts", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text, language_code: ttsLang }),
            ...(controller ? { signal: controller.signal } : {})
        });

        if (opToken !== voiceOpToken || gen !== sessionGeneration) {
            return null;
        }

        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            const error = new Error(voiceErrorMessage(response.status, errorData.detail));

            error.status = response.status;
            throw error;
        }

        const buf = await response.arrayBuffer();
        if (!buf || buf.byteLength === 0) {
            throw new Error("Voice synthesis returned empty audio.");
        }
        return new Blob([buf], { type: "audio/mpeg" });
    } catch (error) {
        if (error && error.name === "AbortError") {
            const timeoutErr = new Error(
                opToken !== voiceOpToken || gen !== sessionGeneration
                    ? "Voice synthesis cancelled."
                    : voiceErrorMessage(504)
            );
            timeoutErr.cancelled = opToken !== voiceOpToken || gen !== sessionGeneration;
            throw timeoutErr;
        }
        throw error;
    } finally {
        if (timer) clearTimeout(timer);
        if (ttsAbortController === controller) {
            ttsAbortController = null;
        }
    }
}

// Plays a list of audio blobs in order. Returns { completed, autoplayBlocked }.
async function playBlobs(blobPromises, token) {
    for (let index = 0; index < blobPromises.length; index += 1) {
        if (token !== playbackToken) return { completed: false, autoplayBlocked: false };

        const blob = await blobPromises[index];

        if (!blob || token !== playbackToken) return { completed: false, autoplayBlocked: false };

        const outcome = await playBlob(blob, token);
        if (outcome === "autoplay_blocked") {
            return { completed: false, autoplayBlocked: true };
        }
        if (outcome !== "ended") {
            return { completed: false, autoplayBlocked: false };
        }
    }

    return { completed: token === playbackToken, autoplayBlocked: false };
}

// Speaks a reply: split into segments, fetch the next while one plays.
async function speakText(text, languageCode, opToken = voiceOpToken, gen = sessionGeneration) {
    const segments = splitForSpeech(text).slice(0, MAX_TTS_SEGMENTS);

    if (segments.length === 0) return false;

    stopCurrentAudio();

    const token = playbackToken;
    const blobs = [];

    setPlaybackState("loading");
    transitionVoiceState("synthesizing", "Preparing voice response…");

    const promises = [];
    let chain = Promise.resolve();

    segments.forEach((segment, index) => {
        const request = chain.then(() => {
            if (token !== playbackToken || opToken !== voiceOpToken || gen !== sessionGeneration) return null;

            return fetchSpeechSegment(segment, languageCode, opToken, gen);
        });

        const stored = request.then((blob) => {
            if (blob) blobs[index] = blob;

            return blob;
        });

        stored.catch(() => {});
        promises.push(stored);
        chain = stored;
    });

    let completed = false;
    let autoplayBlocked = false;

    try {
        const ready = promises.map((promise) => {
            const next = promise.then((blob) => blob || null);
            next.catch(() => {});
            return next;
        });

        const playRes = await playBlobs(ready, token);
        completed = playRes.completed;
        autoplayBlocked = playRes.autoplayBlocked;
    } catch (error) {
        if (!error || !error.cancelled) {
            console.warn("TTS playback failed:", error);
            showToast((error && error.message) || voiceErrorMessage(0), "error");
        }
    }

    if (token === playbackToken) {
        if (blobs.length === segments.length) {
            lastSpoken = { text, language: languageCode, blobs: blobs.slice() };
        } else if (autoplayBlocked) {
            lastSpoken = { text, language: languageCode, blobs: [] };
        }

        if (autoplayBlocked) {
            showToast("Audio playback was blocked by the browser. Tap Replay to listen.", "info");
        }

        setPlaybackState("idle");
    }

    return completed && token === playbackToken && opToken === voiceOpToken && gen === sessionGeneration;
}

async function replayLastReply() {
    if (!lastSpoken || playbackState === "loading" || busy) return;

    const { blobs, text, language } = lastSpoken;

    if (!blobs || blobs.length === 0) {
        const opToken = voiceOpToken;
        const gen = sessionGeneration;
        await speakText(text, language, opToken, gen);
        if (opToken === voiceOpToken && gen === sessionGeneration) {
            setVoiceState("idle");
        }
        return;
    }

    stopCurrentAudio();

    const token = playbackToken;

    transitionVoiceState("speaking");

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

    if (handsFreeTimer) {
        clearTimeout(handsFreeTimer);
        handsFreeTimer = null;
    }
}

function stopHandsFree(reason) {
    if (handsFreeTimer) {
        clearTimeout(handsFreeTimer);
        handsFreeTimer = null;
    }
    if (!handsFree) return;

    handsFree = false;
    emptyTranscriptStreak = 0;

    if (handsFreeToggle) handsFreeToggle.checked = false;

    if (reason) showToast(reason, "info");
}

async function startListening() {
    if (busy || playbackState === "paused" || (voiceState !== "idle" && voiceState !== "speaking")) {
        return;
    }
    if (typeof document !== "undefined" && document.hidden === true) {
        return;
    }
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

    stopCurrentAudio();
    if (voiceState === "speaking") {
        setVoiceState("idle");
    }

    const opToken = ++voiceOpToken;
    const gen = sessionGeneration;
    discardCurrentRecording = false;
    transitionVoiceState("requesting_microphone", "Requesting microphone permission…");

    try {
        let stream;
        try {
            stream = await navigator.mediaDevices.getUserMedia({
                audio: {
                    echoCancellation: true,
                    noiseSuppression: true,
                    autoGainControl: true,
                },
            });
        } catch (constraintErr) {
            if (constraintErr && (constraintErr.name === "OverconstrainedError" || constraintErr.name === "TypeError")) {
                stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            } else {
                throw constraintErr;
            }
        }

        // If cancelled or session changed while permission dialog was open, stop tracks immediately.
        if (opToken !== voiceOpToken || gen !== sessionGeneration || voiceState !== "requesting_microphone") {
            if (stream && typeof stream.getTracks === "function") {
                stream.getTracks().forEach((track) => {
                    if (track && typeof track.stop === "function") track.stop();
                });
            }
            return;
        }

        activeStream = stream;
        audioChunks = [];

        const mimeType = selectRecordingMimeType();
        const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : {});
        mediaRecorder = recorder;
        let recorderHandled = false;
        let speechDetectedInUtterance = false;

        const finalizeRecording = ({ discardReason = null } = {}) => {
            if (recorderHandled) return;
            recorderHandled = true;
            releaseActiveStream();
            clearRecordingTimers();

            const recordedChunks = audioChunks.slice();
            const recMime = recorder.mimeType || mimeType || "";
            if (mediaRecorder === recorder) mediaRecorder = null;
            audioChunks = [];

            if (discardReason === "inactivity") {
                stopHandsFree("No speech detected. Hands-free listening paused.");
                setVoiceState("idle");
                return;
            }

            if (discardCurrentRecording || opToken !== voiceOpToken || gen !== sessionGeneration) {
                return;
            }

            const seconds = (Date.now() - recordingStartedAt) / 1000;
            const audioBlob = new Blob(recordedChunks, recMime ? { type: recMime } : {});

            if (audioBlob.size > 0 && seconds >= MIN_RECORDING_SECONDS) {
                processVoiceInput(audioBlob, opToken, gen);
            } else {
                showToast(voiceErrorMessage(400), "error");
                handleEmptyTranscript();
                setVoiceState("idle");
            }
        };

        const vadDetector = handsFree
            ? createVoiceActivityDetector({
                onSpeechDetected: () => {
                    speechDetectedInUtterance = true;
                    if (opToken === voiceOpToken && voiceState === "listening") {
                        setVoiceState("listening", "Listening — pause when you're finished");
                    }
                },
                onEndOfSpeech: () => {
                    if (opToken !== voiceOpToken || gen !== sessionGeneration || recorderHandled) return;
                    if (recorder.state === "recording") {
                        recorder.stop();
                    } else {
                        finalizeRecording();
                    }
                },
                onInactivityTimeout: () => {
                    if (opToken !== voiceOpToken || gen !== sessionGeneration || recorderHandled) return;
                    discardCurrentRecording = true;
                    if (recorder.state === "recording") {
                        try { recorder.stop(); } catch {}
                    }
                    finalizeRecording({ discardReason: "inactivity" });
                },
            })
            : null;

        startAudioVisualizer(stream, vadDetector);

        recorder.addEventListener("dataavailable", (event) => {
            if (event && event.data && event.data.size > 0) {
                audioChunks.push(event.data);
            }
        });

        recorder.addEventListener("error", () => {
            if (recorderHandled) return;
            recorderHandled = true;
            releaseActiveStream();
            clearRecordingTimers();
            if (mediaRecorder === recorder) mediaRecorder = null;
            audioChunks = [];
            showToast("Microphone recording failed. Please try again.", "error");
            stopHandsFree();
            if (opToken === voiceOpToken && gen === sessionGeneration) {
                setVoiceState("idle");
            }
        });

        recorder.addEventListener("stop", () => {
            finalizeRecording();
        });

        recordingStartedAt = Date.now();
        recorder.start();
        const initialPrompt = handsFree
            ? "Listening — speak naturally"
            : `Listening… 0:00 — tap to stop (max ${MAX_RECORDING_SECONDS}s)`;
        transitionVoiceState("listening", initialPrompt);

        recordingTimer = setInterval(() => {
            const elapsed = (Date.now() - recordingStartedAt) / 1000;

            if (opToken === voiceOpToken && voiceState === "listening") {
                if (handsFree) {
                    setVoiceState(
                        "listening",
                        speechDetectedInUtterance
                            ? "Listening — pause when you're finished"
                            : "Listening — speak naturally"
                    );
                } else {
                    setVoiceState(
                        "listening",
                        `Listening… ${formatDuration(elapsed)} — tap to stop`
                    );
                }
            }
        }, 250);

        recordingStopTimeout = setTimeout(() => {
            if (opToken === voiceOpToken && voiceState === "listening") {
                showToast(
                    `Recording stopped after ${MAX_RECORDING_SECONDS} seconds.`,
                    "info"
                );
                stopListening();
            }
        }, MAX_RECORDING_SECONDS * 1000);

    } catch (error) {
        console.error("Microphone access failed:", error);
        releaseActiveStream();
        clearRecordingTimers();
        mediaRecorder = null;
        audioChunks = [];
        if (opToken === voiceOpToken && gen === sessionGeneration) {
            showToast(micErrorMessage(error), "error");
            stopHandsFree();
            setVoiceState("idle");
        }
    }
}

function stopListening() {
    if (mediaRecorder && mediaRecorder.state === "recording") {
        mediaRecorder.stop();
    }
}

function cancelVoiceInteraction() {
    cleanupVoiceResources("Cancelled");
}

function handleEmptyTranscript() {
    if (!handsFree) return;

    emptyTranscriptStreak += 1;

    if (emptyTranscriptStreak >= MAX_EMPTY_TRANSCRIPTS) {
        stopHandsFree("Hands-free stopped because no speech was heard.");
    }
}

function resumeHandsFree(opToken = voiceOpToken, gen = sessionGeneration) {
    if (!handsFree || voiceState !== "idle" || playbackState !== "idle") return;
    if (opToken !== voiceOpToken || gen !== sessionGeneration) return;
    if (typeof document !== "undefined" && document.hidden === true) return;

    if (handsFreeTimer) clearTimeout(handsFreeTimer);
    handsFreeTimer = setTimeout(() => {
        handsFreeTimer = null;
        if (
            handsFree &&
            voiceState === "idle" &&
            playbackState === "idle" &&
            !busy &&
            opToken === voiceOpToken &&
            gen === sessionGeneration &&
            !(typeof document !== "undefined" && document.hidden === true)
        ) {
            startListening();
        }
    }, PLAYBACK_COOLDOWN_MS);
}

async function processVoiceInput(audioBlob, opToken = voiceOpToken, gen = sessionGeneration) {
    if (opToken !== voiceOpToken || gen !== sessionGeneration) return;

    const effectiveMime = (audioBlob && audioBlob.type) || "";
    const uploadName = extensionForMimeType(effectiveMime);
    if (!uploadName) {
        showToast(voiceErrorMessage(415), "error");
        stopHandsFree();
        setVoiceState("idle");
        return;
    }

    transitionVoiceState("transcribing", "Processing your voice…");

    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    sttAbortController = controller;
    const timer = controller ? setTimeout(() => controller.abort(), STT_TIMEOUT_MS) : null;

    try {
        // Step 1: Speech-to-text.
        const formData = new FormData();
        formData.append("file", audioBlob, uploadName);
        formData.append("language", "unknown"); // Auto-detect language.

        const sttResponse = await fetch("/api/voice/stt", {
            method: "POST",
            body: formData,
            ...(controller ? { signal: controller.signal } : {})
        });

        if (opToken !== voiceOpToken || gen !== sessionGeneration) {
            return;
        }

        if (!sttResponse.ok) {
            const errorData = await sttResponse.json().catch(() => ({}));
            const error = new Error(
                voiceErrorMessage(sttResponse.status, errorData.detail)
            );

            error.fatal = true;
            throw error;
        }

        const sttResult = await sttResponse.json();
        const transcript = sttResult && typeof sttResult.transcript === "string" ? sttResult.transcript : "";

        if (!transcript || !transcript.trim()) {
            showToast(
                "I could not hear any speech. Please try again, closer to the microphone.",
                "error"
            );
            handleEmptyTranscript();
            setVoiceState("idle");
            resumeHandsFree(opToken, gen);
            return;
        }

        emptyTranscriptStreak = 0;

        // Step 2: Send transcript to the agent (reuse sendMessage).
        transitionVoiceState("processing", "Thinking…");
        const agentData = await sendMessage(transcript, { fromVoice: true });

        if (opToken !== voiceOpToken || gen !== sessionGeneration) {
            return;
        }

        if (!agentData) {
            stopHandsFree();
            setVoiceState("idle");
            return;
        }

        // Step 3: Text-to-speech on the spoken_reply (or reply fallback).
        const spokenText = agentData.spoken_reply || agentData.reply;
        const detectedLang = sttResult.language_code || "en-IN";

        const finished = await speakText(spokenText, detectedLang, opToken, gen);

        if (opToken === voiceOpToken && gen === sessionGeneration) {
            setVoiceState("idle");
            if (finished) {
                resumeHandsFree(opToken, gen);
            } else if (playbackState === "idle") {
                stopHandsFree();
            }
        }

    } catch (error) {
        if (opToken !== voiceOpToken || gen !== sessionGeneration) {
            return;
        }
        const msg = error && error.name === "AbortError"
            ? voiceErrorMessage(504)
            : ((error && error.message) || voiceErrorMessage(0));
        console.error("Voice processing failed:", error);
        showToast(msg, "error");
        stopHandsFree();
        setVoiceState("idle");
    } finally {
        if (timer) clearTimeout(timer);
        if (sttAbortController === controller) {
            sttAbortController = null;
        }
    }
}

function handleMicClick() {
    switch (voiceState) {
        case "idle":
            startListening();
            break;

        case "requesting_microphone":
            cancelVoiceInteraction();
            break;

        case "listening":
            stopListening();
            break;

        case "speaking":
            // Sequential stop: halt playback and return to idle.
            stopHandsFree();
            stopCurrentAudio();
            setVoiceState("idle");
            break;

        case "transcribing":
        case "processing":
        case "synthesizing":
            // Ignore mic clicks during active network/synthesis phases (use Cancel button for STT/TTS).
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

function openMobileDrawer() {
    if (typeof document !== "undefined" && document.activeElement) {
        lastFocusedBeforeDrawer = document.activeElement;
    }
    if (mobileDrawer) mobileDrawer.hidden = false;
    if (appShell && typeof appShell.setAttribute === "function") {
        appShell.setAttribute("aria-hidden", "true");
    }
    if (mobileMenuBtn) mobileMenuBtn.setAttribute("aria-expanded", "true");
    if (mobileDrawerClose && typeof mobileDrawerClose.focus === "function") {
        mobileDrawerClose.focus();
    }
}

function closeMobileDrawer() {
    const wasOpen = Boolean(mobileDrawer && !mobileDrawer.hidden);
    if (mobileDrawer) mobileDrawer.hidden = true;
    if (appShell && typeof appShell.removeAttribute === "function") {
        appShell.removeAttribute("aria-hidden");
    }
    if (mobileMenuBtn) mobileMenuBtn.setAttribute("aria-expanded", "false");
    if (wasOpen) {
        const restoreTarget = lastFocusedBeforeDrawer || mobileMenuBtn;
        lastFocusedBeforeDrawer = null;
        if (restoreTarget && typeof restoreTarget.focus === "function") {
            restoreTarget.focus();
        }
    }
}

function switchView(viewKey) {
    const valid = new Set(["home", "assistant", "properties", "maps", "saved", "compare", "requirements", "callbacks", "settings"]);
    const target = valid.has(viewKey) ? viewKey : "home";
    activeView = target;

    if (typeof document.querySelectorAll === "function") {
        document.querySelectorAll("[data-view-panel]").forEach((panel) => {
            const match = panel.getAttribute("data-view-panel") === target;
            panel.hidden = !match;
            panel.classList.toggle("is-active", match);
        });
        document.querySelectorAll("[data-nav-view]").forEach((btn) => {
            const match = btn.getAttribute("data-nav-view") === target;
            btn.classList.toggle("is-active", match);
            if (match) {
                btn.setAttribute("aria-current", "page");
            } else if (typeof btn.removeAttribute === "function") {
                btn.removeAttribute("aria-current");
            }
        });
    }

    if (target === "compare") {
        renderCompareView();
    }
    if (target === "maps") {
        initPropertyMap();
        setTimeout(() => {
            if (propertyMapInstance && typeof propertyMapInstance.invalidateSize === "function") {
                propertyMapInstance.invalidateSize();
            }
            if (lastMappedItems.length > 0) {
                renderMapMarkers(lastMappedItems);
            }
        }, 60);
    }
    if (target !== "assistant" && target !== "home") {
        if (handsFree || voiceState === "listening" || voiceState === "requesting_microphone") {
            stopHandsFree();
            cleanupVoiceResources("Navigation stopped voice listening");
        }
    }
    closeMobileDrawer();
}

function recordRecentlyViewed(item, inventory) {
    if (!item || typeof item !== "object") return;
    const identity = getCanonicalPropertyIdentity(item, inventory) || `${inventory}:${item.title || item.project_name || ""}`;
    recentlyViewed = [
        { item, inventory, identity },
        ...recentlyViewed.filter((entry) => entry.identity !== identity)
    ].slice(0, 3);
    renderRecentlyViewed();
}

function renderRecentlyViewed() {
    if (!recentlyViewedSection || !recentlyViewedList) return;
    recentlyViewedList.replaceChildren();
    if (recentlyViewed.length === 0) {
        recentlyViewedSection.hidden = true;
        return;
    }
    recentlyViewed.forEach(({ item, inventory }) => {
        const isLive = inventory === "live";
        const card = document.createElement("article");
        card.className = "property-card recent-card";
        card.appendChild(
            createPropertyMediaPlaceholder(
                item.image_url,
                isLive ? (item.title || "Live Listing") : (item.project_name || "Property Listing")
            )
        );
        const priceText = isLive
            ? formatLivePrice(item)
            : (hasValue(item.price_display) ? item.price_display : (hasValue(item.price) ? formatPrice(item.price) : "Price on request"));
        card.appendChild(createTextElement("div", "recent-price", priceText));
        const subParts = isLive
            ? [formatLiveBedrooms(item), [item.locality, item.city].filter(hasValue).join(", ")].filter(hasValue)
            : [item.configuration, item.location].filter(hasValue);
        card.appendChild(createTextElement("div", "recent-meta", subParts.join(" · ") || (isLive ? item.title : item.project_name) || "Property"));
        card.addEventListener("click", () => {
            switchView("properties");
        });
        recentlyViewedList.appendChild(card);
    });
    recentlyViewedSection.hidden = false;
}

function switchMobilePanel(panelKey) {
    const viewMap = {
        chat: "assistant",
        properties: "properties",
        requirements: "requirements"
    };
    if (viewMap[panelKey]) {
        switchView(viewMap[panelKey]);
    }
    const tabs = document.querySelectorAll(".mobile-tab");
    const panels = document.querySelectorAll("[data-mobile-panel]");
    tabs.forEach((tab) => {
        const active = tab.getAttribute("data-panel") === panelKey;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    panels.forEach((panel) => {
        const active = panel.getAttribute("data-mobile-panel") === panelKey;
        panel.classList.toggle("is-active-mobile", active);
    });
}

function initializeMobileTabs() {
    const tabs = Array.from(document.querySelectorAll(".mobile-tab"));
    if (tabs.length === 0) return;

    tabs.forEach((tab, idx) => {
        tab.addEventListener("click", () => {
            const key = tab.getAttribute("data-panel");
            if (key) switchMobilePanel(key);
        });
        tab.addEventListener("keydown", (event) => {
            if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
                event.preventDefault();
                const dir = event.key === "ArrowRight" ? 1 : -1;
                const next = tabs[(idx + dir + tabs.length) % tabs.length];
                const key = next.getAttribute("data-panel");
                if (key) switchMobilePanel(key);
                if (typeof next.focus === "function") next.focus();
            }
        });
    });
}

async function init() {
    if (appInitialized) return;
    appInitialized = true;
    updateSendButton();
    renderRequirementsGroups({});

    const syncComposerPlaceholder = () => {
        if (!msgInput) return;
        const isMobile = typeof window !== "undefined" && typeof window.innerWidth === "number" && window.innerWidth <= 768;
        msgInput.placeholder = isMobile ? "Ask RealtyVoice..." : "Describe your ideal home...";
    };
    syncComposerPlaceholder();
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
        window.addEventListener("resize", syncComposerPlaceholder);
    }

    if (newChatBtn) {
        newChatBtn.addEventListener("click", () => {
            startNewConversation();
        });
    }

    if (sessionRetryBtn) {
        sessionRetryBtn.addEventListener("click", () => {
            initializeConversation();
        });
    }

    if (editReqBtn) {
        editReqBtn.addEventListener("click", () => {
            switchMobilePanel("chat");
            if (msgInput) {
                if (!msgInput.value.trim()) {
                    msgInput.value = "Update my preferences: ";
                }
                autoResizeInput();
                updateSendButton();
                if (typeof msgInput.focus === "function") msgInput.focus();
            }
        });
    }

    initializeMobileTabs();

    if (compareSelectedBtn) {
        compareSelectedBtn.addEventListener("click", () => {
            executeComparison();
        });
    }

    if (compareTableBtn) {
        compareTableBtn.addEventListener("click", () => {
            openComparisonModal(getSelectedCompareEntries(), recommendationState.inventory);
        });
    }

    if (clearCompareBtn) {
        clearCompareBtn.addEventListener("click", () => {
            clearCompareSelection();
        });
    }

    if (callbackSavedBtn) {
        callbackSavedBtn.addEventListener("click", () => {
            const active = Array.isArray(conversionState.active_interests) ? conversionState.active_interests : [];
            if (active.length === 0) return;
            openCallbackForm({
                mode: "request",
                associationMode: "replace",
                preselected: active.map((it) => ({
                    source: it.source,
                    listing_kind: it.listing_kind,
                    external_id: it.external_id
                }))
            });
        });
    }

    if (homeNewChatBtn) {
        homeNewChatBtn.addEventListener("click", () => startNewConversation());
    }
    if (drawerNewChatBtn) {
        drawerNewChatBtn.addEventListener("click", () => {
            closeMobileDrawer();
            startNewConversation();
        });
    }
    if (heroMicBtn) {
        heroMicBtn.addEventListener("click", handleMicClick);
    }
    if (mobileBottomMicBtn) {
        mobileBottomMicBtn.addEventListener("click", handleMicClick);
    }
    if (homeComposerForm && homeMsgInput) {
        homeComposerForm.addEventListener("submit", (e) => {
            if (e && typeof e.preventDefault === "function") e.preventDefault();
            const text = homeMsgInput.value.trim();
            if (!text || busy) return;
            homeMsgInput.value = "";
            sendMessage(text);
        });
        homeMsgInput.addEventListener("keydown", (e) => {
            if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                const text = homeMsgInput.value.trim();
                if (!text || busy) return;
                homeMsgInput.value = "";
                sendMessage(text);
            }
        });
    }
    if (typeof document.querySelectorAll === "function") {
        document.querySelectorAll(".home-suggest-chip").forEach((chip) => {
            chip.addEventListener("click", () => {
                if (busy) return;
                const prompt = chip.getAttribute("data-prompt") || chip.textContent.trim();
                if (!prompt) return;
                sendMessage(prompt);
            });
        });
        document.querySelectorAll("[data-nav-view]").forEach((btn) => {
            btn.addEventListener("click", () => {
                const viewKey = btn.getAttribute("data-nav-view");
                if (viewKey) switchView(viewKey);
            });
        });
        document.querySelectorAll("[data-close-drawer]").forEach((el) => {
            el.addEventListener("click", closeMobileDrawer);
        });
    }
    if (mobileMenuBtn) {
        mobileMenuBtn.addEventListener("click", openMobileDrawer);
    }
    if (mobileDrawerClose) {
        mobileDrawerClose.addEventListener("click", closeMobileDrawer);
    }
    if (assistantViewPropertiesBtn) {
        assistantViewPropertiesBtn.addEventListener("click", () => switchView("properties"));
    }
    if (compareAskAiBtn) {
        compareAskAiBtn.addEventListener("click", () => executeComparison());
    }
    if (propertiesStartSearchBtn) {
        propertiesStartSearchBtn.addEventListener("click", () => {
            switchView("home");
            if (homeMsgInput && typeof homeMsgInput.focus === "function") {
                homeMsgInput.focus();
            }
        });
    }
    if (callbackEmptyRequestBtn) {
        callbackEmptyRequestBtn.addEventListener("click", () => {
            openCallbackForm({ mode: "request", associationMode: "general" });
        });
    }

    if (toggleSidebarBtn) {
        toggleSidebarBtn.addEventListener("click", () => {
            const shell = appShell || document.getElementById("main-workspace");
            if (!shell) return;
            const collapsed = shell.classList.toggle("is-sidebar-collapsed");
            toggleSidebarBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
        });
    }

    if (closeComparisonModalBtn) {
        closeComparisonModalBtn.addEventListener("click", closeComparisonModal);
    }
    if (closeDetailModalBtn) {
        closeDetailModalBtn.addEventListener("click", closePropertyDetailModal);
    }
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
        document.addEventListener("keydown", (event) => {
            if (event && event.key === "Escape") {
                closeComparisonModal();
                closePropertyDetailModal();
                closeMobileDrawer();
            }
        });
        document.addEventListener("visibilitychange", () => {
            if (document.hidden === true) {
                if (voiceState === "listening" || voiceState === "requesting_microphone") {
                    cleanupVoiceResources("Paused while tab was hidden.");
                } else if (handsFree) {
                    stopHandsFree();
                }
            }
        });
    }

    if (showMoreBtn) {
        showMoreBtn.addEventListener("click", () => {
            requestMoreOptions();
        });
    }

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
    if (voiceCancelBtn) {
        voiceCancelBtn.addEventListener("click", cancelVoiceInteraction);
    }
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
        window.addEventListener("pagehide", () => cleanupVoiceResources());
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
    applyConversionState(emptyConversionState());

    if (contactFormEl) {
        contactFormEl.addEventListener("submit", submitContactForm);
    }
    if (callbackFormEl) {
        callbackFormEl.addEventListener("submit", submitCallbackForm);
    }
    if (openGeneralCallbackBtn) {
        openGeneralCallbackBtn.addEventListener("click", () => {
            openCallbackForm({ mode: "request", associationMode: "general", preselected: [] });
        });
    }
    if (cancelCallbackFormBtn) {
        cancelCallbackFormBtn.addEventListener("click", () => {
            closeCallbackForm();
        });
    }
    if (clearCallbackTimeBtn) {
        clearCallbackTimeBtn.addEventListener("click", () => {
            if (callbackTimeInput) {
                callbackTimeInput.value = "";
                if (typeof callbackTimeInput.focus === "function") callbackTimeInput.focus();
            }
        });
    }
    if (keepCallbackBtn) {
        keepCallbackBtn.addEventListener("click", () => {
            closeCancelCallbackConfirm();
        });
    }
    if (confirmCancelCallbackBtn) {
        confirmCancelCallbackBtn.addEventListener("click", () => {
            const currentCb = conversionState && conversionState.open_callback;
            if (!pendingCancelCallback || !currentCb || currentCb.callback_id !== pendingCancelCallback.callbackId || pendingCancelCallback.sessionId !== sessionId) {
                closeCancelCallbackConfirm();
                return null;
            }
            return performCustomerAction({ action: "cancel_callback" });
        });
    }
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
        document.addEventListener("keydown", (ev) => {
            if (ev && ev.key === "Escape" && callbackCancelConfirmEl && !callbackCancelConfirmEl.hidden) {
                closeCancelCallbackConfirm();
            }
        });
    }

    // Suggested prompts.
    initializeSuggestionButtons();

    // Backend health.
    await checkBackend();

    // Restore or create conversation.
    initPromise = initializeConversation();
    try {
        await initPromise;
    } finally {
        initPromise = null;
    }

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
        createLiveListingCard,
        createPropertyImageGallery,
        createCallbackCard,
        createMatchSection,
        splitForSpeech,
        voiceErrorMessage,
        micErrorMessage,
        formatDuration,
        renderRequirements,
        applyRecommendationState,
        renderProperties,
        initializeConversation,
        startNewConversation,
        sendMessage,
        startListening,
        switchMobilePanel,
        getCanonicalPropertyIdentity,
        formatLiveBedrooms,
        formatLivePrice,
        buildDetailsMessage,
        buildComparisonMessage,
        toggleCompareSelection,
        clearCompareSelection,
        executeComparison,
        requestMoreOptions,
        renderProviderCoverage,
        performCustomerAction,
        reconcileSessionState,
        applyConversionState,
        submitContactForm,
        submitCallbackForm,
        openCallbackForm,
        closeCallbackForm,
        mapCustomerActionError,
        openCancelCallbackConfirm,
        closeCancelCallbackConfirm,
        transitionVoiceState,
        selectRecordingMimeType,
        extensionForMimeType,
        cancelVoiceInteraction,
        cleanupVoiceResources,
        stopCurrentAudio,
        stopListening,
        computeRmsEnergy,
        createVoiceActivityDetector,
        SPEECH_START_CONFIRM_MS,
        MIN_SPEECH_MS,
        END_OF_SPEECH_SILENCE_MS,
        INITIAL_INACTIVITY_TIMEOUT_MS,
        PLAYBACK_COOLDOWN_MS,
        processVoiceInput,
        renderMessage,
        restoreConversation,
        speakText,
        replayLastReply,
        handleMicClick,
        resumeHandsFree,
    };
}

// ==================================================
// BATCH 2: INTERACTIVE MAPS, GEOLOCATION & ROUTING
// ==================================================

let propertyMapInstance = null;
let propertyMapMarkersLayer = null;
let propertyMapRouteLayer = null;
let userOriginCoords = null;

function setMapStatus(message, isError = false) {
    const el = document.getElementById("map-status");
    if (!el) return;
    if (!message) {
        el.hidden = true;
        el.textContent = "";
        return;
    }
    el.hidden = false;
    el.textContent = message;
    el.dataset.state = isError ? "error" : "info";
}

function initPropertyMap() {
    const container = document.getElementById("property-map");
    if (!container) return null;
    if (typeof window.L === "undefined") {
        if (!document.getElementById("leaflet-dynamic-css") && document.head) {
            const link = document.createElement("link");
            link.id = "leaflet-dynamic-css";
            link.rel = "stylesheet";
            link.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
            document.head.appendChild(link);
        }
        if (!document.getElementById("leaflet-dynamic-js") && document.head) {
            const script = document.createElement("script");
            script.id = "leaflet-dynamic-js";
            script.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
            script.onload = () => {
                initPropertyMap();
                if (propertyMapInstance && typeof propertyMapInstance.invalidateSize === "function") {
                    propertyMapInstance.invalidateSize();
                }
                if (lastMappedItems.length > 0) {
                    renderMapMarkers(lastMappedItems);
                }
            };
            document.head.appendChild(script);
        }
        return null;
    }
    if (propertyMapInstance) return propertyMapInstance;

    propertyMapInstance = window.L.map(container).setView([12.9716, 77.5946], 11);
    window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors",
    }).addTo(propertyMapInstance);
    propertyMapMarkersLayer = window.L.layerGroup().addTo(propertyMapInstance);
    propertyMapRouteLayer = window.L.layerGroup().addTo(propertyMapInstance);
    return propertyMapInstance;
}

let lastMappedItems = [];
let selectedMapPropertyKey = null;

function getMapItemKey(item) {
    if (!item || typeof item !== "object") return null;
    if (item.listing_id != null && String(item.listing_id).trim() !== "") {
        const src = String(item.canonical_source || item.source || "").trim().toLowerCase();
        return src ? `live:${src}:${String(item.listing_id)}` : `live:${String(item.listing_id)}`;
    }
    if (item.property_id != null) {
        return `demo:${String(item.property_id)}`;
    }
    return null;
}

function matchesMapSelection(item, selKey) {
    if (!selKey || !item || typeof item !== "object") return false;
    const itemKey = getMapItemKey(item);
    if (itemKey === selKey) return true;
    if (selKey.startsWith("live:") && item.listing_id != null) {
        const selLid = selKey.split(":").pop();
        return String(item.listing_id) === selLid;
    }
    if (selKey.startsWith("demo:") && item.property_id != null) {
        return `demo:${String(item.property_id)}` === selKey;
    }
    return false;
}

function formatMapPropertyTitle(item, idx) {
    const prefix = Number.isInteger(idx) && idx >= 0 ? `#${idx + 1} ` : "";
    if (item && hasValue(item.title)) {
        return `${prefix}${String(item.title).trim()}`;
    }
    return `${prefix}${formatPropertyCardTitle(item)}`;
}

function formatMapPropertyPrice(item) {
    if (!item || typeof item !== "object") return "Price unavailable";
    if (
        item.inventory === "live" ||
        hasValue(item.price_text) ||
        hasValue(item.price)
    ) {
        return formatLivePrice(item);
    }
    return getPropertyPrice(item) || "Price unavailable";
}

function renderMapMarkers(items = []) {
    lastMappedItems = Array.isArray(items) ? items : [];
    const propSelect = document.getElementById("map-property-select");
    const unavailEl = document.getElementById("map-unavailable-list");
    if (propSelect) {
        propSelect.replaceChildren();
        const defOpt = document.createElement("option");
        defOpt.value = "";
        defOpt.textContent = "Select mapped property...";
        propSelect.appendChild(defOpt);
    }

    const map = initPropertyMap();
    if (!map || !propertyMapMarkersLayer) return 0;
    propertyMapMarkersLayer.clearLayers();
    const bounds = [];
    let count = 0;
    const unavailNames = [];
    const localityGroups = new Map();
    const markerByIdx = new Map();
    let matchedSelectIdx = -1;
    let projectMappedCount = 0;
    let approxMappedCount = 0;

    lastMappedItems.forEach((item, idx) => {
        const title = formatMapPropertyTitle(item, idx);
        const lat = Number(item && item.latitude);
        const lon = Number(item && item.longitude);
        if (!Number.isFinite(lat) || !Number.isFinite(lon) || (lat === 0 && lon === 0)) {
            unavailNames.push(title);
            return;
        }
        const precision = item.location_precision || (item.location_verified ? "verified" : "approximate");
        if (propSelect) {
            const opt = document.createElement("option");
            opt.value = String(idx);
            opt.textContent = `${title} (${precision})`;
            propSelect.appendChild(opt);
        }
        if (selectedMapPropertyKey && matchesMapSelection(item, selectedMapPropertyKey)) {
            matchedSelectIdx = idx;
        }
        if (precision === "locality" || precision === "approximate") {
            approxMappedCount += 1;
            const cKey = `${lat.toFixed(4)},${lon.toFixed(4)}`;
            if (!localityGroups.has(cKey)) {
                localityGroups.set(cKey, { lat, lon, entries: [] });
            }
            localityGroups.get(cKey).entries.push({ item, idx });
            return;
        }
        projectMappedCount += 1;
        count += 1;
        bounds.push([lat, lon]);
        const price = formatMapPropertyPrice(item);
        const source = item.source || item.source_name || "Listing";
        const popupEl = document.createElement("div");
        popupEl.appendChild(createTextElement("strong", "", title));
        popupEl.appendChild(createTextElement("div", "", `${price} · ${source}`));
        popupEl.appendChild(createTextElement("div", "", `Precision: ${precision}`));
        const marker = window.L.marker([lat, lon]);
        marker.bindPopup(popupEl);
        if (typeof marker.on === "function") {
            marker.on("click", () => {
                selectedMapPropertyKey = getMapItemKey(item);
                const ps = document.getElementById("map-property-select");
                if (ps) ps.value = String(idx);
            });
        }
        marker.addTo(propertyMapMarkersLayer);
        markerByIdx.set(idx, marker);
    });

    localityGroups.forEach((grp) => {
        count += 1;
        bounds.push([grp.lat, grp.lon]);
        const popupEl = document.createElement("div");
        popupEl.appendChild(
            createTextElement(
                "strong",
                "",
                `Approximate locality area (not a verified boundary) · ${grp.entries.length} ${grp.entries.length === 1 ? "property" : "properties"}`
            )
        );
        grp.entries.forEach(({ item, idx }) => {
            const row = document.createElement("div");
            const t = formatMapPropertyTitle(item, idx);
            const p = formatMapPropertyPrice(item);
            row.appendChild(document.createTextNode(`${t} · ${p} `));
            if (grp.entries.length > 1) {
                const selBtn = document.createElement("button");
                selBtn.type = "button";
                selBtn.textContent = `Select #${idx + 1}`;
                selBtn.addEventListener("click", () => {
                    selectedMapPropertyKey = getMapItemKey(item);
                    const ps = document.getElementById("map-property-select");
                    if (ps) ps.value = String(idx);
                });
                row.appendChild(selBtn);
            }
            popupEl.appendChild(row);
        });
        popupEl.appendChild(createTextElement("div", "", "Precision: locality (approximate)"));
        const layer = typeof window.L.circle === "function"
            ? window.L.circle([grp.lat, grp.lon], { radius: 450, weight: 2, fillOpacity: 0.18 })
            : window.L.marker([grp.lat, grp.lon]);
        layer.bindPopup(popupEl);
        if (grp.entries.length === 1 && typeof layer.on === "function") {
            const { item, idx } = grp.entries[0];
            layer.on("click", () => {
                selectedMapPropertyKey = getMapItemKey(item);
                const ps = document.getElementById("map-property-select");
                if (ps) ps.value = String(idx);
            });
        }
        layer.addTo(propertyMapMarkersLayer);
        grp.entries.forEach(({ idx }) => markerByIdx.set(idx, layer));
    });

    if (propSelect) {
        propSelect.value = matchedSelectIdx >= 0 ? String(matchedSelectIdx) : "";
    }
    if (matchedSelectIdx >= 0 && markerByIdx.has(matchedSelectIdx)) {
        const targetLayer = markerByIdx.get(matchedSelectIdx);
        if (targetLayer && typeof targetLayer.openPopup === "function") {
            targetLayer.openPopup();
        }
    }

    if (unavailEl) {
        unavailEl.replaceChildren();
        if (unavailNames.length > 0) {
            unavailEl.appendChild(
                createTextElement("p", "", `Properties without coordinates (${unavailNames.length}): ${unavailNames.join("; ")}`)
            );
            unavailEl.hidden = false;
        } else {
            unavailEl.hidden = true;
        }
    }

    const totalMatching = recommendationState
        && recommendationState.providerCoverage
        && Number.isInteger(recommendationState.providerCoverage.total_retained)
        ? recommendationState.providerCoverage.total_retained
        : null;
    const totalSuffix = totalMatching !== null ? ` (${totalMatching} total matching)` : "";
    const countsSummary = `Displayed: ${lastMappedItems.length}${totalSuffix} · Property/project: ${projectMappedCount} · Approximate locality: ${approxMappedCount} · Unavailable: ${unavailNames.length}`;

    if (bounds.length > 0) {
        map.fitBounds(bounds, { padding: [24, 24], maxZoom: 15 });
        setMapStatus(countsSummary);
    } else {
        setMapStatus(`No properties with resolved coordinates in the current batch. ${countsSummary}`);
    }
    return count;
}

function requestCurrentLocation(onSuccess, onError) {
    if (typeof navigator === "undefined" || !navigator.geolocation) {
        const msg = "Browser geolocation is unavailable.";
        setMapStatus(msg, true);
        if (onError) onError(msg);
        return;
    }
    setMapStatus("Requesting your current location...");
    navigator.geolocation.getCurrentPosition(
        (pos) => {
            userOriginCoords = {
                latitude: pos.coords.latitude,
                longitude: pos.coords.longitude,
            };
            setMapStatus("Current location set.");
            if (onSuccess) onSuccess(userOriginCoords);
        },
        (err) => {
            const msg = err && err.code === 1
                ? "Location permission denied. You can enter a starting address manually."
                : "Unable to determine your current location.";
            setMapStatus(msg, true);
            if (onError) onError(msg);
        },
        { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 }
    );
}

async function calculateAndRenderRoute(destLat, destLon, precision = "unknown") {
    if (!userOriginCoords) {
        setMapStatus("Please set your current location or starting coordinates first.", true);
        return null;
    }
    const modeEl = document.getElementById("map-travel-mode");
    const mode = modeEl ? modeEl.value : "driving";
    try {
        const res = await fetch("/api/location/route", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                origin_lat: userOriginCoords.latitude,
                origin_lon: userOriginCoords.longitude,
                dest_lat: destLat,
                dest_lon: destLon,
                travel_mode: mode,
                destination_precision: precision,
            }),
        });
        if (!res.ok) {
            setMapStatus("Routing service unavailable right now.", true);
            return null;
        }
        const data = await res.json();
        const route = data && data.route;
        if (route && propertyMapRouteLayer && typeof window.L !== "undefined") {
            propertyMapRouteLayer.clearLayers();
            if (Array.isArray(route.geometry) && route.geometry.length > 0) {
                window.L.polyline(route.geometry, { weight: 4 }).addTo(propertyMapRouteLayer);
            }
        }
        const summaryEl = document.getElementById("map-route-summary");
        if (summaryEl && route) {
            summaryEl.replaceChildren();
            summaryEl.appendChild(
                createTextElement(
                    "p",
                    "",
                    `${route.travel_mode.toUpperCase()}: ${route.distance_km} km · ~${route.duration_minutes} min (${route.attribution})`
                )
            );
            if (route.destination_precision === "locality" || route.destination_precision === "approximate" || route.destination_precision === "unknown") {
                summaryEl.appendChild(
                    createTextElement(
                        "p",
                        "map-approx-caveat",
                        "Note: destination coordinates are approximate (locality-level), not an exact apartment pin."
                    )
                );
            }
            const navHref = safeListingUrl(route.external_navigation_url);
            if (navHref) {
                const a = createTextElement("a", "card-btn", "Open in OpenStreetMap");
                a.href = navHref;
                a.target = "_blank";
                a.rel = "noopener noreferrer";
                summaryEl.appendChild(a);
            }
            summaryEl.hidden = false;
        }
        return route;
    } catch (err) {
        setMapStatus("Unable to calculate route.", true);
        return null;
    }
}

const mapPropSelectEl = document.getElementById("map-property-select");
if (mapPropSelectEl && typeof mapPropSelectEl.addEventListener === "function") {
    mapPropSelectEl.addEventListener("change", () => {
        const idx = mapPropSelectEl.value !== "" ? Number(mapPropSelectEl.value) : -1;
        const item = idx >= 0 && idx < lastMappedItems.length ? lastMappedItems[idx] : null;
        selectedMapPropertyKey = item ? getMapItemKey(item) : null;
    });
}
const mapCalcRouteBtn = document.getElementById("map-calc-route-btn");
if (mapCalcRouteBtn) {
    mapCalcRouteBtn.addEventListener("click", () => {
        const propSelect = document.getElementById("map-property-select");
        const originInput = document.getElementById("map-origin-input");
        if (originInput && originInput.value && originInput.value.includes(",")) {
            const parts = originInput.value.split(",").map((p) => Number(p.trim()));
            if (parts.length >= 2 && Number.isFinite(parts[0]) && Number.isFinite(parts[1])) {
                userOriginCoords = { latitude: parts[0], longitude: parts[1] };
            }
        }
        const idx = propSelect && propSelect.value !== "" ? Number(propSelect.value) : 0;
        const targetItem = lastMappedItems[idx];
        if (!targetItem || !Number.isFinite(Number(targetItem.latitude)) || !Number.isFinite(Number(targetItem.longitude))) {
            setMapStatus("Please select a property with resolved coordinates.", true);
            return;
        }
        calculateAndRenderRoute(
            Number(targetItem.latitude),
            Number(targetItem.longitude),
            targetItem.location_precision || "approximate"
        );
    });
}
const mapUseLocBtn = document.getElementById("map-use-location-btn");
if (mapUseLocBtn) {
    mapUseLocBtn.addEventListener("click", () => requestCurrentLocation());
}
const mapClearRouteBtn = document.getElementById("map-clear-route-btn");
if (mapClearRouteBtn) {
    mapClearRouteBtn.addEventListener("click", () => {
        if (propertyMapRouteLayer) propertyMapRouteLayer.clearLayers();
        const summaryEl = document.getElementById("map-route-summary");
        if (summaryEl) summaryEl.hidden = true;
    });
}
