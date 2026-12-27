"""Windows 本地语音输入。按住右 Ctrl 说话，双击连续录音，Esc 取消。"""
import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import queue
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import wave
from pathlib import Path

# 从开机启动项（pythonw）运行时，Anaconda 的依赖库目录可能不在 PATH 中
_prefix = Path(sys.prefix)
for _folder in (_prefix / 'Library' / 'bin', _prefix / 'DLLs', _prefix):
    if _folder.is_dir():
        os.environ['PATH'] = str(_folder) + os.pathsep + os.environ.get('PATH', '')
        try:
            os.add_dll_directory(str(_folder))
        except OSError:
            pass

BASE = Path(__file__).resolve().parent
STATE = BASE / '.state'
STATE.mkdir(exist_ok=True)
logging.basicConfig(filename=STATE / 'voice-input.log', level=logging.INFO, encoding='utf-8',
                    format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('voice')
if sys.stderr is None:  # pythonw 没有控制台
    sys.stderr = open(STATE / 'stderr.log', 'a', encoding='utf-8', buffering=1)
    sys.stdout = sys.stderr

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402
import tkinter as tk  # noqa: E402
import win32api  # noqa: E402
import win32clipboard  # noqa: E402
import win32con  # noqa: E402
import win32event  # noqa: E402
import win32gui  # noqa: E402
import winerror  # noqa: E402

from speech import Speech  # noqa: E402

user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.GetAsyncKeyState.restype = ctypes.c_short
VK_ESCAPE, VK_CONTROL, VK_V = 0x1B, 0x11, 0x56
MODIFIERS = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C, 0x14, 0x90, 0x91}
RATE = 16000

DEFAULTS = {
    'hotkey_vk': 0xA3,
    'hotkey_name': '右Ctrl',
    'hold_mode': 'raw',            # 按住说话：raw 原话 / clean 轻度润色 / organize 整理
    'double_tap_mode': 'raw',       # 启用文字整理前请先阅读 README.md
    'hold_delay': 0.25,            # 按住多久算“按住说话”（秒）
    'double_tap_window': 0.45,     # 两次轻按的间隔（秒）
    'model': '',                 # 可选的文字整理模型
    'hotwords': '',
    'max_seconds': 600,
    'restore_clipboard': True,
    'workbench_port': 8766,
}


def load_config():
    path = BASE / 'voice_input.json'
    value = {}
    if path.exists():
        try:
            value = json.loads(path.read_text(encoding='utf-8-sig'))
        except ValueError:
            raise ValueError('voice_input.json 格式有误，请修正或移走该文件后重试') from None
    if not isinstance(value, dict):
        raise ValueError('voice_input.json 需要一个 JSON 对象')
    merged = {**DEFAULTS, **value}
    if merged != value:
        path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding='utf-8')
    return merged


config = load_config()
events = queue.Queue()


def post(*event):
    events.put(event)


# ---------- 按键监听（轮询，不装钩子，不会被系统超时卸载，也不拦截任何按键） ----------

