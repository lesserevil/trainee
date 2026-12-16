import unittest

from browser.backend import PageBackend
from browser.extension_backend import ExtensionBackend
from browser.extension_bridge import ExtensionError
from config import Config


class FakeBridge:
    """Stands in for ExtensionBridge; records requests, returns canned replies."""

    def __init__(self, replies: dict | None = None):
        self.replies = replies or {}
        self.calls: list[tuple[str, dict]] = []
        self.started = False
        self.stopped = False
        self.frames = [
            {"frameKey": "top-1", "tabId": 7, "top": True, "url": "https://lms.example/module/1"},
            {
                "frameKey": "child-1",
                "tabId": 7,
                "top": False,
                "url": "https://scorm.example/launch",
            },
        ]

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def wait_for_extension(self, timeout=None):
        return None

    async def request(self, method: str, **params):
        self.calls.append((method, params))
        if method in self.replies:
            reply = self.replies[method]
            if isinstance(reply, Exception):
                raise reply
            return reply
        if method == "tabs":
            return {"frames": self.frames}
        return {}


def _config(**overrides) -> Config:
    base = dict(extension_port=8917, extension_connect_timeout=1.0)
    base.update(overrides)
    return Config(**base)


class ExtensionBackendLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_selects_the_matching_tab(self) -> None:
        bridge = FakeBridge(replies={"set_target": {"tabId": 7}})
        backend = ExtensionBackend(_config(), bridge=bridge)

        await backend.start("https://lms.example/module/1")

        self.assertTrue(bridge.started)
        methods = [method for method, _ in bridge.calls]
        self.assertEqual(methods[:2], ["tabs", "set_target"])
        self.assertEqual(bridge.calls[1][1], {"tabId": 7})

    async def test_start_falls_back_to_top_most_tab(self) -> None:
        bridge = FakeBridge(
            replies={
                "tabs": {
                    "frames": [
                        {
                            "frameKey": "a",
                            "tabId": 3,
                            "top": False,
                            "url": "https://other.example/",
                        },
                    ]
                }
            }
        )
        backend = ExtensionBackend(_config(), bridge=bridge)

        await backend.start("https://lms.example/module/1")

        self.assertEqual(bridge.calls[-1], ("set_target", {"tabId": 3}))

    async def test_start_uses_an_open_tab_when_no_frame_is_registered(self) -> None:
        # The tab existed before the extension was installed, so no content
        # script has registered yet; the worker injects one on set_target.
        bridge = FakeBridge(
            replies={
                "tabs": {
                    "frames": [],
                    "tabs": [
                        {"tabId": 11, "url": "https://lms.example/module/1", "active": True},
                        {"tabId": 12, "url": "https://mail.example/", "active": False},
                    ],
                },
                "set_target": {"tabId": 11, "frames": 2},
            }
        )
        backend = ExtensionBackend(_config(), bridge=bridge)

        await backend.start("https://lms.example/module/1")

        self.assertEqual(bridge.calls[-1], ("set_target", {"tabId": 11}))

    async def test_start_falls_back_to_the_active_tab(self) -> None:
        bridge = FakeBridge(
            replies={
                "tabs": {
                    "frames": [],
                    "tabs": [
                        {"tabId": 21, "url": "https://a.example/", "active": False},
                        {"tabId": 22, "url": "https://b.example/", "active": True},
                    ],
                },
            }
        )
        backend = ExtensionBackend(_config(), bridge=bridge)

        await backend.start("https://unrelated.example/course")

        self.assertEqual(bridge.calls[-1], ("set_target", {"tabId": 22}))

    async def test_start_tolerates_missing_tabs(self) -> None:
        bridge = FakeBridge(replies={"tabs": {"frames": []}})
        backend = ExtensionBackend(_config(), bridge=bridge)

        await backend.start("https://lms.example/module/1")

        self.assertNotIn("set_target", [method for method, _ in bridge.calls])

    async def test_browser_stop_event_reaches_the_run_loop(self) -> None:
        reasons: list[str] = []
        bridge = FakeBridge()
        backend = ExtensionBackend(_config(), bridge=bridge, on_stop=reasons.append)

        await backend.start("https://lms.example/module/1")
        backend._handle_event("stop")

        self.assertEqual(reasons, ["finished from the browser"])

    async def test_stop_stops_the_bridge(self) -> None:
        bridge = FakeBridge()
        backend = ExtensionBackend(_config(), bridge=bridge)

        await backend.stop()

        self.assertTrue(bridge.stopped)

    async def test_satisfies_the_page_backend_protocol(self) -> None:
        backend = ExtensionBackend(_config(), bridge=FakeBridge())

        self.assertIsInstance(backend, PageBackend)


