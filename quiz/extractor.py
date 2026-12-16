"""Extract question text and answer options from a quiz frame via JS injection."""

from __future__ import annotations

from playwright.async_api import Frame

# Shared helpers for both extractors. `innerText` is used instead of
# `textContent` so inline <script>/<style> source never leaks into a question,
# and anything that still looks like code is rejected outright.
_HELPERS_JS = """
    const CODE_LIKE = /(var\\s+[A-Za-z_$]+\\s*=|function\\s*[A-Za-z_$]*\\s*\\(|=>\\s*\\{|document\\.|window\\.)/;
    const SEARCH_LIKE = /(search|query|filter|find|lookup|email|password|login|signin|username)/i;
    const MAX_QUESTION_CHARS = 400;

    function cleanText(el) {
        if (!el) return '';
        let raw = '';
        try {
            raw = (el.innerText || '').trim();
        } catch (error) {
            raw = '';
        }
        if (!raw) return '';
        if (CODE_LIKE.test(raw)) return '';
        if (raw.length > MAX_QUESTION_CHARS) raw = raw.slice(0, MAX_QUESTION_CHARS);
        return raw;
    }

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

    const QUESTION_SELECTORS = [
        '.question-text', '.h5p-question-content', '.quiz-question-text',
        '.question h2', '.question h3', '.question p',
        'legend', '[role="heading"]', 'h2', 'h3', 'p.question',
        '.question-stem', '.stem',
    ];

    function findQuestionText() {
        for (const sel of QUESTION_SELECTORS) {
            let el;
            try {
                el = document.querySelector(sel);
            } catch (error) {
                continue;
            }
            const text = cleanText(el);
            if (text.length > 10) return text;
        }
        const inputs = document.querySelectorAll(
            "input[type='radio'], input[type='checkbox'], input[type='text'], textarea"
        );
        if (inputs.length === 0) return '';
        let el = inputs[0].parentElement;
        while (el) {
            const text = cleanText(el.previousElementSibling);
            if (text.length > 10) return text;
            el = el.parentElement;
        }
        return '';
    }
"""

_EXTRACT_JS = (
    """
() => {
"""
    + _HELPERS_JS
    + """
    const questionText = findQuestionText();

    // ---- Find answer options ----
    const options = [];

    // Standard radio/checkbox inputs
    const inputs = Array.from(document.querySelectorAll(
        "input[type='radio'], input[type='checkbox']"
    )).filter(isVisible);
    for (const input of inputs) {
        let labelText = '';
        // Try explicit label by 'for' attribute
        if (input.id) {
            labelText = cleanText(document.querySelector('label[for="' + input.id + '"]'));
        }
        // Try ancestor label
        if (!labelText) labelText = cleanText(input.closest('label'));
        // Fall back to value
        if (!labelText) labelText = input.value || '';

        options.push({
            id: input.id || '',
            name: input.name || '',
            value: input.value || '',
            inputType: input.type,
            label: labelText,
            elementType: 'input',
        });
    }

    // ARIA-based options (when no standard inputs are found)
    if (options.length === 0) {
        const ariaOptions = Array.from(document.querySelectorAll(
            '[role="radio"], [role="option"], [role="checkbox"]'
        )).filter(isVisible);
        for (const el of ariaOptions) {
            const text = cleanText(el);
            options.push({
                id: el.id || '',
                name: '',
                value: el.getAttribute('data-value') || text,
                inputType: 'aria',
                label: text,
                elementType: 'aria',
            });
        }
    }

    // Button-list options (some custom LMS platforms use <li data-answer>)
    if (options.length === 0) {
        const btnOptions = Array.from(document.querySelectorAll(
            'li[data-answer], button[data-answer]'
        )).filter(isVisible);
        for (const el of btnOptions) {
            const text = cleanText(el);
            options.push({
                id: el.id || '',
                name: '',
                value: el.getAttribute('data-answer') || text,
                inputType: 'button',
                label: text,
                elementType: 'button',
            });
        }
    }

    return { questionText, options, questionType: 'multiple_choice' };
}
"""
)

_EXTRACT_FREE_TEXT_JS = (
    """
() => {
"""
    + _HELPERS_JS
    + """
    const questionText = findQuestionText();

    // ---- Find text input fields ----
    // Search boxes, login fields, and hidden inputs are not answer fields.
    const options = [];
    const inputSelectors = ["input[type='text']", "textarea"];
    for (const sel of inputSelectors) {
        const inputs = Array.from(document.querySelectorAll(sel))
            .filter(isVisible)
            .filter((el) => !isSearchLike(el));
        if (inputs.length === 0) continue;
        for (const input of inputs) {
            let label = '';
            if (input.id) {
                label = cleanText(document.querySelector('label[for="' + CSS.escape(input.id) + '"]'));
            }
            if (!label) label = cleanText(input.closest('label'));
            if (!label && input.placeholder) label = input.placeholder;
            const selector = input.id ? '#' + CSS.escape(input.id) : sel;
            options.push({
                id: input.id || '',
                name: input.name || '',
                inputType: input.tagName.toLowerCase() === 'textarea' ? 'textarea' : 'text',
                selector: selector,
                label: label,
                elementType: 'free_text',
            });
        }
        break; // stop at first selector that yielded results
    }

    return { questionText, options, questionType: 'free_text' };
}
"""
)


async def extract_quiz(frame: Frame, question_type: str = "multiple_choice") -> dict:
    """
    Return { questionText: str, options: list[dict] } from the given frame.

    For multiple_choice: options are radio/checkbox/aria/button dicts.
    For free_text: options are text input dicts with inputType/selector/label/elementType.
    """
    try:
        if question_type == "free_text":
            return await frame.evaluate(_EXTRACT_FREE_TEXT_JS)
        return await frame.evaluate(_EXTRACT_JS)
    except Exception as e:
        return {"questionText": "", "options": [], "error": str(e)}
