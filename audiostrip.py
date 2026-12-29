# -*- coding: utf-8 -*-
"""
AudioStrip 3.1.0 —— 桌面细柱频谱条（酷狗播放页风格）

贴着 Atrium 任务栏正上方、铺满整屏宽的一条极细频谱：
  · 亚像素级细竖柱（默认 6px 柱距 / 2px 柱宽），单侧向上
  · 已播放区整体压暗，未播放区亮白 —— 中间由琥珀金进度线分开
  · 进度线：已播放为金色发光粗线，未播放为中性细线，头部带亮点
  · 条体外的柔光/倒影/两端渐隐，跟系统正在播放的声音实时跳动

3.0 换了渲染底座：Win32 分层窗口 + UpdateLayeredWindow 逐像素 alpha
（不再是 tkinter + 色键），因此发光/半透明是真正的 alpha 混合，
贴在任何壁纸上都没有黑边，也不再需要"近背景像素吸附"这种补丁。

技术栈：ctypes(Win32 GDI) + numpy + soundcard；托盘用 pystray + Pillow。
"""

import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import sys
import threading
import time
import traceback

USER32 = ctypes.windll.user32
KERNEL32 = ctypes.windll.kernel32
GDI32 = ctypes.windll.gdi32
SHELL32 = ctypes.windll.shell32

try:
    # PER_MONITOR_AWARE_V2，保证拿到的都是物理像素
    USER32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        USER32.SetProcessDPIAware()

import numpy as np

VERSION = "3.1.1"

# --------------------------------------------------------------------------- 可调参数（默认值）
DEFAULTS = {
    # -- 位置 / 尺寸 --
    "width": "full",          # "full" 或具体像素
    "height": 56,             # 条带总高（像素）
    "bottomOffset": None,     # 距屏幕底边像素；null = 自动贴 Atrium 栏上方
    "gapAboveTaskbar": 8,     # bottomOffset 为 null 时：与 Atrium 栏顶部的空隙
    "x": "center",            # "center" / "left" / "right" / 具体左边界像素
    # -- 频谱柱 --
    "pitch": 6,               # 柱距（像素）：越小柱越密
    "barCount": 0,            # 0 = 按 width/pitch 自动算；非 0 则强制条数
    "barRatio": 0.36,         # 柱宽 / 柱距（0.36 ≈ 2.2px 柱 + 3.8px 缝）
    "barColor": "#ece4d3",    # 柱色（暖白）
    "colorStops": [],         # 可选：整宽渐变覆盖 barColor，如 ["#ece4d3","#ffd9a0"]
    # -- 进度线 --
    "showLine": True,         # 是否画底部进度线
    "goldColor": "#f2c98b",   # 已播放段金色
    "trackColor": "#8d8a85",  # 未播放段灰色
    "progress": "sweep",      # follow（跟随真实播放）/ sweep（自动走条）/ fixed（钉在 fixedPos）/ off（不分割）
    "sweepSeconds": 45,       # sweep 模式下走完一整条需要的秒数
    "fixedPos": 0.35,         # fixed 模式下的进度位置 0~1
    "playedDim": 0.30,        # 已播放区亮度倍数（1.0 = 不压暗）
    # -- 观感 --
    "glow": 1.0,              # 外发光倍数 0~2
    "reflection": 0.6,        # 倒影 0~2
    "vignette": 1.0,          # 两端渐隐 0~2
    "smoothing": 0.5,         # 时间平滑 0~0.95
    "smoothBars": 5,          # 频带横向平滑（柱数）1~15
    "peakHold": 0.0,          # 峰值保持秒数 0~3（0 = 关）
    # -- 音频 --
    "sensitivity": 1.0,       # 灵敏度 0.1~8
    "fps": 32,                # 刷新帧率 5~120
    "idleHeight": 2,          # 静音待机高度（像素）
    # -- 显示时机 --
    "onlyOnDesktop": True,    # 只在桌面/没有其他应用在前台时显示，避免挡住应用
}

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LOG_PATH = os.path.join(os.environ.get("TEMP", "."), "audiostrip.log")
MEDIA_PATH = os.path.join(os.environ.get("TEMP", "."), "audiostrip_media.json")
MEDIA_FALLBACK_DURATION = 240.0      # 酷狗不上报时长时的兜底（秒）
DEBUG = bool(os.environ.get("AUDIOSTRIP_DEBUG"))

ATRIUM_TOP_FALLBACK = 1431

SR = 48000
BLOCK = 1024
FFT_N = 8192
F_LO, F_HI = 45.0, 16000.0

ATTACK, DECAY = 0.72, 0.16
REF_SPAN_DB = 52.0
REF_FALL_DB = 20.0
CURVE_P = 0.95
LIVE_DB = -82.0
LOUD_DB_0 = -92.0
LOUD_DB_1 = -62.0

WIN_CLASS = "AudioStripLayer3"
WM_TIMER = 0x0113
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_HOTKEY = 0x0312
WM_APP_TRAY = 0x8001
WM_APP_RELOAD = 0x8002        # 设置面板写完 config.json 后立刻唤醒重载


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def dbg(msg):
    if DEBUG:
        try:
            print(msg, flush=True)
        except Exception:
            pass


# --------------------------------------------------------------------------- 配置
def _clampi(v, dflt, lo, hi):
    try:
        n = int(round(float(v)))
    except Exception:
        return dflt
    return max(lo, min(hi, n))


def _clampf(v, dflt, lo, hi):
    try:
        f = float(v)
    except Exception:
        return dflt
    if f != f:
        return dflt
    return max(lo, min(hi, f))


def parse_color(s):
    """'#rrggbb' / 'rrggbb' / '#rgb' -> (r,g,b) 0~255，失败返回 None。"""
    if not isinstance(s, str):
        return None
    t = s.strip().lstrip("#")
    if len(t) == 3:
        t = "".join(ch * 2 for ch in t)
    if len(t) != 6:
        return None
    try:
        return (int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16))
    except Exception:
        return None


def _color_or(raw, key, dflt):
    c = parse_color(raw.get(key))
    return c if c else parse_color(DEFAULTS[dflt])


