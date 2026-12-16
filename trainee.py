"""trainee — AI-powered course taker.

Watches a browser-based training course in real time and answers quizzes
automatically using a local vision-language model.

Usage:
    python trainee.py --url "https://example.com/course/module1"
    python trainee.py --url "..." --backend nvidia --interval 2.0 --headless
    python trainee.py --url "..." --backend nvidia --no-audio  # diagnostic only
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

from browser.backend import create_backend
from browser.extension_bridge import ExtensionUnavailable
from browser.probe import format_report, probe_backend
from config import (
    DEFAULT_DRIVER,
    DEFAULT_EXTENSION_PORT,
    DEFAULT_MODEL_ID,
    DEFAULT_NVIDIA_API_BASE_URL,
    DEFAULT_NVIDIA_API_KEY_ENV,
    DEFAULT_WHISPER_MODEL_SIZE,
    Config,
)
from content.audio_capture import check_audio_setup
from content.playback import ADVANCE, playback_progress
from content.stop import DEFAULT_STOP_FILE, StopSignal, wait_for_start
from content.watcher import capture_content_frame
from context.accumulator import ContextAccumulator
from model.vlm import VisionModel
from quiz.solver import solve_and_click


class _RunFinished(Exception):
    """Raised inside the run loop when a human asked to finish."""


def _default_knowledge_base_path(config: Config) -> Path | None:
    if not config.save_knowledge_base:
        return None
    if config.knowledge_base_file:
        return Path(config.knowledge_base_file).expanduser()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    knowledge_dir = Path(config.knowledge_base_dir).expanduser()
    path = knowledge_dir / f"trainee-{stamp}.md"
    counter = 2
    while path.exists():
        path = knowledge_dir / f"trainee-{stamp}-{counter}.md"
        counter += 1
    return path


async def run(url: str, config: Config) -> None:
    loop = asyncio.get_event_loop()

    # 0. Pre-flight check: audio setup must be complete before we do anything else
    if config.use_audio:
        check_audio_setup()

    # 1. Load required local audio components before starting browser work.
    audio_capture = None
    transcriber = None
    if config.use_audio:
        from content.audio_capture import AudioCapture
        from content.transcriber import Transcriber

        try:
            audio_capture = AudioCapture(chunk_seconds=config.audio_chunk_seconds)
            transcriber = Transcriber(model_size=config.whisper_model_size)
        except RuntimeError as e:
            print(f"[audio] ERROR: {e}")
            print(
                "[audio] Audio capture is required for normal operation. "
                "Fix audio setup or use --no-audio only for diagnostics."
            )
            raise

    # 2. Load VLM (blocking, runs in the current thread before we start async work)
    vlm = VisionModel.get(
        model_id=config.model_id,
        max_model_len=config.max_model_len,
        max_images=config.max_vllm_images_per_prompt,
        backend=config.backend,
        nvidia_api_base_url=config.nvidia_api_base_url,
        nvidia_api_key_env=config.nvidia_api_key_env,
        nvidia_max_tokens=config.nvidia_max_tokens,
    )

    # 3. Start the page driver (own browser, or an already-running managed one)
    stop = StopSignal(config.stop_file)
    backend = create_backend(config, on_stop=stop.request)
    await backend.start(url)

    # Pause so the user can log in, accept terms, or navigate to the right page
    print("\n" + "=" * 60)
    print("  Browser is open and ready.")
    print("  Log in, accept any terms, and navigate to the start of the course.")
    print("  When you're ready for the AI to begin watching, press Enter here.")
    print("=" * 60)
    print("  > Press Enter to start... ")
    interactive = sys.stdin is not None and sys.stdin.isatty()
    started = await wait_for_start(stop, sys.stdin.readline if interactive else None)
    if not started:
        print(f"\n[trainee] Finishing before starting: {stop.reason}")
        await backend.stop()
        stop.cleanup()
        return
    print()
    stop.watch_stdin(loop)
    print(
        '[trainee] To finish the run: press Enter here, use "Finish run" in the '
        f"browser extension, or create {config.stop_file}."
    )

    # 4. Start required audio capture, unless disabled for diagnostics.
    if audio_capture is not None:
        try:
            audio_capture.start()
        except RuntimeError as e:
            print(f"[audio] ERROR: {e}")
            print(
                "[audio] Audio capture is required for normal operation. "
                "Fix audio setup or use --no-audio only for diagnostics."
            )
            raise

    # 5. Context accumulator and live Markdown knowledge base
    knowledge_base_path = _default_knowledge_base_path(config)
    accumulator = ContextAccumulator(
        vlm,
        compress_every=config.compress_every_n_frames,
        knowledge_base_path=knowledge_base_path,
        metadata={
            "Course URL": url,
            "Model backend": config.backend,
            "Model ID": config.model_id,
            "NVIDIA API base URL": (
                config.nvidia_api_base_url if config.backend == "nvidia" else ""
            ),
            "Audio capture": "enabled" if config.use_audio else "disabled",
        },
    )
    if accumulator.knowledge_base_path:
        print(f"[knowledge] Writing knowledge base to: {accumulator.knowledge_base_path}")

    print(f"\n[trainee] Starting course at: {url}")
    print("[trainee] Press Ctrl+C to stop.\n")

    async def pause(seconds: float) -> None:
        """Sleep, raising _RunFinished when a human asked to stop."""
        if await stop.wait(seconds):
            raise _RunFinished

    last_b64: str | None = None
    quiz_misses = 0
    video_time: float | None = None
    video_stalled = 0
    iteration = 0
    session_status = "running"

    try:
        while iteration < config.max_iterations:
            iteration += 1
            if stop.requested:
                raise _RunFinished

            # --- Drain audio queue ---
            if audio_capture and transcriber:
                chunk = audio_capture.get_chunk()
                if chunk is not None:
                    text = await loop.run_in_executor(None, transcriber.transcribe_chunk, chunk)
                    if text:
                        accumulator.add_transcript(text)

            # --- Check for quiz ---
            quiz_result = await backend.detect_quiz()
            if quiz_result and quiz_misses >= config.max_quiz_misses:
                # A page can keep matching a broad selector (a search box, a
                # filter field). Stop retrying and let the loop make progress.
                if quiz_misses == config.max_quiz_misses:
                    print("[trainee] Ignoring repeated quiz detection on this page.")
                    quiz_misses += 1
                quiz_result = None
            if quiz_result:
                question_type = quiz_result.get("questionType", "multiple_choice")
                print(
                    f"\n[trainee] Quiz detected ({quiz_result['selector']}, type={question_type})"
                )
                quiz_data = await backend.extract_quiz(question_type)

                options = quiz_data.get("options", [])

                if not options:
                    quiz_misses += 1
                    print(
                        "[trainee] Quiz detected but no options found — ignoring "
                        f"this detection ({quiz_misses}/{config.max_quiz_misses})."
                    )
                    await pause(config.screenshot_interval)
                    continue

                b64 = await backend.capture_jpeg(config.screenshot_quality)
                if b64 is None:
                    print("[trainee] Could not screenshot quiz page — waiting...")
                    await pause(config.screenshot_interval)
                    continue
                solved = await solve_and_click(backend, quiz_data, accumulator, vlm, b64, loop)
                if solved:
                    quiz_misses = 0
                    print(f"[trainee] Quiz answered. Waiting {config.post_quiz_wait}s...")
                    await pause(config.post_quiz_wait)
                else:
                    quiz_misses += 1
                    print(
                        "[trainee] Quiz not answered — ignoring this detection "
                        f"({quiz_misses}/{config.max_quiz_misses})."
                    )
                    await pause(config.screenshot_interval)
                continue

            # --- Watch content (video or slides) ---
            video_state = await backend.video_state()
            action, video_time, video_stalled = playback_progress(
                video_state,
                video_time,
                video_stalled,
                config.max_video_stall_rounds,
            )

            if action != ADVANCE:
                # A video is playing, or paused mid-lesson: keep watching it
                # instead of clicking past the content.
                if video_state and video_state.get("paused"):
                    print(
                        "[trainee] Video is paused — watching anyway "
                        f"({video_stalled}/{config.max_video_stall_rounds})."
                    )
                last_b64 = await capture_content_frame(backend, vlm, accumulator, last_b64, loop)
                await pause(config.screenshot_interval)
                continue

            # Slides / text / paused video — capture once then try to advance
            last_b64 = await capture_content_frame(backend, vlm, accumulator, last_b64, loop)

            advanced = await backend.advance()
            if advanced:
                print("[trainee] Advanced to next page.")
                last_b64 = None  # Reset duplicate detection after navigation
                quiz_misses = 0  # A new page deserves a fresh look
                video_time = None
                video_stalled = 0
                await pause(1.5)
            else:
                print("[trainee] No navigation button found — waiting...")
                await pause(config.screenshot_interval)

        session_status = "max iterations reached"

    except _RunFinished:
        session_status = stop.reason or "finished"
        print(f"\n[trainee] Finishing: {session_status}")

    except KeyboardInterrupt:
        session_status = "stopped by user"
        print("\n[trainee] Stopped by user.")

    except Exception:
        session_status = "error"
        raise

    finally:
        if accumulator.has_content:
            try:
                learnings = await loop.run_in_executor(
                    None, vlm.summarize_learnings, accumulator.get_summary()
                )
                accumulator.set_learnings(learnings)
                print("[knowledge] Wrote the course learnings summary.")
            except Exception as error:  # noqa: BLE001 - never fail a run on this
                print(f"[knowledge] Could not write the learnings summary: {error}")
        accumulator.mark_finished(session_status)
        if audio_capture:
            audio_capture.stop()
        await backend.stop()
        stop.cleanup()

    # Print final accumulated context
    print("\n" + "=" * 60)
    print("[trainee] Session complete.")
    print(f"[trainee] Total frames analyzed: {accumulator.frame_count}")
    print("\n[trainee] Accumulated course knowledge:\n")
    print(accumulator.get_summary())
    print("=" * 60)


async def probe(url: str, config: Config) -> None:
    """Connect to the page driver, report what it can see, and disconnect."""
    backend = create_backend(config)
    try:
        await backend.start(url)
        report = await probe_backend(backend, config.screenshot_quality)
    finally:
        await backend.stop()
    print(format_report(report))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="trainee — AI-powered course taker",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--url",
        required=False,
        help="URL of the training course to take (optional with --probe)",
    )
    parser.add_argument(
        "--stop-file",
        default=DEFAULT_STOP_FILE,
        help="Creating this file in the working directory finishes the run",
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help=(
            "Connect to the page driver, report whether a screenshot, quiz, and "
            "video are visible, then exit"
        ),
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL_ID,
        help="Model ID for the vision-language model",
    )
    parser.add_argument(
        "--api-base-url",
        default=DEFAULT_NVIDIA_API_BASE_URL,
        help="OpenAI-compatible API base URL for the NVIDIA backend",
    )
    parser.add_argument(
        "--api-key-env",
        default=DEFAULT_NVIDIA_API_KEY_ENV,
        help="Environment variable containing the NVIDIA API key",
    )
    parser.add_argument(
        "--api-max-tokens",
        type=int,
        default=1024,
        help="Maximum response tokens for the NVIDIA API backend",
    )
    parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Disable audio capture for diagnostic runs only",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run browser in headless mode (may break some LMS platforms)",
    )
    parser.add_argument(
        "--driver",
        default=DEFAULT_DRIVER,
        choices=["playwright", "extension"],
        help=(
            "playwright launches its own browser; extension drives an "
            "already-running browser through the trainee bridge extension"
        ),
    )
    parser.add_argument(
        "--extension-port",
        type=int,
        default=DEFAULT_EXTENSION_PORT,
        help="Local port the extension connects back to",
    )
    parser.add_argument(
        "--extension-timeout",
        type=float,
        default=300.0,
        help="Seconds to wait for the extension to connect",
    )
    parser.add_argument(
        "--no-microsoft-sso",
        action="store_true",
        help="Do not configure Microsoft SSO in trainee's browser profile",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=3.0,
        help="Screenshot interval in seconds during content watching",
    )
    parser.add_argument(
        "--max-iterations",
        type=int,
        default=500,
        help="Safety limit on main loop iterations",
    )
    parser.add_argument(
        "--knowledge-dir",
        default="knowledge",
        help="Directory for per-run Markdown knowledge base files",
    )
    parser.add_argument(
        "--knowledge-file",
        default=None,
        help="Write the run knowledge base to a specific Markdown file",
    )
    parser.add_argument(
        "--no-knowledge-base",
        action="store_true",
        help="Disable the per-run Markdown knowledge base file",
    )
    parser.add_argument(
        "--whisper-model",
        default=DEFAULT_WHISPER_MODEL_SIZE,
        help=("Whisper model size for automatic MLX/faster-whisper transcription (default: small)"),
    )
    parser.add_argument(
        "--backend",
        default="nvidia",
        choices=["nvidia", "auto", "vllm", "mlx"],
        help=(
            "Model backend: nvidia (hosted API), auto (local detect), "
            "vllm (local NVIDIA CUDA), mlx (local Apple Silicon)"
        ),
    )
    args = parser.parse_args()

    config = Config(
        model_id=args.model,
        backend=args.backend,
        nvidia_api_base_url=args.api_base_url,
        nvidia_api_key_env=args.api_key_env,
        nvidia_max_tokens=args.api_max_tokens,
        driver=args.driver,
        extension_port=args.extension_port,
        extension_connect_timeout=args.extension_timeout,
        stop_file=args.stop_file,
        use_audio=not args.no_audio,
        headless=args.headless,
        enable_microsoft_sso=not args.no_microsoft_sso,
        screenshot_interval=args.interval,
        max_iterations=args.max_iterations,
        whisper_model_size=args.whisper_model,
        save_knowledge_base=not args.no_knowledge_base,
        knowledge_base_dir=args.knowledge_dir,
        knowledge_base_file=args.knowledge_file,
    )

    if not args.url and not args.probe:
        parser.error("--url is required unless --probe is given")

    try:
        if args.probe:
            asyncio.run(probe(args.url or "", config))
            return
        asyncio.run(run(args.url, config))
    except ExtensionUnavailable as error:
        print(f"\n[trainee] {error}")
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
