// SPDX-License-Identifier: AGPL-3.0-or-later

"use strict";

(() => {
  const MAX_PROMPT_CHARS = 8_000;
  const MAX_RESPONSE_CHARS = 96_000;
  const MAX_REQUEST_MESSAGE_CHARS = 12_000;
  const MAX_REQUEST_MESSAGES = 32;
  const MAX_REQUEST_CHARS = 48_000;
  const MAX_REQUEST_BYTES = 120 * 1024;
  const MAX_STORED_MESSAGES = 64;
  const MAX_LINKS = 60;
  const MAX_LINKS_CHARS = 8_000;
  const MAX_JSON_BYTES = 256 * 1024;
  const MAX_SSE_BYTES = 5 * 1024 * 1024;
  const MAX_SSE_LINE_CHARS = 256 * 1024;
  const MAX_SSE_EVENT_CHARS = 256 * 1024;
  const API_TIMEOUT_MS = 15_000;
  const CHAT_TIMEOUT_MS = 20 * 60 * 1000;
  // The server sends something at least every 12 seconds, so longer silence means the
  // connection is dead even if the browser has not noticed.
  const STREAM_SILENCE_MS = 30 * 1000;
  const FIRST_WORD_MS = 20 * 1000;
  // An answer that is already there comes back at once. If not, the browser may be
  // reusing a connection that died, so give up on it soon, but be patient with a slow
  // network after a few tries.
  const RESUME_WORD_MS = [3_000, 5_000, 8_000, 12_000];
  // After the page was out of view, a connection gets this long to show it survived.
  const WAKE_SILENCE_MS = 4 * 1000;
  const RECONNECT_DELAYS_MS = [500, 1_000, 2_000, 4_000, 8_000];
  const RECONNECT_LIMIT_MS = 2 * 60 * 1000;
  const STORED_ANSWER_KEY = "kevinbellm-answer";
  const STORED_MODE_KEY = "kevinbellm-mode";
  // Exactly one is chosen. Each one's hint, and what it asks of the server.
  const MODES = {
    fast: { hint: "Fast answers right away.", request: { reasoning: false, fast: true } },
    think: {
      hint: "Think reasons first, so the answer starts later.",
      request: { reasoning: true, fast: false },
    },
  };

  class StreamEventError extends Error {
    constructor(message) {
      super(message);
      this.name = "StreamEventError";
    }
  }

  // The server could not be reached for a while. It may still have the answer.
  class ConnectionLostError extends Error {}

  // The server was reached and no longer has the answer.
  class AnswerGoneError extends Error {}

  const elements = {
    startupScreen: document.getElementById("startupScreen"),
    appShell: document.getElementById("appShell"),
    sidebar: document.getElementById("sidebar"),
    sidebarToggle: document.getElementById("sidebarToggle"),
    sidebarClose: document.getElementById("sidebarClose"),
    sidebarScrim: document.getElementById("sidebarScrim"),
    newChatButton: document.getElementById("newChatButton"),
    headerNewChat: document.getElementById("headerNewChat"),
    undoNotice: document.getElementById("undoNotice"),
    undoButton: document.getElementById("undoButton"),
    accountName: document.getElementById("accountName"),
    accountEmail: document.getElementById("accountEmail"),
    accountAvatar: document.getElementById("accountAvatar"),
    changePasswordButton: document.getElementById("changePasswordButton"),
    logoutButton: document.getElementById("logoutButton"),
    modeChoice: document.getElementById("modeChoice"),
    composerNote: document.getElementById("composerNote"),
    modelSelect: document.getElementById("modelSelect"),
    modelMeta: document.getElementById("modelMeta"),
    recommendedBadge: document.getElementById("recommendedBadge"),
    modelPicker: document.getElementById("modelPicker"),
    modelOnly: document.getElementById("modelOnly"),
    modelOnlyName: document.getElementById("modelOnlyName"),
    chooseModelHint: document.getElementById("chooseModelHint"),
    modelsRetry: document.getElementById("modelsRetry"),
    chatMain: document.getElementById("chatMain"),
    chatScroll: document.getElementById("chatScroll"),
    emptyState: document.getElementById("emptyState"),
    messages: document.getElementById("messages"),
    streamAnnouncement: document.getElementById("streamAnnouncement"),
    appNotice: document.getElementById("appNotice"),
    composerForm: document.getElementById("composerForm"),
    promptInput: document.getElementById("promptInput"),
    sendButton: document.getElementById("sendButton"),
    stopButton: document.getElementById("stopButton"),
    passwordDialog: document.getElementById("passwordDialog"),
    passwordDialogClose: document.getElementById("passwordDialogClose"),
    passwordForm: document.getElementById("passwordForm"),
    currentPassword: document.getElementById("currentPassword"),
    newPassword: document.getElementById("newPassword"),
    confirmPassword: document.getElementById("confirmPassword"),
    passwordMessage: document.getElementById("passwordMessage"),
    passwordCancel: document.getElementById("passwordCancel"),
    passwordSubmit: document.getElementById("passwordSubmit"),
  };

  const state = {
    csrfToken: "",
    user: null,
    models: [],
    defaultModel: "",
    messages: [],
    isGenerating: false,
    activeController: null,
    // The answer the server may still be holding for this page.
    answer: null,
    retryButton: null,
    // The conversation before a new one was started, for Undo.
    previous: null,
    stopRequested: false,
    timeoutFired: false,
    passwordBusy: false,
    mode: "think",
  };

  // The server needs it for "today" and to tell same-named towns apart. The pattern is
  // the server's own, so an unusual browser value is left out instead of refused.
  function deviceTimeZone() {
    try {
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      return /^[A-Za-z0-9_+\-/]{1,64}$/.test(zone || "") ? zone : "";
    } catch {
      return "";
    }
  }

  function setComposerHint(text) {
    elements.composerNote.textContent = text;
    elements.composerNote.hidden = !text;
  }

  function setMode(mode) {
    state.mode = mode;
    for (const option of elements.modeChoice.querySelectorAll("input")) {
      option.checked = option.value === mode;
    }
    setComposerHint(MODES[mode].hint);
  }

  // The choice stays on this device. A first visit starts with Think.
  function storedMode() {
    try {
      const mode = window.localStorage.getItem(STORED_MODE_KEY);
      return Object.hasOwn(MODES, mode) ? mode : "think";
    } catch {
      return "think";
    }
  }

  function chooseMode(mode) {
    setMode(mode);
    try {
      window.localStorage.setItem(STORED_MODE_KEY, mode);
    } catch {
      // Storage can be blocked. The choice then lasts until the page closes.
    }
  }

  function createElement(tagName, className, text) {
    const node = document.createElement(tagName);
    if (className) {
      node.className = className;
    }
    if (text !== undefined) {
      node.textContent = text;
    }
    return node;
  }

  function boundedText(value, maxLength = 500) {
    return typeof value === "string" ? value.slice(0, maxLength) : "";
  }

  function redirectToLogin() {
    window.location.replace("./login.html");
  }

  function showNotice(text) {
    elements.appNotice.textContent = boundedText(text, 700);
    elements.appNotice.hidden = false;
  }

  function clearNotice() {
    elements.appNotice.textContent = "";
    elements.appNotice.hidden = true;
  }

  function showFatalStartup(text) {
    elements.startupScreen.replaceChildren();
    const mark = document.createElement("img");
    mark.src = "mark.svg";
    mark.width = 52;
    mark.height = 52;
    mark.alt = "";
    const message = createElement("p", "startup-error", boundedText(text, 500));
    const retry = createElement("button", "primary-button", "Try again");
    retry.type = "button";
    retry.addEventListener("click", () => window.location.reload());
    elements.startupScreen.append(mark, message, retry);
  }

  async function fetchWithTimeout(url, options, timeoutMs = API_TIMEOUT_MS) {
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await fetch(url, { ...options, signal: controller.signal });
    } finally {
      window.clearTimeout(timeoutId);
    }
  }

  async function readTextBounded(response, byteLimit) {
    const declaredLength = Number(response.headers.get("Content-Length"));
    if (Number.isFinite(declaredLength) && declaredLength > byteLimit) {
      throw new Error("The server returned an unexpectedly large response.");
    }

    if (!response.body) {
      const fallbackText = await response.text();
      if (new Blob([fallbackText]).size > byteLimit) {
        throw new Error("The server returned an unexpectedly large response.");
      }
      return fallbackText;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let totalBytes = 0;
    let output = "";
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) {
          break;
        }
        totalBytes += value.byteLength;
        if (totalBytes > byteLimit) {
          await reader.cancel();
          throw new Error("The server returned an unexpectedly large response.");
        }
        output += decoder.decode(value, { stream: true });
      }
      output += decoder.decode();
      return output;
    } finally {
      reader.releaseLock();
    }
  }

  async function readJsonBounded(response, byteLimit = MAX_JSON_BYTES) {
    const text = await readTextBounded(response, byteLimit);
    if (!text) {
      return {};
    }
    try {
      return JSON.parse(text);
    } catch {
      throw new Error("The server returned an unreadable response.");
    }
  }

  function apiError(status, data, fallback) {
    if (status === 401) {
      return "Your session has expired. Please sign in again.";
    }
    if (status === 403) {
      return "This request was not authorized. Refresh the page and sign in again.";
    }
    if (status === 429) {
      return "The service is receiving too many requests. Please wait and try again.";
    }
    const serverMessage = typeof data.message === "string"
      ? data.message
      : (typeof data.detail === "string" ? data.detail : "");
    return boundedText(serverMessage, 500) || fallback;
  }

  async function loadSession() {
    const response = await fetchWithTimeout("/api/auth/session", {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "Accept": "application/json" },
    });

    if (response.status === 401) {
      redirectToLogin();
      return false;
    }
    const data = await readJsonBounded(response, 32 * 1024);
    if (!response.ok) {
      throw new Error(apiError(response.status, data, "The authenticated session could not be checked."));
    }
    if (data.authenticated !== true) {
      redirectToLogin();
      return false;
    }
    if (typeof data.csrf_token !== "string" || data.csrf_token.length < 8 || data.csrf_token.length > 1024) {
      throw new Error("The authenticated session did not include a valid request token.");
    }

    state.csrfToken = data.csrf_token;
    state.user = data.user && typeof data.user === "object" ? data.user : {};
    populateAccount(state.user);
    return true;
  }

  function populateAccount(user) {
    const name = boundedText(user.name, 120).trim();
    const email = boundedText(user.email, 254).trim();
    const displayName = name || email || "Authorized user";
    elements.accountName.textContent = displayName;
    elements.accountEmail.textContent = name ? email : "Private account";
    elements.accountAvatar.textContent = Array.from(displayName)[0]?.toLocaleUpperCase() || "U";
  }

  function normalizeModel(rawModel) {
    if (!rawModel || typeof rawModel !== "object") {
      return null;
    }
    const id = boundedText(rawModel.id, 300).trim();
    if (!id) {
      return null;
    }
    return {
      id,
      name: boundedText(rawModel.name, 300).trim() || id,
      size: typeof rawModel.size === "number" && rawModel.size >= 0 ? rawModel.size : null,
      parameterSize: boundedText(rawModel.parameter_size, 100).trim(),
      quantization: boundedText(rawModel.quantization, 100).trim(),
      recommended: rawModel.recommended === true,
    };
  }

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes <= 0) {
      return "";
    }
    const units = ["B", "KB", "MB", "GB", "TB"];
    const unitIndex = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
    const value = bytes / (1024 ** unitIndex);
    return `${value >= 10 || unitIndex === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[unitIndex]}`;
  }

  function selectedModel() {
    return state.models.find((model) => model.id === elements.modelSelect.value) || null;
  }

  function updateModelDetails() {
    const model = selectedModel();
    elements.recommendedBadge.hidden = !model?.recommended;
    if (!model) {
      updateSendButton();
      return;
    }
    const details = [model.parameterSize, model.quantization, formatBytes(model.size)].filter(Boolean);
    elements.modelMeta.textContent = details.length > 0
      ? details.join(" · ")
      : "Installed on the private host";
    updateSendButton();
  }

  // With exactly one model there is nothing to choose, so its name stands in for
  // the menu. The menu keeps its value either way: selectedModel() reads it.
  function updateModelPicker() {
    const onlyModel = state.models.length === 1 ? state.models[0] : null;
    elements.appShell.classList.toggle("one-model", Boolean(onlyModel));
    elements.modelPicker.hidden = Boolean(onlyModel);
    elements.chooseModelHint.hidden = Boolean(onlyModel);
    elements.modelOnly.hidden = !onlyModel;
    elements.modelOnlyName.textContent = onlyModel?.name || "";
  }

  async function loadModels() {
    const priorSelection = elements.modelSelect.value;
    elements.modelsRetry.hidden = true;
    elements.modelSelect.disabled = true;
    elements.modelMeta.textContent = "Checking the local model service…";

    try {
      const response = await fetchWithTimeout("/api/models", {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Accept": "application/json" },
      });
      if (response.status === 401) {
        redirectToLogin();
        return;
      }
      const data = await readJsonBounded(response);
      if (!response.ok) {
        throw new Error(apiError(response.status, data, "Installed models could not be loaded."));
      }

      const rawModels = Array.isArray(data.models) ? data.models.slice(0, 200) : [];
      const uniqueIds = new Set();
      state.models = rawModels
        .map(normalizeModel)
        .filter((model) => model && !uniqueIds.has(model.id) && uniqueIds.add(model.id));
      state.defaultModel = boundedText(data.default_model, 300).trim();
      updateModelPicker();
      elements.modelSelect.replaceChildren();

      if (state.models.length === 0) {
        const option = createElement("option", "", "No installed models found");
        option.value = "";
        elements.modelSelect.append(option);
        elements.modelMeta.textContent = "Install a model on the host, then retry.";
        elements.modelsRetry.hidden = false;
        updateSendButton();
        return;
      }

      for (const model of state.models) {
        const label = model.recommended ? `${model.name} — Recommended` : model.name;
        const option = createElement("option", "", label);
        option.value = model.id;
        elements.modelSelect.append(option);
      }

      const preferred = state.models.find((model) => model.id === priorSelection)
        || state.models.find((model) => model.id === state.defaultModel)
        || state.models.find((model) => model.recommended)
        || state.models[0];
      elements.modelSelect.value = preferred.id;
      elements.modelSelect.disabled = state.isGenerating;
      updateModelDetails();
    } catch (error) {
      state.models = [];
      updateModelPicker();
      elements.modelSelect.replaceChildren();
      const option = createElement("option", "", "Models unavailable");
      option.value = "";
      elements.modelSelect.append(option);
      elements.modelMeta.textContent = error instanceof DOMException && error.name === "AbortError"
        ? "Model service timed out."
        : boundedText(error instanceof Error ? error.message : "Models could not be loaded.", 250);
      elements.modelsRetry.hidden = false;
      updateSendButton();
    }
  }

  function resizePrompt() {
    elements.promptInput.style.height = "auto";
    elements.promptInput.style.height = `${Math.min(elements.promptInput.scrollHeight, 190)}px`;
  }

  function updateSendButton() {
    const hasPrompt = elements.promptInput.value.trim().length > 0;
    const hasModel = Boolean(selectedModel());
    elements.sendButton.disabled = state.isGenerating || !hasPrompt || !hasModel;
  }

  function setGenerating(isGenerating) {
    state.isGenerating = isGenerating;
    elements.messages.setAttribute("aria-busy", String(isGenerating));
    elements.modelSelect.disabled = isGenerating || state.models.length === 0;
    elements.sendButton.hidden = isGenerating;
    elements.stopButton.hidden = !isGenerating;
    elements.stopButton.disabled = false;
    updateSendButton();
  }

  function openSidebar() {
    document.body.classList.add("sidebar-open");
    elements.sidebarToggle.setAttribute("aria-expanded", "true");
    elements.sidebarScrim.tabIndex = 0;
    elements.sidebarClose.focus();
  }

  function closeSidebar(restoreFocus = false) {
    document.body.classList.remove("sidebar-open");
    elements.sidebarToggle.setAttribute("aria-expanded", "false");
    elements.sidebarScrim.tabIndex = -1;
    if (restoreFocus) {
      elements.sidebarToggle.focus();
    }
  }

  // A new question starts at the end of the conversation. The page then moves with the
  // answer until its first line is at the top, and stays there, so that a finished answer
  // reads from its start. A reader who scrolls away is left where they are.
  let scrollFrame = null;
  let endPending = false;
  let movesWithAnswer = false;
  let lastPosition = 0;
  let readerMoved = false;
  let readerMovedAt = -Infinity;
  const READER_PAUSE_MS = 300;

  // "end", "start" of the last answer, or "" for anywhere else.
  let place = "";
  let conversationSize = "";

  function measureConversation() {
    return `${elements.chatScroll.clientWidth}x${elements.chatScroll.clientHeight}`;
  }

  function endPosition() {
    return elements.chatScroll.scrollHeight - elements.chatScroll.clientHeight;
  }

  // Until an answer fills the page, its start can't be at the top, and this is the end.
  function startPosition() {
    const last = elements.messages.lastElementChild;
    if (!last?.classList.contains("message-assistant")) {
      return endPosition();
    }
    const above = last.getBoundingClientRect().top - elements.chatScroll.getBoundingClientRect().top;
    return Math.min(elements.chatScroll.scrollTop + above, endPosition());
  }

  function moveTo(position) {
    elements.chatScroll.scrollTop = position;
    lastPosition = elements.chatScroll.scrollTop;
    conversationSize = measureConversation();
  }

  function scrollConversation(toEnd = false) {
    endPending = endPending || toEnd;
    if (scrollFrame !== null) {
      return;
    }
    scrollFrame = window.requestAnimationFrame(() => {
      scrollFrame = null;
      if (endPending) {
        moveTo(endPosition());
        movesWithAnswer = true;
        readerMoved = false;
      } else if (movesWithAnswer && performance.now() - readerMovedAt > READER_PAUSE_MS) {
        // A finger that only brushed the page leaves it about where it was.
        movesWithAnswer = !readerMoved
          || Math.abs(elements.chatScroll.scrollTop - lastPosition) < 24;
        readerMoved = false;
        if (movesWithAnswer) {
          moveTo(startPosition());
        }
      }
      endPending = false;
      notePlace();
    });
  }

  function noteReaderMoved() {
    readerMoved = true;
    readerMovedAt = performance.now();
  }

  function noteScroll() {
    // A page that was flicked keeps going after the finger is gone.
    if (performance.now() - readerMovedAt < READER_PAUSE_MS) {
      readerMovedAt = performance.now();
    }
    notePlace();
  }

  function notePlace() {
    // Between a new size and keepPlace, the position still belongs to the old size.
    if (measureConversation() !== conversationSize) {
      return;
    }
    const position = elements.chatScroll.scrollTop;
    if (endPosition() - position < 24) {
      place = "end";
    } else {
      place = Math.abs(startPosition() - position) < 4 ? "start" : "";
    }
  }

  // A longer draft, a notice, the keyboard, or turning the phone changes the size of the
  // conversation. Whoever was at its last line, or at the start of the answer, still is.
  function keepPlace() {
    const reading = performance.now() - readerMovedAt < READER_PAUSE_MS;
    if (place && !reading && !elements.messages.hidden) {
      moveTo(place === "end" ? endPosition() : startPosition());
    } else {
      conversationSize = measureConversation();
    }
  }

  // The keyboard covers half of a phone, so there it opens only for a tap in the box.
  const touchScreen = window.matchMedia("(pointer: coarse)");

  function focusPrompt() {
    if (!touchScreen.matches) {
      elements.promptInput.focus();
    }
  }

  function revealMessages() {
    elements.emptyState.hidden = true;
    elements.messages.hidden = false;
    elements.headerNewChat.hidden = false;
  }

  function renderUserMessage(content) {
    revealMessages();
    const article = createElement("article", "message message-user");
    article.setAttribute("aria-label", "You said");
    const avatar = createElement("span", "message-avatar", "You");
    avatar.setAttribute("aria-hidden", "true");
    const body = createElement("div", "message-body");
    const label = createElement("div", "message-label", "You");
    const text = createElement("p", "message-text", content);
    body.append(label, text);
    article.append(avatar, body);
    elements.messages.append(article);
    scrollConversation(true);
    return text;
  }

  function renderAssistantMessage(model) {
    const article = createElement("article", "message message-assistant is-streaming");
    article.setAttribute("aria-label", "Assistant response");
    const avatar = createElement("span", "message-avatar");
    avatar.setAttribute("aria-hidden", "true");
    const mark = document.createElement("img");
    mark.src = "mark.svg";
    mark.width = 23;
    mark.height = 23;
    mark.alt = "";
    avatar.append(mark);

    const body = createElement("div", "message-body");
    const label = createElement("div", "message-label");
    label.append(createElement("span", "", "Assistant"));
    const modelLabel = createElement("span", "message-model", model?.name || model?.id || "Local model");
    label.append(modelLabel);
    const activityList = createElement("div", "activity-list");
    activityList.setAttribute("aria-live", "polite");
    // A div, not a p: the finished answer is re-rendered as Markdown blocks,
    // and lists or code blocks cannot legally nest inside a paragraph.
    const text = createElement("div", "message-text");
    text.setAttribute("aria-live", "off");
    const textNode = document.createTextNode("");
    text.append(textNode);
    body.append(label, activityList, text);
    article.append(avatar, body);
    elements.messages.append(article);
    scrollConversation(true);

    return {
      article,
      body,
      modelLabel,
      activityList,
      statusItem: null,
      textElement: text,
      textNode,
      content: "",
    };
  }

  function setAssistantStatus(view, message) {
    const safeMessage = boundedText(message, 350).trim();
    if (!safeMessage) {
      return;
    }
    if (!view.statusItem) {
      view.statusItem = createElement("div", "activity-item is-status");
      view.statusItem.append(createElement("span", "activity-icon"), createElement("span", ""));
      view.activityList.append(view.statusItem);
    }
    view.statusItem.lastElementChild.textContent = safeMessage;
    scrollConversation();
  }

  function clearAssistantStatus(view) {
    view.statusItem?.remove();
    view.statusItem = null;
  }

  function finishAssistantActivity(view) {
    clearAssistantStatus(view);
    if (!view.activityList.hasChildNodes()) {
      view.activityList.remove();
    }
    view.article.classList.remove("is-streaming");
  }

  function addMessageError(view, message) {
    const errorNote = createElement("p", "message-error-note", boundedText(message, 700));
    view.body.append(errorNote);
    scrollConversation(true);
  }

  function addStoppedNote(view) {
    view.body.append(createElement("p", "message-stopped-note", "Generation stopped. Partial output was not added to the next request’s context."));
    scrollConversation();
  }

  // markdown.js is a separate deferred script. Destructuring it here would make
  // a failed load a top-level TypeError that aborts the rest of this file and
  // leaves an inert page. Degrading instead keeps the workspace usable: answers
  // stay readable as the plain streamed text, and the citation card is dropped
  // rather than rendered through an unvetted URL check.
  const markdown = globalThis.kevinbellmMarkdown ?? null;

  function renderMarkdownInto(view, text) {
    if (!markdown) {
      return;
    }
    let rendered;
    try {
      rendered = markdown.renderMarkdown(text);
    } catch {
      // Any parser surprise must never cost the user their answer.
      return;
    }
    view.textElement.replaceChildren(rendered);
    view.textElement.classList.add("is-rendered");
  }

  function renderSources(view, sources) {
    if (!Array.isArray(sources) || !markdown) {
      return;
    }
    const safeSources = sources.slice(0, 20).map((source) => {
      if (!source || typeof source !== "object") {
        return null;
      }
      const url = markdown.safeExternalUrl(source.url);
      if (!url) {
        return null;
      }
      return {
        url,
        title: boundedText(source.title, 240).trim() || new URL(url).hostname,
      };
    }).filter(Boolean);
    if (safeSources.length === 0) {
      return;
    }

    const block = createElement("section", "sources-block");
    block.setAttribute("aria-label", "Sources");
    block.append(createElement("h3", "sources-title", "Sources"));
    const list = createElement("ul", "sources-list");
    for (const source of safeSources) {
      const item = document.createElement("li");
      const link = createElement("a", "source-link");
      link.href = source.url;
      link.target = "_blank";
      link.rel = "external noopener noreferrer";
      link.append(createElement("span", "", source.title), createElement("span", "", "↗"));
      item.append(link);
      list.append(item);
    }
    block.append(list);
    view.body.append(block);
  }

  // The server opens only pages that the user named or that a lookup returned. It keeps
  // no conversation, and the request leaves old messages out, so their addresses go along.
  function conversationLinks(messages) {
    const links = new Set();
    let room = MAX_LINKS_CHARS;
    for (const message of messages.slice().reverse()) {
      const found = message.role === "user"
        ? message.content.split(/\s+/).filter((word) => /[^\s.]\.\p{L}{2}/u.test(word))
        : message.links || [];
      for (const link of found) {
        if (links.size < MAX_LINKS && link.length <= Math.min(room, 2_048) && !links.has(link)) {
          links.add(link);
          room -= link.length;
        }
      }
    }
    return [...links];
  }

  function buildBoundedRequest(allMessages, modelId, mode) {
    const selected = [];
    let charCount = 0;
    let wasTrimmed = false;
    for (let index = allMessages.length - 1; index >= 0; index -= 1) {
      const message = allMessages[index];
      if (!message || (message.role !== "user" && message.role !== "assistant")) {
        continue;
      }
      const rawContent = typeof message.content === "string" ? message.content : "";
      const content = boundedText(rawContent, MAX_REQUEST_MESSAGE_CHARS);
      if (!content) {
        wasTrimmed = true;
        continue;
      }
      if (content.length < rawContent.length) {
        wasTrimmed = true;
      }
      let reasoningContent = "";
      if (message.role === "assistant" && typeof message.reasoning_content === "string") {
        const rawReasoning = message.reasoning_content;
        // The end of a trace contains the settled plan/conclusion and is more
        // useful than its discarded opening if the context budget is tight.
        reasoningContent = rawReasoning.slice(-MAX_REQUEST_MESSAGE_CHARS);
        if (reasoningContent.length < rawReasoning.length) {
          wasTrimmed = true;
        }
      }
      if (selected.length >= MAX_REQUEST_MESSAGES || charCount + content.length > MAX_REQUEST_CHARS) {
        wasTrimmed = true;
        break;
      }
      const reasoningRoom = MAX_REQUEST_CHARS - charCount - content.length;
      if (reasoningContent.length > reasoningRoom) {
        reasoningContent = reasoningRoom > 0 ? reasoningContent.slice(-reasoningRoom) : "";
        wasTrimmed = true;
      }
      const selectedMessage = { role: message.role, content };
      if (reasoningContent) {
        selectedMessage.reasoning_content = reasoningContent;
      }
      selected.push(selectedMessage);
      charCount += content.length + reasoningContent.length;
    }
    selected.reverse();
    if (selected.length < allMessages.length) {
      wasTrimmed = true;
    }

    const request = { model: modelId, messages: selected, ...MODES[mode].request };
    const timeZone = deviceTimeZone();
    if (timeZone) {
      request.time_zone = timeZone;
    }
    const links = conversationLinks(allMessages);
    if (links.length > 0) {
      request.links = links;
    }
    const byteLength = () => new TextEncoder().encode(JSON.stringify(request)).byteLength;
    while (byteLength() > MAX_REQUEST_BYTES && selected.length > 1) {
      selected.shift();
      wasTrimmed = true;
    }
    if (byteLength() > MAX_REQUEST_BYTES) {
      throw new Error("The message is too large to send safely.");
    }
    return {
      request,
      wasTrimmed,
    };
  }

  async function consumeEventStream(response, onEvent, onBytes) {
    if (!response.body) {
      throw new Error("This browser could not open the streaming response.");
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let totalBytes = 0;
    let buffer = "";
    let eventName = "message";
    let dataLines = [];

    const dispatch = () => {
      if (dataLines.length === 0) {
        eventName = "message";
        return;
      }
      const rawData = dataLines.join("\n");
      dataLines = [];
      const dispatchedName = eventName;
      eventName = "message";
      if (rawData.length > MAX_SSE_EVENT_CHARS) {
        throw new Error("A streaming event exceeded the safe response limit.");
      }
      let payload;
      try {
        payload = JSON.parse(rawData);
      } catch {
        throw new Error("The model service sent an unreadable streaming event.");
      }
      const effectiveName = dispatchedName === "message" && typeof payload.type === "string"
        ? payload.type
        : dispatchedName;
      onEvent(effectiveName, payload);
    };

    const processLine = (rawLine) => {
      const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
      if (line === "") {
        dispatch();
        return;
      }
      if (line.startsWith(":")) {
        return;
      }
      const colonIndex = line.indexOf(":");
      const field = colonIndex === -1 ? line : line.slice(0, colonIndex);
      let value = colonIndex === -1 ? "" : line.slice(colonIndex + 1);
      if (value.startsWith(" ")) {
        value = value.slice(1);
      }
      if (field === "event") {
        eventName = value.slice(0, 80);
      } else if (field === "data") {
        dataLines.push(value);
      }
    };

    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) {
          break;
        }
        onBytes();
        totalBytes += value.byteLength;
        if (totalBytes > MAX_SSE_BYTES) {
          await reader.cancel();
          throw new Error("The streaming response exceeded the safe size limit.");
        }
        buffer += decoder.decode(value, { stream: true });
        if (buffer.length > MAX_SSE_LINE_CHARS && !buffer.includes("\n")) {
          await reader.cancel();
          throw new Error("A streaming line exceeded the safe response limit.");
        }

        let newlineIndex = buffer.indexOf("\n");
        while (newlineIndex !== -1) {
          processLine(buffer.slice(0, newlineIndex));
          buffer = buffer.slice(newlineIndex + 1);
          newlineIndex = buffer.indexOf("\n");
        }
      }
      // Whatever is left belongs to an event that the connection cut in half. Every
      // whole event ends in a blank line and is already handled.
    } catch (error) {
      await reader.cancel().catch(() => undefined);
      throw error;
    } finally {
      reader.releaseLock();
    }
  }

  function appendReasoning(view, thought) {
    if (!view.reasoningBlock) {
      const block = createElement("details", "reasoning-block");
      const summary = createElement("summary", "reasoning-summary", "Thinking…");
      block.append(summary);
      view.reasoningText = document.createTextNode("");
      const body = createElement("div", "reasoning-body");
      body.append(view.reasoningText);
      block.append(body);
      view.reasoningBlock = block;
      view.reasoningSummary = summary;
      // A sibling of the answer element, not a child: "done" and "reset"
      // both replace that element's children wholesale.
      view.body.insertBefore(block, view.textElement);
    }
    if (view.reasoningText.length < MAX_RESPONSE_CHARS) {
      view.reasoningText.appendData(thought);
    }
  }

  function restoreAnswer(view, payload) {
    // Everything the server has so far, in one piece. The parts this page already
    // showed are replaced in place, so an open Thinking box stays open.
    clearAssistantStatus(view);
    if (!payload.content) {
      setAssistantStatus(view, payload.status);
    }
    if (view.reasoningText) {
      view.reasoningText.data = "";
    }
    if (typeof payload.reasoning === "string" && payload.reasoning) {
      appendReasoning(view, payload.reasoning);
    }
    view.content = boundedText(payload.content, MAX_RESPONSE_CHARS);
    view.textNode.data = view.content;
    view.textElement.replaceChildren(view.textNode);
    view.textElement.classList.remove("is-rendered");
    scrollConversation();
  }

  function handleStreamEvent(view, eventName, payload, streamState) {
    if (!payload || typeof payload !== "object") {
      return;
    }
    switch (eventName) {
      case "snapshot":
        restoreAnswer(view, payload);
        break;
      case "status":
        setAssistantStatus(view, payload.message);
        break;
      case "delta": {
        const content = typeof payload.content === "string" ? payload.content : "";
        if (view.content.length + content.length > MAX_RESPONSE_CHARS) {
          throw new Error("The model response exceeded the safe display limit.");
        }
        // The status is about the wait, which ends with the first words.
        clearAssistantStatus(view);
        view.content += content;
        view.textNode.appendData(content);
        scrollConversation();
        break;
      }
      case "reasoning": {
        const thought = typeof payload.content === "string" ? payload.content : "";
        if (!thought) {
          break;
        }
        appendReasoning(view, thought);
        scrollConversation();
        break;
      }
      case "reset":
        // A tool round streamed a preamble that its own tool calls superseded.
        // Drop it so the next round's answer does not append to dead text.
        view.content = "";
        view.textNode.data = "";
        view.textElement.replaceChildren(view.textNode);
        view.textElement.classList.remove("is-rendered");
        break;
      case "done":
        streamState.done = true;
        if (view.reasoningSummary) {
          view.reasoningSummary.textContent = "Thought before answering";
        }
        if (typeof payload.content === "string") {
          if (payload.content.length > MAX_RESPONSE_CHARS) {
            throw new Error("The model response exceeded the safe display limit.");
          }
          // The streamed text was a plain live preview. Replace it with the
          // server's authoritative answer, then render that answer's Markdown.
          // state.messages keeps the raw text, so the model always sees back
          // exactly what it wrote.
          view.content = payload.content;
          view.textNode.data = payload.content;
          renderMarkdownInto(view, payload.content);
        }
        if (typeof payload.model === "string" && payload.model) {
          const matchingModel = state.models.find((model) => model.id === payload.model);
          view.modelLabel.textContent = matchingModel?.name || boundedText(payload.model, 300);
        }
        renderSources(view, payload.sources);
        view.links = (Array.isArray(payload.sources) ? payload.sources : [])
          .map((source) => source?.url)
          .filter((url) => typeof url === "string");
        // The finished text and its sources can be a little taller than the preview.
        scrollConversation();
        break;
      case "error":
        throw new StreamEventError(boundedText(payload.message, 700) || "The model service reported an error.");
      default:
        break;
    }
  }

  function friendlyChatError(error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      return "The model request was interrupted.";
    }
    if (error instanceof TypeError) {
      return "The private host could not be reached. Check the connection and try again.";
    }
    return boundedText(error instanceof Error ? error.message : "The model request failed.", 700);
  }

  // An answer belongs to the server until this page has all of it, so losing the
  // connection does not lose the answer. The page picks the id, which lets it ask again
  // even if the connection drops before the server's first word.
  function createAnswer(model, request) {
    return {
      id: Array.from(
        window.crypto.getRandomValues(new Uint8Array(16)),
        (byte) => byte.toString(16).padStart(2, "0"),
      ).join(""),
      model,
      request,
      asked: false,
      askedAgain: false,
      heard: false,
      visibleFor: 0,
      questionElement: null,
    };
  }

  // Only the id is stored, never any of the conversation. It lets the page find the
  // answer again after a reload, or after Android closed it in the background.
  function storeAnswerId(id) {
    try {
      if (id) {
        window.localStorage.setItem(STORED_ANSWER_KEY, id);
      } else {
        window.localStorage.removeItem(STORED_ANSWER_KEY);
      }
    } catch {
      // Storage can be blocked. Reconnecting without a reload still works.
    }
  }

  function storedAnswerId() {
    try {
      const id = window.localStorage.getItem(STORED_ANSWER_KEY) || "";
      return /^[0-9a-f]{32}$/.test(id) ? id : "";
    } catch {
      return "";
    }
  }

  // Tells the server to stop the answer, or to forget it once this page has it.
  function releaseAnswer(answer) {
    if (state.answer === answer) {
      state.answer = null;
    }
    // Another tab may have stored an answer of its own since.
    if (storedAnswerId() === answer.id) {
      storeAnswerId("");
    }
    void fetch(`/api/chat/${answer.id}`, {
      method: "DELETE",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "X-CSRF-Token": state.csrfToken },
      keepalive: true,
    }).catch(() => undefined);
  }

  function clearRetry() {
    state.retryButton?.remove();
    state.retryButton = null;
  }

  // Asks a question, or gets the rest of an answer that the server may still have.
  function askAgain(answer) {
    answer.setAside = false;
    answer.heard = false;
    answer.askedAgain = false;
    answer.visibleFor = 0;
    const view = renderAssistantMessage(answer.model);
    setAssistantStatus(view, "Connecting to the local model…");
    void runAnswer(answer, view);
  }

  function offerRetry(view, answer) {
    clearRetry();
    const button = createElement("button", "secondary-button message-retry", "Try again");
    button.type = "button";
    button.addEventListener("click", () => {
      if (state.isGenerating) {
        return;
      }
      clearRetry();
      view.article.remove();
      // The choice may have changed because of this failure, so the question goes out
      // with the one that is chosen now.
      const request = { ...answer.request, ...MODES[state.mode].request };
      const sameSettings =
        request.reasoning === answer.request.reasoning && request.fast === answer.request.fast;
      // If the server may still have the answer, ask for that one first. When it is
      // gone, or failed, the same question goes out again.
      const held = state.answer === answer && sameSettings;
      if (state.answer === answer && !held) {
        releaseAnswer(answer);
      }
      askAgain(held ? answer : createAnswer(answer.model, request));
    });
    state.retryButton = button;
    view.body.append(button);
    scrollConversation(true);
  }

  async function sendMessage() {
    if (state.isGenerating) {
      return;
    }
    clearNotice();
    const content = elements.promptInput.value.trim();
    const model = selectedModel();
    if (!model) {
      showNotice("Choose an installed model before sending a message.");
      elements.modelSelect.focus();
      return;
    }
    if (!content) {
      return;
    }
    if (content.length > MAX_PROMPT_CHARS) {
      showNotice(`Messages are limited to ${MAX_PROMPT_CHARS.toLocaleString()} characters.`);
      elements.promptInput.focus();
      return;
    }

    state.messages.push({ role: "user", content });
    let boundedRequest;
    try {
      boundedRequest = buildBoundedRequest(state.messages, model.id, state.mode);
    } catch (error) {
      state.messages.pop();
      showNotice(error instanceof Error ? error.message : "The message is too large to send safely.");
      elements.promptInput.focus();
      return;
    }
    if (state.answer) {
      releaseAnswer(state.answer);
    }
    forgetPrevious();
    clearRetry();
    renderUserMessage(content);
    elements.promptInput.value = "";
    if (touchScreen.matches) {
      // Sent with the keyboard's own key, which leaves the keyboard open over the answer.
      elements.promptInput.blur();
    }
    resizePrompt();
    const assistantView = renderAssistantMessage(model);
    setAssistantStatus(
      assistantView,
      boundedRequest.wasTrimmed ? "Sending the most recent conversation context…" : "Connecting to the local model…",
    );
    await runAnswer(createAnswer(model, boundedRequest.request), assistantView);
  }

  // Shows an answer that was still on its way when this page was reloaded or closed.
  async function pickUpStoredAnswer() {
    const id = storedAnswerId();
    if (!id || state.isGenerating || state.messages.length > 0) {
      return;
    }
    const answer = { ...createAnswer(selectedModel(), null), id, asked: true, heard: true };
    let response;
    try {
      response = await openAnswer(answer, new AbortController().signal);
    } catch (error) {
      if (error instanceof AnswerGoneError) {
        storeAnswerId("");
      }
      return;
    }
    if (!response) {
      return;
    }
    if (state.isGenerating || state.messages.length > 0) {
      await response.body?.cancel().catch(() => undefined);
      return;
    }
    answer.response = response;
    answer.questionElement = renderUserMessage("");
    await runAnswer(answer, renderAssistantMessage(answer.model));
  }

  async function runAnswer(answer, assistantView) {
    const controller = new AbortController();
    state.activeController = controller;
    state.answer = answer;
    state.stopRequested = false;
    state.timeoutFired = false;
    storeAnswerId(answer.id);
    setGenerating(true);

    try {
      if (!await followAnswer(answer, assistantView, controller.signal)) {
        return;
      }
      releaseAnswer(answer);
      if (!assistantView.content) {
        throw new Error("The model completed without returning any text.");
      }

      const assistantMessage = {
        role: "assistant",
        content: assistantView.content,
        links: assistantView.links || [],
      };
      const reasoningContent = assistantView.reasoningText?.data || "";
      if (reasoningContent) {
        assistantMessage.reasoning_content = reasoningContent.slice(-MAX_REQUEST_MESSAGE_CHARS);
      }
      state.messages.push(assistantMessage);
      if (state.messages.length > MAX_STORED_MESSAGES) {
        state.messages = state.messages.slice(-MAX_STORED_MESSAGES);
      }
      elements.streamAnnouncement.textContent = "Assistant response complete.";
    } catch (error) {
      if (answer.setAside) {
        return;
      }
      // A lost connection is the one failure after which the server may still have
      // the rest, so the answer stays there for Try again or a reload.
      if (!(error instanceof ConnectionLostError) && state.answer === answer) {
        releaseAnswer(answer);
      }
      if (assistantView.content) {
        renderMarkdownInto(assistantView, assistantView.content);
      }
      if (state.stopRequested) {
        addStoppedNote(assistantView);
        elements.streamAnnouncement.textContent = "Assistant generation stopped.";
      } else {
        if (state.timeoutFired) {
          addMessageError(assistantView, "The request reached the 20-minute safety limit and was stopped.");
          elements.streamAnnouncement.textContent = "Assistant request timed out.";
        } else {
          addMessageError(assistantView, answerError(error, assistantView));
          elements.streamAnnouncement.textContent = "Assistant request failed.";
        }
        if (answer.request) {
          offerRetry(assistantView, answer);
        }
      }
    } finally {
      finishAssistantActivity(assistantView);
      if (state.activeController === controller) {
        state.activeController = null;
      }
      state.stopRequested = false;
      state.timeoutFired = false;
      setGenerating(false);
      focusPrompt();
    }
  }

  function answerError(error, view) {
    const lost = error instanceof ConnectionLostError;
    if (!lost && !(error instanceof AnswerGoneError)) {
      return friendlyChatError(error);
    }
    const what = view.content
      ? "The connection dropped partway through this answer, so only the first part is here."
      : "The connection dropped before the answer arrived.";
    return lost
      ? `${what} KevinBeLLM can’t be reached right now.`
      : `${what} The rest is no longer on the server.`;
  }

  // Asks the question, or asks for an answer that is already on its way. Returns null
  // when the session has ended and the sign-in page is opening.
  async function openAnswer(answer, signal) {
    const resuming = answer.asked;
    answer.asked = true;
    const response = resuming
      ? await fetch(`/api/chat/${answer.id}`, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Accept": "text/event-stream" },
        signal,
      })
      : await fetch("/api/chat", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          "Accept": "text/event-stream",
          "Content-Type": "application/json",
          "X-CSRF-Token": state.csrfToken,
        },
        body: JSON.stringify({ ...answer.request, answer_id: answer.id }),
        signal,
      });

    if (response.status === 401) {
      redirectToLogin();
      return null;
    }
    if (resuming && response.status === 404) {
      throw new AnswerGoneError();
    }
    // 520 and up are Cloudflare's own: the tunnel to the server is down for a moment.
    if (response.status >= 520 || (resuming && (response.status === 429 || response.status >= 500))) {
      throw new ConnectionLostError();
    }
    if (!response.ok) {
      const errorData = await readJsonBounded(response, 64 * 1024).catch(() => ({}));
      throw new Error(apiError(response.status, errorData, `The model request failed (${response.status}).`));
    }
    const contentType = response.headers.get("Content-Type") || "";
    if (!contentType.toLowerCase().includes("text/event-stream")) {
      throw new Error("The model service returned a non-streaming response.");
    }
    return response;
  }

  // Reads the answer to its end, over as many connections as that takes.
  async function followAnswer(answer, view, signal) {
    const streamState = { done: false };
    let connection = null;
    let silentUntil = 0;
    let lostFor = 0;
    let attempt = 0;
    let connected = false;
    let lastTick = Date.now();
    let away = false;
    let endPause = () => undefined;

    const onBytes = () => {
      connected = true;
      lostFor = 0;
      silentUntil = Date.now() + STREAM_SILENCE_MS;
    };
    const onEvent = (eventName, payload) => {
      answer.heard = true;
      if (eventName === "snapshot" && answer.questionElement && payload && typeof payload === "object") {
        adoptQuestion(answer, view, payload);
      }
      try {
        handleStreamEvent(view, eventName, payload, streamState);
      } catch (error) {
        // A TypeError means a lost connection below, so do not let one out of here.
        throw error instanceof TypeError ? new Error("This browser could not show the answer.") : error;
      }
    };
    // Counts only time with the page in view. A phone in a pocket is not a timeout.
    const tick = () => {
      const now = Date.now();
      const elapsed = now - lastTick;
      lastTick = now;
      if (document.visibilityState === "hidden") {
        away = true;
        return;
      }
      answer.visibleFor += Math.min(elapsed, 1_500);
      lostFor += Math.min(elapsed, 1_500);
      if (answer.visibleFor > CHAT_TIMEOUT_MS && !signal.aborted) {
        state.timeoutFired = true;
        state.activeController?.abort();
        return;
      }
      if (away || elapsed > 5_000) {
        away = false;
        silentUntil = now + WAKE_SILENCE_MS;
      }
      if (now > silentUntil) {
        connection?.abort();
      }
    };
    const onReturn = () => {
      tick();
      if (document.visibilityState !== "hidden") {
        endPause();
      }
    };
    const onAbort = () => {
      connection?.abort();
      endPause();
    };
    const pause = (milliseconds) => new Promise((resolve) => {
      const timer = window.setTimeout(resolve, milliseconds);
      endPause = () => {
        window.clearTimeout(timer);
        resolve();
      };
    });

    const ticker = window.setInterval(tick, 1_000);
    document.addEventListener("visibilitychange", onReturn);
    window.addEventListener("online", onReturn);
    signal.addEventListener("abort", onAbort);
    try {
      while (true) {
        const openedAt = Date.now();
        connection = new AbortController();
        connected = false;
        silentUntil = openedAt + (answer.asked
          ? RESUME_WORD_MS[Math.min(attempt, RESUME_WORD_MS.length - 1)]
          : FIRST_WORD_MS);
        let gone = false;
        try {
          const response = answer.response || await openAnswer(answer, connection.signal);
          answer.response = null;
          if (!response) {
            return false;
          }
          await consumeEventStream(response, onEvent, onBytes);
          if (streamState.done) {
            return true;
          }
        } catch (error) {
          gone = error instanceof AnswerGoneError;
          const lost = gone
            || error instanceof TypeError
            || error instanceof ConnectionLostError
            || (error instanceof DOMException && connection.signal.aborted);
          if (signal.aborted || !lost) {
            throw error;
          }
        }
        if (gone) {
          // Nothing ever came back, so the question itself was lost on the way.
          if (answer.heard || answer.askedAgain || !answer.request) {
            throw new AnswerGoneError();
          }
          answer.askedAgain = true;
          answer.asked = false;
          continue;
        }
        if (lostFor > RECONNECT_LIMIT_MS) {
          throw new ConnectionLostError();
        }
        if (connected && Date.now() - openedAt > 10_000) {
          attempt = 0;
        }
        setAssistantStatus(view, "The connection dropped. Getting the answer back…");
        elements.streamAnnouncement.textContent = "The connection dropped. Reconnecting.";
        const delay = RECONNECT_DELAYS_MS[Math.min(attempt, RECONNECT_DELAYS_MS.length - 1)];
        attempt += 1;
        await pause(document.visibilityState === "hidden" ? 30_000 : delay);
        if (signal.aborted) {
          throw new DOMException("The request was stopped.", "AbortError");
        }
      }
    } finally {
      window.clearInterval(ticker);
      document.removeEventListener("visibilitychange", onReturn);
      window.removeEventListener("online", onReturn);
      signal.removeEventListener("abort", onAbort);
    }
  }

  // After a reload the server is the only one who still knows what was asked.
  function adoptQuestion(answer, view, payload) {
    const question = boundedText(payload.question, MAX_REQUEST_MESSAGE_CHARS);
    const modelId = boundedText(payload.model, 300);
    answer.questionElement.textContent = question;
    answer.questionElement = null;
    answer.model = state.models.find((model) => model.id === modelId) || answer.model;
    answer.request = {
      model: modelId,
      messages: [{ role: "user", content: question }],
      ...MODES[state.mode].request,
    };
    view.modelLabel.textContent = answer.model?.name || modelId;
    state.messages = [{ role: "user", content: question }];
  }

  function stopGeneration() {
    if (!state.activeController) {
      return;
    }
    state.stopRequested = true;
    elements.stopButton.disabled = true;
    state.activeController.abort();
  }

  // Starts over with one tap. A stray tap loses nothing: until the next question goes
  // out, Undo brings everything back, also an answer that was still being written.
  function newConversation() {
    if (state.messages.length > 0) {
      forgetPrevious();
      const controller = state.activeController;
      state.previous = {
        messages: state.messages,
        nodes: [...elements.messages.childNodes],
        scrollTop: elements.chatScroll.scrollTop,
        draft: elements.promptInput.value,
        retryButton: state.retryButton,
        answer: state.answer,
        unfinished: controller !== null,
      };
      if (controller) {
        state.answer.setAside = true;
        controller.abort();
      }
      // A reload starts with the new conversation.
      if (state.answer && storedAnswerId() === state.answer.id) {
        storeAnswerId("");
      }
      state.answer = null;
      state.retryButton = null;
      state.messages = [];
      elements.undoNotice.hidden = false;
    } else if (state.activeController) {
      // After a reload, before the page knows what was asked.
      state.stopRequested = true;
      state.activeController.abort();
      releaseAnswer(state.answer);
    }
    elements.messages.replaceChildren();
    elements.messages.hidden = true;
    elements.headerNewChat.hidden = true;
    elements.emptyState.hidden = false;
    elements.chatScroll.scrollTop = 0;
    elements.streamAnnouncement.textContent = state.previous
      ? "New conversation started. Undo is above the message box."
      : "New conversation ready.";
    elements.promptInput.value = "";
    resizePrompt();
    clearNotice();
    closeSidebar(false);
    focusPrompt();
    updateSendButton();
  }

  function undoNewConversation() {
    const previous = state.previous;
    if (!previous || state.isGenerating) {
      return;
    }
    state.previous = null;
    elements.undoNotice.hidden = true;
    state.messages = previous.messages;
    state.retryButton = previous.retryButton;
    state.answer = previous.answer;
    elements.messages.replaceChildren(...previous.nodes);
    revealMessages();
    elements.promptInput.value ||= previous.draft;
    resizePrompt();
    updateSendButton();
    moveTo(previous.scrollTop);
    notePlace();
    elements.streamAnnouncement.textContent = "The conversation is back.";
    if (previous.answer) {
      storeAnswerId(previous.answer.id);
    }
    if (previous.unfinished) {
      // The server kept writing, so the page asks for what it has by now and the rest.
      elements.messages.lastElementChild.remove();
      askAgain(previous.answer);
    }
    focusPrompt();
  }

  function forgetPrevious() {
    if (state.previous?.answer) {
      releaseAnswer(state.previous.answer);
    }
    state.previous = null;
    elements.undoNotice.hidden = true;
  }

  function clearPasswordForm() {
    elements.passwordForm.reset();
    for (const input of [elements.currentPassword, elements.newPassword, elements.confirmPassword]) {
      input.removeAttribute("aria-invalid");
      input.setCustomValidity("");
    }
    elements.passwordMessage.textContent = "";
    elements.passwordMessage.hidden = true;
  }

  function setPasswordBusy(isBusy) {
    state.passwordBusy = isBusy;
    for (const control of [
      elements.currentPassword,
      elements.newPassword,
      elements.confirmPassword,
      elements.passwordDialogClose,
      elements.passwordCancel,
      elements.passwordSubmit,
    ]) {
      control.disabled = isBusy;
    }
    elements.passwordSubmit.classList.toggle("is-loading", isBusy);
    elements.passwordSubmit.setAttribute("aria-busy", String(isBusy));
    elements.passwordSubmit.querySelector(".button-label").textContent = isBusy
      ? "Changing…"
      : "Change password";
  }

  function showPasswordMessage(text) {
    elements.passwordMessage.textContent = boundedText(text, 600);
    elements.passwordMessage.hidden = false;
  }

  function openPasswordDialog() {
    clearPasswordForm();
    closeSidebar(false);
    if (typeof elements.passwordDialog.showModal !== "function") {
      showNotice("This browser cannot open the password form. Update it before changing account credentials.");
      return;
    }
    elements.passwordDialog.showModal();
    window.requestAnimationFrame(() => elements.currentPassword.focus());
  }

  function closePasswordDialog() {
    if (state.passwordBusy) {
      return;
    }
    clearPasswordForm();
    if (elements.passwordDialog.open) {
      elements.passwordDialog.close();
    }
    elements.changePasswordButton.focus();
  }

  async function changePassword() {
    for (const input of [elements.currentPassword, elements.newPassword, elements.confirmPassword]) {
      input.removeAttribute("aria-invalid");
      input.setCustomValidity("");
    }
    elements.passwordMessage.hidden = true;

    if (!elements.passwordForm.reportValidity()) {
      return;
    }
    if (elements.newPassword.value !== elements.confirmPassword.value) {
      elements.confirmPassword.setAttribute("aria-invalid", "true");
      elements.confirmPassword.setCustomValidity("The new passwords do not match.");
      showPasswordMessage("The new passwords do not match.");
      elements.confirmPassword.focus();
      return;
    }

    setPasswordBusy(true);
    try {
      const response = await fetchWithTimeout("/api/auth/change-password", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          "Accept": "application/json",
          "Content-Type": "application/json",
          "X-CSRF-Token": state.csrfToken,
        },
        body: JSON.stringify({
          current_password: elements.currentPassword.value,
          new_password: elements.newPassword.value,
        }),
      });

      if (!response.ok) {
        const data = await readJsonBounded(response, 32 * 1024).catch(() => ({}));
        if (response.status === 401 && data.detail !== "Current password is incorrect") {
          clearPasswordForm();
          redirectToLogin();
          return;
        }
        if (response.status === 401 && data.detail === "Current password is incorrect") {
          throw new Error("The current password is incorrect.");
        }
        throw new Error(apiError(response.status, data, "The password could not be changed."));
      }

      state.csrfToken = "";
      state.messages = [];
      storeAnswerId("");
      clearPasswordForm();
      redirectToLogin();
    } catch (error) {
      clearPasswordForm();
      showPasswordMessage(error instanceof DOMException && error.name === "AbortError"
        ? "The password-change request timed out. No success was confirmed."
        : friendlyChatError(error));
      setPasswordBusy(false);
      elements.currentPassword.focus();
    }
  }

  async function logout() {
    if (state.activeController) {
      state.stopRequested = true;
      state.activeController.abort();
    }
    elements.logoutButton.disabled = true;
    elements.logoutButton.textContent = "Signing out…";
    try {
      const response = await fetchWithTimeout("/api/auth/logout", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          "Accept": "application/json",
          "X-CSRF-Token": state.csrfToken,
        },
      });
      if (!response.ok && response.status !== 401) {
        const data = await readJsonBounded(response, 32 * 1024).catch(() => ({}));
        throw new Error(apiError(response.status, data, "Sign-out failed. Please try again."));
      }
      state.csrfToken = "";
      state.messages = [];
      storeAnswerId("");
      redirectToLogin();
    } catch (error) {
      elements.logoutButton.disabled = false;
      elements.logoutButton.textContent = "Sign out";
      closeSidebar(false);
      showNotice(error instanceof DOMException && error.name === "AbortError"
        ? "The sign-out request timed out."
        : friendlyChatError(error));
    }
  }

  function bindEvents() {
    elements.modelSelect.addEventListener("change", updateModelDetails);
    elements.modelsRetry.addEventListener("click", () => void loadModels());
    elements.promptInput.addEventListener("input", () => {
      resizePrompt();
      updateSendButton();
      clearNotice();
    });
    elements.promptInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!elements.sendButton.disabled && !state.isGenerating) {
          elements.composerForm.requestSubmit();
        }
      }
    });
    elements.composerForm.addEventListener("submit", (event) => {
      event.preventDefault();
      void sendMessage();
    });
    elements.stopButton.addEventListener("click", stopGeneration);
    elements.modeChoice.addEventListener("change", (event) => chooseMode(event.target.value));
    elements.newChatButton.addEventListener("click", newConversation);
    elements.headerNewChat.addEventListener("click", newConversation);
    elements.undoButton.addEventListener("click", undoNewConversation);
    elements.sidebarToggle.addEventListener("click", openSidebar);
    elements.sidebarClose.addEventListener("click", () => closeSidebar(true));
    elements.sidebarScrim.addEventListener("click", () => closeSidebar(true));
    elements.changePasswordButton.addEventListener("click", openPasswordDialog);
    elements.logoutButton.addEventListener("click", () => void logout());
    elements.passwordDialogClose.addEventListener("click", closePasswordDialog);
    elements.passwordCancel.addEventListener("click", closePasswordDialog);
    elements.passwordDialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      closePasswordDialog();
    });
    elements.passwordForm.addEventListener("submit", (event) => {
      event.preventDefault();
      void changePassword();
    });
    elements.confirmPassword.addEventListener("input", () => {
      elements.confirmPassword.removeAttribute("aria-invalid");
      elements.confirmPassword.setCustomValidity("");
      elements.passwordMessage.hidden = true;
    });

    for (const suggestion of document.querySelectorAll("[data-prompt]")) {
      suggestion.addEventListener("click", () => {
        elements.promptInput.value = boundedText(suggestion.dataset.prompt, MAX_PROMPT_CHARS);
        resizePrompt();
        updateSendButton();
        focusPrompt();
      });
    }

    document.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase() === "k") {
        if (elements.passwordDialog.open) {
          return;
        }
        event.preventDefault();
        newConversation();
        return;
      }
      if (event.key === "Escape") {
        if (elements.passwordDialog.open) {
          return;
        }
        if (document.body.classList.contains("sidebar-open")) {
          closeSidebar(true);
        } else if (state.isGenerating) {
          stopGeneration();
        }
      }
    });

    elements.chatScroll.addEventListener("scroll", noteScroll, { passive: true });
    for (const type of ["touchmove", "wheel", "keydown"]) {
      elements.chatScroll.addEventListener(type, noteReaderMoved, { passive: true });
    }
    elements.chatScroll.addEventListener("pointerdown", (event) => {
      // Only the scroll bar is the area itself. Anything else is inside of it.
      if (event.target === elements.chatScroll) {
        noteReaderMoved();
      }
    });
    new ResizeObserver(keepPlace).observe(elements.chatScroll);

    window.addEventListener("resize", () => {
      // Turning a phone changes how many lines a draft wraps to.
      resizePrompt();
      if (window.matchMedia("(min-width: 781px)").matches) {
        closeSidebar(false);
      }
    });
  }

  async function initialize() {
    bindEvents();
    setMode(storedMode());
    try {
      const authenticated = await loadSession();
      if (!authenticated) {
        return;
      }
      elements.startupScreen.hidden = true;
      elements.appShell.hidden = false;
      // The box has no height to measure until the workspace is on screen.
      resizePrompt();
      focusPrompt();
      await loadModels();
      void pickUpStoredAnswer();
    } catch (error) {
      const message = error instanceof DOMException && error.name === "AbortError"
        ? "The private host did not respond in time."
        : (error instanceof Error ? error.message : "The private workspace could not be opened.");
      showFatalStartup(message);
    }
  }

  void initialize();
})();