def load_config():
    """读 config.json；任何缺失/非法项退回内置默认，绝不抛异常。"""
    cfg = dict(DEFAULTS)
    raw = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                raw = data
            else:
                log("config.json 根节点不是对象，改用默认配置")
        except Exception as e:
            log("config.json 解析失败（改用默认配置）：%r" % (e,))
    else:
        log("未找到 config.json，使用内置默认配置")

    w = raw.get("width", DEFAULTS["width"])
    if isinstance(w, str) and w.strip().lower() == "full":
        cfg["width"] = "full"
    else:
        wi = _clampi(w, -1, 100, 100000)
        cfg["width"] = "full" if wi < 0 else wi

    cfg["height"] = _clampi(raw.get("height", DEFAULTS["height"]), DEFAULTS["height"], 20, 400)
    cfg["gapAboveTaskbar"] = _clampi(raw.get("gapAboveTaskbar", DEFAULTS["gapAboveTaskbar"]),
                                     DEFAULTS["gapAboveTaskbar"], 0, 600)

    bo = raw.get("bottomOffset", DEFAULTS["bottomOffset"])
    if isinstance(bo, (int, float)) and not isinstance(bo, bool):
        cfg["bottomOffset"] = _clampi(bo, DEFAULTS["height"], 0, 3000)
    else:
        cfg["bottomOffset"] = None

    xv = raw.get("x", DEFAULTS["x"])
    if isinstance(xv, str) and xv.strip().lower() in ("center", "left", "right"):
        cfg["x"] = xv.strip().lower()
    elif isinstance(xv, (int, float)) and not isinstance(xv, bool):
        cfg["x"] = _clampi(xv, 0, -100000, 100000)
    else:
        cfg["x"] = DEFAULTS["x"]

    cfg["pitch"] = _clampi(raw.get("pitch", DEFAULTS["pitch"]), DEFAULTS["pitch"], 2, 40)
    cfg["barCount"] = _clampi(raw.get("barCount", DEFAULTS["barCount"]), DEFAULTS["barCount"], 0, 2000)
    cfg["barRatio"] = _clampf(raw.get("barRatio", DEFAULTS["barRatio"]), DEFAULTS["barRatio"], 0.08, 0.95)

    cfg["barColor"] = _color_or(raw, "barColor", "barColor")
    cfg["goldColor"] = _color_or(raw, "goldColor", "goldColor")
    cfg["trackColor"] = _color_or(raw, "trackColor", "trackColor")

    cols = raw.get("colorStops", DEFAULTS["colorStops"])
    stops = []
    if isinstance(cols, list):
        for c in cols[:8]:
            p = parse_color(c)
            if p is None:
                stops = []
                break
            stops.append(p)
    if len(stops) == 1:
        stops = []
    cfg["colorStops"] = stops

    cfg["showLine"] = bool(raw.get("showLine", DEFAULTS["showLine"]))
    pr = raw.get("progress", DEFAULTS["progress"])
    pr = pr.strip().lower() if isinstance(pr, str) else ""
    cfg["progress"] = pr if pr in ("follow", "sweep", "fixed", "off") else DEFAULTS["progress"]
    cfg["sweepSeconds"] = _clampf(raw.get("sweepSeconds", DEFAULTS["sweepSeconds"]),
                                  DEFAULTS["sweepSeconds"], 5.0, 900.0)
    cfg["fixedPos"] = _clampf(raw.get("fixedPos", DEFAULTS["fixedPos"]), DEFAULTS["fixedPos"], 0.0, 1.0)
    cfg["playedDim"] = _clampf(raw.get("playedDim", DEFAULTS["playedDim"]), DEFAULTS["playedDim"], 0.0, 1.0)

    cfg["glow"] = _clampf(raw.get("glow", DEFAULTS["glow"]), DEFAULTS["glow"], 0.0, 2.0)
    cfg["reflection"] = _clampf(raw.get("reflection", DEFAULTS["reflection"]), DEFAULTS["reflection"], 0.0, 2.0)
    cfg["vignette"] = _clampf(raw.get("vignette", DEFAULTS["vignette"]), DEFAULTS["vignette"], 0.0, 2.0)
    cfg["smoothing"] = _clampf(raw.get("smoothing", DEFAULTS["smoothing"]), DEFAULTS["smoothing"], 0.0, 0.95)
    cfg["smoothBars"] = _clampi(raw.get("smoothBars", DEFAULTS["smoothBars"]), DEFAULTS["smoothBars"], 1, 15)
    cfg["peakHold"] = _clampf(raw.get("peakHold", DEFAULTS["peakHold"]), DEFAULTS["peakHold"], 0.0, 3.0)

    cfg["sensitivity"] = _clampf(raw.get("sensitivity", DEFAULTS["sensitivity"]), DEFAULTS["sensitivity"], 0.1, 8.0)
    cfg["fps"] = _clampi(raw.get("fps", DEFAULTS["fps"]), DEFAULTS["fps"], 5, 120)
    cfg["idleHeight"] = _clampi(raw.get("idleHeight", DEFAULTS["idleHeight"]), DEFAULTS["idleHeight"], 0, 40)
    cfg["onlyOnDesktop"] = bool(raw.get("onlyOnDesktop", DEFAULTS["onlyOnDesktop"]))
    return cfg


# --------------------------------------------------------------------------- 音频采集
class Capture(threading.Thread):
    """WASAPI loopback 后台采集，主线程只取最新一帧。"""

    def __init__(self):
        super().__init__(name="audiostrip-capture", daemon=True)
        self.lock = threading.Lock()
        self.buf = np.zeros(FFT_N, dtype=np.float32)
        self.level = 0.0
        self.ok = False
        self._stop = threading.Event()

    def run(self):
        try:
            import soundcard as sc
            spk = sc.default_speaker()
            mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
            with mic.recorder(samplerate=SR, blocksize=BLOCK, channels=2) as rec:
                self.ok = True
                log("capture ok: %r" % spk.name)
                while not self._stop.is_set():
                    data = rec.record(numframes=BLOCK)
                    mono = data.mean(axis=1).astype(np.float32)
                    with self.lock:
                        self.buf = np.concatenate((self.buf[BLOCK:], mono))[-FFT_N:]
                        self.level = float(np.sqrt(np.mean(mono ** 2)))
        except Exception:
            self.ok = False
            log("capture FAILED:\n" + traceback.format_exc())

    def snapshot(self):
        with self.lock:
            return self.buf.copy(), self.level

    def stop(self):
        self._stop.set()