def pressed(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class KeyWatcher(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.hotkey = int(config['hotkey_vk'])
        self.others = [vk for vk in range(0x08, 0xFF) if vk not in MODIFIERS and vk != self.hotkey]

    def run(self):
        down = False
        combo = held = False
        start = 0.0
        last_tap = None
        esc = False
        while True:
            now = time.monotonic()
            hot = pressed(self.hotkey)
            if pressed(VK_ESCAPE):
                if not esc:
                    post('esc')
                esc = True
            else:
                esc = False
            if hot and not down:
                down, combo, held, start = True, False, False, now
                for vk in self.others:  # 清掉之前留下的“按过”标记
                    user32.GetAsyncKeyState(vk)
                post('press')
            elif hot and down:
                # 0x8000：正按着；0x0001：上次检查后按过（抓住很快的按键）
                if not combo and any(user32.GetAsyncKeyState(vk) & 0x8001 for vk in self.others):
                    combo = True  # 右Ctrl 组合键（如 Ctrl+C），不是语音
                    post('combo')
                elif not combo and not held and now - start >= config['hold_delay']:
                    held = True
                    post('hold_start')
            elif not hot and down:
                down = False
                if combo:
                    pass
                elif held:
                    post('hold_end')
                else:
                    if last_tap and now - last_tap < config['double_tap_window']:
                        last_tap = None
                        post('double_tap')
                    else:
                        last_tap = now
                        post('tap')
            time.sleep(0.01)


# ---------- 录音 ----------

class Recorder:
    def __init__(self):
        self.stream = None
        self.chunks = []
        self.rate = RATE
        self.level = 0.0
        self.started = 0.0

    def start(self):
        self.chunks, self.level, self.started = [], 0.0, time.monotonic()

        def callback(data, frames, when, status):
            self.chunks.append(data.copy())
            self.level = min(1.0, float(np.sqrt(np.mean((data.astype(np.float32) / 32768) ** 2))) * 6)

        for rate in (RATE, None):
            try:
                self.rate = rate or int(sd.query_devices(kind='input')['default_samplerate'])
                self.stream = sd.InputStream(samplerate=self.rate, channels=1, dtype='int16', callback=callback)
                self.stream.start()
                return
            except Exception:
                self.stream = None
                if rate is None:
                    raise

    def elapsed(self):
        return time.monotonic() - self.started

    def stop(self):
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        audio = np.concatenate(self.chunks).reshape(-1) if self.chunks else np.zeros(0, dtype=np.int16)
        self.chunks = []
        if self.rate != RATE and len(audio):
            target = int(len(audio) * RATE / self.rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, target), np.arange(len(audio)), audio).astype(np.int16)
        return audio


# ---------- 识别与整理 ----------

speech = Speech(hotwords=config.get('hotwords', ''))


def transcribe(audio):
    with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
        path = f.name
    try:
        with wave.open(path, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(audio.astype('<i2').tobytes())
        return speech.transcribe(path).strip()
    finally:
        os.unlink(path)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def polish(text, mode):
    """可选的本地整理服务。默认不会发送识别结果。"""
    port = int(config.get('workbench_port', 8766))
    token = os.environ.get('VOICE_WORKBENCH_TOKEN')
    headers = {'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{port}'}
    if token:  # 兼容已有工作台，凭据只从调用者显式设置的环境变量读取
        headers['Cookie'] = f'claude_web={token}'
    payload = {'text': text, 'mode': mode, 'model': config.get('model') or None}
    request = urllib.request.Request(f'http://127.0.0.1:{port}/api/quick',
                                     data=json.dumps(payload, ensure_ascii=False).encode(),
                                     headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=45) as r:
            return json.loads(r.read())['text'].strip()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError('整理服务不可用') from None


# ---------- 输入到当前窗口（粘贴，之后恢复原剪贴板） ----------

def open_clipboard():
    for _ in range(20):
        try:
            win32clipboard.OpenClipboard()
            return True
        except Exception:
            time.sleep(0.03)
    return False


def save_clipboard():
    saved = {}
    if not open_clipboard():
        return saved
    try:
        for fmt in (win32con.CF_UNICODETEXT, win32con.CF_DIB):
            if win32clipboard.IsClipboardFormatAvailable(fmt):
                try:
                    saved[fmt] = win32clipboard.GetClipboardData(fmt)
                except Exception:
                    pass
    finally:
        win32clipboard.CloseClipboard()
    return saved


def set_clipboard(text=None, saved=None):
    if not open_clipboard():
        raise RuntimeError('剪贴板被其他程序占用')
    try:
        win32clipboard.EmptyClipboard()
        if text is not None:
            win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
        for fmt, data in (saved or {}).items():
            win32clipboard.SetClipboardData(fmt, data)
    finally:
        win32clipboard.CloseClipboard()


def clipboard_text():
    if not open_clipboard():
        return None
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()
    return None


def focus(hwnd):
    if not hwnd or not win32gui.IsWindow(hwnd) or win32gui.GetForegroundWindow() == hwnd:
        return
    try:
        win32api.keybd_event(0x12, 0, 0, 0)  # 按一下 Alt，系统才允许切换前台窗口
        win32api.keybd_event(0x12, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def type_text(text, hwnd):
    if not hwnd or not win32gui.IsWindow(hwnd):
        raise RuntimeError('原窗口已关闭，未粘贴')
    focus(hwnd)
    time.sleep(0.05)
    if win32gui.GetForegroundWindow() != hwnd:
        raise RuntimeError('无法切回原窗口，未粘贴')
    saved = save_clipboard() if config.get('restore_clipboard', True) else {}
    set_clipboard(text)
    for vk in (0xA3, 0xA2):  # 确保两边的 Ctrl 都已松开，避免和 Ctrl+V 冲突
        if pressed(vk):
            win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(VK_V, 0, 0, 0)
    win32api.keybd_event(VK_V, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
    if saved:
        def restore():
            time.sleep(0.6)
            if clipboard_text() == text:  # 期间用户没有复制别的东西才恢复
                try:
                    set_clipboard(None, saved)
                except Exception:
                    log.warning('恢复剪贴板失败', exc_info=True)
        threading.Thread(target=restore, daemon=True).start()


# ---------- 浮窗（不抢焦点） ----------

class Overlay:
    def __init__(self, root):
        self.root = root
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes('-topmost', True)
        self.win.attributes('-alpha', 0.94)
        self.win.configure(bg='#262422')
        frame = tk.Frame(self.win, bg='#262422', padx=16, pady=10)
        frame.pack(fill='both', expand=True)
        self.dot = tk.Label(frame, text='●', fg='#d97757', bg='#262422', font=('Microsoft YaHei UI', 13))
        self.dot.pack(side='left')
        self.label = tk.Label(frame, text='', fg='#f2efe9', bg='#262422', font=('Microsoft YaHei UI', 11))
        self.label.pack(side='left', padx=(8, 12))
        self.canvas = tk.Canvas(frame, width=90, height=22, bg='#262422', highlightthickness=0)
        self.canvas.pack(side='right')
        self.bars = [self.canvas.create_rectangle(i * 13, 9, i * 13 + 7, 13, fill='#d97757', width=0) for i in range(7)]
        self.win.update_idletasks()
        self.hwnd = user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
        style = user32.GetWindowLongW(self.hwnd, -20)
        user32.SetWindowLongW(self.hwnd, -20, style | 0x08000000 | 0x00000080 | 0x00000008)  # 不激活、工具窗口、置顶
        self.hide_job = None
        self.visible = False
        self.hide()

    def show(self, text, color='#d97757', level=None, hide_after=None):
        self.label.configure(text=text)
        self.dot.configure(fg=color)
        self.set_level(level)
        self.win.update_idletasks()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        self.win.geometry(f'{w}x{h}+{(sw - w) // 2}+{sh - h - 110}')
        if not self.visible:
            user32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            self.visible = True
        if self.hide_job:
            self.root.after_cancel(self.hide_job)
            self.hide_job = None
        if hide_after:
            self.hide_job = self.root.after(int(hide_after * 1000), self.hide)

    def set_level(self, level):
        for i, bar in enumerate(self.bars):
            k = 1 - abs(i - 3) / 4
            hgt = 3 if level is None else max(3, min(22, int(level * 22 * k * (0.7 + 0.6 * ((i * 7 + int(time.time() * 20)) % 5) / 4))))
            self.canvas.coords(bar, i * 13, 11 - hgt / 2, i * 13 + 7, 11 + hgt / 2)

    def hide(self):
        self.hide_job = None
        user32.ShowWindow(self.hwnd, 0)
        self.visible = False


# ---------- 托盘图标 ----------

class Tray(threading.Thread):
    MSG = win32con.WM_USER + 20

    def __init__(self):
        super().__init__(daemon=True)
        self.hwnd = None
        self.paused = False

    def tip(self):
        hot = config['hotkey_name']
        return f'本地语音输入{"（已暂停）" if self.paused else ""}\n按住{hot}说话 · 双击{hot}连续记录'

    def run(self):
        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = 'LocalDictationTray'
        wc.lpfnWndProc = {self.MSG: self.on_notify, win32con.WM_DESTROY: lambda *a: win32gui.PostQuitMessage(0)}
        win32gui.RegisterClass(wc)
        self.hwnd = win32gui.CreateWindow(wc.lpszClassName, 'ClaudeVoiceInput', 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
        icon_path = BASE / 'microphone.ico'
        try:
            self.icon = win32gui.LoadImage(None, str(icon_path), win32con.IMAGE_ICON, 0, 0,
                                           win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
        except Exception:
            self.icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, (self.hwnd, 0, flags, self.MSG, self.icon, self.tip()))
        win32gui.PumpMessages()

    def refresh(self):
        if self.hwnd:
            flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, (self.hwnd, 0, flags, self.MSG, self.icon, self.tip()))

    def on_notify(self, hwnd, msg, wparam, lparam):
        if lparam in (win32con.WM_RBUTTONUP, win32con.WM_LBUTTONUP):
            menu = win32gui.CreatePopupMenu()
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1, '恢复语音输入' if self.paused else '暂停语音输入')
            win32gui.AppendMenu(menu, win32con.MF_STRING, 2, '打开设置文件')
            win32gui.AppendMenu(menu, win32con.MF_STRING, 3, '使用说明')
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, '')
            win32gui.AppendMenu(menu, win32con.MF_STRING, 4, '退出')
            x, y = win32gui.GetCursorPos()
            win32gui.SetForegroundWindow(hwnd)
            cmd = win32gui.TrackPopupMenu(menu, win32con.TPM_LEFTALIGN | win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY,
                                          x, y, 0, hwnd, None)
            win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
            if cmd == 1:
                self.paused = not self.paused
                self.refresh()
                post('paused', self.paused)
            elif cmd == 2:
                os.startfile(BASE / 'voice_input.json')
            elif cmd == 3:
                os.startfile(BASE / 'README.md')
            elif cmd == 4:
                post('quit')
        return 0

    def remove(self):
        if self.hwnd:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, 0))
                win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass


