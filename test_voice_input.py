"""本地自检。不访问麦克风和剪贴板，不注入按键，不需要下载模型。"""
import queue
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
import numpy as np
import voice_input as v


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.app = a = v.App.__new__(v.App)
        a.mode = a.busy = a.raw_pending = None
        a.job = 0
        a.target = 50
        a.paused = False
        a.overlay, a.recorder = Mock(), Mock()
        a.recorder.stop.return_value = np.ones(16000, dtype=np.int16)
        self.enterContext(patch.object(v, "events", queue.Queue()))
        self.enterContext(patch.object(v.win32gui, "GetForegroundWindow", return_value=50))
        self.paste = self.enterContext(patch.object(v, "type_text"))
        self.work = self.enterContext(patch.object(v.threading, "Thread"))

    def actions(self, *names):
        for name in names:
            self.app.handle(name)

    def test_hold(self):
        self.actions("press", "hold_start", "hold_end")
        self.work.return_value.start.assert_called_once()
        self.assertEqual(self.work.call_args.kwargs["args"][2], v.config["hold_mode"])
        self.app.handle("done", 1, "你好", None, 50)
        self.paste.assert_called_once_with("你好", 50)

    def test_double_tap(self):
        self.actions("press", "tap", "press", "double_tap")
        self.assertEqual(self.app.mode, "toggle")
        self.actions("press", "tap")
        self.work.return_value.start.assert_called_once()
        self.assertEqual(self.work.call_args.kwargs["args"][2], v.config["double_tap_mode"])

    def test_shortcut_tap_escape(self):
        self.actions("press", "combo", "hold_end", "press", "tap", "press", "hold_start", "esc", "hold_end")
        self.work.assert_not_called()
        self.paste.assert_not_called()

    def test_short_audio(self):
        self.app.recorder.stop.return_value = np.zeros(4000, dtype=np.int16)
        self.actions("press", "hold_start", "hold_end")
        self.work.assert_not_called()
        self.assertIsNone(self.app.mode)

    def test_cancel_pending(self):
        self.actions("press", "hold_start", "hold_end", "esc")
        self.app.handle("done", 1, "不应粘贴", None, 50)
        self.paste.assert_not_called()

    def test_cancel_cleanup(self):
        self.app.busy = 7
        self.app.raw_pending = (7, "原文")
        self.actions("esc")
        self.app.handle(*v.events.get_nowait())
        self.app.handle("done", 7, "迟到的结果", None, 50)
        self.paste.assert_called_once_with("原文", 50)

    def test_cleanup_fallback(self):
        self.app.busy = 1
        with patch.object(v, "transcribe", return_value="原文"), patch.object(v, "polish", side_effect=OSError):
            self.app.process(1, np.zeros(16000), "organize", 50)
        while not v.events.empty():
            self.app.handle(*v.events.get_nowait())
        self.paste.assert_called_once_with("原文", 50)

    def test_temp_audio_deleted_on_error(self):
        with patch.object(v.speech, "transcribe", side_effect=RuntimeError) as recognize:
            with self.assertRaises(RuntimeError):
                v.transcribe(np.zeros(16000, dtype=np.int16))
            self.assertFalse(Path(recognize.call_args.args[0]).exists())

    def test_resample(self):
        r = v.Recorder()
        r.rate = 48000
        r.chunks = [np.zeros((48000, 1), dtype=np.int16)]
        self.assertEqual(len(r.stop()), v.RATE)

    def test_pause(self):
        self.app.handle("paused", True)
        self.actions("press", "hold_start", "hold_end")
        self.app.recorder.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
