# -*- coding: utf-8 -*-
"""
AudioStrip 3.1 设置面板 —— 液态玻璃 / 磨砂玻璃（全自绘）

实现要点
  · 一个 WS_EX_LAYERED 的 Win32 窗口：整窗用 PIL 逐像素合成后 UpdateLayeredWindow
    贴上去，圆角、外投影、玻璃折射、逐像素半透明都是真的（不是色键抠图）。
  · 玻璃底：开窗前抓屏 → 高斯模糊 → 压暗加暖 → 叠白色高光 / 内阴影 / 1px 亮边；
    卡片是叠在玻璃上的半透明白（真正的"磨砂玻璃叠层"）。
  · 控件全部自绘（滑杆 / 开关 / 分段 / 色块 / 按钮 / 侧栏），所以观感统一；
    仅"选颜色"借用系统取色器。
  · 没有【应用】按钮：拖动即写 config.json 并 PostMessage 让频谱条立刻重载。

与频谱条的通路：config.json + PostMessageW(hwnd, WM_APP_RELOAD)。
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time
import traceback

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

USER32 = ctypes.windll.user32
GDI32 = ctypes.windll.gdi32
KERNEL32 = ctypes.windll.kernel32

try:
    USER32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        USER32.SetProcessDPIAware()

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
MEDIA_PATH = os.path.join(os.environ.get("TEMP", "."), "audiostrip_media.json")
LOG_PATH = os.path.join(os.environ.get("TEMP", "."), "audiostrip_control.log")

WIN_CLASS = "AudioStripPanel3"
WM_APP_RELOAD = 0x8002
SW, SH = USER32.GetSystemMetrics(0), USER32.GetSystemMetrics(1)


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


# --------------------------------------------------------------------------- 配置
FALLBACK_DEFAULTS = {
    "width": "full", "height": 56, "bottomOffset": None, "gapAboveTaskbar": 8, "x": "center",
    "pitch": 6, "barCount": 0, "barRatio": 0.36,
    "barColor": "#ece4d3", "colorStops": [], "showLine": True,
    "goldColor": "#f2c98b", "trackColor": "#8d8a85",
    "progress": "sweep", "sweepSeconds": 45, "fixedPos": 0.35, "playedDim": 0.3,
    "glow": 1.0, "reflection": 0.6, "vignette": 1.0, "smoothing": 0.5,
    "smoothBars": 5, "peakHold": 0.0, "sensitivity": 1.0, "fps": 32,
    "idleHeight": 2, "onlyOnDesktop": True,
}
COLOR_KEYS = ("barColor", "goldColor", "trackColor")
# 内置调色板（暖白 / 金 / 暖色 / 冷色 / 灰阶），点击即换，省掉系统取色器
PALETTE = ("#f7f2e8", "#ece4d3", "#f2c98b", "#e0a765", "#c98a4b", "#e07a5f", "#d98fa0",
           "#c9b8e8", "#9fb8e0", "#8fd0c8", "#a8d29a", "#8d8a85", "#5f5c57", "#ffffff")


def load_core():
    try:
        if APP_DIR not in sys.path:
            sys.path.insert(0, APP_DIR)
        import audiostrip as core            # noqa: F401
        return core
    except Exception:
        log("import audiostrip 失败（用内置默认）：\n" + traceback.format_exc())
        return None


CORE = load_core()
DEFAULTS = dict(CORE.DEFAULTS) if CORE else dict(FALLBACK_DEFAULTS)


def to_hex(v, dflt="#ffffff"):
    if isinstance(v, (list, tuple)) and len(v) == 3:
        try:
            return "#%02x%02x%02x" % tuple(max(0, min(255, int(x))) for x in v)
        except Exception:
            return dflt
    if isinstance(v, str):
        t = v.strip().lstrip("#")
        if len(t) == 3:
            t = "".join(c * 2 for c in t)
        if len(t) == 6:
            try:
                int(t, 16)
                return "#" + t.lower()
            except Exception:
                return dflt
    return dflt


def hex_rgb(h):
    h = to_hex(h).lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def read_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
    except Exception:
        raw = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in cfg:
                cfg[k] = v
    return cfg


def write_cfg(cfg):
    tmp = CONFIG_PATH + ".tmp"
    ordered = {k: cfg[k] for k in DEFAULTS if k in cfg}
    for k, v in cfg.items():
        ordered.setdefault(k, v)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ordered, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)


def strip_hwnd():
    try:
        USER32.FindWindowW.restype = ctypes.c_void_p
        USER32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
        return USER32.FindWindowW(CORE.WIN_CLASS if CORE else "AudioStripLayer3", None)
    except Exception:
        log("FindWindowW 失败：\n" + traceback.format_exc())
        return None


def notify_strip():
    hwnd = strip_hwnd()
    if not hwnd:
        return False
    try:
        USER32.PostMessageW(ctypes.c_void_p(hwnd), WM_APP_RELOAD, 0, 0)
        return True
    except Exception:
        return False


def spawn_strip():
    import subprocess
    try:
        if getattr(sys, "frozen", False):
            subprocess.Popen([sys.executable], cwd=APP_DIR, creationflags=0x08000000)
        else:
            pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            if not os.path.exists(pyw):
                pyw = sys.executable
            subprocess.Popen([pyw, os.path.join(APP_DIR, "audiostrip.py")],
                             cwd=APP_DIR, creationflags=0x08000000)
        log("已拉起频谱条进程")
        return True
    except Exception:
        log("拉起频谱条失败：\n" + traceback.format_exc())
        return False


def read_media():
    try:
        with open(MEDIA_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or time.time() - float(d.get("ts", 0)) > 15:
            return {}
        return d
    except Exception:
        return {}


# --------------------------------------------------------------------------- 视觉常量
ACCENT = (242, 201, 139)
ACCENT_HI = (255, 219, 166)
INK = (38, 27, 14, 255)
LABEL = (247, 244, 239, 255)
SUB = (255, 255, 255, 156)
SECOND = SUB
TERT = (255, 255, 255, 104)
FAINT = (255, 255, 255, 62)
WARN = (226, 142, 116)

FS_BODY, FS_SUB, FS_VAL = 21, 16, 19
FS_TITLE, FS_BRAND, FS_NAV, FS_H2 = 29, 26, 20, 23
DIMCOL = (255, 255, 255, 74)

FONTS = {}


def load_icon_img(size=34):
    try:
        img = Image.open(os.path.join(APP_DIR, "app.ico"))
        img.load()
        return img.convert("RGBA").resize((size, size), Image.LANCZOS)
    except Exception:
        return None


def font(size, bold=False, mono=False):
    key = (size, bold, mono)
    got = FONTS.get(key)
    if got is not None:
        return got
    win = os.environ.get("SystemRoot", r"C:\Windows")
    if mono:
        names = ["consola.ttf", "msyh.ttc"]
    elif bold:
        names = ["msyhbd.ttc", "segoeuib.ttf"]
    else:
        names = ["msyh.ttc", "segoeui.ttf"]
    f = None
    for n in names:
        try:
            f = ImageFont.truetype(os.path.join(win, "Fonts", n), size)
            break
        except Exception:
            continue
    if f is None:
        f = ImageFont.load_default()
    FONTS[key] = f
    return f


_RR = {}


def rr_img(w, h, r, fill, stroke=None, sw=1, ss=3):
    """抗锯齿圆角矩形（超采样后缩小），带缓存。"""
    w, h = max(1, int(round(w))), max(1, int(round(h)))
    key = (w, h, round(float(r), 1), tuple(fill) if isinstance(fill, tuple) else fill,
           tuple(stroke) if isinstance(stroke, tuple) else stroke, sw)
    got = _RR.get(key)
    if got is not None:
        return got
    W, H = w * ss, h * ss
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    kw = dict(radius=max(0, int(round(r * ss))), fill=fill)
    if stroke:
        kw.update(outline=stroke, width=max(1, int(round(sw * ss))))
    d.rounded_rectangle([0, 0, W - 1, H - 1], **kw)
    img = img.resize((w, h), Image.LANCZOS)
    if len(_RR) > 600:
        _RR.clear()
    _RR[key] = img
    return img


_KNOB = {}


def knob_img(radius=9, color=(255, 255, 255, 255), shadow=110, ss=3):
    """白色圆钮 + 柔和外投影（滑杆 / 开关共用）。"""
    key = (radius, color, shadow)
    got = _KNOB.get(key)
    if got is not None:
        return got
    pad = 6
    size = int(radius * 2 + pad * 2)
    W = size * ss
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    sh = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ds = ImageDraw.Draw(sh)
    c = W / 2.0
    r = radius * ss
    ds.ellipse([c - r, c - r + 1.6 * ss, c + r, c + r + 1.6 * ss], fill=(0, 0, 0, shadow))
    sh = sh.filter(ImageFilter.GaussianBlur(1.8 * ss))
    img.alpha_composite(sh)
    d = ImageDraw.Draw(img)
    d.ellipse([c - r, c - r, c + r, c + r], fill=color)
    # 顶部一点点高光，像真玻璃钮
    hl = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(hl).ellipse([c - r * 0.62, c - r * 0.78, c + r * 0.62, c + r * 0.1],
                               fill=(255, 255, 255, 78))
    hl = hl.filter(ImageFilter.GaussianBlur(1.2 * ss))
    img.alpha_composite(hl)
    img = img.resize((size, size), Image.LANCZOS)
    _KNOB[key] = img
    return img


def grab_backdrop(x, y, w, h):
    """抓取窗口背后那块桌面，做成磨砂玻璃的底。"""
    from PIL import ImageGrab
    try:
        shot = ImageGrab.grab(bbox=(int(x), int(y), int(x + w), int(y + h)))
        shot = shot.convert("RGB")
    except Exception:
        log("抓屏失败（用纯色底）：\n" + traceback.format_exc())
        shot = Image.new("RGB", (max(1, w), max(1, h)), (34, 30, 27))
    sw_, sh_ = shot.size
    small = shot.resize((max(1, sw_ // 8), max(1, sh_ // 8)), Image.BILINEAR)
    small = small.filter(ImageFilter.GaussianBlur(8))
    shot = small.resize((sw_, sh_), Image.BILINEAR)
    arr = np.asarray(shot, np.float32) / 255.0
    gray = arr.mean(axis=2, keepdims=True)
    arr = gray + (arr - gray) * 1.35                                   # 提饱和，玻璃感
    arr = arr * 0.50 + np.array([0.115, 0.100, 0.085], np.float32)     # 压暗 + 暖
    arr = np.clip(arr, 0.0, 1.0) ** 1.08
    return Image.fromarray((arr * 255.0).astype(np.uint8), "RGB")


def rounded_mask(w, h, r, ss=2):
    m = Image.new("L", (int(w * ss), int(h * ss)), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, int(w * ss) - 1, int(h * ss) - 1],
                                        radius=int(r * ss), fill=255)
    return m.resize((int(w), int(h)), Image.LANCZOS)


# --------------------------------------------------------------------------- 分层窗口
class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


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
USER32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT),
                                       ctypes.POINTER(wt.SIZE), wt.HDC,
                                       ctypes.POINTER(wt.POINT), wt.COLORREF,
                                       ctypes.POINTER(BLENDFUNCTION), wt.DWORD]

WM_TIMER, WM_PAINT, WM_CLOSE, WM_DESTROY = 0x0113, 0x000F, 0x0010, 0x0002
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
WM_MOUSELEAVE, WM_KEYDOWN, WM_EXITSIZEMOVE, WM_KILLFOCUS = 0x02A3, 0x0100, 0x0232, 0x0008
WM_LBUTTONDBLCLK = 0x0203
WM_APP_REFRESH = 0x8003         # 后台线程请求重绘

ICON_IMG = None       # 侧栏图标缩略图（模块末尾初始化）


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("dwFlags", wt.DWORD),
                ("hwndTrack", wt.HWND), ("dwHoverTime", wt.DWORD)]


class Panel(object):
    PAD = 30                    # 投影留白
    RADIUS = 26                 # 面板圆角
    PW, PH = 1080, 620          # 面板尺寸（不含留白）
    SIDE = 250                  # 侧栏宽
    ROW = 64                    # 行高

    def __init__(self):
        self.W = self.PW + self.PAD * 2
        self.H = self.PH + self.PAD * 2
        self.cfg = read_cfg()
        self.v = {}
        self.colors = {k: to_hex(self.cfg.get(k)) for k in COLOR_KEYS}
        self.page = "layout"
        self.hits = []
        self.hover = None
        self.drag = None
        self.picker = None
        self.anim = {}
        self.anim_until = 0.0
        self.dirty = True
        self._job = None
        self._media = {}
        self._media_t = 0.0
        self._status_t = 0.0
        self.alive = False
        self.hwnd = None
        self.memdc = self.hbmp = self.bits = None
        self.base = None
        self.side = None
        self.tip = ""               # 底部提示（同步状态）
        self.tip_t = 0.0
        self._wndproc = WNDPROC(self._proc)     # 必须持有引用
        self._load_values()
        self._create_window()
        self._build_base()
        self.paint()

    # -- 面板坐标 -> 窗口坐标 ------------------------------------------------
    def _load_values(self):
        c = self.cfg
        w = c.get("width", "full")
        if isinstance(w, str) and w.strip().lower() == "full":
            self.v["width"] = SW
        else:
            try:
                self.v["width"] = max(320, min(SW, int(round(float(w)))))
            except Exception:
                self.v["width"] = SW
        self.v["height"] = float(c.get("height", 56))
        self.v["pitch"] = float(c.get("pitch", 6))
        self.v["ratio"] = float(c.get("barRatio", 0.36))
        self.v["idle"] = float(c.get("idleHeight", 2))
        self.v["sens"] = float(c.get("sensitivity", 1.0))
        self.v["sbars"] = float(c.get("smoothBars", 5))
        self.v["glow"] = float(c.get("glow", 1.0))
        self.v["refl"] = float(c.get("reflection", 0.6))
        self.v["vig"] = float(c.get("vignette", 1.0))
        self.v["smooth"] = float(c.get("smoothing", 0.5))
        self.v["peak"] = float(c.get("peakHold", 0.0))
        self.v["fps"] = float(c.get("fps", 32))
        self.v["gap"] = float(c.get("gapAboveTaskbar", 8))
        self.v["sweep"] = float(c.get("sweepSeconds", 45))
        self.v["fixedpos"] = float(c.get("fixedPos", 0.35))
        self.v["dim"] = float(c.get("playedDim", 0.30))
        bo = c.get("bottomOffset")
        self.v["bo"] = float(bo) if isinstance(bo, (int, float)) else 120.0
        self.v["vmode"] = "fixed" if isinstance(bo, (int, float)) else "follow"
        xv = c.get("x", "center")
        self.v["x"] = xv if xv in ("center", "left", "right") else "center"
        pr = c.get("progress", "sweep")
        self.v["progress"] = pr if pr in ("follow", "sweep", "fixed", "off") else "sweep"
        self.v["onlyOnDesktop"] = bool(c.get("onlyOnDesktop", True))
        try:
            self.v["autostart"] = bool(CORE.autostart_enabled()) if CORE else False
        except Exception:
            self.v["autostart"] = False

    def collect(self):
        c = dict(self.cfg)
        wv = int(round(self.v["width"]))
        c["width"] = "full" if wv >= SW - 2 else max(320, wv)
        c["height"] = int(round(self.v["height"]))
        c["x"] = self.v["x"]
        c["bottomOffset"] = int(round(self.v["bo"])) if self.v["vmode"] == "fixed" else None
        c["gapAboveTaskbar"] = int(round(self.v["gap"]))
        c["pitch"] = int(round(self.v["pitch"]))
        c["barRatio"] = round(self.v["ratio"], 3)
        c["idleHeight"] = int(round(self.v["idle"]))
        c["sensitivity"] = round(self.v["sens"], 2)
        c["smoothBars"] = int(round(self.v["sbars"]))
        c["glow"] = round(self.v["glow"], 2)
        c["reflection"] = round(self.v["refl"], 2)
        c["vignette"] = round(self.v["vig"], 2)
        c["smoothing"] = round(self.v["smooth"], 2)
        c["peakHold"] = round(self.v["peak"], 2)
        c["fps"] = int(round(self.v["fps"]))
        c["sweepSeconds"] = round(self.v["sweep"], 1)
        c["fixedPos"] = round(self.v["fixedpos"], 2)
        c["playedDim"] = round(self.v["dim"], 2)
        c["progress"] = self.v["progress"]
        c["onlyOnDesktop"] = bool(self.v["onlyOnDesktop"])
        for k in COLOR_KEYS:
            c[k] = to_hex(self.colors.get(k), to_hex(DEFAULTS.get(k)))
        return c

    def create_window_geom(self):
        sw_, sh_ = SW, SH
        x = (sw_ - self.W) // 2
        top = None
        if CORE:
            try:
                top = int(CORE.atrium_top())
            except Exception:
                top = None
        if not top or top <= 200:
            top = sh_ - 169
        y = top - int(self.v["gap"]) - int(self.v["height"]) - self.H - 16
        y = max(16, min(y, sh_ - self.H - 16))
        return x, y

    # -- 窗口 ---------------------------------------------------------------
    def _create_window(self):
        hinst = KERNEL32.GetModuleHandleW(None)
        ico = None
        try:
            USER32.LoadImageW.restype = wt.HICON
            ico = USER32.LoadImageW(None, os.path.join(APP_DIR, "app.ico"), 1, 0, 0, 0x0010)
        except Exception:
            ico = None
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = USER32.LoadCursorW(None, ctypes.c_void_p(32512))
        wc.hIcon = ico
        wc.hIconSm = ico
        wc.lpszClassName = WIN_CLASS
        USER32.RegisterClassExW(ctypes.byref(wc))

        EX = 0x00080000 | 0x00040000              # WS_EX_LAYERED | WS_EX_APPWINDOW
        self.hwnd = USER32.CreateWindowExW(EX, WIN_CLASS, "AudioStrip Settings", 0x80000000,
                                           0, 0, self.W, self.H, None, None, hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW 失败: %d" % ctypes.get_last_error())
        x, y = self.create_window_geom()
        self.win_x, self.win_y = x, y
        USER32.SetWindowPos(self.hwnd, 0, x, y, self.W, self.H, 0x0010)
        USER32.ShowWindow(self.hwnd, 5)           # SW_SHOW
        USER32.SetForegroundWindow(self.hwnd)
        self._ensure_dib()
        self._alive_stop = False
        import threading
        threading.Thread(target=self._pulse, name="audio-panel-pulse", daemon=True).start()

    def _post_refresh(self):
        try:
            USER32.PostMessageW(ctypes.c_void_p(self.hwnd), WM_APP_REFRESH, 0, 0)
        except Exception:
            pass

    def _pulse(self):
        """后台心跳：动画、播放信息、条带状态都由它推，不依赖消息泵的定时器。"""
        while not getattr(self, "_alive_stop", True):
            anim = bool(self.anim)
            time.sleep(0.03 if anim else 0.4)
            try:
                need = anim
                now = time.time()
                for k in list(self.anim):
                    if now - self.anim[k]["t0"] >= self.anim[k]["dur"]:
                        del self.anim[k]
                if now - self._media_t > 1.0:
                    self._media_t = now
                    m = read_media()
                    if (m.get("title"), m.get("playing"), m.get("artist")) != \
                            (self._media.get("title"), self._media.get("playing"),
                             self._media.get("artist")):
                        self._media = m
                        need = True
                if now - self._status_t > 1.5:
                    self._status_t = now
                    alive = bool(strip_hwnd())
                    if alive != self.alive:
                        self.alive = alive
                        need = True
                if need:
                    self._post_refresh()
            except Exception:
                log("pulse failed:\n" + traceback.format_exc())

    def _ensure_dib(self):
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
        bmi.bmiHeader.biHeight = -self.H
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        pbits = ctypes.c_void_p()
        self.hbmp = GDI32.CreateDIBSection(screen_dc, ctypes.byref(bmi), 0,
                                           ctypes.byref(pbits), None, 0)
        USER32.ReleaseDC(None, screen_dc)
        GDI32.SelectObject(self.memdc, self.hbmp)
        self.bits = pbits

    # -- 静态层：抓屏 → 磨砂玻璃 → 投影 -------------------------------------
    def _build_base(self):
        pw, ph, r = self.PW, self.PH, self.RADIUS
        bg = grab_backdrop(self.win_x + self.PAD, self.win_y + self.PAD, pw, ph)
        mask = rounded_mask(pw, ph, r)

        body = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        body.paste(bg, (0, 0), mask)

        # 顶部白色高光（玻璃被光打亮的部分）
        grad = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad)
        h = int(ph * 0.52)
        for i in range(h):
            a = int(34 * (1.0 - i / float(h)) ** 2.2)
            if a <= 0:
                break
            gd.line([(0, i), (pw, i)], fill=(255, 255, 255, a))
        body.alpha_composite(grad)

        # 底部略暗，像玻璃有厚度
        grad2 = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        g2 = ImageDraw.Draw(grad2)
        h2 = int(ph * 0.3)
        for i in range(h2):
            a = int(30 * (1.0 - i / float(h2)) ** 2)
            g2.line([(0, ph - 1 - i), (pw, ph - 1 - i)], fill=(0, 0, 0, a))
        body.alpha_composite(grad2)

        # 内阴影（沿边缘一圈压暗，玻璃的厚度感）
        inner = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        ImageDraw.Draw(inner).rounded_rectangle([0, 0, pw - 1, ph - 1], radius=r,
                                                outline=(0, 0, 0, 92), width=8)
        inner = inner.filter(ImageFilter.GaussianBlur(7))
        body.alpha_composite(Image.composite(inner, Image.new("RGBA", (pw, ph), (0, 0, 0, 0)),
                                             mask))

        # 1px 亮边 + 顶部镜面高光（液态玻璃的关键）
        body.alpha_composite(rr_img(pw, ph, r, (0, 0, 0, 0), (255, 255, 255, 44), 1))
        spec = rr_img(pw, ph, r, (0, 0, 0, 0), (255, 255, 255, 210), 1)
        gm = np.zeros((ph, pw), np.uint8)
        ys = np.arange(ph, dtype=np.float32)
        gm[:] = np.clip(255.0 * np.clip(1.0 - ys / 78.0, 0.0, 1.0) ** 2.4, 0, 255) \
            .astype(np.uint8)[:, None]
        spec.putalpha(Image.composite(spec.split()[3], Image.new("L", (pw, ph), 0),
                                      Image.fromarray(gm, "L")))
        body.alpha_composite(spec)

        # 斜向柔光：玻璃被窗外光打出一条亮带
        gx = np.linspace(0.0, 1.0, pw, dtype=np.float32)[None, :]
        gy = np.linspace(0.0, 1.0, ph, dtype=np.float32)[:, None]
        band = np.clip(1.0 - np.abs((gx * 0.75 + gy * 0.55) - 0.26) / 0.20, 0.0, 1.0) ** 2.2
        bm = np.zeros((ph, pw), np.uint8)
        bm[:] = (band * 24.0).astype(np.uint8)
        bm_img = Image.fromarray(bm, "L")
        sheen = Image.new("RGBA", (pw, ph), (255, 250, 240, 255))
        sheen.putalpha(bm_img)
        body.alpha_composite(Image.composite(sheen, Image.new("RGBA", (pw, ph), (0, 0, 0, 0)),
                                             mask))

        # 外投影
        shadow = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(
            [self.PAD + 4, self.PAD + 12, self.PAD + pw - 4, self.PAD + ph + 4],
            radius=r, fill=(0, 0, 0, 140))
        shadow = shadow.filter(ImageFilter.GaussianBlur(17))

        base = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        base.alpha_composite(shadow)
        base.alpha_composite(body, (self.PAD, self.PAD))
        self.base = base

        # 侧栏：左圆角半透明白
        sw_ = self.SIDE + r
        side = Image.new("RGBA", (sw_, ph), (255, 255, 255, 10))
        m2 = rounded_mask(sw_, ph, r)
        side.putalpha(Image.composite(side.split()[3], Image.new("L", (sw_, ph), 0), m2))
        self.side = side.crop((0, 0, self.SIDE, ph))

    # -- 合成 / 上屏 --------------------------------------------------------
    def _compose(self):
        img = self.base.copy()
        panel = Image.new("RGBA", (self.PW, self.PH), (0, 0, 0, 0))
        panel.alpha_composite(self.side, (0, 0))
        d = ImageDraw.Draw(panel)
        d.line([(self.SIDE, 2), (self.SIDE, self.PH - 2)], fill=(255, 255, 255, 26))
        self.hits = []
        self._draw_sidebar(d, panel)
        self._draw_content(d, panel)
        img.alpha_composite(panel, (self.PAD, self.PAD))
        return img

    def paint(self):
        if not self.hwnd or not self.bits:
            return
        t0 = time.time()
        try:
            img = self._compose()
            arr = np.asarray(img, dtype=np.uint8)
            a = arr[:, :, 3].astype(np.uint16)
            rgb = (arr[:, :, :3].astype(np.uint16) * a[:, :, None]) >> 8
            out = np.empty((self.H, self.W, 4), np.uint8)
            out[..., 0] = rgb[..., 2]
            out[..., 1] = rgb[..., 1]
            out[..., 2] = rgb[..., 0]
            out[..., 3] = a
            ctypes.memmove(self.bits, out.ctypes.data, out.nbytes)
            pt = wt.POINT(self.win_x, self.win_y)
            size = wt.SIZE(self.W, self.H)
            src = wt.POINT(0, 0)
            blend = BLENDFUNCTION(0, 0, 255, 1)
            USER32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(pt), ctypes.byref(size),
                                       self.memdc, ctypes.byref(src), 0,
                                       ctypes.byref(blend), 0x02)
            self.dirty = False
            self._last_paint_ms = (time.time() - t0) * 1000.0
        except Exception:
            log("paint failed:\n" + traceback.format_exc())

    # -- 消息 ---------------------------------------------------------------
    def _proc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TIMER:
                self._tick()
                return 0
            if msg == WM_APP_REFRESH:
                self._tick()
                return 0
            if msg == WM_PAINT:
                self.paint()
                return 0
            if msg == WM_MOUSEMOVE:
                self._on_move(self._mx(lp), self._my(lp))
                return 0
            if msg == WM_LBUTTONDOWN:
                self._on_down(self._mx(lp), self._my(lp))
                return 0
            if msg == WM_LBUTTONUP:
                self._on_up()
                return 0
            if msg == WM_MOUSELEAVE:
                if self.hover is not None:
                    self.hover = None
                    self.dirty = True
                return 0
            if msg == WM_KEYDOWN and wp == 27:
                self.close()
                return 0
            if msg == WM_LBUTTONDBLCLK and (self._my(lp) - self.PAD) < 58:
                self.close()
                return 0
            if msg == WM_CLOSE:
                self.close()
                return 0
            if msg == WM_DESTROY:
                USER32.PostQuitMessage(0)
                return 0
        except Exception:
            log("wndproc failed:\n" + traceback.format_exc())
        return USER32.DefWindowProcW(hwnd, msg, wp, lp)

    @staticmethod
    def _mx(lp):
        return ctypes.c_short(lp & 0xFFFF).value

    @staticmethod
    def _my(lp):
        return ctypes.c_short((lp >> 16) & 0xFFFF).value

    def _tick(self):
        now = time.time()
        need = bool(self.anim)
        if getattr(self, "_pending", False) and now - self._touch_t > 0.06:
            self._flush()
            need = True
        if self.tip and now - self.tip_t > 3.0:
            self.tip = ""
            need = True
        if need or self.dirty:
            self.paint()

    def run(self):
        self.paint()
        msg = wt.MSG()
        while USER32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            USER32.TranslateMessage(ctypes.byref(msg))
            USER32.DispatchMessageW(ctypes.byref(msg))

    def close(self):
        self._alive_stop = True
        try:
            if getattr(self, "_pending", False):
                self._flush()
        except Exception:
            pass
        try:
            USER32.DestroyWindow(self.hwnd)
        except Exception:
            pass

    # -- 命中 / 输入 ---------------------------------------------------------
    def _hit(self, mx, my):
        x, y = mx - self.PAD, my - self.PAD
        for it in self.hits:
            rx, ry, rw, rh = it["r"]
            if rx <= x < rx + rw and ry <= y < ry + rh:
                return it
        return None

    def _on_move(self, mx, my):
        if not getattr(self, "_tracked", False):
            self._tracked = True
            tme = TRACKMOUSEEVENT()
            tme.cbSize = ctypes.sizeof(TRACKMOUSEEVENT)
            tme.dwFlags = 2                     # TME_LEAVE
            tme.hwndTrack = self.hwnd
            USER32.TrackMouseEvent(ctypes.byref(tme))
        if self.drag:
            if self.drag["k"] == "win":
                nx = self.win_x + (mx - self.drag["mx"])
                ny = self.win_y + (my - self.drag["my"])
                USER32.SetWindowPos(self.hwnd, 0, nx, ny, 0, 0, 0x0015)
                self.win_x, self.win_y = nx, ny
            elif self.drag["k"] == "slider":
                self._drag_slider(mx, self.drag["sl"])
            return
        it = self._hit(mx, my)
        key = (it["k"], it.get("key")) if it else None
        if key != self.hover:
            self.hover = key
            cur = 32649 if it else 32512          # IDC_HAND / IDC_ARROW
            USER32.LoadCursorW.restype = ctypes.c_void_p
            USER32.SetCursor(ctypes.c_void_p(USER32.LoadCursorW(None, ctypes.c_void_p(cur))))
            self.paint()

    def _on_down(self, mx, my):
        it = self._hit(mx, my)
        if not it:
            if self.picker:
                self.picker = None
            if my - self.PAD < 60:
                self.drag = {"k": "win", "mx": mx, "my": my}
            return
        k = it["k"]
        if self.picker and k not in ("pick", "swatch"):
            self.picker = None
        if k == "slider":
            self.drag = {"k": "slider", "sl": it}
            self._drag_slider(mx, it)
        elif k == "toggle":
            key = it["key"]
            self.v[key] = not bool(self.v[key])
            self._animate(key, 1.0 if self.v[key] else 0.0)
            if key == "autostart" and CORE:
                CORE.set_autostart(bool(self.v[key]))
                self.tip = "已设置开机自启" if self.v[key] else "已取消开机自启"
                self.tip_t = time.time()
            else:
                self._touch()
            self.paint()
        elif k == "seg":
            if self.v.get(it["key"]) != it["value"]:
                self.v[it["key"]] = it["value"]
                self._touch()
            self.paint()
        elif k == "swatch":
            key = it["key"]
            if self.picker and self.picker["key"] == key:
                self.picker = None
            else:
                rx, ry, rw, rh = it["r"]
                self.picker = {"key": key, "x": rx + rw, "y": ry}
            self.paint()
        elif k == "pick":
            if self.picker:
                self.colors[self.picker["key"]] = it["color"]
                self.picker = None
                self._touch()
            self.paint()
        elif k == "button":
            try:
                it["fn"]()
            except Exception:
                log("按钮回调失败：\n" + traceback.format_exc())
        elif k == "nav":
            if self.page != it["key"]:
                self.page = it["key"]
                self.paint()
        elif k == "close":
            self.close()

    def _on_up(self):
        d = self.drag
        self.drag = None
        if getattr(self, "_pending", False):
            self._flush()                    # 松手即落盘（哪怕定时器被消息泵饿着）
        if d and d["k"] == "win":
            # 面板背后的壁纸变了：重新抓屏做玻璃底
            self._build_base()
            self.paint()

    def _drag_slider(self, mx, it):
        x, y, w, h = it["r"]
        lo, hi, step = it["lo"], it["hi"], it["step"]
        t = (mx - self.PAD - (x + 12)) / max(1.0, w - 24)
        t = max(0.0, min(1.0, t))
        val = lo + t * (hi - lo)
        if step:
            val = lo + round((val - lo) / step) * step
        val = max(lo, min(hi, val))
        if abs(val - float(self.v.get(it["key"], val))) < 1e-9:
            return
        self.v[it["key"]] = val
        self._touch()
        self.paint()

    # -- 动画 / 写盘 ---------------------------------------------------------
    def _animate(self, key, to, dur=0.18):
        self.anim[key] = {"from": self._anim_t(key), "to": to, "t0": time.time(), "dur": dur}

    def _anim_t(self, key):
        a = self.anim.get(key)
        if a:
            p = (time.time() - a["t0"]) / a["dur"]
            if p >= 1.0:
                return a["to"]
            e = 1.0 - (1.0 - p) ** 3
            return a["from"] + (a["to"] - a["from"]) * e
        return 1.0 if self.v.get(key) is True else 0.0

    def _touch(self):
        """改动 → 立刻（最多 90ms 一次）写盘并叫醒条带，不依赖消息泵的定时器。"""
        now = time.time()
        self._touch_t = now
        self._pending = True
        if now - getattr(self, "_write_t", 0.0) >= 0.09:
            self._flush()

    def _flush(self):
        self._pending = False
        try:
            c = self.collect()
            if c == self.cfg:
                return
            write_cfg(c)
            self.cfg = c
            self._write_t = time.time()
        except Exception:
            log("写 config.json 失败：\n" + traceback.format_exc())
            self.tip = "写入失败，详见日志"
            self.tip_t = time.time()
            return
        if notify_strip():
            self.tip = "已同步到频谱条 · " + time.strftime("%H:%M:%S")
        else:
            spawn_strip()
            self.tip = "频谱条未运行，已启动"
        self.tip_t = time.time()

    def _draw_picker(self, img, d):
        """自绘调色板浮层：14 个预设色，点一下即换（不弹系统对话框）。"""
        cols, cell = 7, 38
        w = cols * cell + 22
        h = 2 * cell + 22
        x = max(18, min(self.picker["x"] - w + 40, self.PW - w - 18))
        y = min(self.picker["y"] + 26, self.PH - h - 18)
        img.alpha_composite(rr_img(w + 8, h + 12, 16, (0, 0, 0, 120)), (int(x - 4), int(y + 2)))
        img.alpha_composite(rr_img(w, h, 15, (30, 26, 22, 250), (255, 255, 255, 52), 1),
                            (int(x), int(y)))
        cur = to_hex(self.colors.get(self.picker["key"], "#ffffff"))
        for i, c in enumerate(PALETTE):
            cx = x + 11 + (i % cols) * cell + cell / 2.0
            cy = y + 11 + (i // cols) * cell + cell / 2.0
            img.alpha_composite(knob_img(13, hex_rgb(c) + (255,), shadow=45),
                                (int(cx - 14), int(cy - 14)))
            if c == cur:
                img.alpha_composite(rr_img(34, 34, 17, (0, 0, 0, 0), (255, 255, 255, 235), 2),
                                    (int(cx - 17), int(cy - 17)))
            self.hits.append({"r": (cx - 16, cy - 16, 32, 32), "k": "pick", "color": c})

    # -- 绘制：侧栏 ----------------------------------------------------------
    def _draw_sidebar(self, d, img):
        if ICON_IMG is not None:
            img.alpha_composite(ICON_IMG, (26, 26))
        d.text((72, 44), "AudioStrip", font=font(FS_BRAND, True), fill=LABEL, anchor="lm")

        nav = [("layout", "尺寸与位置"), ("bars", "频谱柱"), ("line", "进度线"),
               ("look", "观感"), ("run", "运行")]
        y = 120
        for key, text in nav:
            x = 16
            w = self.SIDE - 32
            sel = (self.page == key)
            hov = self.hover and self.hover[0] == "nav" and self.hover[1] == key
            if sel:
                img.alpha_composite(rr_img(w, 40, 12, (255, 255, 255, 30)), (x, y))
                img.alpha_composite(rr_img(3, 18, 2, ACCENT + (235,)), (x + 1, y + 11))
            elif hov:
                img.alpha_composite(rr_img(w, 40, 12, (255, 255, 255, 16)), (x, y))
            d.text((x + 18, y + 20), text, font=font(FS_NAV, sel),
                   fill=LABEL if sel else SUB, anchor="lm")
            self.hits.append({"r": (x, y, w, 40), "k": "nav", "key": key})
            y += 46

    # -- 绘制：卡片 / 行 -----------------------------------------------------
    def _card(self, img, x, y, w, h):
        img.alpha_composite(rr_img(w, h, 18, (255, 255, 255, 17), (255, 255, 255, 26), 1),
                            (int(x), int(y)))
        img.alpha_composite(rr_img(w - 40, 1, 0, (255, 255, 255, 38)),
                            (int(x + 20), int(y + 1)))

    def _row(self, d, x, y, w, label, sub=None, alpha=255):
        cy = y + self.ROW // 2
        d.text((x + 24, cy), label, font=font(FS_BODY), fill=(247, 244, 239, alpha),
               anchor="lm")
        return cy

    def _sep(self, d, x, y, w):
        d.line([(x + 24, y), (x + w - 24, y)], fill=(255, 255, 255, 30))

    def _value(self, d, xr, cy, num, unit, alpha=255):
        if unit:
            d.text((xr, cy + 1), unit, font=font(FS_SUB), fill=(255, 255, 255, min(alpha, 118)),
                   anchor="rm")
            uw = d.textlength(unit, font=font(FS_SUB))
        else:
            uw = 0
        d.text((xr - uw - (7 if unit else 0), cy), num, font=font(FS_VAL, mono=True),
               fill=(247, 244, 239, alpha), anchor="rm")

    # -- 绘制：控件 ---------------------------------------------------------
    def _slider(self, img, d, xr, cy, key, lo, hi, step, unit, nd=0, enabled=True, fmt=None):
        w = 290
        x = xr - 92 - w
        y = cy - 16
        val = max(lo, min(hi, float(self.v.get(key, lo))))
        t = 0.0 if hi <= lo else (val - lo) / float(hi - lo)
        cx = x + 12 + t * (w - 24)
        alpha = 255 if enabled else 92
        track_a = 62 if enabled else 30
        img.alpha_composite(rr_img(w - 24, 6, 3, (255, 255, 255, track_a)), (int(x + 12), int(cy - 3)))
        if cx - (x + 12) > 1.5:
            img.alpha_composite(rr_img(cx - (x + 12), 6, 3,
                                       ACCENT + (238 if enabled else 90,)),
                                (int(x + 12), int(cy - 3)))
        kn = knob_img(9, (255, 255, 255, 255) if enabled else (198, 193, 188, 150),
                      shadow=120 if enabled else 40)
        hov = self.hover and self.hover[0] == "slider" and self.hover[1] == key
        if hov:
            halo = knob_img(15, (255, 255, 255, 30), shadow=0)
            img.alpha_composite(halo, (int(cx - 15), int(cy - 15)))
        img.alpha_composite(kn, (int(cx - 15), int(cy - 15)))
        if fmt is not None:
            num, un = fmt(val)
            self._value(d, xr, cy, num, un, alpha)
        else:
            num = str(int(round(val))) if nd == 0 else ("%%.%df" % nd) % val
            self._value(d, xr, cy, num, unit, alpha)
        self.hits.append({"r": (x, y, w, 32), "k": "slider", "key": key,
                          "lo": float(lo), "hi": float(hi), "step": float(step)})

    def _switch(self, img, xr, cy, key):
        w, h = 52, 30
        x = xr - w
        y = cy - h // 2
        t = self._anim_t(key)
        r0, g0, b0 = 255, 255, 255
        a = int(38 + (238 - 38) * t)
        fill = (int(r0 * (1 - t) + ACCENT[0] * t),
                int(g0 * (1 - t) + ACCENT[1] * t),
                int(b0 * (1 - t) + ACCENT[2] * t), a)
        img.alpha_composite(rr_img(w, h, h / 2.0, fill, (255, 255, 255, 24), 1), (int(x), int(y)))
        kd = 24
        kx = x + 3 + t * (w - 6 - kd)
        img.alpha_composite(knob_img(12, (255, 255, 255, 255), shadow=90),
                            (int(kx - 3), int(y + h / 2 - 15)))
        self.hits.append({"r": (x - 4, y - 4, w + 8, h + 8), "k": "toggle", "key": key})

    def _seg(self, img, d, xr, cy, key, options, values, enabled=True):
        h = 32
        pads = 20
        widths = [int(d.textlength(o, font=font(FS_SUB + 2))) + pads * 2 for o in options]
        total = sum(widths) + 6
        x = xr - total
        y = cy - h // 2
        img.alpha_composite(rr_img(total, h, h / 2.0, (255, 255, 255, 22),
                                   (255, 255, 255, 20), 1), (int(x), int(y)))
        cur = self.v.get(key)
        acc = x + 3
        for i, o in enumerate(options):
            sel = (cur == values[i])
            if sel:
                img.alpha_composite(rr_img(widths[i], h - 6, (h - 6) / 2.0, (255, 255, 255, 46)),
                                    (int(acc), int(y + 3)))
            d.text((acc + widths[i] / 2.0, y + h / 2.0 + 1), o, font=font(FS_SUB + 2, sel),
                   fill=LABEL if sel else (SECOND if enabled else DIMCOL), anchor="mm")
            self.hits.append({"r": (acc, y, widths[i], h), "k": "seg", "key": key,
                              "value": values[i]})
            acc += widths[i]

    def _swatch(self, img, d, xr, cy, key, label):
        sz = 28
        x = xr - sz
        y = cy - sz // 2
        col = hex_rgb(self.colors.get(key, "#ffffff"))
        img.alpha_composite(knob_img(14, col + (255,), shadow=70), (int(x - 1), int(y - 1)))
        img.alpha_composite(rr_img(sz + 2, sz + 2, (sz + 2) / 2.0, (0, 0, 0, 0),
                                   (255, 255, 255, 70), 1), (int(x - 1), int(y - 1)))
        d.text((x - 12, cy), label, font=font(FS_SUB), fill=SECOND, anchor="rm")
        self.hits.append({"r": (x - 12, y - 6, sz + 16, sz + 12), "k": "swatch", "key": key})

    def _button(self, img, d, x, y, label, fn, accent=False, w=None):
        h = 36
        if w is None:
            w = int(d.textlength(label, font=font(FS_BODY - 2))) + 44
        hov = self.hover and self.hover[0] == "button" and self.hover[1] == (x, y, label)
        if accent:
            fill = ACCENT_HI + (255,) if hov else ACCENT + (255,)
            ink = INK
        else:
            fill = (255, 255, 255, 42) if hov else (255, 255, 255, 24)
            ink = LABEL
        img.alpha_composite(rr_img(w, h, 10, fill, (255, 255, 255, 26), 1), (int(x), int(y)))
        d.text((x + w / 2.0, y + h / 2.0 + 1), label, font=font(FS_BODY - 2), fill=ink, anchor="mm")
        self.hits.append({"r": (x, y, w, h), "k": "button", "fn": fn,
                          "key": (x, y, label)})
        return w

    # -- 绘制：内容区 -------------------------------------------------------
    PAGE_META = {
        "layout": ("尺寸与位置", "条带的几何"),
        "bars": ("频谱柱", "密度、颜色与灵敏度"),
        "line": ("进度线", "已播放 / 未播放的分割"),
        "look": ("观感", "发光、倒影与动效手感"),
        "run": ("运行", "显示时机与刷新"),
    }

    def _draw_content(self, d, img):
        x0 = self.SIDE + 34
        xr = self.PW - 34
        title = self.PAGE_META.get(self.page, ("设置", ""))[0]
        d.text((x0, 44), title, font=font(FS_TITLE, True), fill=LABEL, anchor="lm")

        bx, by = self.PW - 40, 44
        hov = self.hover and self.hover[0] == "close"
        img.alpha_composite(rr_img(28, 28, 14,
                                   (222, 116, 96, 245) if hov else (255, 255, 255, 26),
                                   (255, 255, 255, 22), 1), (int(bx - 14), int(by - 14)))
        d.line([(bx - 5, by - 5), (bx + 5, by + 5)], fill=(255, 255, 255, 232), width=2)
        d.line([(bx + 5, by - 5), (bx - 5, by + 5)], fill=(255, 255, 255, 232), width=2)
        self.hits.append({"r": (bx - 14, by - 14, 28, 28), "k": "close"})

        fn = getattr(self, "_page_" + self.page, None)
        if fn is not None:
            fn(d, img, x0, xr, 100)
        self._footer(d, img, x0, xr)
        if self.picker:
            self._draw_picker(img, d)

    def _footer(self, d, img, x0, xr):
        y = self.PH - 30
        col = ACCENT + (255,) if self.alive else WARN + (255,)
        d.ellipse([x0, y - 4, x0 + 8, y + 4], fill=col)
        d.text((x0 + 16, y), "运行中" if self.alive else "未运行",
               font=font(FS_SUB), fill=SECOND, anchor="lm")

    def _page_layout(self, d, img, x0, xr, y):
        w = xr - x0
        rows = 6
        self._card(img, x0, y, w, 24 + rows * self.ROW)
        top = y + 12
        rx = xr - 22
        for i in range(1, rows):
            self._sep(d, x0, top + i * self.ROW, w)

        cy = self._row(d, x0, top, w, "宽度", "条带总宽 · 拖到最右就是铺满屏幕")
        self._slider(img, d, rx, cy, "width", 360, SW, 1, "",
                     fmt=lambda v: ("", "铺满屏幕") if v >= SW - 2
                     else (str(int(round(v))), "px"))

        cy = self._row(d, x0, top + self.ROW, w, "高度", "条带总高")
        self._slider(img, d, rx, cy, "height", 20, 200, 1, "px")

        cy = self._row(d, x0, top + 2 * self.ROW, w, "水平位置")
        self._seg(img, d, rx, cy, "x", ["居中", "左", "右"], ["center", "left", "right"])

        cy = self._row(d, x0, top + 3 * self.ROW, w, "垂直贴靠", "跟随任务栏时自动避开 Atrium 栏")
        self._seg(img, d, rx, cy, "vmode", ["跟随任务栏", "固定底距"], ["follow", "fixed"])

        follow = self.v["vmode"] == "follow"
        cy = self._row(d, x0, top + 4 * self.ROW, w, "任务栏上方间隙", None, 255 if follow else 110)
        self._slider(img, d, rx, cy, "gap", 0, 240, 1, "px", enabled=follow)

        cy = self._row(d, x0, top + 5 * self.ROW, w, "距屏幕底部", None, 110 if follow else 255)
        self._slider(img, d, rx, cy, "bo", 0, 600, 1, "px", enabled=not follow)

    def _page_bars(self, d, img, x0, xr, y):
        w = xr - x0
        rx = xr - 22

        h1 = 24 + self.ROW
        self._card(img, x0, y, w, h1)
        cy = self._row(d, x0, y + 12, w, "颜色", "点击色块挑颜色")
        cx = rx
        for key, label in (("barColor", "柱体"), ("goldColor", "进度金"), ("trackColor", "轨道")):
            self._swatch(img, d, cx, cy, key, label)
            cx -= int(d.textlength(label, font=font(FS_SUB))) + 20 + 28 + 30

        y2 = y + h1 + 18
        rows = 5
        self._card(img, x0, y2, w, 24 + rows * self.ROW)
        top = y2 + 12
        for i in range(1, rows):
            self._sep(d, x0, top + i * self.ROW, w)

        cy = self._row(d, x0, top, w, "柱距", "越小柱越密")
        self._slider(img, d, rx, cy, "pitch", 3, 24, 1, "px")
        cy = self._row(d, x0, top + self.ROW, w, "柱宽比", "柱宽 / 柱距")
        self._slider(img, d, rx, cy, "ratio", 0.08, 0.9, 0.01, "", 2)
        cy = self._row(d, x0, top + 2 * self.ROW, w, "待机高度", "静音时保留的柱高")
        self._slider(img, d, rx, cy, "idle", 0, 24, 1, "px")
        cy = self._row(d, x0, top + 3 * self.ROW, w, "灵敏度", "整体抬高/压低柱高")
        self._slider(img, d, rx, cy, "sens", 0.2, 6, 0.05, "×", 2)
        cy = self._row(d, x0, top + 4 * self.ROW, w, "横向平滑")
        self._slider(img, d, rx, cy, "sbars", 1, 15, 2, "")

    def _page_line(self, d, img, x0, xr, y):
        w = xr - x0
        rx = xr - 22

        h1 = 24 + 2 * self.ROW
        self._card(img, x0, y, w, h1)
        top = y + 12
        self._sep(d, x0, top + self.ROW, w)

        m = self._media or {}
        title = m.get("title") or ""
        artist = m.get("artist") or ""
        playing = bool(m.get("playing"))
        cy = self._row(d, x0, top, w, "当前播放", "读系统媒体会话（酷狗 / 网易云）")
        if title:
            d.text((rx, cy - 11), title, font=font(FS_BODY - 2), fill=LABEL, anchor="rm")
            d.text((rx, cy + 12), (artist or "未知歌手") + ("　播放中" if playing else "　已暂停"),
                   font=font(FS_SUB), fill=TERT, anchor="rm")
        else:
            d.text((rx, cy), "未检测到播放", font=font(FS_BODY - 2), fill=DIMCOL, anchor="rm")

        cy = self._row(d, x0, top + self.ROW, w, "进度模式", "跟随播放 = 用真实播放进度")
        self._seg(img, d, rx, cy, "progress",
                  ["跟随播放", "自动走条", "固定位置", "关闭"],
                  ["follow", "sweep", "fixed", "off"])

        y2 = y + h1 + 18
        rows = 3
        self._card(img, x0, y2, w, 24 + rows * self.ROW)
        top = y2 + 12
        for i in range(1, rows):
            self._sep(d, x0, top + i * self.ROW, w)
        mode = self.v["progress"]
        cy = self._row(d, x0, top, w, "走完秒数", "仅自动走条", 110 if mode != "sweep" else 255)
        self._slider(img, d, rx, cy, "sweep", 5, 300, 1, "s", enabled=(mode == "sweep"))
        cy = self._row(d, x0, top + self.ROW, w, "固定位置", "仅固定位置", 110 if mode != "fixed" else 255)
        self._slider(img, d, rx, cy, "fixedpos", 0.0, 1.0, 0.01, "", 2,
                     enabled=(mode == "fixed"))
        cy = self._row(d, x0, top + 2 * self.ROW, w, "已播放亮度", "已播放段压暗程度",
                       110 if mode == "off" else 255)
        self._slider(img, d, rx, cy, "dim", 0.0, 1.0, 0.01, "", 2,
                     enabled=(mode != "off"))

    def _page_look(self, d, img, x0, xr, y):
        w = xr - x0
        rx = xr - 22
        rows = 5
        self._card(img, x0, y, w, 24 + rows * self.ROW)
        top = y + 12
        for i in range(1, rows):
            self._sep(d, x0, top + i * self.ROW, w)
        cy = self._row(d, x0, top, w, "发光", "柱体外的柔光")
        self._slider(img, d, rx, cy, "glow", 0.0, 2.0, 0.05, "", 2)
        cy = self._row(d, x0, top + self.ROW, w, "倒影", "基线下方的一层反光")
        self._slider(img, d, rx, cy, "refl", 0.0, 2.0, 0.05, "", 2)
        cy = self._row(d, x0, top + 2 * self.ROW, w, "两端渐隐")
        self._slider(img, d, rx, cy, "vig", 0.0, 2.0, 0.05, "", 2)
        cy = self._row(d, x0, top + 3 * self.ROW, w, "时间平滑", "柱体的跟手程度")
        self._slider(img, d, rx, cy, "smooth", 0.0, 0.95, 0.05, "", 2)
        cy = self._row(d, x0, top + 4 * self.ROW, w, "峰值保持", "0 = 关闭")
        self._slider(img, d, rx, cy, "peak", 0.0, 3.0, 0.1, "s", 1)

    def _page_run(self, d, img, x0, xr, y):
        w = xr - x0
        rx = xr - 22

        h1 = 24 + 3 * self.ROW
        self._card(img, x0, y, w, h1)
        top = y + 12
        for i in range(1, 3):
            self._sep(d, x0, top + i * self.ROW, w)
        cy = self._row(d, x0, top, w, "只在桌面显示", "其他应用在前台时自动隐藏，不挡窗口")
        self._switch(img, rx, cy, "onlyOnDesktop")
        cy = self._row(d, x0, top + self.ROW, w, "开机自启")
        self._switch(img, rx, cy, "autostart")
        cy = self._row(d, x0, top + 2 * self.ROW, w, "帧率", "越高越顺滑，也越费电")
        self._slider(img, d, rx, cy, "fps", 5, 120, 1, "fps")

        y2 = y + h1 + 18
        rows = 2
        self._card(img, x0, y2, w, 24 + rows * self.ROW)
        top = y2 + 12
        self._sep(d, x0, top + self.ROW, w)
        cy = self._row(d, x0, top, w, "频谱条状态")
        d.text((rx, cy), "运行中" if self.alive else "未运行", font=font(FS_BODY - 2),
               fill=ACCENT + (255,) if self.alive else WARN + (255,), anchor="rm")
        cy = self._row(d, x0, top + self.ROW, w, "操作", "配置丢了可以一键恢复")
        self._button(img, d, rx - 132, cy - 18, "恢复默认", self._defaults, w=132)
        self._button(img, d, rx - 132 - 10 - 122, cy - 18, "重新读取", self._reload, w=122)

    # -- 按钮动作 -----------------------------------------------------------
    def _reload(self):
        self.cfg = read_cfg()
        self._load_values()
        self.colors = {k: to_hex(self.cfg.get(k)) for k in COLOR_KEYS}
        self.tip = "已重新读取 config.json"
        self.tip_t = time.time()
        self.paint()

    def _defaults(self):
        d = dict(DEFAULTS)
        self.cfg = d
        self._load_values()
        self.colors = {k: to_hex(d.get(k), "#ffffff") for k in COLOR_KEYS}
        self._pending = True
        self._touch_t = 0.0          # 立刻写盘
        self._flush()
        self.tip = "已恢复默认值 · " + time.strftime("%H:%M:%S")
        self.tip_t = time.time()
        self.paint()


def main():
    global ICON_IMG
    log("---- panel start 3.1 (pid %d) ----" % os.getpid())
    ICON_IMG = load_icon_img()
    try:
        p = Panel()
        p.run()
    except Exception:
        log("panel crashed:\n" + traceback.format_exc())


if __name__ == "__main__":
    main()
