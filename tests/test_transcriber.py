import importlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

import numpy as np

from content.transcriber import (
    SILENCE_RMS_THRESHOLD,
    Transcriber,
    _FasterWhisperBackend,
    _mlx_runtime_available,
    _MLXWhisperBackend,
    clean_transcript,
    is_silent,
)


class SilenceGateTest(unittest.TestCase):
    def test_silent_chunk_is_detected(self) -> None:
        self.assertTrue(is_silent(np.zeros(16000, dtype=np.float32)))

    def test_quiet_noise_is_treated_as_silence(self) -> None:
        rng = np.random.default_rng(0)
        noise = (rng.standard_normal(16000) * (SILENCE_RMS_THRESHOLD / 4)).astype(np.float32)

        self.assertTrue(is_silent(noise))

    def test_speech_level_signal_is_not_silent(self) -> None:
        tone = (0.2 * np.sin(np.linspace(0, 200 * np.pi, 16000))).astype(np.float32)

        self.assertFalse(is_silent(tone))

    def test_empty_chunk_is_silent(self) -> None:
        self.assertTrue(is_silent(np.array([], dtype=np.float32)))


class CleanTranscriptTest(unittest.TestCase):
    def test_keeps_real_speech(self) -> None:
        self.assertEqual(
            clean_transcript("  Export control   applies.\n"),
            "Export control applies.",
        )

    def test_drops_known_hallucinations(self) -> None:
        for text in ("you", "You.", "Thank you.", "thanks for watching", "[Music]"):
            self.assertEqual(clean_transcript(text), "", text)

    def test_drops_single_characters(self) -> None:
        self.assertEqual(clean_transcript("a"), "")

    def test_empty_input(self) -> None:
        self.assertEqual(clean_transcript(""), "")
        self.assertEqual(clean_transcript(None), "")


class TranscriberSilenceTest(unittest.TestCase):
    def _transcriber_with_fake_backend(self) -> tuple[Transcriber, Mock]:
        backend = Mock()
        backend.name = "fake"
        backend.transcribe_chunk.return_value = "you"
        transcriber = Transcriber.__new__(Transcriber)
        transcriber._model_size = "small"
        transcriber._backend = backend
        transcriber.backend_name = backend.name
        return transcriber, backend

    def test_silent_audio_never_reaches_the_model(self) -> None:
        transcriber, backend = self._transcriber_with_fake_backend()

        self.assertEqual(transcriber.transcribe_chunk(np.zeros(16000, dtype=np.float32)), "")
        backend.transcribe_chunk.assert_not_called()

    def test_hallucinated_text_is_dropped(self) -> None:
        transcriber, backend = self._transcriber_with_fake_backend()
        tone = (0.2 * np.sin(np.linspace(0, 200 * np.pi, 16000))).astype(np.float32)

        self.assertEqual(transcriber.transcribe_chunk(tone), "")
        backend.transcribe_chunk.assert_called_once()

    def test_real_speech_is_returned(self) -> None:
        transcriber, backend = self._transcriber_with_fake_backend()
        backend.transcribe_chunk.return_value = "  Export control applies.  "
        tone = (0.2 * np.sin(np.linspace(0, 200 * np.pi, 16000))).astype(np.float32)

        self.assertEqual(transcriber.transcribe_chunk(tone), "Export control applies.")


