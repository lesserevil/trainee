// trainee bridge — content script.
//
// Runs in every frame of every tab and answers DOM questions from the extension
// service worker, which relays them to the trainee CLI over a local WebSocket.
// Selector lists mirror quiz/detector.py, quiz/extractor.py and
// browser/navigator.py; tests/test_extension_assets.py keeps them in sync.
(() => {
  "use strict";

  // The worker injects this file on demand into tabs that were already open
  // when the extension was installed, so guard against double registration.
  if (window.__traineeBridgeLoaded) return;
  window.__traineeBridgeLoaded = true;

  const QUIZ_SELECTORS = [
    // Standard HTML form controls
    "input[type='radio']",
    "input[type='checkbox']",
    // ARIA roles
    "[role='radio']",
    "[role='radiogroup']",
    "[role='checkbox']",
    // Common LMS class patterns
    ".quiz-question",
    ".question-container",
    ".mc-question",
    ".answer-option",
    ".quiz-answer",
    // H5P
    ".h5p-question",
    ".h5p-mc-question",
    ".h5p-question-content",
    // SCORM generic
    "#quiz",
    ".scorm-quiz",
    // Articulate Storyline
    ".slide-object-radio",
    // iSpring
    ".ft-quiz",
    // Button-based answer patterns
    "button[data-answer]",
    "li[data-answer]",
  ];

  const FREE_TEXT_SELECTORS = [
    ".quiz-question input[type='text']",
    ".question-container input[type='text']",
    ".h5p-question input[type='text']",
    ".h5p-question textarea",
    ".h5p-text-input",
    ".h5p-fill-in input",
    ".ft-quiz input[type='text']",
    ".ft-quiz textarea",
    "input[type='text']", // broad fallback, tried last
    "textarea",
  ];

  // Ordered from most-specific to broadest, mirroring browser/navigator.py.
  const ADVANCE_SELECTORS = [
    // Standard button elements
    "button:has-text('Next')",
    "button:has-text('Continue')",
    "button:has-text('Proceed')",
    "button:has-text('Next Page')",
    "button:has-text('Next Slide')",
    "button:has-text('Next Module')",
    "button:has-text('Go to Next')",
    // Anchor links used as buttons
    "a:has-text('Next')",
    "a:has-text('Continue')",
    // ARIA role=button elements (common in JS-heavy LMSes)
    "[role='button']:has-text('Next')",
    "[role='button']:has-text('Continue')",
    "[role='button']:has-text('Proceed')",
    // Input-type buttons
    "input[type='button'][value='Next']",
    "input[type='button'][value='Continue']",
    // ARIA labels (exact match)
    "[aria-label='Next']",
    "[aria-label='Continue']",
    // Title attributes
    "[title='Next']",
    "[title='Continue']",
    // Class/ID patterns
    ".next-button",
    ".btn-next",
    ".course-next",
    "[data-action='next']",
    "[data-action='continue']",
    // Articulate Storyline
    ".slide-object-next",
    // iSpring
    ".ft-btn-next",
    // Moodle
    "#mod_scorm_navnext",
    ".mod_scorm-display-inline a[title='Next']",
  ];

  const SUBMIT_SELECTORS = [
    "button[type='submit']",
    "input[type='submit']",
    "button:has-text('Submit')",
    "button:has-text('Check')",
    "button:has-text('Check Answer')",
    "button:has-text('Confirm')",
    ".submit-button",
    ".h5p-check-button",
    "button:has-text('Next')",
    ".btn-submit",
    "[data-action='submit']",
  ];

  // The Playwright selector engine understands :has-text(); querySelectorAll
  // does not. Advance and submit lists are therefore parsed into a base
  // selector plus an optional text requirement.
  const HAS_TEXT = /^(.*?):has-text\('(.+)'\)$/;

  const QUESTION_SELECTORS = [
    ".question-text",
    ".h5p-question-content",
    ".quiz-question-text",
    ".question h2",
    ".question h3",
    ".question p",
    "legend",
    "[role='heading']",
    "h2",
    "h3",
    "p.question",
    ".question-stem",
    ".stem",
  ];

  const PING_INTERVAL_MS = 20000;
  const RECONNECT_MS = 2000;

  let port = null;
  let reconnectTimer = null;

  // ---------------------------------------------------------------- utilities

  function isVisible(element) {
    if (!element || typeof element.getClientRects !== "function") return false;
    if (element.getClientRects().length === 0) return false;
    const style = window.getComputedStyle(element);
    if (style.visibility === "hidden" || style.display === "none") return false;
    if (style.opacity === "0") return false;
    return true;
  }

  function isActionable(element) {
    if (!isVisible(element)) return false;
    if (element.disabled === true) return false;
    if (element.getAttribute("aria-disabled") === "true") return false;
    return true;
  }

  function parseSelector(selector) {
    const match = HAS_TEXT.exec(selector);
    if (!match) return { base: selector, text: null };
    return { base: match[1] || "*", text: match[2] };
  }

  function textMatches(element, wanted) {
    const haystack = (element.textContent || "").trim().toLowerCase();
    return haystack.includes(wanted.trim().toLowerCase());
  }

  function queryAll(selector) {
    const { base, text } = parseSelector(selector);
    let nodes;
    try {
      nodes = Array.from(document.querySelectorAll(base));
    } catch (error) {
      return [];
    }
    if (text === null) return nodes;
    return nodes.filter((node) => textMatches(node, text));
  }

  function firstActionable(selector) {
    for (const node of queryAll(selector)) {
      if (isActionable(node)) return node;
    }
    return null;
  }

  function clickByText(text) {
    const wanted = text.trim().toLowerCase();
    const candidates = Array.from(
      document.querySelectorAll(
        "label, button, a, li, [role='radio'], [role='option'], [role='checkbox'], [role='button']",
      ),
    );
    const exact = candidates.find(
      (node) => (node.textContent || "").trim().toLowerCase() === wanted,
    );
    if (exact && isActionable(exact)) return exact;
    const partial = candidates.find(
      (node) =>
        (node.textContent || "").trim().toLowerCase().includes(wanted) &&
        isActionable(node),
    );
    return partial || null;
  }

  function setNativeValue(element, text) {
    const prototype =
      element.tagName === "TEXTAREA"
        ? window.HTMLTextAreaElement.prototype
        : window.HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(prototype, "value");
    if (descriptor && descriptor.set) {
      descriptor.set.call(element, text);
    } else {
      element.value = text;
    }
    element.dispatchEvent(new Event("input", { bubbles: true }));
    element.dispatchEvent(new Event("change", { bubbles: true }));
  }

  const CODE_LIKE =
    /(var\s+[A-Za-z_$]+\s*=|function\s*[A-Za-z_$]*\s*\(|=>\s*\{|document\.|window\.)/;
  const SEARCH_LIKE =
    /(search|query|filter|find|lookup|email|password|login|signin|username)/i;
  const QUIZ_HINT = /(quiz|question|h5p|scorm|assessment|survey|exam|answer)/i;
  const MAX_QUESTION_CHARS = 400;

  // innerText (not textContent) so inline <script>/<style> source never leaks
  // into a question, and anything that still looks like code is rejected.
  function cleanText(element) {
    if (!element) return "";
    let raw = "";
    try {
      raw = (element.innerText || "").trim();
    } catch (error) {
      raw = "";
    }
    if (!raw) return "";
    if (CODE_LIKE.test(raw)) return "";
    if (raw.length > MAX_QUESTION_CHARS) raw = raw.slice(0, MAX_QUESTION_CHARS);
    return raw;
  }

  function descriptor(element) {
    return [
      element.getAttribute("type"),
      element.getAttribute("name"),
      element.id,
      element.getAttribute("placeholder"),
      element.getAttribute("aria-label"),
      typeof element.className === "string" ? element.className : "",
    ]
      .filter((value) => typeof value === "string" && value.length > 0)
      .join(" ");
  }

  function isSearchLike(element) {
    const type = (element.getAttribute("type") || "").toLowerCase();
    if (type === "search") return true;
    return SEARCH_LIKE.test(descriptor(element));
  }

  function quizAncestor(element) {
    let node = element.parentElement;
    for (let depth = 0; depth < 4 && node; depth += 1) {
      const hint = `${node.id || ""} ${
        typeof node.className === "string" ? node.className : ""
      }`;
      if (QUIZ_HINT.test(hint)) return true;
      node = node.parentElement;
    }
    return false;
  }

  function formWithSubmit(element) {
    const form = element.closest("form");
    if (!form) return false;
    return Boolean(
      form.querySelector("button, input[type='submit'], input[type='button']"),
    );
  }

  function visibleMatches(selector) {
    let nodes;
    try {
      nodes = Array.from(document.querySelectorAll(selector));
    } catch (error) {
      return [];
    }
    return nodes.filter(isVisible);
  }

  function findQuestionText() {
    for (const selector of QUESTION_SELECTORS) {
      let element;
      try {
        element = document.querySelector(selector);
      } catch (error) {
        continue;
      }
      const text = cleanText(element);
      if (text.length > 10) return text;
    }
    const inputs = document.querySelectorAll(
      "input[type='radio'], input[type='checkbox'], input[type='text'], textarea",
    );
    if (inputs.length === 0) return "";
    let element = inputs[0].parentElement;
    while (element) {
      const text = cleanText(element.previousElementSibling);
      if (text.length > 10) return text;
      element = element.parentElement;
    }
    return "";
  }

  function labelFor(input) {
    if (input.id) {
      const explicit = document.querySelector(
        `label[for="${window.CSS.escape(input.id)}"]`,
      );
      if (explicit) return cleanText(explicit);
    }
    const ancestor = input.closest("label");
    if (ancestor) return cleanText(ancestor);
    return "";
  }

  // ------------------------------------------------------------------ queries

  // Detection is deliberately conservative: a page-wide search box, a
  // "remember me" checkbox, or a hidden CSRF field is not a quiz. The same
  // rules live in quiz/detector.py so both drivers agree.
  function detectQuiz() {
    for (const selector of QUIZ_SELECTORS) {
      const options = visibleMatches(selector);
      if (options.length < 2) continue;
      const names = options.map((element) => element.getAttribute("name"));
      const grouped = names.every(Boolean) && new Set(names).size === 1;
      if (!grouped && !quizAncestor(options[0]) && !formWithSubmit(options[0])) {
        continue;
      }
      return {
        detected: true,
        selector,
        count: options.length,
        questionType: "multiple_choice",
      };
    }
    for (const selector of FREE_TEXT_SELECTORS) {
      const fields = visibleMatches(selector).filter(
        (element) => !isSearchLike(element),
      );
      if (fields.length === 0) continue;
      const plausible = fields.filter(
        (element) => quizAncestor(element) || formWithSubmit(element),
      );
      if (plausible.length === 0) continue;
      return {
        detected: true,
        selector,
        count: plausible.length,
        questionType: "free_text",
      };
    }
    return null;
  }

  function extractMultipleChoice() {
    const questionText = findQuestionText();
    const options = [];

    const inputs = visibleMatches("input[type='radio'], input[type='checkbox']");
    for (const input of inputs) {
      options.push({
        id: input.id || "",
        name: input.name || "",
        value: input.value || "",
        inputType: input.type,
        label: labelFor(input),
        elementType: "input",
      });
    }

    if (options.length === 0) {
      for (const element of visibleMatches(
        "[role='radio'], [role='option'], [role='checkbox']",
      )) {
        const text = cleanText(element);
        options.push({
          id: element.id || "",
          name: "",
          value: element.getAttribute("data-value") || text,
          inputType: "aria",
          label: text,
          elementType: "aria",
        });
      }
    }

    if (options.length === 0) {
      for (const element of visibleMatches("li[data-answer], button[data-answer]")) {
        const text = cleanText(element);
        options.push({
          id: element.id || "",
          name: "",
          value: element.getAttribute("data-answer") || text,
          inputType: "button",
          label: text,
          elementType: "button",
        });
      }
    }

    return { questionText, options, questionType: "multiple_choice" };
  }

  // Search boxes, login fields, and hidden inputs are not answer fields.
  function extractFreeText() {
    const questionText = findQuestionText();
    const options = [];

    for (const selector of ["input[type='text']", "textarea"]) {
      const inputs = visibleMatches(selector).filter(
        (element) => !isSearchLike(element),
      );
      if (inputs.length === 0) continue;
      for (const input of inputs) {
        let label = labelFor(input);
        if (!label && input.placeholder) label = input.placeholder;
        options.push({
          id: input.id || "",
          name: input.name || "",
          inputType:
            input.tagName.toLowerCase() === "textarea" ? "textarea" : "text",
          selector: input.id ? `#${window.CSS.escape(input.id)}` : selector,
          label,
          elementType: "free_text",
        });
      }
      break;
    }

    return { questionText, options, questionType: "free_text" };
  }

  // LMS players often ship hidden preload <video> elements, so report the most
  // interesting one: playing beats paused, then a real duration, then the
  // furthest through. Open shadow roots are searched too.
  function collectVideos(root, found) {
    if (!root || typeof root.querySelectorAll !== "function") return found;
    for (const video of root.querySelectorAll("video")) found.push(video);
    for (const element of root.querySelectorAll("*")) {
      if (element.shadowRoot) collectVideos(element.shadowRoot, found);
    }
    return found;
  }

  function videoState() {
    const videos = collectVideos(document, []);
    if (videos.length === 0) return null;

    const described = videos.map((video) => ({
      currentTime: video.currentTime,
      duration: video.duration || 0,
      paused: video.paused,
      ended: video.ended,
      readyState: video.readyState,
      hasSrc: Boolean(video.src || video.srcObject || video.querySelector("source")),
    }));

    described.sort((left, right) => {
      if (left.paused !== right.paused) return left.paused ? 1 : -1;
      if (left.ended !== right.ended) return left.ended ? 1 : -1;
      if (right.duration !== left.duration) return right.duration - left.duration;
      return right.currentTime - left.currentTime;
    });

    const best = described[0];
    best.videoCount = videos.length;
    return best;
  }

  // ------------------------------------------------------------------ actions

  function advance() {
    for (const selector of ADVANCE_SELECTORS) {
      const target = firstActionable(selector);
      if (target) {
        target.click();
        return { clicked: true, selector };
      }
    }
    return { clicked: false, selector: null };
  }

  function submit() {
    for (const selector of SUBMIT_SELECTORS) {
      const target = firstActionable(selector);
      if (target) {
        target.click();
        return { clicked: true, selector };
      }
    }
    return { clicked: false, selector: null };
  }

  function clickOption(option) {
    const elementType = option.elementType || "input";
    const inputType = option.inputType || "radio";
    const id = option.id || "";
    const label = (option.label || "").trim();

    if (elementType === "input" && (inputType === "radio" || inputType === "checkbox")) {
      if (id) {
        const explicit = document.querySelector(
          `label[for="${window.CSS.escape(id)}"]`,
        );
        if (explicit) {
          explicit.click();
          return { ok: true, via: "label" };
        }
        const input = document.getElementById(id);
        if (input) {
          input.click();
          return { ok: true, via: "input" };
        }
      }
      if (label) {
        const byText = clickByText(label);
        if (byText) {
          byText.click();
          return { ok: true, via: "text" };
        }
      }
      return { ok: false, error: "option element not found" };
    }

    if (id) {
      const element = document.getElementById(id);
      if (element) {
        element.click();
        return { ok: true, via: "id" };
      }
    }
    if (label) {
      const byText = clickByText(label);
      if (byText) {
        byText.click();
        return { ok: true, via: "text" };
      }
    }
    return { ok: false, error: "option element not found" };
  }

  function typeAnswer(option, text) {
    const id = option.id || "";
    const selector = option.selector || "";
    let element = null;
    if (id) element = document.getElementById(id);
    if (!element && selector) {
      try {
        element = document.querySelector(selector);
      } catch (error) {
        element = null;
      }
    }
    if (!element && option.label) {
      const byText = clickByText(option.label);
      if (byText && /^(INPUT|TEXTAREA)$/.test(byText.tagName)) element = byText;
    }
    if (!element) return { ok: false, error: "text field not found" };

    element.focus();
    setNativeValue(element, text);
    return { ok: true, via: id ? "id" : "selector" };
  }

  // ---------------------------------------------------------------- messaging

  const HANDLERS = {
    detect_quiz: () => detectQuiz(),
    extract_quiz: (params) =>
      params.questionType === "free_text" ? extractFreeText() : extractMultipleChoice(),
    video_state: () => videoState(),
    advance: () => advance(),
    submit: () => submit(),
    click_option: (params) => clickOption(params.option || {}),
    type_answer: (params) => typeAnswer(params.option || {}, params.text || ""),
    probe: () => ({
      top: window === window.top,
      url: location.href,
      title: document.title,
      frames: window.frames.length,
    }),
  };

  function handle(message) {
    const handler = HANDLERS[message.method];
    if (!handler) {
      return Promise.resolve({ ok: false, error: `unknown method: ${message.method}` });
    }
    try {
      return Promise.resolve(handler(message.params || {})).then(
        (result) => ({ ok: true, result }),
        (error) => ({ ok: false, error: String((error && error.message) || error) }),
      );
    } catch (error) {
      return Promise.resolve({ ok: false, error: String((error && error.message) || error) });
    }
  }

  function scheduleReconnect() {
    if (reconnectTimer !== null) return;
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, RECONNECT_MS);
  }

  function connect() {
    try {
      port = chrome.runtime.connect({ name: "trainee-frame" });
    } catch (error) {
      port = null;
      scheduleReconnect();
      return;
    }

    port.onMessage.addListener((message) => {
      if (!message || message.type !== "call") return;
      handle(message).then((reply) => {
        try {
          port.postMessage({
            type: "result",
            id: message.id,
            ok: reply.ok,
            result: reply.result,
            error: reply.error,
          });
        } catch (error) {
          // Port closed mid-flight; the worker will time the call out.
        }
      });
    });

    port.onDisconnect.addListener(() => {
      port = null;
      scheduleReconnect();
    });

    try {
      port.postMessage({
        type: "register",
        url: location.href,
        title: document.title,
        top: window === window.top,
      });
    } catch (error) {
      port = null;
      scheduleReconnect();
    }
  }

  window.setInterval(() => {
    if (!port) return;
    try {
      port.postMessage({ type: "ping" });
    } catch (error) {
      port = null;
      scheduleReconnect();
    }
  }, PING_INTERVAL_MS);

  connect();
})();
