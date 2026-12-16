"""DOM scanning to detect when a quiz is present on the current page."""

from __future__ import annotations

from playwright.async_api import Frame, Page

# Ordered list of CSS selectors that indicate quiz content.
# Checked from most-specific to most-generic.
QUIZ_SELECTORS = [
    # Standard HTML form controls
    "input[type='radio']",
    "input[type='checkbox']",
    # ARIA roles
    "[role='radio']",
    "[role='radiogroup']",
    "[role='checkbox']",
    # Common LMS class patterns
    ".quiz-question",
    ".question-container",
    ".mc-question",
    ".answer-option",
    ".quiz-answer",
    # H5P
    ".h5p-question",
    ".h5p-mc-question",
    ".h5p-question-content",
    # SCORM generic
    "#quiz",
    ".scorm-quiz",
    # Articulate Storyline
    ".slide-object-radio",
    # iSpring
    ".ft-quiz",
    # Button-based answer patterns
    "button[data-answer]",
    "li[data-answer]",
]

FREE_TEXT_SELECTORS = [
    ".quiz-question input[type='text']",
    ".question-container input[type='text']",
    ".h5p-question input[type='text']",
    ".h5p-question textarea",
    ".h5p-text-input",
    ".h5p-fill-in input",
    ".ft-quiz input[type='text']",
    ".ft-quiz textarea",
    "input[type='text']",  # broad fallback, tried last
    "textarea",
]

# Detection is deliberately conservative: a page-wide search box, a "remember
# me" checkbox, or a hidden CSRF field is not a quiz. The same rules live in
# extension/content.js so both drivers agree.
_DETECT_JS = """
([mcSelectors, ftSelectors]) => {
    const CODE_LIKE = /(var\\s+[A-Za-z_$]+\\s*=|function\\s*[A-Za-z_$]*\\s*\\(|=>\\s*\\{|document\\.|window\\.)/;
    const SEARCH_LIKE = /(search|query|filter|find|lookup|email|password|login|signin|username)/i;
    const QUIZ_HINT = /(quiz|question|h5p|scorm|assessment|survey|exam|answer)/i;

    function isVisible(el) {
        if (!el || typeof el.getClientRects !== 'function') return false;
        if (el.getClientRects().length === 0) return false;
        const style = window.getComputedStyle(el);
        return style.visibility !== 'hidden' && style.display !== 'none';
    }

    function descriptor(el) {
        return [
            el.getAttribute('type'), el.getAttribute('name'), el.id,
            el.getAttribute('placeholder'), el.getAttribute('aria-label'),
            typeof el.className === 'string' ? el.className : '',
        ].filter((value) => typeof value === 'string' && value.length > 0).join(' ');
    }

    function isSearchLike(el) {
        const type = (el.getAttribute('type') || '').toLowerCase();
        if (type === 'search') return true;
        return SEARCH_LIKE.test(descriptor(el));
    }

    function quizAncestor(el) {
        let node = el.parentElement;
        for (let depth = 0; depth < 4 && node; depth += 1) {
            const hint = `${node.id || ''} ${typeof node.className === 'string' ? node.className : ''}`;
            if (QUIZ_HINT.test(hint)) return true;
            node = node.parentElement;
        }
        return false;
    }

    function formWithSubmit(el) {
        const form = el.closest('form');
        if (!form) return false;
        return Boolean(form.querySelector(
            "button, input[type='submit'], input[type='button']"
        ));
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

    // Multiple choice needs at least two visible options, either a named group
    // or something that looks like a quiz container / answer form.
    for (const selector of mcSelectors) {
        const options = visibleMatches(selector);
        if (options.length < 2) continue;
        const names = options.map((el) => el.getAttribute('name'));
        const grouped = names.every(Boolean) && new Set(names).size === 1;
        if (!grouped && !quizAncestor(options[0]) && !formWithSubmit(options[0])) continue;
        return { detected: true, selector, count: options.length, questionType: 'multiple_choice' };
    }

    // Free text needs a visible, non-search field inside a quiz container or a
    // form that actually has a submit control.
    for (const selector of ftSelectors) {
        const fields = visibleMatches(selector).filter((el) => !isSearchLike(el));
        if (fields.length === 0) continue;
        const plausible = fields.filter((el) => quizAncestor(el) || formWithSubmit(el));
        if (plausible.length === 0) continue;
        return { detected: true, selector, count: plausible.length, questionType: 'free_text' };
    }

    return null;
}
"""


async def detect_quiz(page: Page) -> dict | None:
    """
    Scan the main page and all accessible iframes for quiz elements.

    Returns a dict with keys {detected, selector, count, frame} or None.
    The `frame` value is the Playwright Frame object where the quiz lives.
    """
    # Check main frame
    result = await _check_frame(page.main_frame)
    if result:
        result["frame"] = page.main_frame
        return result

    # Check sub-frames (SCORM / H5P iframes)
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        result = await _check_frame(frame)
        if result:
            result["frame"] = frame
            return result

    return None


async def _check_frame(frame: Frame) -> dict | None:
    try:
        return await frame.evaluate(_DETECT_JS, [QUIZ_SELECTORS, FREE_TEXT_SELECTORS])
    except Exception:
        return None