class TranscriberTest(unittest.TestCase):
    def _faster_whisper_modules(
        self,
        *,
        model_path: str = "/cache/faster-whisper-small",
        download_error: Exception | None = None,
    ) -> tuple[dict[str, types.ModuleType], Mock, Mock]:
        whisper_model = Mock()
        download_model = Mock(
            return_value=model_path,
            side_effect=download_error,
        )

        package = types.ModuleType("faster_whisper")
        package.WhisperModel = whisper_model
        utils = types.ModuleType("faster_whisper.utils")
        utils.download_model = download_model
        return (
            {
                "faster_whisper": package,
                "faster_whisper.utils": utils,
            },
            whisper_model,
            download_model,
        )

    def test_detects_mlx_runtime_on_apple_silicon(self) -> None:
        with (
            patch("content.transcriber.platform.system", return_value="Darwin"),
            patch("content.transcriber.platform.machine", return_value="arm64"),
            patch.object(importlib, "import_module") as import_module,
        ):
            self.assertTrue(_mlx_runtime_available())

        import_module.assert_called_once_with("mlx_whisper")

    def test_mlx_runtime_is_unavailable_when_import_fails(self) -> None:
        with (
            patch("content.transcriber.platform.system", return_value="Darwin"),
            patch("content.transcriber.platform.machine", return_value="arm64"),
            patch.object(
                importlib,
                "import_module",
                side_effect=ImportError("mlx-whisper is not installed"),
            ),
        ):
            self.assertFalse(_mlx_runtime_available())

    def test_mlx_runtime_is_unavailable_on_other_platforms(self) -> None:
        with (
            patch("content.transcriber.platform.system", return_value="Linux"),
            patch.object(importlib, "import_module") as import_module,
        ):
            self.assertFalse(_mlx_runtime_available())

        import_module.assert_not_called()

    def test_automatically_uses_mlx_when_available(self) -> None:
        backend = Mock()
        backend.name = "mlx"

        with (
            patch("content.transcriber._mlx_runtime_available", return_value=True),
            patch(
                "content.transcriber._MLXWhisperBackend",
                return_value=backend,
            ) as mlx_backend,
            patch("content.transcriber._FasterWhisperBackend") as faster_backend,
        ):
            transcriber = Transcriber("small")

        mlx_backend.assert_called_once_with("small")
        faster_backend.assert_not_called()
        self.assertEqual(transcriber.backend_name, "mlx")

    def test_falls_back_to_faster_whisper_when_mlx_is_unavailable(self) -> None:
        backend = Mock()
        backend.name = "faster-whisper"

        with (
            patch("content.transcriber._mlx_runtime_available", return_value=False),
            patch("content.transcriber._MLXWhisperBackend") as mlx_backend,
            patch(
                "content.transcriber._FasterWhisperBackend",
                return_value=backend,
            ) as faster_backend,
        ):
            transcriber = Transcriber("small")

        mlx_backend.assert_not_called()
        faster_backend.assert_called_once_with("small")
        self.assertEqual(transcriber.backend_name, "faster-whisper")

    def test_eagerly_loads_and_warms_mlx_from_the_local_cache(self) -> None:
        transcribe = Mock(
            side_effect=[
                {"text": ""},
                {"text": "  locally transcribed  "},
            ]
        )
        mlx_whisper = types.ModuleType("mlx_whisper")
        mlx_whisper.transcribe = transcribe

        with (
            patch.dict(sys.modules, {"mlx_whisper": mlx_whisper}),
            patch(
                "huggingface_hub.snapshot_download",
                return_value="/cache/mlx-whisper-small",
            ) as snapshot_download,
        ):
            backend = _MLXWhisperBackend("small")
            text = backend.transcribe_chunk(np.ones(16_000, dtype=np.float32))

        snapshot_download.assert_called_once_with(
            repo_id="mlx-community/whisper-small-mlx",
            allow_patterns=["config.json", "weights.npz"],
            local_files_only=True,
        )
        warmup = transcribe.call_args_list[0]
        np.testing.assert_array_equal(
            warmup.args[0],
            np.zeros(16_000, dtype=np.float32),
        )
        self.assertEqual(
            warmup.kwargs,
            {
                "path_or_hf_repo": "/cache/mlx-whisper-small",
                "language": "en",
                "temperature": 0.0,
                "verbose": None,
            },
        )
        self.assertEqual(text, "locally transcribed")

    def test_eagerly_loads_faster_whisper_from_the_local_cache(self) -> None:
        modules, whisper_model, download_model = self._faster_whisper_modules()

        with patch.dict(sys.modules, modules):
            backend = _FasterWhisperBackend("small")

        download_model.assert_called_once_with(
            "small",
            local_files_only=True,
        )
        whisper_model.assert_called_once_with(
            "/cache/faster-whisper-small",
            device="auto",
            compute_type="auto",
        )
        self.assertIs(backend._model, whisper_model.return_value)

    def test_reports_when_faster_whisper_model_is_not_cached(self) -> None:
        modules, whisper_model, _ = self._faster_whisper_modules(
            download_error=OSError("cache miss")
        )

        with patch.dict(sys.modules, modules):
            with self.assertRaisesRegex(RuntimeError, "Run `make setup`"):
                _FasterWhisperBackend("small")

        whisper_model.assert_not_called()

    def test_reports_when_mlx_model_is_not_cached(self) -> None:
        mlx_whisper = types.ModuleType("mlx_whisper")
        mlx_whisper.transcribe = Mock()

        with (
            patch.dict(sys.modules, {"mlx_whisper": mlx_whisper}),
            patch(
                "huggingface_hub.snapshot_download",
                side_effect=OSError("cache miss"),
            ),
            self.assertRaisesRegex(RuntimeError, "Run `make setup`"),
        ):
            _MLXWhisperBackend("small")

        mlx_whisper.transcribe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
