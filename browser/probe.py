"""Setup probe: check that a page driver can actually see the course page.

`trainee --probe` uses this to answer three questions before a real run:

* does a screenshot come back, and does it contain content (a capture policy
  that blanks frames shows up here as a near-uniform image);
* is a quiz visible on the page;
* is a video playing.

It works for both drivers, so the same command validates a Playwright setup and
a managed-browser extension setup.
"""

from __future__ import annotations

import base64
from io import BytesIO

from PIL import Image, ImageStat

# Standard deviation of luminance below which a frame is treated as blank.
# A real page is never this uniform; a policy-blocked capture is.
BLANK_STDDEV = 2.0


def describe_jpeg(base64_jpeg: str | None) -> dict:
    """Summarise a base64 JPEG: size, byte count, brightness, blankness."""
    if not base64_jpeg:
        return {"present": False, "reason": "no frame returned"}

    try:
        raw = base64.b64decode(base64_jpeg)
        with Image.open(BytesIO(raw)) as image:
            width, height = image.size
            stats = ImageStat.Stat(image.convert("L"))
            mean = float(stats.mean[0])
            stddev = float(stats.stddev[0])
    except Exception as error:  # noqa: BLE001 - any decode failure is "no frame"
        return {"present": False, "reason": f"could not decode frame: {error}"}

    return {
        "present": True,
        "bytes": len(raw),
        "width": width,
        "height": height,
        "mean": round(mean, 2),
        "stddev": round(stddev, 2),
        "looks_blank": stddev < BLANK_STDDEV,
    }


async def probe_backend(backend, quality: int = 75) -> dict:
    """Collect one capture, one quiz detection, and one video probe."""
    capture = describe_jpeg(await backend.capture_jpeg(quality))
    quiz = await backend.detect_quiz()
    video = await backend.video_state()
    return {"capture": capture, "quiz": quiz, "video": video}


def format_report(report: dict) -> str:
    """Render a probe report as the lines trainee prints."""
    capture = report.get("capture") or {}
    lines = ["", "Probe results"]

    if capture.get("present"):
        lines.append(
            "  capture : "
            f"{capture['width']}x{capture['height']}, {capture['bytes']} bytes, "
            f"mean {capture['mean']}, stddev {capture['stddev']}"
        )
        lines.append(
            "  blank   : "
            + (
                "YES — the page captured as a near-uniform image"
                if capture["looks_blank"]
                else "no"
            )
        )
    else:
        lines.append(f"  capture : unavailable ({capture.get('reason', 'unknown')})")

    quiz = report.get("quiz")
    if quiz:
        lines.append(
            "  quiz    : detected "
            f"({quiz.get('selector')}, {quiz.get('questionType', 'multiple_choice')}, "
            f"{quiz.get('count', '?')} match(es))"
        )
    else:
        lines.append("  quiz    : none detected on this page")

    video = report.get("video")
    if video:
        state = "playing" if not video.get("paused") and not video.get("ended") else "not playing"
        duration = video.get("duration") or 0
        lines.append(f"  video   : present, {state}, duration {duration:.0f}s")
    else:
        lines.append("  video   : none")

    lines.append("")
    return "\n".join(lines)