# --------------------------------------------------------------------------- 系统媒体（酷狗等）
class MediaWatch(threading.Thread):
    """通过 Windows SMTC 读系统"正在播放"（酷狗/网易云/浏览器都走这里）。

    实测酷狗的 timeline（position / end_time）恒为 0，不上报时长，所以进度只能自己估：
      · 换歌（标题或歌手变了）→ 锚点归零
      · 播放中按墙钟累加；暂停/停止则冻结
      · 条带上报了真实时长就按真实时长算比例，否则用兜底秒数
    """

    def __init__(self, poll=0.7):
        super().__init__(name="audiostrip-media", daemon=True)
        self.poll = float(poll)
        self.lock = threading.Lock()
        self.ok = False
        self.title = ""
        self.artist = ""
        self.app = ""
        self.playing = False
        self.duration = 0.0
        self._anchor = 0.0              # 最近一次确认的播放位置（秒）
        self._anchor_t = time.time()
        self._key = None
        self._last_pub = None
        self._pub_t = 0.0
        self._stop = threading.Event()

    # -- 对外 ---------------------------------------------------------------
    def frac(self):
        """0~1 的播放进度；没有媒体会话时返回 None。"""
        with self.lock:
            if not self._key or not (self.title or self.app):
                return None
            dur = self.duration if self.duration > 1.0 else MEDIA_FALLBACK_DURATION
            pos = self._anchor
            if self.playing:
                pos += max(0.0, time.time() - self._anchor_t)
            if dur <= 0.5:
                return None
            return max(0.0, min(1.0, pos / dur))

    def desc(self):
        with self.lock:
            if not self.title:
                return ""
            return (self.title + " · " + self.artist) if self.artist else self.title

    def stop(self):
        self._stop.set()

    # -- 线程 ---------------------------------------------------------------
    def run(self):
        try:
            import asyncio
            asyncio.run(self._loop())
        except Exception:
            self.ok = False
            log("SMTC 不可用（只是不显示播放进度）：\n" + traceback.format_exc())

    async def _loop(self):
        import asyncio
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager)
        mgr = await Manager.request_async()
        self.ok = True
        log("SMTC 就绪")
        while not self._stop.is_set():
            try:
                await self._sample(mgr)
            except Exception:
                log("SMTC 采样失败：\n" + traceback.format_exc())
            await asyncio.sleep(self.poll)

    @staticmethod
    def _secs(td):
        try:
            return max(0.0, float(td.total_seconds()))
        except Exception:
            return 0.0

    async def _sample(self, mgr):
        sess = mgr.get_current_session()
        now = time.time()
        if sess is None:
            with self.lock:
                self._key = None
                self.title = self.artist = self.app = ""
                self.playing = False
                self.duration = 0.0
                self._anchor, self._anchor_t = 0.0, now
            self._publish()
            return

        st = 0
        try:
            st = int(sess.get_playback_info().playback_status)
        except Exception:
            pass
        playing = (st == 4)                     # 4 = Playing, 5 = Paused

        pos = dur = 0.0
        try:
            tl = sess.get_timeline_properties()
            pos = self._secs(tl.position)
            dur = self._secs(tl.end_time)
        except Exception:
            pass

        title = artist = ""
        try:
            props = await sess.try_get_media_properties_async()
            title = (props.title or "").strip()
            artist = (props.artist or "").strip()
        except Exception:
            pass

        app = ""
        try:
            app = sess.source_app_user_model_id or ""
        except Exception:
            pass

        with self.lock:
            key = (title, artist, app)
            if key != self._key:
                self._key = key
                self._anchor, self._anchor_t = 0.0, now
            if pos > 0.05 and dur > 0.05:
                self._anchor, self._anchor_t = pos, now      # 有真实进度就对齐
            elif playing:
                self._anchor = self._anchor + max(0.0, now - self._anchor_t)
                self._anchor_t = now
            else:
                self._anchor_t = now
            self.title, self.artist, self.app = title, artist, app
            self.playing = playing
            self.duration = dur
        self._publish()

    def _publish(self):
        """把当前歌曲写到临时文件，供设置面板/其他程序读取（变了或 5 秒心跳）。"""
        with self.lock:
            cur = (self.title, self.artist, self.playing, self.app)
            now = time.time()
            if cur == self._last_pub and now - self._pub_t < 5.0:
                return
            self._last_pub, self._pub_t = cur, now
            data = {"title": self.title, "artist": self.artist, "app": self.app,
                    "playing": self.playing, "duration": self.duration,
                    "position": self._anchor if not self.playing
                    else self._anchor + max(0.0, now - self._anchor_t),
                    "ts": now}
        try:
            tmp = MEDIA_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, MEDIA_PATH)
        except Exception:
            pass


# --------------------------------------------------------------------------- Win32 小工具
class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def atrium_top():
    """Atrium 任务栏窗口顶部 y（物理像素）。"""
    found = []

    PROTO = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, _lp):
        try:
            if not USER32.IsWindowVisible(hwnd):
                return True
            n = USER32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            USER32.GetWindowTextW(hwnd, buf, n + 1)
            if "Atrium Bar" in buf.value:
                r = RECT()
                USER32.GetWindowRect(hwnd, ctypes.byref(r))
                if r.bottom >= 1400 and r.top > 1000:
                    found.append(int(r.top))
        except Exception:
            pass
        return True

    try:
        USER32.EnumWindows(PROTO(cb), 0)
    except Exception:
        log("EnumWindows failed:\n" + traceback.format_exc())
    return min(found) if found else ATRIUM_TOP_FALLBACK


def _f(a, b, t):
    return a + (b - a) * t


def ramp(stops, t):
    """(pos,color) 列表按 t 取色 -> (r,g,b) float。"""
    t = max(0.0, min(1.0, t))
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t <= t1 or i == len(stops) - 2:
            k = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
            k = max(0.0, min(1.0, k))
            return tuple(_f(c0[j], c1[j], k) for j in range(3))
    c = stops[-1][1]
    return (float(c[0]), float(c[1]), float(c[2]))