# ---------- 主流程 ----------

class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.overlay = Overlay(self.root)
        self.recorder = Recorder()
        self.tray = Tray()
        self.mode = None        # None / 'tentative'（刚按下）/ 'hold' / 'toggle'
        self.busy = None        # 正在识别或整理的任务编号
        self.job = 0
        self.raw_pending = None  # 整理中按 Esc 时改为输入原文
        self.target = None
        self.paused = False

    def start(self):
        self.tray.start()
        KeyWatcher().start()
        threading.Thread(target=self.preload, daemon=True).start()
        self.root.after(20, self.pump)
        self.root.after(80, self.tick)
        self.root.mainloop()

    def preload(self):
        try:
            began = time.monotonic()
            speech.load()
            post('ready')
            log.info('识别模型已加载：%s，%.1f 秒', speech.device, time.monotonic() - began)
        except Exception:
            log.exception('识别模型加载失败')
            post('error', '语音识别模型加载失败，详见日志')

    # 录音控制
    def begin(self, mode):
        self.target = win32gui.GetForegroundWindow()
        try:
            self.recorder.start()
            self.mode = mode
        except Exception as exc:
            log.exception('麦克风无法使用')
            self.mode = None
            self.overlay.show(f'麦克风无法使用：{exc}', '#e5604d', hide_after=3)

    def discard(self):
        if self.mode:
            self.recorder.stop()
        self.mode = None

    def finish(self, task):
        audio = self.recorder.stop()
        self.mode = None
        if len(audio) < RATE * 0.4:
            self.overlay.show('说话时间太短', '#9b958d', hide_after=1.2)
            return
        self.job += 1
        job = self.busy = self.job
        self.overlay.show('识别中…', '#e5b440')
        threading.Thread(target=self.process, args=(job, audio, task, self.target), daemon=True).start()

    def process(self, job, audio, task, target):
        try:
            began = time.monotonic()
            text = transcribe(audio)
            log.info('识别 %.1f 秒音频用时 %.2f 秒', len(audio) / RATE, time.monotonic() - began)
            if not text:
                post('done', job, None, '没有听清，请再说一次', target)
                return
            if self.busy != job:
                return
            if task in ('organize', 'clean'):
                self.raw_pending = (job, text)
                post('status', job, 'AI 整理中…　Esc 直接输入原文' if task == 'organize' else '润色中…　Esc 直接输入原文')
                try:
                    began = time.monotonic()
                    result = polish(text, task)
                    log.info('整理用时 %.1f 秒', time.monotonic() - began)
                    post('done', job, result or text, None, target)
                except Exception as exc:
                    log.warning('整理失败：%s', exc)
                    post('done', job, text, f'{exc}，已输入原文', target)
            else:
                post('done', job, text, None, target)
        except Exception:
            log.exception('识别失败')
            post('done', job, None, '识别失败，详见日志', target)

    def tick(self):
        if self.mode in ('hold', 'toggle'):
            seconds = int(self.recorder.elapsed())
            stamp = f'{seconds // 60}:{seconds % 60:02d}'
            hot = config['hotkey_name']
            if self.mode == 'hold':
                text = f'正在听　{stamp}　松开{hot}输入'
            else:
                text = f'想法记录中　{stamp}　再按{hot}结束 · Esc 取消'
            if seconds >= config['max_seconds']:
                self.finish(config['double_tap_mode' if self.mode == 'toggle' else 'hold_mode'])
            else:
                self.overlay.show(text, '#d97757', level=self.recorder.level)
        self.root.after(80, self.tick)

    def pump(self):
        try:
            while True:
                self.handle(*events.get_nowait())
        except queue.Empty:
            pass
        except Exception:
            log.exception('处理事件出错')
        self.root.after(20, self.pump)

    def handle(self, kind, *args):
        if kind == 'quit':
            self.discard()
            self.tray.remove()
            self.root.destroy()
            return
        if kind == 'paused':
            self.paused = args[0]
            self.busy, self.raw_pending = None, None
            self.discard()
            self.overlay.show('语音输入已暂停' if self.paused else '语音输入已恢复', '#9b958d', hide_after=1.5)
            return
        if kind == 'ready':
            if not self.busy and not self.mode and not self.paused:
                self.overlay.show('语音输入已就绪 · 按住' + config['hotkey_name'] + '说话', '#5bb974', hide_after=3)
            return
        if kind == 'error':
            self.overlay.show(args[0], '#e5604d', hide_after=4)
            return
        if kind == 'status':
            if args[0] == self.busy:
                self.overlay.show(args[1], '#e5b440')
            return
        if kind == 'done':
            job, text, note, target = args
            if job != self.busy:
                return  # 已取消或已按 Esc 输入原文
            self.busy, self.raw_pending = None, None
            if text:
                try:
                    type_text(text, target)
                    self.overlay.show(f'✓ 已输入 {len(text)} 字' + (f'（{note}）' if note else ''),
                                      '#e5b440' if note else '#5bb974', hide_after=3 if note else 1.4)
                except Exception as exc:
                    log.exception('输入失败')
                    self.overlay.show(f'输入失败：{exc}', '#e5604d', hide_after=4)
            else:
                self.overlay.show(note or '没有识别到内容', '#9b958d', hide_after=2)
            return
        if kind == 'esc':
            if self.mode in ('hold', 'toggle'):
                self.discard()
                self.overlay.show('已取消', '#9b958d', hide_after=1)
            elif self.busy and self.raw_pending and self.raw_pending[0] == self.busy:
                job, text = self.raw_pending
                post('done', job, text, '已跳过整理', self.target)
            elif self.busy:
                self.busy = None
                self.overlay.show('已取消', '#9b958d', hide_after=1)
            return
        if self.paused or self.busy is not None:
            return
        # 右Ctrl 的各种动作
        if kind == 'press':
            if self.mode is None:
                self.begin('tentative')  # 先开始录音，避免丢掉第一个字
        elif kind == 'hold_start':
            if self.mode == 'tentative':
                self.mode = 'hold'
        elif kind == 'combo':
            if self.mode in ('tentative', 'hold'):
                self.discard()
                self.overlay.hide()
        elif kind == 'hold_end':
            if self.mode == 'hold':
                self.finish(config['hold_mode'])
            elif self.mode == 'toggle':
                self.finish(config['double_tap_mode'])
        elif kind == 'tap':
            if self.mode == 'toggle':
                self.finish(config['double_tap_mode'])
            elif self.mode == 'tentative':
                self.discard()
        elif kind == 'double_tap':
            if self.mode == 'tentative':
                self.discard()
            if self.mode is None:
                self.begin('toggle')


def main():
    mutex = win32event.CreateMutex(None, False, 'Local\\ClaudeVoiceInput')
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        print('语音输入已在运行，请查看托盘。')
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    if sys.stdout is not None:
        print('正在启动语音输入。首次运行可能需要下载模型，完成后会在屏幕下方提示。', flush=True)
    log.info('语音输入启动，热键 %s', config['hotkey_name'])
    try:
        App().start()
    except Exception:
        log.error('意外退出：%s', traceback.format_exc())
        raise
    finally:
        del mutex


if __name__ == '__main__':
    main()