class ExtensionBackendBehaviourTest(unittest.IsolatedAsyncioTestCase):
    async def _started(self, replies: dict | None = None) -> tuple[ExtensionBackend, FakeBridge]:
        bridge = FakeBridge(replies=replies)
        backend = ExtensionBackend(_config(), bridge=bridge)
        await backend.start("https://lms.example/module/1")
        bridge.calls.clear()
        return backend, bridge

    async def test_capture_returns_jpeg(self) -> None:
        backend, bridge = await self._started({"capture": {"jpeg": "QUJD", "tabId": 7}})

        self.assertEqual(await backend.capture_jpeg(80), "QUJD")
        self.assertEqual(bridge.calls[-1], ("capture", {"quality": 80}))

    async def test_capture_returns_none_when_the_extension_fails(self) -> None:
        backend, _ = await self._started({"capture": ExtensionError("capture failed")})

        self.assertIsNone(await backend.capture_jpeg())

    async def test_detect_and_extract_quiz_share_the_frame_key(self) -> None:
        backend, bridge = await self._started(
            {
                "detect_quiz": {
                    "detected": True,
                    "selector": "#quiz",
                    "count": 1,
                    "questionType": "multiple_choice",
                    "frameKey": "child-1",
                },
                "extract_quiz": {"questionText": "Pick one", "options": [{"label": "A"}]},
            }
        )

        detection = await backend.detect_quiz()
        self.assertEqual(detection["selector"], "#quiz")
        extracted = await backend.extract_quiz("multiple_choice")

        self.assertEqual(extracted["questionText"], "Pick one")
        self.assertEqual(
            bridge.calls[-1],
            ("extract_quiz", {"frameKey": "child-1", "questionType": "multiple_choice"}),
        )

    async def test_extract_without_detection_reports_an_error(self) -> None:
        backend, bridge = await self._started()

        extracted = await backend.extract_quiz()

        self.assertEqual(extracted["options"], [])
        self.assertIn("error", extracted)
        self.assertEqual(bridge.calls, [])

    async def test_advance_reports_success_from_the_extension(self) -> None:
        backend, _ = await self._started({"advance": {"clicked": True, "selector": ".btn-next"}})
        self.assertTrue(await backend.advance())

    async def test_advance_is_false_when_no_control_is_found(self) -> None:
        backend, _ = await self._started({"advance": {"clicked": False, "selector": None}})
        self.assertFalse(await backend.advance())

    async def test_video_state_passes_through(self) -> None:
        backend, _ = await self._started({"video_state": {"paused": False, "ended": False}})

        self.assertEqual(await backend.video_state(), {"paused": False, "ended": False})

    async def test_click_type_and_submit_target_the_detected_frame(self) -> None:
        backend, bridge = await self._started(
            {
                "detect_quiz": {"detected": True, "selector": "#quiz", "frameKey": "top-1"},
                "click_option": {"ok": True, "via": "label"},
                "type_answer": {"ok": True, "via": "id"},
                "submit": {"clicked": True, "selector": "button[type='submit']"},
            }
        )
        await backend.detect_quiz()

        await backend.click_option({"label": "Yes"})
        await backend.type_answer({"id": "answer"}, "42")
        self.assertTrue(await backend.submit())

        self.assertEqual(
            bridge.calls[1], ("click_option", {"frameKey": "top-1", "option": {"label": "Yes"}})
        )
        self.assertEqual(
            bridge.calls[2],
            ("type_answer", {"frameKey": "top-1", "option": {"id": "answer"}, "text": "42"}),
        )
        self.assertEqual(bridge.calls[3], ("submit", {"frameKey": "top-1"}))

    async def test_click_before_detection_is_a_no_op(self) -> None:
        backend, bridge = await self._started()

        await backend.click_option({"label": "Yes"})

        self.assertEqual(bridge.calls, [])


if __name__ == "__main__":
    unittest.main()
