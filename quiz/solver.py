"""Quiz solving: ask the VLM for an answer, then click and submit through the backend."""

from __future__ import annotations

import asyncio
import re


async def solve_and_click(
    backend,
    quiz_data: dict,
    accumulator,
    vlm,
    base64_jpeg: str,
    loop: asyncio.AbstractEventLoop,
) -> bool:
    """
    Given extracted quiz data, ask the VLM which option(s) to pick,
    click them, and submit the quiz.

    `backend` is any object satisfying browser.backend.PageBackend, so the same
    logic drives a Playwright browser or the managed-browser extension.

    Returns True if answers were successfully clicked.
    """
    if quiz_data.get("questionType") == "free_text":
        return await _solve_free_text(backend, quiz_data, accumulator, vlm, base64_jpeg, loop)

    question = quiz_data.get("questionText", "").strip()
    options = quiz_data.get("options", [])

    if not options:
        print("[solver] No answer options found — skipping.")
        return False

    if not question:
        print("[solver] No question text extracted — using screenshot context only.")
        question = "(Question text not detected — see screenshot)"

    option_labels = [
        opt["label"] or opt["value"] or f"Option {i + 1}" for i, opt in enumerate(options)
    ]

    print(f"[solver] Question: {question[:120]}")
    for i, label in enumerate(option_labels):
        print(f"  {chr(65 + i)}. {label}")

    # Ask the VLM
    context = accumulator.get_summary()
    raw_answer = await loop.run_in_executor(
        None, vlm.answer_quiz, base64_jpeg, question, option_labels, context
    )
    print(f"[solver] VLM answer: {raw_answer}")

    # Parse letter(s) from the response: e.g. "B" or "A, C"
    chosen_indices = _parse_answer_letters(raw_answer, len(options))
    if not chosen_indices:
        print("[solver] Could not parse answer letters from VLM response.")
        return False

    # Click the chosen options
    for idx in chosen_indices:
        opt = options[idx]
        print(f"[solver] Clicking option {chr(65 + idx)}: {opt['label']}")
        await backend.click_option(opt)

    # Submit the quiz
    await backend.submit()
    return True


def _parse_answer_letters(response: str, num_options: int) -> list[int]:
    """
    Parse letter(s) like 'B' or 'A, C' or 'A and C' from the VLM response.
    Returns a list of 0-based indices.
    """
    # Find all capital letters A-Z in the response
    letters = re.findall(r"\b([A-Z])\b", response.upper())
    indices = []
    for letter in letters:
        idx = ord(letter) - ord("A")
        if 0 <= idx < num_options and idx not in indices:
            indices.append(idx)
    return indices


async def _solve_free_text(
    backend,
    quiz_data: dict,
    accumulator,
    vlm,
    base64_jpeg: str,
    loop: asyncio.AbstractEventLoop,
) -> bool:
    """Handle a free-text quiz question: generate an answer and type it into the field."""
    question = quiz_data.get("questionText", "").strip()
    inputs = quiz_data.get("options", [])

    if not inputs:
        print("[solver] No text input fields found — skipping.")
        return False

    if not question:
        print("[solver] No question text extracted — using screenshot context only.")
        question = "(Question text not detected — see screenshot)"

    print(f"[solver] Free-text question: {question[:120]}")

    context = accumulator.get_summary()
    raw_answer = await loop.run_in_executor(
        None, vlm.answer_free_text, base64_jpeg, question, context
    )
    answer = raw_answer.strip()
    print(f"[solver] VLM free-text answer: {answer}")

    await backend.type_answer(inputs[0], answer)
    # Report what actually happened: a page with no submit control is usually a
    # false positive, and claiming success would loop on it forever.
    return await backend.submit()