def smoothstep(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


# --------------------------------------------------------------------------- 渲染层
class Skin(object):
    """把一帧的条高数组合成成 BGRA（预乘 alpha）像素。

    所有几何/静态色板在构造时算一次，每帧只做几次 (H,W) 的向量运算。
    """

    def __init__(self, W, H, cfg):
        self.W, self.H = int(W), int(H)
        self.cfg = cfg

        # ---- 纵向布局 ----
        self.line_h = 2 if H >= 26 else 1
        self.line_cy = H - 1 - int(round(self.line_h / 2.0))    # 进度线中心行
        self.y_base = self.line_cy - self.line_h                 # 条形基线（线正上方）
        self.top_pad = max(3, int(round(H * 0.08)))
        self.max_bar = max(3, self.y_base - self.top_pad)
        self.min_bar = max(0, min(int(cfg["idleHeight"]), self.max_bar - 1))
        self.span = float(max(1, self.max_bar - self.min_bar))

        # ---- 横向几何 ----
        pitch = max(2.0, float(cfg["pitch"]))
        if int(cfg["barCount"]) > 0:
            n = max(8, min(int(cfg["barCount"]), self.W))
            pitch = float(self.W) / n
        else:
            n = max(8, int(round(self.W / pitch)))
            pitch = float(self.W) / n
        self.n, self.pitch = n, pitch

        xs = np.arange(self.W, dtype=np.float32) + 0.5
        bidx = np.clip((xs / pitch).astype(np.int32), 0, n - 1)
        self._bidx = bidx
        centers = (bidx.astype(np.float32) + 0.5) * pitch
        bw = max(0.9, pitch * float(cfg["barRatio"]))
        self._cov = np.clip(bw * 0.5 + 0.5 - np.abs(xs - centers), 0.0, 1.0).astype(np.float32)

        # ---- 色板 ----
        bar = np.array(cfg["barColor"], dtype=np.float32) / 255.0
        gold = np.array(cfg["goldColor"], dtype=np.float32) / 255.0
        track = np.array(cfg["trackColor"], dtype=np.float32) / 255.0
        if cfg["colorStops"]:
            stops = [(i / float(len(cfg["colorStops"]) - 1), c) for i, c in enumerate(cfg["colorStops"])]
            col = np.array([ramp(stops, (i + 0.5) / float(n)) for i in range(n)], dtype=np.float32) / 255.0
        else:
            col = np.repeat(bar[None, :], n, axis=0)
        self._col = col                                     # (n,3) 每根条的颜色

        # 进度线：金色沿 x 轻微渐变（头部更亮），轨道灰
        t = np.clip(np.arange(self.W, dtype=np.float32) / max(1.0, self.W - 1.0), 0.0, 1.0)
        k = (0.72 + 0.28 * t)[:, None]
        self._gold_rgb = np.clip(gold[None, :] * k, 0.0, 1.0)          # (W,3)
        self._track_rgb = np.repeat(track[None, :], self.W, axis=0)    # (W,3)

        # ---- 两端渐隐 ----
        vig = float(cfg["vignette"])
        self._vig = np.ones(self.W, dtype=np.float32)
        if vig > 0.01:
            edge = max(24.0, self.W * 0.035)
            d = np.minimum(xs, self.W + 1 - xs) / edge
            self._vig = (1.0 - np.clip(1.0 - d, 0.0, 1.0) ** 1.6 * vig).astype(np.float32)

        # ---- 行掩模（进度线 / 头部亮点）----
        y = np.arange(self.H, dtype=np.float32) + 0.5
        self._y = y[:, None]
        self._rise = (self.y_base + 0.5 - y)[:, None]           # >0 在基线之上
        self._row_line = self._band(self.line_cy - (self.line_h - 1) * 0.5 - 0.5,
                                    self.line_cy + (self.line_h - 1) * 0.5 + 0.5)
        self._row_track = self._band(self.line_cy - 0.5, self.line_cy + 0.5)
        self._row_head = self._band(self.line_cy - 2.5, self.line_cy + 2.5)

        # ---- 平滑核 ----
        k1 = max(1, int(cfg["smoothBars"]))
        if k1 % 2 == 0:
            k1 += 1
        self._ker1 = np.ones(k1, dtype=np.float32) / k1
        k2 = k1 * 5 + 2
        self._ker2 = np.ones(k2, dtype=np.float32) / k2

        # ---- 复用缓冲 ----
        self._acc_a = np.zeros((self.H, self.W), dtype=np.float32)
        self._acc_c = np.zeros((self.H, self.W, 3), dtype=np.float32)
        self._out = np.zeros((self.H, self.W, 4), dtype=np.uint8)

        self.alpha_bar = 0.97
        self.gl = float(cfg["glow"])
        self.refl = float(cfg["reflection"])
        self.dim = float(cfg["playedDim"])
        self.bed = 0.18 * min(1.0, float(cfg["glow"]) * 0.8 + 0.2)

    # -- 行区间覆盖（亚像素）------------------------------------------------
    def _band(self, y0, y1):
        lo = np.clip(self._y[:, 0] + 0.5 - y0, 0.0, 1.0)
        hi = np.clip(y1 + 0.5 - self._y[:, 0], 0.0, 1.0)
        return np.minimum(lo, hi)[:, None].astype(np.float32)

    # -- 合成 -------------------------------------------------------------
    def _over(self, a, cr, cg, cb):
        """预乘 alpha 的 over 合成：a 与 cr/cg/cb 均可广播到 (H,W)。"""
        acc_a, acc_c = self._acc_a, self._acc_c
        inv = 1.0 - a
        acc_c[..., 0] = cr * a + acc_c[..., 0] * inv
        acc_c[..., 1] = cg * a + acc_c[..., 1] * inv
        acc_c[..., 2] = cb * a + acc_c[..., 2] * inv
        acc_a *= inv
        acc_a += a

    def render(self, vals, peaks, frac):
        H, W, n = self.H, self.W, self.n
        cfg = self.cfg

        h = self.min_bar + np.asarray(vals, dtype=np.float32) * self.span     # (n,)
        if n > 3:
            h = np.convolve(h, self._ker1, mode="same")      # 参考里紧邻柱高差很平滑
        hx = h[self._bidx]                                                    # (W,)

        # 进度分割：xp 左侧压暗
        if cfg["progress"] == "off":
            xp = float(W) * 1.0001
        else:
            xp = float(frac) * W
        reg = self.dim + (1.0 - self.dim) * smoothstep((np.arange(W, dtype=np.float32) + 0.5 - xp + 2.0) / 9.0)
        reg = (reg * self._vig).astype(np.float32)

        rise = self._rise           # (H,1)
        hrow = hx[None, :]          # (1,W)

        self._acc_a.fill(0.0)
        self._acc_c.fill(0.0)

        # ---- 0. 暗底（参考里柱体后面那层"影子"，让白柱在任何壁纸上都立得住）----
        if self.bed > 0.01:
            hs0 = np.convolve(h, self._ker2, mode="same")[self._bidx]
            d0 = rise - hs0[None, :]
            bed = smoothstep(np.clip((d0 + 7.0) / 12.0, 0.0, 1.0)) * (rise > -1.0)
            bed = bed * (self.bed * self._vig)[None, :]
            self._over(bed, 0.0, 0.0, 0.0)

        # ---- 1. 外发光（两层：紧贴条顶 + 大范围柔光）----
        if self.gl > 0.02:
            hs1 = np.convolve(h, self._ker1, mode="same")[self._bidx]
            hs2 = np.convolve(h, self._ker2, mode="same")[self._bidx]
            d1 = rise - hs1[None, :]
            d2 = rise - hs2[None, :]
            g1 = np.clip(1.0 - d1 / 7.0, 0.0, 1.0) ** 1.6 * (d1 > -4.0)
            g2 = np.clip(1.0 - d2 / 20.0, 0.0, 1.0) ** 2.0 * (d2 > -8.0)
            ag = (g1 * 0.13 + g2 * 0.055) * self.gl
            ag *= reg[None, :]
            np.clip(ag, 0.0, 1.0, out=ag)
            cw = self._col[0] * 0.55 + 0.45
            self._over(ag, cw[0], cw[1], cw[2])

        # ---- 2. 条体 ----
        a = np.clip(hrow - rise + 0.5, 0.0, 1.0) * (rise >= 0.0)
        t = np.clip(rise / np.maximum(hrow, 1.0), 0.0, 1.0)
        shade = 0.90 + 0.10 * t                       # 参考里柱体接近平色，顶端略亮
        A = a * self._cov[None, :]
        # 已播放区既压颜色也压 alpha；但保留 alpha 下限，避免贴浅色壁纸时整段"消失"
        alpha = A * (self.alpha_bar * (0.55 + 0.45 * reg)[None, :])

        colx = self._col[self._bidx]                  # (W,3)
        kk = (shade * (0.25 + 0.75 * reg)[None, :])
        self._over(alpha, colx[None, :, 0] * kk, colx[None, :, 1] * kk, colx[None, :, 2] * kk)

        # ---- 3. 倒影（基线下方快速衰减）----
        if self.refl > 0.02:
            span = max(2.0, float(H - self.y_base - 1))
            rr = (self._y - (self.y_base + 0.5))
            hr = hrow * 0.85 * self.refl
            ar = np.clip(hr - rr + 0.8, 0.0, 1.0) * (rr > 0.6)
            fade = np.clip(1.0 - rr / (span * 0.9), 0.0, 1.0) ** 1.5 * 0.26
            ar = ar * fade * self._cov[None, :] * (0.55 + 0.45 * reg)[None, :]
            self._over(ar, colx[None, :, 0], colx[None, :, 1], colx[None, :, 2])

        # ---- 4. 峰值保持帽 ----
        if peaks is not None:
            ph = self.min_bar + np.asarray(peaks, dtype=np.float32) * self.span
            phx = ph[self._bidx]                                  # (W,) 每列对应柱
            prow = self.y_base + 0.5 - phx[None, :]               # (1,W)
            pa = np.clip(1.2 - np.abs(self._y - prow), 0.0, 1.0) * (phx[None, :] > self.min_bar + 1.0)
            pa = pa * self._cov[None, :] * (0.25 + 0.75 * reg)[None, :] * 0.75
            self._over(pa, 1.0, 0.96, 0.88)

        # ---- 5. 进度线 ----
        if cfg["showLine"]:
            if cfg["progress"] == "off":
                xm = np.ones(W, dtype=np.float32)
            else:
                xm = np.clip(xp - (np.arange(W, dtype=np.float32) + 0.5) + 0.5, 0.0, 1.0)
            a_line = self._row_line * xm[None, :] * (self._vig * 0.95)[None, :]
            self._over(a_line, self._gold_rgb[None, :, 0], self._gold_rgb[None, :, 1], self._gold_rgb[None, :, 2])

            if cfg["progress"] != "off":
                a_tr = self._row_track * (1.0 - xm)[None, :] * (self._vig * 0.42)[None, :]
                self._over(a_tr, self._track_rgb[None, :, 0], self._track_rgb[None, :, 1], self._track_rgb[None, :, 2])

                # 头部亮点 + 小光晕
                dx = np.arange(W, dtype=np.float32) + 0.5 - xp
                head = np.exp(-(dx / 2.2) ** 2)[None, :] * self._row_head * 0.9
                halo = np.exp(-(dx / 11.0) ** 2)[None, :] * self._row_head * 0.28
                ah = (head + halo) * self._vig[None, :]
                np.clip(ah, 0.0, 1.0, out=ah)
                self._over(ah, 1.0, 0.92, 0.78)

        # ---- 输出：BGRA 预乘 ----
        out = self._out
        acc_a, acc_c = self._acc_a, self._acc_c
        np.clip(acc_a, 0.0, 1.0, out=acc_a)
        out[..., 0] = np.clip(acc_c[..., 2] * 255.0, 0.0, 255.0)
        out[..., 1] = np.clip(acc_c[..., 1] * 255.0, 0.0, 255.0)
        out[..., 2] = np.clip(acc_c[..., 0] * 255.0, 0.0, 255.0)
        out[..., 3] = np.clip(acc_a * 255.0, 0.0, 255.0)
        return out


# --------------------------------------------------------------------------- 分层窗口
class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("style", ctypes.c_uint), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


USER32.CreateWindowExW.restype = wt.HWND
USER32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
USER32.DefWindowProcW.restype = LRESULT
USER32.DefWindowProcW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
KERNEL32.GetModuleHandleW.restype = wt.HMODULE
GDI32.CreateCompatibleDC.restype = wt.HDC
GDI32.CreateCompatibleDC.argtypes = [wt.HDC]
GDI32.CreateDIBSection.restype = wt.HBITMAP
GDI32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
GDI32.SelectObject.restype = wt.HGDIOBJ
GDI32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
GDI32.DeleteObject.argtypes = [wt.HGDIOBJ]
GDI32.DeleteDC.argtypes = [wt.HDC]
USER32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
                                       wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF,
                                       ctypes.POINTER(BLENDFUNCTION), wt.DWORD]


