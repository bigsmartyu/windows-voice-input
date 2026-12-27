"""普通话本地识别，优先使用已缓存的模型。"""
import contextlib
import importlib.util
import logging
import os
from pathlib import Path
import sys
import threading
import time

log = logging.getLogger("voice")


class Speech:
    """faster-whisper 识别；首次使用时加载模型（之后常驻内存）。"""

    def __init__(self, hotwords=''):
        self.hotwords = hotwords  # 常用专有名词，提示识别引擎
        self.model = None
        self.device = None
        self.lock = threading.Lock()
        self.converter = None
        if importlib.util.find_spec('opencc'):
            try:
                import opencc
                self.converter = opencc.OpenCC('t2s')
            except Exception:
                self.converter = None

    @staticmethod
    def cuda_libraries():
        """显卡识别需要 cuBLAS / cuDNN；借用 PyTorch 自带的那份（不导入 torch，避免 OpenMP 冲突）。"""
        if sys.platform != 'win32':
            return
        for package in ('torch', 'nvidia'):
            spec = importlib.util.find_spec(package)
            if not spec or not spec.submodule_search_locations:
                continue
            base = Path(list(spec.submodule_search_locations)[0])
            folders = [base / 'lib'] if package == 'torch' else list(base.glob('*/bin'))
            for folder in folders:
                if folder.is_dir() and str(folder) not in os.environ.get('PATH', ''):
                    with contextlib.suppress(OSError):
                        os.add_dll_directory(str(folder))
                    os.environ['PATH'] = str(folder) + os.pathsep + os.environ.get('PATH', '')

    @staticmethod
    def available():
        return importlib.util.find_spec('faster_whisper') is not None

    def load(self, prefer_gpu=True):
        with self.lock:
            if self.model:
                return self.model
            self.cuda_libraries()
            from faster_whisper import WhisperModel

            def make(name, device, compute):
                # 优先用本机已下载的模型，不联网；本机没有时才下载
                try:
                    return WhisperModel(name, device=device, compute_type=compute, local_files_only=True)
                except Exception:
                    if os.environ.get('HF_HUB_OFFLINE') == '1' or Path(name).is_dir():
                        raise
                    return WhisperModel(name, device=device, compute_type=compute)

            began = time.monotonic()
            name = None
            import ctranslate2
            if prefer_gpu and os.environ.get('VOICE_DEVICE', 'auto') != 'cpu' and ctranslate2.get_cuda_device_count() > 0:
                name = os.environ.get('VOICE_ASR_MODEL', 'mobiuslabsgmbh/faster-whisper-large-v3-turbo')
                try:
                    self.model, self.device = make(name, 'cuda', 'float16'), 'cuda'
                except Exception:
                    log.warning('显卡语音识别不可用，改用 CPU', exc_info=True)
                    self.model = None
            if not self.model:
                name = os.environ.get('VOICE_ASR_CPU_MODEL', 'small')
                self.model, self.device = make(name, 'cpu', 'int8'), 'cpu'
            log.info('语音识别模型 %s 已加载（%s，%.1f 秒）', name, self.device, time.monotonic() - began)
            return self.model

    def transcribe(self, path):
        model = self.load()
        try:
            return self._run(model, path)
        except Exception:
            if self.device != 'cuda':
                raise
            # 显卡环境不完整时退回 CPU
            with self.lock:
                self.model = None
            return self._run(self.load(prefer_gpu=False), path)

    @staticmethod
    def load_wav(path):
        """自己解码 WAV（录音为 16 kHz 单声道），不依赖 PyAV；其他格式交给 faster-whisper。"""
        import wave
        import numpy as np
        try:
            with wave.open(str(path), 'rb') as w:
                channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
                raw = w.readframes(w.getnframes())
        except (wave.Error, EOFError):
            return str(path)
        if width != 2:
            return str(path)
        audio = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
        if channels > 1:
            audio = audio.reshape(-1, channels).mean(axis=1)
        if rate != 16000 and len(audio):
            target = int(len(audio) * 16000 / rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, target), np.arange(len(audio)), audio).astype(np.float32)
        return audio

    def words(self):
        return str(self.hotwords or '')[:300]

    @staticmethod
    def prepare(audio):
        """麦克风音量有时偏小：峰值过低时放大（最多 8 倍），识别更稳。"""
        if isinstance(audio, str) or not len(audio):
            return audio
        import numpy as np
        peak = float(np.max(np.abs(audio)))
        if 0 < peak < 0.5:
            audio = (audio * min(0.9 / peak, 8.0)).astype(np.float32)
        return audio

    def _run(self, model, path):
        words = self.words()
        # 静音判定放宽、前后多留一点，避免句首句尾被切掉；不沿用上一段的文字，减少重复和臆造
        segments, _ = model.transcribe(self.prepare(self.load_wav(path)), language='zh', beam_size=5, vad_filter=True,
                                       vad_parameters={'min_silence_duration_ms': 700, 'speech_pad_ms': 400},
                                       condition_on_previous_text=False,
                                       initial_prompt='以下是普通话的句子，请使用简体中文并加上标点。'
                                       + (f'可能出现的词：{words}。' if words else ''))
        text = ''.join(s.text for s in segments).strip()
        if self.converter:
            text = self.converter.convert(text)
        return text
