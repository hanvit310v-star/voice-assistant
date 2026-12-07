# -*- coding: utf-8 -*-
"""
화면 효과(오버레이): 음성 인식 중 하단 중앙 카드 + AI 작업 중 화면 테두리 빛

보이는 것
  1) 하단 중앙 카드: 실시간 글자(자막), 마이크 소리에 따라 움직이는 파형, 상태 문구(듣는 중/인식 중/해석 중/실행 중)
  2) 화면 테두리 빛: AI가 해석·실행하는 동안 가장자리에 은은한 그라데이션 빛이 천천히 돌며 숨 쉬듯 반짝임
  3) 결과 알림 카드: 실행 결과(성공/실패/안내)를 몇 초간 보여 주고 사라짐

원리(쉬운 설명)
  - 모양은 Pillow로 그림을 그려서, Windows의 '투명 창'(레이어드 윈도우)에 올립니다. → 둥근 모서리·그림자·부드러운 빛 가능
  - 창에는 '클릭 통과'·'포커스 안 가져감' 속성을 줘서, 쓰던 창에 글자 입력/클릭이 그대로 갑니다. (안전 규칙과 충돌 없음)
  - 화면 그리기는 별도 스레드 1개가 담당, 다른 코드는 show_*/set_* 함수만 부르면 됩니다.
  - 그리기에 실패해도 프로그램은 계속 동작합니다(트레이 알림으로 대체).

[직접 고칠 수 있는 곳] 아래 COLORS(색), PILL_W/PILL_H(카드 크기), GLOW_THICK/GLOW_ALPHA(테두리 빛 두께·진하기), FPS
"""
import ctypes
import math
import threading
import time
from ctypes import wintypes
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ----------------------------------------------------------------------
# 모양 설정 (여기 숫자를 바꾸면 모양이 바뀝니다. 단위는 '보통 화면(100%) 기준 픽셀')
# ----------------------------------------------------------------------
CW, CH = 680, 330             # 카드가 그려지는 투명 캔버스 크기 (그림자 여백 포함)
PILL_W, PILL_H = 560, 142     # 듣는 중 카드 크기
BOTTOM_GAP = 8                # 작업표시줄과 캔버스 사이 간격
BAR_COUNT = 36                # 파형 막대 개수
BAR_W, BAR_GAP, BAR_MAX = 4, 4, 38
ASK_W = 600                   # 확인 카드(예/아니오) 너비
CH_ASK = 700                  # 확인 카드가 그려지는 투명 캔버스 높이
TOAST_W = 600                 # 결과 카드(알림) 최대 너비
TOPMOST_EVERY = 0.35          # 다른 창에 묻히지 않게 '맨 위'를 다시 확인하는 간격(초)
# 글꼴 후보 (앞에 있는 것부터 찾음). 글꼴을 바꾸려면 파일 이름을 맨 앞에 넣으세요. (일반, 굵게)
FONT_CANDIDATES = [
    ("Pretendard-Medium.otf", "Pretendard-Bold.otf"),           # Pretendard (기본): 가독성 좋은 현대적 고딕
    ("NotoSansKR-Medium.ttf", "NotoSansKR-Bold.ttf"),          # Noto Sans KR: 또렷하고 깔끔한 고딕 (기본)
    ("AppleSDGothicNeoM.ttf", "AppleSDGothicNeoB.ttf"),        # Apple SD Gothic Neo (직접 설치한 경우)
    ("malgun.ttf", "malgunbd.ttf"), ("NanumGothic.ttf", "NanumGothicBold.ttf"),   # 마지막 보험: 맑은 고딕·나눔고딕
]
FONT_DIRS = [Path("C:/Windows/Fonts"), Path.home() / "AppData/Local/Microsoft/Windows/Fonts"]
GLOW_THICK = 90               # 테두리 빛이 안쪽으로 번지는 두께
GLOW_ALPHA = 0.85             # 테두리 빛 진하기(0~1). 더 은은하게 하려면 줄이세요
FPS = 30
GLOW_FPS = 24
COLORS = {
    "bg": (20, 22, 29, 240), "edge": (255, 255, 255, 40),
    "text": (245, 247, 250, 255), "dim": (150, 158, 172, 255),
    "listen": (79, 140, 255), "think": (155, 107, 255), "work": (255, 107, 168),
    "wait": (255, 190, 70), "ok": (74, 222, 128), "error": (248, 113, 113), "info": (96, 165, 250),
}
GLOW_PALETTE = [(79, 140, 255), (155, 107, 255), (255, 107, 168), (53, 208, 186), (79, 140, 255)]  # 파랑→보라→분홍→청록→파랑

# ----------------------------------------------------------------------
# Windows 호출 준비
# ----------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
kernel32 = ctypes.WinDLL("kernel32")
try:
    shcore = ctypes.WinDLL("shcore")
except OSError:
    shcore = None

WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_LAYERED = 0x8, 0x20, 0x80000
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
ULW_ALPHA = 2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
HWND_TOPMOST = ctypes.c_void_p(-1)


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


HANDLE = ctypes.c_void_p
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   HANDLE, HANDLE, HANDLE, HANDLE]
user32.CreateWindowExW.restype = HANDLE
user32.DestroyWindow.argtypes = [HANDLE]
user32.ShowWindow.argtypes = [HANDLE, ctypes.c_int]
user32.SetWindowPos.argtypes = [HANDLE, HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wintypes.UINT]
user32.GetDC.argtypes = [HANDLE]
user32.GetDC.restype = HANDLE
user32.ReleaseDC.argtypes = [HANDLE, HANDLE]
user32.UpdateLayeredWindow.argtypes = [HANDLE, HANDLE, ctypes.POINTER(POINT), ctypes.POINTER(SIZE), HANDLE,
                                       ctypes.POINTER(POINT), wintypes.DWORD, ctypes.POINTER(BLENDFUNCTION),
                                       wintypes.DWORD]