class StripWindow(object):
    """一条逐像素透明的置顶窗口 + 渲染节拍。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.hwnd = None
        self._wndproc = WNDPROC(self._wnd_proc)      # 必须持有引用，否则被回收
        self.memdc = None
        self.hbmp = None
        self.bits = None
        self.bits_arr = None
        self.W = self.H = 0
        self.skin = None
        self.cap = Capture()
        self.media = MediaWatch()
        self._frac = 0.0
        self._last_t = time.time()
        self._cfg_mtime = self._stat_mtime()
        self._cfg_check = 0
        self._vis_check = 0
        self._hide_since = 0.0
        self.visible = True
        self.user_hidden = False

        # 音频分析
        self._win = np.hanning(FFT_N).astype(np.float32)
        freqs = np.fft.rfftfreq(FFT_N, 1.0 / SR)[1:]
        self._bin_logf = np.log10(np.maximum(freqs, 1e-3))
        self._ref_g = -40.0

        self._create_window()
        self.apply_config(cfg, first=True)
        self.cap.start()
        self.media.start()

    # -- 配置 -------------------------------------------------------------
    def _stat_mtime(self):
        try:
            return os.path.getmtime(CONFIG_PATH)
        except Exception:
            return 0.0

    def _log_cfg(self, msg):
        """配置类日志限流：拖动滑杆时每秒最多一条。"""
        now = time.time()
        if now - getattr(self, "_cfg_log_t", 0.0) >= 1.0:
            self._cfg_log_t = now
            log(msg)

    def reload_if_changed(self):
        m = self._stat_mtime()
        if m and m != self._cfg_mtime:
            self._cfg_mtime = m
            cfg = load_config()
            self._log_cfg("config.json 变化 -> 热重载")
            self.apply_config(cfg)

    # -- 几何 -------------------------------------------------------------
    def apply_config(self, cfg, first=False):
        self.cfg = cfg
        sw = USER32.GetSystemMetrics(0)
        sh = USER32.GetSystemMetrics(1)
        self.H = int(cfg["height"])
        self.W = sw if cfg["width"] == "full" else min(int(cfg["width"]), sw)

        xv = cfg["x"]
        if xv == "center":
            x = (sw - self.W) // 2
        elif xv == "right":
            x = sw - self.W
        elif xv == "left":
            x = 0
        else:
            x = int(xv)
        x = max(0, min(x, max(0, sw - self.W)))

        bo = cfg["bottomOffset"]
        if bo is not None:
            y = sh - int(bo) - self.H
            place = "bottomOffset=%d" % int(bo)
        else:
            top = atrium_top()
            y = top - int(cfg["gapAboveTaskbar"]) - self.H
            place = "atrium_top=%d gap=%d" % (top, int(cfg["gapAboveTaskbar"]))
        y = max(0, min(y, max(0, sh - self.H)))
        self.x, self.y = x, y

        self.frame_ms = max(8, int(round(1000.0 / float(cfg["fps"]))))
        sm = float(cfg["smoothing"])
        self.atk = max(0.18, ATTACK - (ATTACK - 0.30) * sm)
        self.dec = max(0.04, DECAY - (DECAY - 0.05) * sm)
        self.peak_hold = float(cfg["peakHold"])
        self.gain = float(cfg["sensitivity"])

        if (first or self.skin is None or self.W != getattr(self, "_skin_w", -1)
                or self.H != getattr(self, "_skin_h", -1)):
            self._resize_surface()

        self.skin = Skin(self.W, self.H, cfg)
        self._skin_w = self.W
        self._skin_h = self.H
        n = self.skin.n

        if n == getattr(self, "_n_bars", -1):
            # 柱数没变：保留当前条高，拖动滑杆时不会"清零重来"
            self._map_band = np.log10(np.geomspace(F_LO, F_HI, n))
        else:
            self._n_bars = n
            centers = np.geomspace(F_LO, F_HI, n)
            self._map_band = np.log10(centers)
            self._tilt = 9.0 * np.linspace(0.0, 1.0, n) ** 0.9 - 2.0
            self._vals = np.zeros(n, dtype=np.float32)
            self._peak = np.zeros(n, dtype=np.float32)
            self._peak_t = np.zeros(n, dtype=np.float64)

        USER32.SetWindowPos(self.hwnd, -1, x, y, self.W, self.H, 0x0010)   # TOPMOST|NOACTIVATE
        USER32.SetTimer(self.hwnd, 1, self.frame_ms, None)

        self._log_cfg("v%s 屏幕 %dx%d %s -> x=%d y=%d w=%d h=%d bars=%d fps=%d 柱距=%.1f 进度=%s"
                      % (VERSION, sw, sh, place, x, y, self.W, self.H, n, int(cfg["fps"]),
                         self.skin.pitch, cfg["progress"]))

    # -- 窗口 -------------------------------------------------------------
    def _create_window(self):
        hinst = KERNEL32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = USER32.LoadCursorW(None, ctypes.c_void_p(32512))   # IDC_ARROW
        wc.lpszClassName = WIN_CLASS
        USER32.RegisterClassExW(ctypes.byref(wc))

        EX = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000 | 0x00000008
        # LAYERED | TRANSPARENT | TOOLWINDOW | NOACTIVATE | TOPMOST
        self.hwnd = USER32.CreateWindowExW(EX, WIN_CLASS, "AudioStrip", 0x80000000,  # WS_POPUP
                                           0, 0, 200, 60, None, None, hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW 失败: %d" % ctypes.get_last_error())
        self._set_win_taskbar_hidden()
        USER32.ShowWindow(self.hwnd, 4)      # SW_SHOWNOACTIVATE

    def _set_win_taskbar_hidden(self):
        try:
            # 不进 Alt+Tab / 任务栏
            GWL_EXSTYLE = -20
            USER32.GetWindowLongW.restype = ctypes.c_long
            ex = USER32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
            USER32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, ex | 0x00000080 | 0x08000000)
        except Exception:
            log("set exstyle failed:\n" + traceback.format_exc())

    def _resize_surface(self):
        if self.memdc:
            try:
                GDI32.DeleteObject(self.hbmp)
                GDI32.DeleteDC(self.memdc)
            except Exception:
                pass
        screen_dc = USER32.GetDC(None)
        self.memdc = GDI32.CreateCompatibleDC(screen_dc)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.W
        bmi.bmiHeader.biHeight = -self.H          # 自上而下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0           # BI_RGB
        pbits = ctypes.c_void_p()
        self.hbmp = GDI32.CreateDIBSection(screen_dc, ctypes.byref(bmi), 0, ctypes.byref(pbits), None, 0)
        USER32.ReleaseDC(None, screen_dc)
        if not self.hbmp or not pbits:
            raise OSError("CreateDIBSection 失败")
        GDI32.SelectObject(self.memdc, self.hbmp)
        self.bits = pbits
        self.bits_arr = np.ctypeslib.as_array(
            ctypes.cast(self.bits, ctypes.POINTER(ctypes.c_ubyte)),
            shape=(self.H * self.W * 4,))

    def _blit(self, arr):
        if arr.nbytes != self.W * self.H * 4:
            log("跳过一帧：缓冲尺寸不匹配 %d != %d" % (arr.nbytes, self.W * self.H * 4))
            return
        ctypes.memmove(self.bits, arr.ctypes.data, arr.nbytes)
        pt_dst = wt.POINT(self.x, self.y)
        size = wt.SIZE(self.W, self.H)
        pt_src = wt.POINT(0, 0)
        blend = BLENDFUNCTION(0, 0, 255, 1)        # AC_SRC_OVER + AC_SRC_ALPHA
        ok = USER32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(pt_dst), ctypes.byref(size),
                                        self.memdc, ctypes.byref(pt_src), 0,
                                        ctypes.byref(blend), 0x02)   # ULW_ALPHA
        if not ok:
            log("UpdateLayeredWindow 失败: %d" % ctypes.get_last_error())

    # -- 消息循环 ---------------------------------------------------------
    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TIMER:
                self._tick()
                return 0
            if msg == WM_APP_RELOAD:
                # 设置面板刚写完配置：立刻重载，不用等轮询
                now = time.time()
                if now - getattr(self, "_msg_log_t", 0.0) >= 2.0:
                    self._msg_log_t = now
                    log("面板请求重载")
                self._cfg_mtime = 0.0
                self.reload_if_changed()
                return 0
            if msg == WM_CLOSE:
                USER32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                USER32.PostQuitMessage(0)
                return 0
        except Exception:
            log("wndproc failed:\n" + traceback.format_exc())
        return USER32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run(self):
        msg = wt.MSG()
        while USER32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            USER32.TranslateMessage(ctypes.byref(msg))
            USER32.DispatchMessageW(ctypes.byref(msg))

    def quit(self):
        try:
            USER32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass

    def toggle_visible(self):
        """托盘手动显示/隐藏；手动隐藏后不再自动弹出。"""
        if self.visible:
            self.user_hidden = True
            self._set_visible(False)
        else:
            self.user_hidden = False
            self._set_visible(True)
        log("手动%s" % ("隐藏" if not self.visible else "显示"))
        return self.visible

    def _set_visible(self, show):
        self.visible = bool(show)
        USER32.ShowWindow(self.hwnd, 4 if show else 0)   # SW_SHOWNOACTIVATE / SW_HIDE

    # -- 只在桌面显示（避免挡住前台应用）------------------------------------
    DESKTOP_CLASSES = ("Progman", "WorkerW", "SHELLDLL_DefView")
    OVERLAY_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
                       "XamlExplorerHostIslandWindow", "Windows.UI.Core.CoreWindow",
                       "MultitaskingViewFrame", "TaskListThumbnailWnd", "ForegroundStaging",
                       "Shell_InputSwitchTopLevelWindow", "SysShadow")
    PANEL_CLASS = "AudioStripPanel3"
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080

    @staticmethod
    def _panel_open():
        """设置面板是否开着（按窗口类名判断，跟焦点无关）。"""
        try:
            USER32.FindWindowW.restype = ctypes.c_void_p
            USER32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
            return bool(USER32.FindWindowW(StripWindow.PANEL_CLASS, None))
        except Exception:
            return False

    def _fg_is_desktop(self):
        hwnd = USER32.GetForegroundWindow()
        self._fg_desc = ""
        if not hwnd:
            return True
        buf = ctypes.create_unicode_buffer(300)
        USER32.GetClassNameW(hwnd, buf, 300)
        cls = buf.value or ""
        buf2 = ctypes.create_unicode_buffer(300)
        USER32.GetWindowTextW(hwnd, buf2, 300)
        title = buf2.value or ""
        self._fg_desc = "%s | %s" % (cls, title[:40])
        if cls in self.DESKTOP_CLASSES or cls in self.OVERLAY_CLASSES:
            return True
        if cls.startswith("Atrium") or "Atrium" in title:
            return True                      # Atrium 任务栏 / 托盘 / 开始面板
        if self._panel_open():
            return True                      # 设置面板开着就保持可见，方便边调边看
        pid = wt.DWORD(0)
        USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == os.getpid():
            return True
        try:
            ex = USER32.GetWindowLongW(hwnd, self.GWL_EXSTYLE)
            if ex & self.WS_EX_TOOLWINDOW:
                return True                  # 桌面小组件（如 Melos 卡片）不当成"应用"
        except Exception:
            pass
        return False

    def _auto_visibility(self):
        if self.user_hidden:
            return
        if not self.cfg.get("onlyOnDesktop", True):
            if not self.visible:
                self._set_visible(True)
            return
        want = self._fg_is_desktop()
        now = time.time()
        if want:
            self._hide_since = 0.0
            if not self.visible:
                self._set_visible(True)
                log("自动显示（前台：%s）" % self._fg_desc)
            return
        # 隐藏加 0.8s 迟滞：关面板 / 切窗口时的瞬时焦点变化不再让条带闪没
        if not self._hide_since:
            self._hide_since = now
        elif self.visible and now - self._hide_since > 0.8:
            self._set_visible(False)
            log("自动隐藏（前台：%s）" % self._fg_desc)

    # -- 每帧 -------------------------------------------------------------
    def _tick(self):
        try:
            self._cfg_check += 1
            if self._cfg_check >= 4:       # 约每 0.12s 兜底看一眼配置（面板另有即时消息）
                self._cfg_check = 0
                self.reload_if_changed()
            self._vis_check += 1
            if self._vis_check >= 8:       # 约每 0.25s 判断一次前台
                self._vis_check = 0
                self._auto_visibility()
            if self.visible:
                self._update()
        except Exception:
            log("tick failed:\n" + traceback.format_exc())

    def _update(self):
        now = time.time()
        dt = min(0.2, max(0.0, now - self._last_t))
        self._last_t = now

        buf, level = self.cap.snapshot()
        lvl_db = 20.0 * math.log10(level + 1e-12)
        live = self.cap.ok and lvl_db > LIVE_DB
        n = self.skin.n

        if live:
            spec = np.abs(np.fft.rfft(buf * self._win))[1:]
            spec = np.convolve(spec, np.ones(3) / 3.0, mode="same")
            band = np.interp(self._map_band, self._bin_logf, spec) + 1e-12
            dbs = 20.0 * np.log10(band) + self._tilt

            fall = REF_FALL_DB * dt
            self._ref_g = max(float(dbs.max()), self._ref_g - fall)
            v = np.clip((dbs - (self._ref_g - REF_SPAN_DB)) / REF_SPAN_DB, 0.0, 1.0) ** CURVE_P
            v = v * max(0.06, min(1.0, (lvl_db - LOUD_DB_0) / (LOUD_DB_1 - LOUD_DB_0)))
            if self.gain != 1.0:
                v = np.clip(v * self.gain, 0.0, 1.0)
            # 拉开动态：让峰顶接近满高、谷底接近基线（参考里的包络起伏很大）
            v = np.clip(v * 1.28, 0.0, 1.0) ** 1.3
            v = v.astype(np.float32)
        else:
            v = np.zeros(n, dtype=np.float32)

        up = v > self._vals
        self._vals = np.where(up,
                              self._vals + (v - self._vals) * self.atk,
                              self._vals + (v - self._vals) * self.dec).astype(np.float32)

        # 峰值保持
        hit = self._vals >= self._peak
        self._peak = np.where(hit, self._vals, self._peak)
        self._peak_t = np.where(hit, now, self._peak_t)
        expired = (now - self._peak_t) > max(0.05, self.peak_hold)
        self._peak = np.where(expired, np.maximum(self._vals, self._peak - 1.6 * dt), self._peak)
        peaks = self._peak.astype(np.float32) if self.peak_hold > 0.05 else None

        # 进度
        p = self.cfg["progress"]
        if p == "follow":
            f = self.media.frac()
            frac = 0.0 if f is None else f
        elif p == "sweep":
            if live:
                self._frac += dt / max(1.0, float(self.cfg["sweepSeconds"]))
                if self._frac >= 1.0:
                    self._frac -= 1.0
            frac = self._frac
        elif p == "fixed":
            frac = float(self.cfg["fixedPos"])
        else:
            frac = 1.0

        self._blit(self.skin.render(self._vals, peaks, frac))


# --------------------------------------------------------------------------- 托盘 / 自启 / 设置
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "AudioStrip"


def set_config_key(key, value):
    """读改写 config.json 里的单个键，其它键原样保留；返回新的 mtime。"""
    raw = {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        if isinstance(d, dict):
            raw = d
    except Exception:
        log("写配置前读取失败（按空对象处理）：\n" + traceback.format_exc())
    raw[key] = value
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)
    try:
        return os.path.getmtime(CONFIG_PATH)
    except Exception:
        return 0.0


def exe_path():
    return sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)


def _launch_args():
    """启动"设置面板"用的命令行。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--settings"]
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    return [pyw, os.path.join(APP_DIR, "controlpanel.py")]