user32.GetForegroundWindow.restype = HANDLE
user32.MonitorFromWindow.argtypes = [HANDLE, wintypes.DWORD]
user32.MonitorFromWindow.restype = HANDLE
user32.GetMonitorInfoW.argtypes = [HANDLE, ctypes.POINTER(MONITORINFO)]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), HANDLE, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
gdi32.CreateCompatibleDC.argtypes = [HANDLE]
gdi32.CreateCompatibleDC.restype = HANDLE
gdi32.CreateDIBSection.argtypes = [HANDLE, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), HANDLE, wintypes.DWORD]
gdi32.CreateDIBSection.restype = HANDLE
gdi32.SelectObject.argtypes = [HANDLE, HANDLE]
gdi32.SelectObject.restype = HANDLE
gdi32.DeleteObject.argtypes = [HANDLE]
gdi32.DeleteDC.argtypes = [HANDLE]


def enable_dpi_awareness():
    """화면 배율(125% 등)에서도 흐리지 않게 그리기. 다른 창을 만들기 전에 한 번 호출."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # Per-monitor v2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def monitor_info():
    """지금 앞에 있는 창이 있는 모니터의 (전체 영역, 작업 영역, 배율). 실패하면 주 모니터."""
    try:
        hwnd = user32.GetForegroundWindow()
        hmon = user32.MonitorFromWindow(hwnd, 2)   # 가장 가까운 모니터
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        scale = 1.0
        if shcore:
            dx, dy = wintypes.UINT(), wintypes.UINT()
            if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
                scale = dx.value / 96.0
        r, w = mi.rcMonitor, mi.rcWork
        if r.right > r.left:
            # 해상도가 큰 모니터(1440p·4K)에서는 100% 배율이어도 작아 보이므로 카드를 자동으로 키움
            scale *= max(1.0, min(1.6, (r.bottom - r.top) / 1080.0))
            return (r.left, r.top, r.right, r.bottom), (w.left, w.top, w.right, w.bottom), scale
    except Exception:
        pass
    w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return (0, 0, w, h), (0, 0, w, h - 48), 1.0


class LayeredWindow:
    """그림(BGRA)을 올릴 수 있는 투명 창. 클릭이 통과하고 포커스를 가져가지 않는다."""

    def __init__(self, w, h, clickable=False):
        self.w, self.h = int(w), int(h)
        ex = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if not clickable:
            ex |= WS_EX_TRANSPARENT          # 클릭이 뒤의 창으로 통과 (clickable이면 카드 위 클릭을 이 창이 받음)
        self.hwnd = user32.CreateWindowExW(ex, "Static", "", WS_POPUP, 0, 0, self.w, self.h, None, None, None, None)
        if not self.hwnd:
            raise OSError("오버레이 창을 만들지 못했습니다")
        self.screen_dc = user32.GetDC(None)
        self.mem_dc = gdi32.CreateCompatibleDC(self.screen_dc)
        bmi = BITMAPINFOHEADER()
        bmi.biSize, bmi.biWidth, bmi.biHeight = ctypes.sizeof(BITMAPINFOHEADER), self.w, -self.h   # 음수 = 위에서 아래로
        bmi.biPlanes, bmi.biBitCount, bmi.biCompression = 1, 32, 0
        bits = ctypes.c_void_p()
        self.bmp = gdi32.CreateDIBSection(self.screen_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not self.bmp or not bits.value:
            raise OSError("오버레이 그림판을 만들지 못했습니다")
        self.old = gdi32.SelectObject(self.mem_dc, self.bmp)
        size = self.w * self.h * 4
        self.buf = np.ctypeslib.as_array((ctypes.c_ubyte * size).from_address(bits.value)).reshape(self.h, self.w, 4)
        self.visible = False

    def raise_top(self):
        """다른 '항상 위' 창에 가려졌을 수 있으니 맨 위로 다시 올림 (포커스는 가져가지 않음)."""
        if self.visible:
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def present(self, x, y, alpha=255):
        pt, sz, src = POINT(int(x), int(y)), SIZE(self.w, self.h), POINT(0, 0)
        blend = BLENDFUNCTION(0, 0, max(0, min(255, int(alpha))), 1)   # 1 = 그림 자체의 투명도 사용
        user32.UpdateLayeredWindow(self.hwnd, self.screen_dc, ctypes.byref(pt), ctypes.byref(sz), self.mem_dc,
                                   ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA)
        if not self.visible:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            self.visible = True

    def hide(self):
        if self.visible:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = False

    def destroy(self):
        try:
            self.buf = None
            gdi32.SelectObject(self.mem_dc, self.old)
            gdi32.DeleteObject(self.bmp)
            gdi32.DeleteDC(self.mem_dc)
            user32.ReleaseDC(None, self.screen_dc)
            user32.DestroyWindow(self.hwnd)
        except Exception:
            pass


def _lerp(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def _gradient(colors, t):
    """colors를 순서대로 잇는 그라데이션에서 t(0~1) 위치의 색."""
    t = max(0.0, min(1.0, t)) * (len(colors) - 1)
    i = min(int(t), len(colors) - 2)
    return _lerp(colors[i], colors[i + 1], t - i)


def _ease(x):
    return x * x * (3 - 2 * x)


class Overlay:
    VISIBLE_MODES = ("listening", "recognizing", "thinking", "working", "waiting", "toast")

    def __init__(self, glow=True, hint="", log=None):
        self.glow_enabled = glow
        self.hint = hint
        self.log = log or (lambda m: None)
        self.available = False
        self.mode = "hidden"
        self.level = 0.0
        self.text = ""
        self.label = ""
        self.toast_text, self.toast_kind, self.toast_until = "", "info", 0.0
        self._stop = False
        self._thread = None
        self._ready = threading.Event()
        self._ask = None
        self._fonts = {}
        self._bases = {}
        self._font_path, self._font_bold = self._find_fonts()

    # ------------------------------------------------------------------
    # 바깥에서 부르는 함수들 (어느 스레드에서 불러도 됨)
    # ------------------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name="overlay")
        self._thread.start()
        self._ready.wait(5)
        return self.available

    def stop(self):
        self._stop = True

    def show_listening(self):
        self.level, self.text, self.label = 0.0, "", "듣는 중"
        self.mode = "listening"

    def set_level(self, v):
        self.level = max(0.0, min(1.0, float(v)))

    def set_text(self, text):
        self.text = text or ""

    def show_recognizing(self, text=None):
        """음성을 글자로 바꾸는 중 (테두리 빛은 아직 없음)."""
        self.label = "인식 중"
        if text is not None:
            self.text = text
        self.mode = "recognizing"

    def show_thinking(self, label="해석 중", text=None):
        self.label = label
        if text is not None:
            self.text = text
        self.mode = "thinking"

    def show_working(self, text=None, label="실행 중"):
        self.label = label
        if text is not None:
            self.text = text
        self.mode = "working"

    def show_waiting(self, label="확인이 필요해요", text=None):
        self.label = label
        if text is not None:
            self.text = text
        self.mode = "waiting"

    def toast(self, text, kind="info", seconds=None):
        """결과 알림 카드. 글자 수에 따라 표시 시간을 조절."""
        text = str(text or "").strip()
        if not text:
            return
        self.toast_text, self.toast_kind = text, kind
        self.toast_until = time.time() + (seconds or min(11.0, 2.5 + len(text) * 0.06))
        self.mode = "toast"

    def ask(self, title, body, level="caution", timeout=60, yes="예, 실행", no="아니오", chip=""):
        """전용 확인 카드로 예/아니오를 물음 (어느 스레드에서 불러도 됨, 고를 때까지 기다림).
        반환: 'yes' / 'no' / 'timeout'. 화면 효과를 못 쓰면 None (부르는 쪽이 다른 방법으로 대신 물어야 함).
        기본 선택은 '아니오'이고, Esc도 '아니오'. 마우스로 버튼을 눌러 고른다."""
        if not self.available:
            return None
        req = {"title": title, "body": str(body), "level": level, "timeout": float(timeout), "yes": yes, "no": no,
               "chip": chip, "t0": time.time(), "result": None, "ev": threading.Event(), "hover": None,
               "press": None, "was_down": None, "esc_was": None}
        self._ask = req
        req["ev"].wait(timeout + 5)
        if req["result"] is None:
            req["result"] = "timeout" if self.available else None
        self._ask = None
        return req["result"]

    def end_activity(self):
        """작업이 끝났을 때: 결과 카드(toast)는 남기고 나머지는 숨김."""
        if self.mode in ("listening", "recognizing", "thinking", "working", "waiting"):
            self.mode = "hidden"

    def hide(self):
        self.mode = "hidden"

    # ------------------------------------------------------------------
    # 글꼴·그리기 도구
    # ------------------------------------------------------------------
    @staticmethod
    def _find_fonts():
        """FONT_CANDIDATES 순서대로 컴퓨터에 있는 첫 글꼴 (일반, 굵게). 없으면 (None, None) → 기본 글꼴."""
        for reg, bold in FONT_CANDIDATES:
            for d in FONT_DIRS:
                if (d / reg).exists():
                    return str(d / reg), str((d / bold)) if (d / bold).exists() else str(d / reg)
        return None, None

    def _font(self, size, bold=False, f=1.0):
        """글꼴 (size는 100% 화면 기준 크기, f는 실제 배율). 글자는 최종 크기로 직접 그려야 선명합니다."""
        key = (round(size * f), bold)
        if key not in self._fonts:
            path = self._font_bold if bold else self._font_path
            try:
                self._fonts[key] = ImageFont.truetype(path, key[0]) if path else ImageFont.load_default()
            except Exception:
                self._fonts[key] = ImageFont.load_default()
        return self._fonts[key]

    @staticmethod
    def _wrap(text, font, maxw):
        lines = []
        for para in str(text).split("\n"):
            cur = ""
            for word in para.split(" "):
                trial = (cur + " " + word).strip()
                if font.getlength(trial) <= maxw:
                    cur = trial
                    continue
                if cur:
                    lines.append(cur)
                cur = ""
                for ch in word:     # 단어 하나가 너무 길면 글자 단위로 줄바꿈
                    if font.getlength(cur + ch) <= maxw:
                        cur += ch
                    else:
                        lines.append(cur)
                        cur = ch
            lines.append(cur)
        return [ln for ln in lines if ln != ""] or [""]

    def _base(self, pw, ph, cw, ch, f):
        """그림자+카드 바탕. 3배 크게 그려 부드럽게 줄인 뒤 저장(크기가 같으면 재사용)."""
        key = (pw, ph, cw, ch, round(f, 3))
        if key in self._bases:
            return self._bases[key]
        if len(self._bases) > 12:
            self._bases.clear()
        ss = 3
        k = f * ss
        W, H = cw * ss, ch * ss
        x0, y0 = (W - pw * k) / 2, H - (24 + ph) * k
        rect = (x0, y0, x0 + pw * k, y0 + ph * k)
        radius = min(ph * k / 2, 30 * k)
        shadow = Image.new("L", (W, H), 0)
        ImageDraw.Draw(shadow).rounded_rectangle((rect[0], rect[1] + 6 * k, rect[2], rect[3] + 6 * k), radius, fill=120)
        shadow = shadow.filter(ImageFilter.GaussianBlur(11 * k))
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        img.paste(Image.new("RGBA", (W, H), (0, 0, 0, 255)), (0, 0), shadow)
        d = ImageDraw.Draw(img, "RGBA")
        d.rounded_rectangle(rect, radius, fill=COLORS["bg"], outline=COLORS["edge"], width=max(1, int(k * 1.2)))
        img = img.resize((cw, ch), Image.LANCZOS)
        fr = (rect[0] / ss, rect[1] / ss, rect[2] / ss, rect[3] / ss)      # 최종 크기 기준 카드 영역
        self._bases[key] = (img, fr)
        return self._bases[key]

    @staticmethod
    def _layer(w, h, draw_fn, ss=4):
        """작은 도형 묶음을 크게 그려 줄인 투명 이미지 (모서리가 매끈함)."""
        im = Image.new("RGBA", (int(w * ss), int(h * ss)), (0, 0, 0, 0))
        draw_fn(ImageDraw.Draw(im, "RGBA"), ss)
        return im.resize((int(w), int(h)), Image.LANCZOS)

    # ------------------------------------------------------------------
    # 카드 한 장면 그리기 → 투명 배경 RGBA 이미지(실제 크기)
    #   도형(파형·점)은 크게 그려 줄이고, 글자는 최종 크기로 직접 그려서 선명하게 만든다.
    # ------------------------------------------------------------------
    def render_pill(self, t, cw=CW, ch=CH, s=1.0, bars=None, mode=None):
        mode = mode or self.mode
        f = cw / CW
        if mode == "toast":
            return self._render_toast(t, cw, ch, f)
        pw, ph = PILL_W, PILL_H
        base, rect = self._base(pw, ph, cw, ch, f)
        img = base.copy()
        d = ImageDraw.Draw(img, "RGBA")
        x0, y0 = rect[0], rect[1]
        accent = {"listening": COLORS["listen"], "recognizing": COLORS["think"], "thinking": COLORS["think"],
                  "working": COLORS["work"], "waiting": COLORS["wait"]}.get(mode, COLORS["listen"])

        # (1) 상태 점(은은한 번짐 포함) + 문구 + 오른쪽 안내
        pulse = 0.5 + 0.5 * math.sin(t * 5.0)
        r = (4.5 + 1.8 * (self.level if mode == "listening" else pulse)) * f
        cx, cy = 26 * f, 22 * f
        box = int(r * 4)

        def dot(dd, ss):
            c = box * ss / 2
            dd.ellipse((c - r * 1.9 * ss, c - r * 1.9 * ss, c + r * 1.9 * ss, c + r * 1.9 * ss), fill=(*accent, 50))
            dd.ellipse((c - r * ss, c - r * ss, c + r * ss, c + r * ss), fill=(*accent, 255))
        img.alpha_composite(self._layer(box, box, dot), (int(x0 + cx - box / 2), int(y0 + cy - box / 2)))
        d.text((x0 + 42 * f, y0 + cy), self.label or "", font=self._font(15, True, f), fill=COLORS["text"], anchor="lm")
        if self.hint and mode == "listening":
            d.text((x0 + (pw - 24) * f, y0 + cy), self.hint, font=self._font(13, False, f), fill=COLORS["dim"],
                   anchor="rm")

        # (2) 파형 막대: 가운데가 높고 양끝이 낮은 모양, 색은 왼쪽 파랑 → 오른쪽 분홍
        n = BAR_COUNT
        total = n * BAR_W + (n - 1) * BAR_GAP
        hs = bars if bars is not None else [0.05] * n
        lw, lh = (total + 4) * f, (BAR_MAX + 10) * f
        stops = [COLORS["listen"], COLORS["think"], COLORS["work"]]

        def draw_bars(dd, ss):
            for i in range(n):
                h = (3 + BAR_MAX * hs[i]) * f * ss
                col = _gradient(stops, i / (n - 1))
                xx = (2 + i * (BAR_W + BAR_GAP)) * f * ss
                mid = lh * ss / 2
                alpha = 160 + int(95 * min(1.0, hs[i] * 1.6))
                dd.rounded_rectangle((xx, mid - h / 2, xx + BAR_W * f * ss, mid + h / 2), BAR_W * f * ss / 2,
                                     fill=(int(col[0]), int(col[1]), int(col[2]), alpha))
        layer = self._layer(lw, lh, draw_bars)
        img.alpha_composite(layer, (int(x0 + (pw * f - lw) / 2), int(y0 + 58 * f - lh / 2)))

        # (3) 실시간 글자 (마지막 2줄만, 아래쪽 가운데 정렬)
        font = self._font(22, False, f)
        maxw = (pw - 56) * f
        txt = self.text.strip()
        if txt:
            lines = self._wrap(txt, font, maxw)
            if len(lines) > 2:
                lines = lines[-2:]
                lines[0] = "…" + lines[0]
            fill = COLORS["text"]
        else:
            hint = {"listening": "말씀하세요…", "recognizing": "알아듣는 중…"}.get(mode, "")
            lines, fill = [hint], COLORS["dim"]
        ty = y0 + 92 * f
        for ln in lines:
            d.text((x0 + pw * f / 2, ty), ln, font=font, fill=fill, anchor="mt")
            ty += 28 * f
        return img

    def _ask_accent(self, req):
        return {"danger": COLORS["error"], "caution": COLORS["wait"]}.get(req["level"], COLORS["info"])

    def _ask_build(self, req, cw, ch, f):
        """확인 카드의 안 변하는 부분(바탕·제목·본문)과 버튼 그림을 만들어 req에 저장."""
        accent = self._ask_accent(req)
        body_font, bold_font = self._font(15, False, f), self._font(15, True, f)
        maxw = (ASK_W - 60) * f
        rows, blank = [], True
        for raw in req["body"].split(chr(10)):
            line = raw.strip()
            if not line:
                if not blank:
                    rows.append(("", body_font, None, 8, 0))
                blank = True
                continue
            blank = False
            if line.startswith("- ["):
                font, color, lh = bold_font, COLORS["text"], 23
            elif line.startswith(("이유", "되돌리기", "내가 한 말", "인식 신뢰도", "입력할 창", "※", "(")):
                font, color, lh = body_font, (150, 158, 172, 255), 21
            else:
                font, color, lh = body_font, (205, 212, 224, 255), 22
            ind = 16 if raw.startswith("  ") else 0
            for w in self._wrap(line, font, maxw - ind * f):
                rows.append((w, font, color, lh, ind))
        while rows and rows[-1][0] == "":
            rows.pop()
        if len(rows) > 15:
            rows = rows[:15]
            rows[-1] = (rows[-1][0].rstrip() + " …",) + rows[-1][1:]
        body_h = sum(r[3] for r in rows)
        ph = int(24 + 40 + 12 + body_h + 18 + 4 + 8 + 16 + 16 + 46 + 22)
        base, rect = self._base(ASK_W, ph, cw, ch, f)
        img = base.copy()
        d = ImageDraw.Draw(img, "RGBA")
        x0, y0 = rect[0], rect[1]
        # 머리: 아이콘 + 제목 + (등급 표시)
        size = 40 * f

        def icon(dd, ss):
            k = f * ss
            c, r = size * ss / 2, 16 * k
            dd.ellipse((c - r, c - r, c + r, c + r), fill=(*accent, 255))
            dark = (30, 20, 8, 255)
            dd.line([(c, c - 7 * k), (c, c + 1.5 * k)], fill=dark, width=int(3 * k))
            dd.ellipse((c - 1.8 * k, c + 5 * k, c + 1.8 * k, c + 8.6 * k), fill=dark)
        img.alpha_composite(self._layer(size, size, icon), (int(x0 + 24 * f), int(y0 + 24 * f)))
        tf = self._font(20, True, f)
        d.text((x0 + 76 * f, y0 + 44 * f), req["title"], font=tf, fill=COLORS["text"], anchor="lm")
        if req.get("chip"):
            cf = self._font(13, True, f)
            tw = cf.getlength(req["chip"])
            cx1 = x0 + (ASK_W - 24) * f
            cx0 = cx1 - tw - 22 * f

            def chip(dd, ss, w=cx1 - cx0, h=26 * f):
                dd.rounded_rectangle((0, 0, w * ss, h * ss), h * ss / 2, fill=(*accent, 255))
            img.alpha_composite(self._layer(cx1 - cx0, 26 * f, chip), (int(cx0), int(y0 + 31 * f)))
            d.text(((cx0 + cx1) / 2, y0 + 44 * f), req["chip"], font=cf, fill=(30, 20, 8, 255), anchor="mm")
        # 본문
        ty = y0 + (24 + 40 + 12) * f
        for text, font, color, lh, ind in rows:
            if text:
                d.text((x0 + (28 + ind) * f, ty), text, font=font, fill=color, anchor="lt")
            ty += lh * f
        # 버튼 (왼쪽 '아니오'가 기본·강조, 오른쪽 '예'는 테두리만 → 실수로 누르기 어렵게)
        by0 = y0 + (ph - 22 - 46) * f
        bw, bh = (ASK_W - 56 - 12) / 2 * f, 46 * f
        nx0 = x0 + 28 * f
        yx0 = nx0 + bw + 12 * f
        bfont = self._font(16, True, f)
        sprites = {}
        for name, label, left in (("no", req["no"], nx0), ("yes", req["yes"], yx0)):
            for hov in (False, True):
                def draw(dd, ss, name=name, hov=hov):
                    w, h = bw * ss, bh * ss
                    r = h / 2
                    if name == "no":
                        dd.rounded_rectangle((0, 0, w, h), r, fill=(245, 247, 250, 255 if hov else 235))
                    else:
                        dd.rounded_rectangle((0, 0, w, h), r, fill=(*accent, 255 if hov else 28),
                                             outline=(*accent, 255), width=int(2 * f * ss))
                spr = self._layer(bw, bh, draw)
                ImageDraw.Draw(spr).text((bw / 2, bh / 2), label, font=bfont, anchor="mm",
                                         fill=(20, 22, 29, 255) if (name == "no" or hov) else (*accent, 255))
                sprites[(name, hov)] = spr
        req["_ask"] = {"img": img, "sprites": sprites, "accent": accent, "key": (cw, ch, round(f, 3)),
                       "rects": {"no": (nx0, by0, nx0 + bw, by0 + bh), "yes": (yx0, by0, yx0 + bw, by0 + bh)},
                       "bar": (x0 + 28 * f, y0 + (ph - 22 - 46 - 16 - 8 - 4 - 6) * f, (ASK_W - 56) * f),
                       "ph": ph, "card_bottom": rect[3], "f": f}

    def render_ask(self, req, cw, ch, f, now):
        """확인 카드 한 장면 (남은 시간 막대 + 눌림 상태 포함) → (RGBA 이미지, 버튼 영역들)."""
        if req.get("_ask") is None or req["_ask"]["key"] != (cw, ch, round(f, 3)):
            self._ask_build(req, cw, ch, f)
        a = req["_ask"]
        img = a["img"].copy()
        d = ImageDraw.Draw(img, "RGBA")
        left = max(0.0, req["timeout"] - (now - req["t0"]))
        frac = left / max(1.0, req["timeout"])
        bx, by, bwid = a["bar"]
        d.rounded_rectangle((bx, by, bx + bwid, by + 4 * f), 2 * f, fill=(255, 255, 255, 30))
        if frac > 0.01:
            d.rounded_rectangle((bx, by, bx + bwid * frac, by + 4 * f), 2 * f, fill=(*a["accent"], 255))
        d.text((bx, by + 12 * f), f"{int(left + 0.99)}초 안에 고르지 않으면 자동으로 '아니오' 처리돼요",
               font=self._font(13, False, f), fill=(150, 158, 172, 255), anchor="lm")
        for name, rc in a["rects"].items():
            img.alpha_composite(a["sprites"][(name, req.get("hover") == name)], (int(rc[0]), int(rc[1])))
        return img, a["rects"]

    def _poll_ask(self, req, rects, origin):
        """마우스 위치·왼쪽 버튼·Esc를 직접 읽어 버튼 선택을 판단 (창이 포커스를 안 가져가므로)."""
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        x, y = pt.x - origin[0], pt.y - origin[1]
        hover = None
        for name, (x0, y0, x1, y1) in rects.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                hover = name
        req["hover"] = hover
        vk = 0x02 if user32.GetSystemMetrics(23) else 0x01          # 마우스 버튼을 바꿔 쓰는 경우 대응
        down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
        if req["was_down"] is None:                                # 카드가 뜨기 전부터 눌려 있던 클릭은 무시
            req["was_down"] = down
            req["esc_was"] = bool(user32.GetAsyncKeyState(0x1B) & 0x8000)
            return
        if down and not req["was_down"]:
            req["press"] = hover
        if not down and req["was_down"]:
            if req["press"] and req["press"] == hover:
                req["result"] = req["press"]
            req["press"] = None
        req["was_down"] = down
        esc = bool(user32.GetAsyncKeyState(0x1B) & 0x8000)
        if esc and not req["esc_was"]:
            req["result"] = "no"
        req["esc_was"] = esc
        if req["result"] is None and time.time() - req["t0"] > req["timeout"]:
            req["result"] = "timeout"

    def _render_toast(self, t, cw, ch, f):
        """결과·안내 카드: 첫 줄은 굵게(핵심), 나머지는 작고 흐리게(자세한 내용). 길어도 잘리지 않게 최대 8줄."""
        head_font, body_font = self._font(18, True, f), self._font(15, False, f)
        paras = [p.strip() for p in self.toast_text.split(chr(10)) if p.strip()] or [""]
        maxw = (TOAST_W - 96) * f
        head = self._wrap(paras[0], head_font, maxw)[:3]
        body = []
        for p in paras[1:]:
            body += self._wrap(p, body_font, maxw)
        if len(body) > 6:
            body = body[:6]
            body[-1] = body[-1].rstrip() + " …"
        rows = [(ln, head_font, COLORS["text"], 26) for ln in head] +                [(ln, body_font, (190, 198, 212, 255), 22) for ln in body]
        widest = max(fnt.getlength(ln) for ln, fnt, _, _ in rows) / f
        pw = int(min(TOAST_W, max(260, widest + 96)))
        ph = int(max(64, 40 + sum(r[3] for r in rows) + (6 if body else 0)))
        base, rect = self._base(pw, ph, cw, ch, f)
        img = base.copy()
        d = ImageDraw.Draw(img, "RGBA")
        x0, y0 = rect[0], rect[1]
        col = COLORS.get(self.toast_kind, COLORS["info"])
        kind = self.toast_kind
        size = 36 * f

        def icon(dd, ss):
            k = f * ss
            c, r = size * ss / 2, 15 * k
            dd.ellipse((c - r, c - r, c + r, c + r), fill=(*col, 255))
            w = int(3 * k)
            if kind == "ok":          # 체크 표시
                dd.line([(c - 6.5 * k, c + 0.5 * k), (c - 1.5 * k, c + 5.5 * k), (c + 7 * k, c - 5 * k)],
                        fill=(15, 23, 20, 255), width=w, joint="curve")
            elif kind == "error":     # 느낌표
                dd.line([(c, c - 7 * k), (c, c + 1.5 * k)], fill=(40, 12, 12, 255), width=w)
                dd.ellipse((c - 1.8 * k, c + 5 * k, c + 1.8 * k, c + 8.6 * k), fill=(40, 12, 12, 255))
            else:                     # i 표시
                dd.ellipse((c - 1.8 * k, c - 8 * k, c + 1.8 * k, c - 4.4 * k), fill=(10, 20, 40, 255))
                dd.line([(c, c - 1.5 * k), (c, c + 7 * k)], fill=(10, 20, 40, 255), width=w)
        img.alpha_composite(self._layer(size, size, icon),
                            (int(x0 + 38 * f - size / 2), int(y0 + (ph * f - size) / 2) if len(rows) <= 2 else int(y0 + 18 * f)))
        total = sum(r[3] for r in rows) + (6 if body else 0)
        ty = y0 + (ph - total) / 2 * f
        for i, (ln, fnt, fill, lh) in enumerate(rows):
            if body and i == len(head):
                ty += 6 * f
            d.text((x0 + 66 * f, ty), ln, font=fnt, fill=fill, anchor="lt")
            ty += lh * f
        return img

    # ------------------------------------------------------------------
    # 화면 테두리 빛
    # ------------------------------------------------------------------
    def _prepare_glow(self, w, h, s):
        """가장자리 4개 띠(위·아래·왼쪽·오른쪽)의 '투명도'와 '둘레 위치'를 미리 계산 (한 번만)."""
        thick = int(GLOW_THICK * s)
        dx = np.minimum(np.arange(w), w - 1 - np.arange(w)).astype(np.float32)
        dy = np.minimum(np.arange(h), h - 1 - np.arange(h)).astype(np.float32)
        lut = np.array([_gradient(GLOW_PALETTE, i / 255.0) for i in range(256)], dtype=np.uint16)[:, ::-1]  # BGR
        strips = []
        for (y0, y1, x0, x1) in ((0, thick, 0, w), (h - thick, h, 0, w),
                                 (thick, h - thick, 0, thick), (thick, h - thick, w - thick, w)):
            d = np.minimum(dy[y0:y1, None], dx[None, x0:x1])
            alpha = np.where(d < thick, np.exp(-d / (thick * 0.30)) * GLOW_ALPHA * 256, 0).astype(np.uint16)
            ys, xs = np.mgrid[y0:y1, x0:x1]
            ang = np.arctan2(ys - h / 2.0, xs - w / 2.0)
            pos = ((ang / (2 * math.pi) + 0.5) * 255).astype(np.uint8)       # 둘레 위치 0~255
            strips.append((y0, y1, x0, x1, alpha, pos))
        return {"strips": strips, "lut": lut, "w": w, "h": h}

    def _draw_glow(self, win, g, t, vis):
        shift = np.uint8(int(t * 30) % 256)                        # 둘레를 따라 색이 천천히 흐름
        breath = 0.72 + 0.28 * math.sin(t * 2 * math.pi / 2.6)   # 숨 쉬듯 밝기 변화
        scale = int(256 * breath * vis)                            # 0~256
        lut = g["lut"]
        for y0, y1, x0, x1, alpha, pos in g["strips"]:
            a = (alpha * scale) >> 8                               # 픽셀별 투명도 (0~256 눈금)
            col = lut[pos + shift]                                 # uint8 덧셈은 256에서 저절로 0으로 돌아감
            dst = win.buf[y0:y1, x0:x1]
            dst[..., :3] = (col * a[..., None]) >> 8               # 색 x 투명도 (미리 곱한 형식)
            dst[..., 3] = np.minimum(a, 255)

    # ------------------------------------------------------------------
    # 그리기 스레드
    # ------------------------------------------------------------------
    def _pump(self):
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _run(self):
        pill = glow = None
        try:
            geom = None
            pill_vis = glow_vis = 0.0
            bars = [0.0] * BAR_COUNT
            lvl = 0.0
            last = time.time()
            last_top = 0.0
            askwin = None
            ask_vis = 0.0
            ask_req = None
            ask_geo = None
            g = None
            geo = {"s": 1.0, "cw": CW, "ch": CH}
            self.available = True
            self._ready.set()
            errors = 0
            shown_mode = "listening"
            while not self._stop:
              try:
                now = time.time()
                dt = min(0.2, now - last)
                last = now
                self._pump()
                mode = self.mode
                if mode == "toast" and now > self.toast_until:
                    self.mode = mode = "hidden"
                if mode in self.VISIBLE_MODES:
                    shown_mode = mode          # 사라지는 동안에도 마지막 모양을 유지
                cur_ask = self._ask if (self._ask and self._ask["result"] is None) else None
                want_pill = 1.0 if (mode in self.VISIBLE_MODES and not cur_ask) else 0.0
                want_glow = 0.0
                if self.glow_enabled:
                    # 카드가 떠 있는 동안은 항상 빛이 보임 (듣는 중엔 목소리 크기에 따라 밝기가 살짝 변함)
                    want_glow = {"listening": 0.55 + 0.45 * min(1.0, lvl * 1.3), "recognizing": 0.85,
                                 "thinking": 1.0, "working": 1.0, "waiting": 0.4}.get(mode, 0.0)

                # 새로 나타날 때 모니터/배율을 다시 읽음
                if (want_pill and pill_vis < 0.01) or (want_glow and glow_vis < 0.01):
                    mon, work, s = monitor_info()
                    cw = max(2, int(round(CW * s)) // 2 * 2)
                    chh = max(2, int(round(CH * s)) // 2 * 2)
                    if pill is None or (pill.w, pill.h) != (cw, chh):
                        if pill:
                            pill.destroy()
                        pill = LayeredWindow(cw, chh)
                    geom = (mon, work, s)
                    geo = {"s": s, "cw": cw, "ch": chh}
                    if want_glow and (g is None or (g["w"], g["h"]) != (mon[2] - mon[0], mon[3] - mon[1])):
                        if glow:
                            glow.destroy()
                        gw, gh = mon[2] - mon[0], mon[3] - mon[1]
                        glow = LayeredWindow(gw, gh)
                        g = self._prepare_glow(gw, gh, s)
                    elif want_glow and glow is None:
                        gw, gh = mon[2] - mon[0], mon[3] - mon[1]
                        glow = LayeredWindow(gw, gh)

                # 부드럽게 나타나고 사라짐
                pill_vis += (want_pill - pill_vis) * min(1.0, dt * 14)
                glow_vis += (want_glow - glow_vis) * min(1.0, dt * (9 if want_glow > glow_vis else 3.5))
                if abs(pill_vis - want_pill) < 0.01:
                    pill_vis = want_pill
                if abs(glow_vis - want_glow) < 0.01:
                    glow_vis = want_glow

                if pill_vis > 0 and geom:
                    # 파형: 마이크 소리 크기에 반응 (듣는 중) / 물결이 흐름 (해석·실행 중)
                    lvl += ((self.level - lvl) * 0.6) if self.level > lvl else ((self.level - lvl) * 0.2)
                    for i in range(BAR_COUNT):
                        p = i / (BAR_COUNT - 1)
                        env = 0.25 + 0.75 * math.sin(math.pi * p) ** 1.3
                        if mode == "listening":
                            wob = 0.5 + 0.5 * math.sin(now * 9 + i * 0.75) * math.sin(now * 5.3 + i * 1.31 + 1.0)
                            target = 0.04 + lvl * env * (0.45 + 0.55 * abs(wob))
                        elif mode in ("recognizing", "thinking", "working"):
                            speed = 6.5 if mode == "working" else 4.5
                            target = 0.06 + 0.30 * env * max(0.0, math.sin(now * speed - i * 0.42)) ** 2
                        else:
                            target = 0.04
                        bars[i] += (target - bars[i]) * (0.55 if target > bars[i] else 0.18)
                    mon, work, s = geom
                    img = self.render_pill(now, geo["cw"], geo["ch"], s, bars, mode=shown_mode)
                    pr = np.asarray(img.convert("RGBa"))
                    pill.buf[..., 0], pill.buf[..., 1], pill.buf[..., 2], pill.buf[..., 3] = \
                        pr[..., 2], pr[..., 1], pr[..., 0], pr[..., 3]
                    x = mon[0] + ((mon[2] - mon[0]) - geo["cw"]) // 2
                    y = work[3] - geo["ch"] - int(BOTTOM_GAP * s) + int((1 - _ease(pill_vis)) * 16 * s)
                    pill.present(x, y, 255 * _ease(pill_vis))
                elif pill and pill.visible:
                    pill.hide()

                if glow_vis > 0 and glow and g:
                    self._draw_glow(glow, g, now, _ease(glow_vis))
                    glow.present(geom[0][0], geom[0][1], 255)
                elif glow and glow.visible:
                    glow.hide()

                # ---- 확인 카드(예/아니오)
                if cur_ask is not None:
                    if ask_req is not cur_ask:                       # 새 질문: 화면 정보를 읽고 창 준비
                        ask_req = cur_ask
                        mon2, work2, s2 = monitor_info()
                        aw = max(2, int(round(CW * s2)) // 2 * 2)
                        ah = max(2, int(round(CH_ASK * s2)) // 2 * 2)
                        if askwin is None or (askwin.w, askwin.h) != (aw, ah):
                            if askwin:
                                askwin.destroy()
                            askwin = LayeredWindow(aw, ah, clickable=True)
                        ask_geo = (mon2, work2, s2, aw, ah)
                        ask_vis = 0.0
                if ask_req is not None and askwin is not None and ask_geo:
                    ask_vis += ((1.0 if cur_ask is not None else 0.0) - ask_vis) * min(1.0, dt * 14)
                    if cur_ask is None and ask_vis < 0.02:
                        ask_vis = 0.0
                    if ask_vis > 0:
                        mon2, work2, s2, aw, ah = ask_geo
                        img, rects = self.render_ask(ask_req, aw, ah, aw / CW, now)
                        pr = np.asarray(img.convert("RGBa"))
                        askwin.buf[..., 0], askwin.buf[..., 1], askwin.buf[..., 2], askwin.buf[..., 3] = \
                            pr[..., 2], pr[..., 1], pr[..., 0], pr[..., 3]
                        a = ask_req["_ask"]
                        x = mon2[0] + ((mon2[2] - mon2[0]) - aw) // 2
                        cy = (work2[1] + work2[3]) / 2                 # 카드가 화면(작업 영역) 가운데쯤에 오도록
                        y = int(cy + a["ph"] * (aw / CW) / 2 + 24 * (aw / CW) - ah) + int((1 - _ease(ask_vis)) * 14 * s2)
                        askwin.present(x, y, 255 * _ease(ask_vis))
                        ask_req["_origin"] = (x, y)
                        if cur_ask is not None and ask_vis > 0.5:
                            self._poll_ask(cur_ask, rects, (x, y))
                            if cur_ask["result"] is not None:
                                cur_ask["ev"].set()
                    elif askwin.visible:
                        askwin.hide()
                        ask_req = None

                if now - last_top > TOPMOST_EVERY:         # 다른 창에 묻히지 않게 주기적으로 맨 위로 (빛 → 카드 순서)
                    last_top = now
                    if glow:
                        glow.raise_top()
                    if pill:
                        pill.raise_top()
                    if askwin:
                        askwin.raise_top()               # 확인 카드는 가장 위

                busy = pill_vis > 0 or glow_vis > 0 or want_pill or want_glow or ask_vis > 0 or cur_ask is not None
                spent = time.time() - now
                period = 1.0 / (GLOW_FPS if glow_vis > 0 else FPS)
                time.sleep(max(0.005, period - spent) if busy else 0.06)
                errors = 0
              except Exception as e:      # 한 프레임 오류로 화면 효과 전체가 죽지 않게
                errors += 1
                self.log(f"OVERLAY_FRAME_ERROR | {type(e).__name__}: {e}")
                if errors > 20:
                    raise
                time.sleep(0.2)
        except Exception as e:
            self.available = False
            self.log(f"OVERLAY_ERROR | {type(e).__name__}: {e}")
            self._ready.set()
        finally:
            for w in (pill, glow, askwin):
                if w:
                    w.destroy()