def autostart_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, RUN_NAME)
            return bool(v)
    except Exception:
        return False


def set_autostart(on):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                cmd = '"%s"' % (sys.executable if getattr(sys, "frozen", False)
                                else os.path.join(APP_DIR, "start.vbs"))
                if not getattr(sys, "frozen", False):
                    cmd = '"%s"' % os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                                "System32", "wscript.exe")
                    cmd += ' "%s"' % os.path.join(APP_DIR, "start.vbs")
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
        log("autostart=%s" % on)
        return True
    except Exception:
        log("set_autostart failed:\n" + traceback.format_exc())
        return False


def tray_image(size=64):
    """托盘图标：优先用 app.ico（交付级图标），缺文件时退回内置绘制。"""
    from PIL import Image
    ico = os.path.join(APP_DIR, "app.ico")
    try:
        if os.path.exists(ico):
            img = Image.open(ico)
            img.load()
            return img.convert("RGBA").resize((size, size), Image.LANCZOS)
    except Exception:
        log("读取 app.ico 失败，用内置图标：\n" + traceback.format_exc())

    from PIL import ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, size - 3, size - 3], radius=int(size * 0.28),
                        fill=(28, 26, 24, 255), outline=(242, 201, 139, 90), width=2)
    hei = [0.28, 0.52, 0.78, 0.55, 0.34]
    w = int(size * 0.09)
    gap = int(size * 0.055)
    total = len(hei) * w + (len(hei) - 1) * gap
    x0 = (size - total) // 2
    base = size - int(size * 0.2)
    for i, f in enumerate(hei):
        x = x0 + i * (w + gap)
        h = int((base - int(size * 0.18)) * f)
        d.rounded_rectangle([x, base - h, x + w, base], radius=max(1, w // 2),
                            fill=(242, 201, 139, 245))
    d.rectangle([int(size * 0.2), base + 2, size - int(size * 0.2), base + 2], fill=(242, 201, 139, 120))
    return img


def start_tray(strip):
    try:
        import pystray
        from pystray import Menu, MenuItem

        def do_settings(_=None):
            import subprocess
            try:
                subprocess.Popen(_launch_args(), cwd=APP_DIR,
                                 creationflags=0x08000000)   # CREATE_NO_WINDOW
            except Exception:
                log("打开设置面板失败:\n" + traceback.format_exc())

        def do_toggle(_, __):
            strip.toggle_visible()

        def do_only_desktop(_, __):
            now = not strip.cfg.get("onlyOnDesktop", True)
            strip.cfg["onlyOnDesktop"] = now
            strip.user_hidden = False
            strip._cfg_mtime = set_config_key("onlyOnDesktop", now)   # 自己写的不触发重载
            strip._auto_visibility()

        def do_reload(_, __):
            strip.apply_config(load_config())

        def do_autostart(_, __):
            set_autostart(not autostart_enabled())

        def do_quit(_, __):
            try:
                icon.stop()
            except Exception:
                pass
            strip.quit()

        def is_visible(_):
            return strip.visible

        def is_auto(_):
            return autostart_enabled()

        def is_only_desktop(_):
            return bool(strip.cfg.get("onlyOnDesktop", True))

        menu = Menu(
            MenuItem("显示频谱条", do_toggle, checked=is_visible),
            MenuItem("只在桌面显示", do_only_desktop, checked=is_only_desktop),
            MenuItem("设置…", do_settings, default=True),
            MenuItem("重新载入配置", do_reload),
            Menu.SEPARATOR,
            MenuItem("开机自启", do_autostart, checked=is_auto),
            Menu.SEPARATOR,
            MenuItem("退出", do_quit),
        )
        icon = pystray.Icon("AudioStrip", tray_image(), "AudioStrip", menu)
        threading.Thread(target=icon.run, name="audiostrip-tray", daemon=True).start()

        def tip_loop():
            # 托盘提示里带上正在播放的歌名
            while True:
                try:
                    d = strip.media.desc()
                    want = ("AudioStrip · " + d) if d else "AudioStrip"
                    if want != icon.title:
                        icon.title = want
                except Exception:
                    pass
                time.sleep(2.0)

        threading.Thread(target=tip_loop, name="audiostrip-tip", daemon=True).start()
        log("托盘已启动（右键图标可【设置…】/显示隐藏/开机自启/退出）")
        return icon
    except Exception:
        log("托盘启动失败（不影响频谱条）：\n" + traceback.format_exc())
        return None


def single_instance():
    """同名互斥体，防止重复启动（返回 True 表示可以继续）。"""
    KERNEL32.CreateMutexW.restype = wt.HANDLE
    h = KERNEL32.CreateMutexW(None, False, "AudioStrip_SingleInstance_v3")
    if not h:
        return True
    return KERNEL32.GetLastError() != 183      # ERROR_ALREADY_EXISTS


def main():
    if "--settings" in sys.argv:
        import controlpanel
        controlpanel.main()
        return

    log("---- start v%s (pid %d) frozen=%s ----" % (VERSION, os.getpid(), getattr(sys, "frozen", False)))
    if not single_instance():
        log("已有实例在跑，退出")
        return

    cfg = load_config()
    strip = StripWindow(cfg)
    icon = start_tray(strip)
    try:
        strip.run()
    finally:
        strip.cap.stop()
        strip.media.stop()
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        log("---- exit ----")


if __name__ == "__main__":
    main()
