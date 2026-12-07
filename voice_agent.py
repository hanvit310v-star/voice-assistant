# -*- coding: utf-8 -*-
"""
음성 명령 PC 조작 프로그램 (Windows)

사용법: 단축키(기본 Ctrl+Space)를 '한 번' 누르면 듣기 시작, 말이 끝났다 싶으면 자동으로 실행됩니다.
        (다시 누르면 바로 완료, Esc는 취소, 트레이 아이콘을 눌러도 시작) -- 갤럭시의 제미나이 음성 버튼과 같은 방식
화면: 하단 중앙에 실시간 자막+파형 카드(overlay.py), AI가 일할 때는 화면 테두리에 은은한 빛
흐름: 녹음(말 끝 자동 감지, vad.py) -> 음성 인식(Google 무료, 신뢰도 포함) -> 빠른 규칙 또는 내 PC의 AI(Ollama)가 동작 계획(JSON) 작성
      -> 입력값 정리(sanitize) -> 실제 대상 확인(어떤 앱/창인지) -> 안전 등급 검사(safety.py)
      -> (필요시 확인 팝업, 위험은 2번) -> 실행(긴급 정지 가능) -> 되돌리기 기록 -> 로그

[직접 고칠 수 있는 곳]
  1) settings.json   : 단축키, 긴급 정지 키, 모델, 팝업 시간, 신뢰도 기준, 말 끝 판단 시간, 화면 효과·효과음 켜기/끄기 등
  2) safety.py       : 안전 규칙 전부 (금지 단어, 위험 앱, 허용 사이트, PowerShell 허용 명령, 단축키 등급)
  3) 아래 APP_ALIASES / SITE_ALIASES : 자주 쓰는 앱·사이트 별칭
  4) 아래 SYSTEM_PROMPT : AI에게 주는 지시문
"""
import os
import sys
import re
import json
import time
import ctypes
import shutil
import difflib
import logging
import threading
import subprocess
import urllib.parse
import urllib.request
import urllib.error
import webbrowser
from collections import deque
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from logging.handlers import RotatingFileHandler

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import intent  # noqa: E402  (말한 이름 -> 실제 창·앱·게임 연결: 별칭·발음 비교)
ALIASES_PATH = BASE_DIR / "aliases.json"   # 내가 직접 고칠 수 있는 별칭 파일 ("이터널 리턴": ["Eternal Return"])
sys.path.insert(0, str(BASE_DIR))
from safety import (LEVELS, LEVEL_KO, ACTION_BASE_LEVEL, MAX_ACTIONS, SAFE_EXE, INPUT_BLOCKED_EXES,  # noqa: E402
                    PROTECTED_PROCESSES, FORBIDDEN_SHELL, RE_FORBIDDEN_SPEECH, max_level, classify,
                    classify_plan, sanitize_action, speech_gate, is_undo_request, is_risky_app,
                    resolve_folder, RE_OUTWARD_SPEECH)

RE_DESTRUCTIVE = RE_FORBIDDEN_SPEECH   # 예전 이름 호환
SETTINGS_PATH = BASE_DIR / "settings.json"
LOG_PATH = BASE_DIR / "voice_agent.log"
SHOT_DIR = BASE_DIR / "screenshots"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # PowerShell 검은 창 숨기기

# ----------------------------------------------------------------------
# 로그 (무엇을 말했고, 무엇을 실행했는지 기록)  ※ 비밀 값은 절대 기록하지 않음
# ----------------------------------------------------------------------
log = logging.getLogger("voice_agent")
log.setLevel(logging.INFO)
_handler = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
_handler.setFormatter(logging.Formatter("%(asctime)s | %(message)s", "%Y-%m-%d %H:%M:%S"))
log.addHandler(_handler)

# ----------------------------------------------------------------------
# 설정
# ----------------------------------------------------------------------
DEFAULT_SETTINGS = {
    "hotkey": "ctrl+space",            # 한 번 누르면 듣기 시작 (다시 누르면 바로 완료)
    "panic_hotkey": "ctrl+alt+x",      # 긴급 정지: 실행 중인 작업을 멈추고 일시정지
    "ollama_url": "http://127.0.0.1:11434",  # 내 PC에서 돌아가는 Ollama 주소
    "model": "qwen3.5:4b",             # 한국어 이해가 더 필요하면 qwen3.5:9b (느려질 수 있음)
    "gpu_idle_seconds": 120,           # AI를 쓴 뒤 모델을 GPU에 남겨 둘 초 (0이면 쓰자마자 바로 해제)
    "preload_on_press": True,          # 단축키를 누르는 순간 모델을 미리 올림 (끄면 GPU를 덜 쓰지만 AI 명령이 약 4초 느려짐)
    "llm_timeout": 30,                 # AI 응답을 기다리는 최대 초 (모델이 이미 올라가 있을 때)
    "language": "ko-KR",               # 음성 인식 언어
    "search_url": "https://www.google.com/search?q=",  # 네이버: https://search.naver.com/search.naver?query=
    "min_record_seconds": 0.4,         # 이보다 짧은 소리는 무시
    "max_record_seconds": 30,          # 최대 녹음 시간 (5~120)
    "end_silence_seconds": 1.0,        # 말이 끝난 뒤 이만큼 조용하면 '말 끝'으로 보고 실행 (0.5~3)
    "no_speech_timeout_seconds": 7,    # 누른 뒤 이 시간 동안 아무 말이 없으면 취소 (3~20)
    "vad_min_level": 30,               # 이보다 작은 소리는 말로 보지 않음 (10~3000. 멀리서 말하면 낮추고, 잡음 때문에 안 끝나면 높임)
    "auto_gain": True,                 # 작게 들어온 소리를 인식 서버로 보내기 전에 자동으로 키움 (멀리서 말해도 인식)
    "live_caption": True,              # 말하는 동안 실시간 자막 표시 (끄면 음성을 Google에 보내는 횟수가 줄어듦)
    "show_overlay": True,              # 하단 자막 카드 + 결과 카드 + 테두리 빛 표시
    "show_glow": True,                 # AI 해석·실행 중 화면 테두리 빛
    "sound_effects": True,             # 시작/완료/오류 효과음
    "autostart_prompted": False,       # 첫 실행 때 '자동 실행할까요?'를 이미 물어봤는지
    "confirm_timeout_seconds": 60,     # 확인 팝업을 이 시간 안에 안 누르면 자동 '아니오'
    "min_approve_seconds": 0.8,        # 팝업이 뜨고 이 시간 안에 '예'가 눌리면 실수로 보고 취소
    "stt_min_confidence": 0.6,         # 음성 인식 신뢰도가 이보다 낮으면 '안전' 동작도 확인 팝업
    "max_commands_per_minute": 10,     # 1분에 이보다 많이 실행되면 오작동으로 보고 자동 일시정지
    "confirm_all": False,              # true면 모든 동작을 실행 전에 확인
    "dry_run": False,                  # true면 실제로 실행하지 않고 로그만 남김 (시험용)
}


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    if SETTINGS_PATH.exists():
        try:
            settings.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
        except Exception as e:  # 설정 파일이 깨졌으면 기본값 사용
            log.info(f"SETTINGS_ERROR | {e}")
    else:
        SETTINGS_PATH.write_text(
            json.dumps(DEFAULT_SETTINGS, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        settings["gpu_idle_seconds"] = max(0, int(settings["gpu_idle_seconds"]))
    except (TypeError, ValueError):
        settings["gpu_idle_seconds"] = DEFAULT_SETTINGS["gpu_idle_seconds"]
    # 안전 관련 숫자는 범위를 강제 (설정 실수로 안전장치가 꺼지지 않게)
    for key, lo, hi in (("confirm_timeout_seconds", 10, 300), ("min_approve_seconds", 0.5, 5),
                        ("stt_min_confidence", 0.0, 1.0), ("max_commands_per_minute", 1, 30),
                        ("end_silence_seconds", 0.5, 3.0), ("no_speech_timeout_seconds", 3, 20),
                        ("vad_min_level", 10, 3000), ("max_record_seconds", 5, 120),
                        ("min_record_seconds", 0.2, 3.0)):
        try:
            settings[key] = min(max(float(settings[key]), lo), hi)
        except (TypeError, ValueError):
            settings[key] = DEFAULT_SETTINGS[key]
    for key in ("live_caption", "show_overlay", "show_glow", "sound_effects", "autostart_prompted", "auto_gain"):
        settings[key] = bool(settings.get(key, DEFAULT_SETTINGS[key]))
    settings["confirm_all"] = bool(settings.get("confirm_all"))
    settings["dry_run"] = bool(settings.get("dry_run"))
    return settings


SETTINGS = load_settings()


def save_setting(key, value):
    """트레이 메뉴에서 바꾼 옵션 1개만 settings.json에 저장 (나머지 값은 그대로 둠)."""
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8")) if SETTINGS_PATH.exists() else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data[key] = value
    SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    SETTINGS[key] = value

# ----------------------------------------------------------------------
# 외부 라이브러리 (설치 안 됐을 때 쉬운 안내)
# ----------------------------------------------------------------------
try:
    import keyboard
    import sounddevice as sd
    import speech_recognition as sr
    import pystray
    import numpy as np
    from PIL import Image, ImageDraw, ImageGrab
    import winsound
    import autostart
    import overlay as overlay_mod
    from vad import EndpointDetector, LevelMeter, normalize_pcm
except ImportError as e:
    msg = f"필요한 부품이 설치되지 않았습니다: {e.name}\n\n'pip install -r requirements.txt' 를 먼저 실행해 주세요."
    log.info(f"IMPORT_ERROR | {e}")
    ctypes.windll.user32.MessageBoxW(0, msg, "음성 명령 프로그램", 0x10)
    sys.exit(1)

# ----------------------------------------------------------------------
# 창(윈도우) 정보 읽기: 어떤 창이 앞에 있는지, 어떤 창을 닫을지 '실제 대상'을 확인하는 데 사용
# ----------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.GetForegroundWindow.restype = wintypes.HWND
for _fn in ("IsWindowVisible", "GetWindowTextLengthW", "IsWindow", "SetForegroundWindow"):
    getattr(user32, _fn).argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
WM_CLOSE = 0x0010


def _exe_path(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)   # 조회 권한만
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        kernel32.CloseHandle(h)


def win_info(hwnd):
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    n = user32.GetWindowTextLengthW(hwnd)
    title = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, title, n + 1)
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    path = _exe_path(pid.value)
    return {"hwnd": hwnd, "pid": pid.value, "title": title.value, "cls": cls.value,
            "path": path, "exe": Path(path).stem.lower() if path else ""}


def _cloaked(hwnd):
    val = ctypes.c_int(0)
    dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(val), ctypes.sizeof(val))
    return val.value != 0


def list_windows():
    """작업표시줄에 보이는 일반 창 목록 (이 프로그램 자신은 제외)."""
    found = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0 \
                and not user32.GetWindow(hwnd, 4) and not _cloaked(hwnd):   # 4 = 소유자 창 있음(팝업)
            found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    wins = [win_info(h) for h in found]
    return [w for w in wins if w and w["pid"] != os.getpid()]


def foreground_info():
    return win_info(user32.GetForegroundWindow())


def _norm(s):
    return re.sub(r"[\s\-_.()·,:]+", "", str(s)).lower()


def window_matches(w, names):
    """창이 names(앱 이름들) 중 하나에 해당하는지. exe 이름 또는 창 제목의 앞/끝으로 비교."""
    keys = [_norm(n) for n in names if len(_norm(n)) >= 2]
    exe, title = _norm(w["exe"]), _norm(w["title"])
    return any(k == exe or (len(k) >= 4 and k in exe) or title.endswith(k) or title.startswith(k)
               for k in keys)


def input_blocked(fg):
    """글자/단축키를 보내면 안 되는 창이면 이유를 돌려줌."""
    if not fg:
        return "앞에 있는 창을 확인하지 못했습니다"
    title = fg["title"].strip().lower()
    if fg["exe"] in INPUT_BLOCKED_EXES:
        return f"명령창·관리 도구 창({fg['exe']})에는 자동 입력하지 않습니다"
    if title.startswith(("관리자:", "administrator:")):
        return "관리자 권한 창에는 자동 입력하지 않습니다"
    if fg["cls"] == "#32770" and title in ("실행", "run"):
        return "Windows '실행' 창에는 자동 입력하지 않습니다"
    if fg["cls"] in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return "바탕화면·작업표시줄에는 자동 입력하지 않습니다"
    if fg["pid"] == os.getpid():
        return "이 프로그램 자신의 창입니다"
    return None


# ----------------------------------------------------------------------
# 설명 문구 (팝업/로그용)
# ----------------------------------------------------------------------
def describe(action):
    """확인 팝업/로그에 보여줄 사람이 읽기 쉬운 설명."""
    t = action.get("type")
    if t == "open_app":
        info = action.get("_app") or {}
        found = f" → '{info.get('name')}'" if info.get("name") else " (설치된 앱 없음 → 웹 검색)"
        via = f" [{info['via']}]" if info.get("via") else ""
        return f"앱 실행: {action.get('name')}{found}{via}"
    if t == "open_url":
        return f"웹사이트 열기: {action.get('url')}"
    if t == "web_search":
        return f"웹 검색: {action.get('query')}"
    if t == "media_key":
        return f"미디어 키: {action.get('key')} x{action.get('count', 1)}"
    if t == "open_folder":
        return f"폴더 열기: {action.get('path')}"
    if t == "screenshot":
        return "화면 캡처 저장"
    if t == "close_app":
        wins = (action.get("_close") or {}).get("windows")
        if wins is None:
            return f"앱 닫기: {action.get('name')}"
        if not wins:
            return f"앱 닫기: {action.get('name')} (열린 창 없음)"
        via = (action.get("_close") or {}).get("via")
        return (f"앱 닫기: {action.get('name')} → " + ", ".join(f"'{w['title'][:40]}'({w['exe']})" for w in wins)
                + (f" [{via}]" if via else ""))
    if t == "type_text":
        return f"현재 창에 글자 입력: {str(action.get('text'))[:80]}"
    if t == "press_hotkey":
        return f"단축키 누르기: {action.get('keys')}"
    if t == "lock_screen":
        return "화면 잠금"
    if t == "shell":
        return f"PowerShell 조회 명령 실행: {action.get('command')}"
    return str(action)


UNDO_HINT = {   # 팝업에 '실행 후 되돌릴 수 있는지' 미리 알려 줌
    "open_app": "되돌리기 가능(새로 열린 창 닫기)", "open_url": "직접 탭 닫기(Ctrl+W)",
    "web_search": "직접 탭 닫기(Ctrl+W)", "media_key": "되돌리기 가능",
    "open_folder": "직접 창 닫기", "screenshot": "되돌리기 가능(휴지통으로)",
    "close_app": "일부 가능(프로그램 다시 열기, 저장 안 한 내용은 복구 불가)",
    "type_text": "되돌리기 가능(같은 창이면 입력한 글자 지우기)",
    "press_hotkey": "붙여넣기·잘라내기만 되돌리기 가능", "lock_screen": "다시 로그인",
    "shell": "조회 명령이라 바뀌는 것 없음",
}

# ----------------------------------------------------------------------
# 실행 전 준비: '실제로 무엇이 실행/닫히는지' 미리 찾아서 팝업에 보여 주고, 그대로 실행
# ----------------------------------------------------------------------
_apps_cache = {"time": 0, "apps": [], "refreshing": False}
_apps_lock = threading.Lock()
APPS_MAX_AGE = 1800   # 앱 목록을 새로 읽는 주기(초). 읽기 1회 약 2.3초(측정)라 기다리지 않게 뒤에서 읽음


def _load_start_apps():
    ps = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=40, creationflags=NO_WINDOW)
    data = json.loads(r.stdout.decode("utf-8-sig", "replace") or "[]")
    if isinstance(data, dict):
        data = [data]
    _apps_cache.update(time=time.time(), apps=data)
    return data


def _refresh_apps_background():
    try:
        with _apps_lock:
            _load_start_apps()
    except Exception as e:
        log.info(f"APPS | 목록 새로 읽기 실패 | {type(e).__name__}: {e}")
    finally:
        _apps_cache["refreshing"] = False


def get_start_apps(force=False):
    """시작 메뉴에 등록된 설치 앱 목록 (이름, AppID).
    목록이 없거나 force면 그 자리에서 읽고, 오래됐으면 지금 목록을 쓰면서 뒤에서 새로 읽는다."""
    if force or not _apps_cache["apps"]:
        with _apps_lock:
            if force or not _apps_cache["apps"]:
                return _load_start_apps()
    if time.time() - _apps_cache["time"] > APPS_MAX_AGE and not _apps_cache["refreshing"]:
        _apps_cache["refreshing"] = True
        threading.Thread(target=_refresh_apps_background, daemon=True).start()
    return _apps_cache["apps"]


_alias_cache = {"mtime": None, "table": {}}


def get_aliases():
    """별칭표(기본 + aliases.json). 파일을 고치면 다음 명령부터 바로 반영(수정 시각이 바뀔 때만 다시 읽음)."""
    try:
        mt = ALIASES_PATH.stat().st_mtime if ALIASES_PATH.exists() else 0
    except OSError:
        mt = 0
    if _alias_cache["mtime"] != mt or not _alias_cache["table"]:
        table = intent.load_aliases(ALIASES_PATH)
        for k, v in APP_ALIASES.items():       # 코드 안의 줄임말 목록도 같은 표로 합침
            cur = table.setdefault(intent.normalize(k), [])
            cur.extend(x for x in v if x not in cur)
        _alias_cache.update(mtime=mt, table=table)
    return _alias_cache["table"]


def alias_names(name):
    """말한 이름에 연결된 실제 이름들 (예: '이터널 리턴' -> ['Eternal Return'])."""
    return get_aliases().get(intent.normalize(name), [])


# --- Steam 게임: 시작 메뉴에 없는 게임(예: 이터널 리턴)도 찾아서 실행 -----------------------------
_steam_cache = {"time": 0, "games": []}
STEAM_SKIP = re.compile(r"redistributable|proton|steamworks|steam linux runtime|dedicated server|sdk", re.I)


def get_steam_games():
    """설치된 Steam 게임 [{id, name}]. 라이브러리 폴더의 appmanifest 파일만 읽음(10분 캐시). 없으면 빈 목록."""
    if _steam_cache["games"] and time.time() - _steam_cache["time"] < 600:
        return _steam_cache["games"]
    games = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            root = Path(winreg.QueryValueEx(k, "SteamPath")[0])
        libs = [root / "steamapps"]
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="replace")):
                libs.append(Path(m.group(1).replace("\\\\", "\\")) / "steamapps")
        seen = set()
        for lib in libs:
            if not lib.is_dir():
                continue
            for f in lib.glob("appmanifest_*.acf"):
                txt = f.read_text(encoding="utf-8", errors="replace")
                mid = re.search(r'"appid"\s+"(\d+)"', txt)
                mname = re.search(r'"name"\s+"([^"]+)"', txt)
                if mid and mname and mid.group(1) not in seen and not STEAM_SKIP.search(mname.group(1)):
                    seen.add(mid.group(1))
                    games.append({"id": mid.group(1), "name": mname.group(1)})
    except Exception as e:
        log.info(f"STEAM | 게임 목록 읽기 실패(없을 수 있음) | {type(e).__name__}: {e}")
    _steam_cache.update(time=time.time(), games=games)
    return games


def clean_target_name(name):
    """'이터널 리턴 게임' → '이터널 리턴' (뒤에 붙은 '게임·앱·프로그램·어플·창' 제거)."""
    n = re.sub(r"\s*(게임|앱|프로그램|어플|창|브라우저)$", "", str(name).strip()).strip()
    return n or str(name).strip()


VIA_TEXT = {"alias": "내가 알려 준 이름·기본 별칭", "sound": "발음이 비슷해서 추측", "text": "이름이 비슷해서 추측"}


def resolve_app(a, _retry=True):
    """말한 앱 이름으로 실제 실행할 앱을 찾음. 못 찾으면 None.
    순서: 별칭 → 글자 일치 → 발음 비교(한글로 말한 영어 이름). 시작 메뉴 앱 + Steam 게임이 대상.
    발음·비슷한 이름으로 찾은 것은 점수를 0.8 아래로 눌러, safety.py가 '확인 팝업'을 띄우게 한다."""
    names = [n for n in [clean_target_name(a.get("name", ""))] + list(a.get("candidates") or []) if n]
    cands = []
    for app in get_start_apps():
        title = app.get("Name", "")
        if not re.search(r"uninstall|setup|install|제거|삭제|설치", title, re.IGNORECASE):
            cands.append((title, {"kind": "appid", "name": title, "appid": app["AppID"]}))
    for g in get_steam_games():
        cands.append((g["name"], {"kind": "steam", "name": g["name"], "appid": g["id"]}))
    info_by_title = {}
    for t, info in cands:
        info_by_title.setdefault(t, info)
    best, best_score, best_why = None, 0.0, ""
    aliases = get_aliases()
    for n in names:
        for score, title, why in intent.rank(n, list(info_by_title), aliases)[:3]:
            if why == "sound":
                score = min(score, 0.79)
            elif why == "text" and score < 0.9:
                score = min(score, 0.85)
            if score > best_score:
                best, best_score, best_why = info_by_title[title], score, why
    if best and best_score >= 0.6:
        res = dict(best, score=round(best_score, 2))
        if best_score < 0.97 or best_why != "text":
            res["via"] = VIA_TEXT.get(best_why, "")
        return res
    for n in names:                      # 시작 메뉴에 없으면 메모장·계산기 같은 기본 프로그램만 허용
        path = shutil.which(n)
        if path and Path(path).stem.lower() in SAFE_EXE:
            return {"kind": "exe", "name": Path(path).stem, "path": path, "score": 1.0}
    if _retry and time.time() - _apps_cache["time"] > 60:   # 못 찾았으면 새로 설치된 앱일 수 있어 한 번 다시 읽음
        get_start_apps(force=True)
        return resolve_app(a, _retry=False)
    return None


APP_ALIASES = {   # 말한 이름 -> 시작 메뉴에서 찾을 때 함께 시도할 다른 이름
    "카톡": ["카카오톡", "KakaoTalk"], "카카오톡": ["KakaoTalk"],
    "크롬": ["Chrome", "Google Chrome"], "엣지": ["Edge", "Microsoft Edge", "msedge"],
    "메모장": ["Notepad", "notepad"], "계산기": ["Calculator", "calc"],
    "그림판": ["Paint", "mspaint"], "워드": ["Word", "winword"], "엑셀": ["Excel"],
    "파워포인트": ["PowerPoint", "powerpnt"], "디스코드": ["Discord"], "슬랙": ["Slack"],
    "줌": ["Zoom"], "스포티파이": ["Spotify"], "설정": ["Settings"],
}


DEMONSTRATIVE = {"이", "이거", "이것", "이창", "이앱", "이프로그램", "이게임", "지금", "지금창", "현재창", "현재", "여기"}


def find_close_targets(name, wins=None):
    """닫을 창 찾기(확실한 일치만). exe 이름이 맞는 창을 우선, 없으면 창 제목으로. 별칭도 함께 씀."""
    name = clean_target_name(name)
    names = [name] + APP_ALIASES.get(name, []) + alias_names(name)
    wins = list_windows() if wins is None else wins
    keys = [_norm(n) for n in names if len(_norm(n)) >= 2]
    by_exe = [w for w in wins if any(k == _norm(w["exe"]) or (len(k) >= 4 and k in _norm(w["exe"]))
                                     for k in keys)]
    return by_exe or [w for w in wins if window_matches(w, names)]


def resolve_close(name, wins=None):
    """(닫을 창 목록, 찾은 방법). 확실한 일치가 없으면 '발음·이름이 비슷한' 창을 추측한다.
    추측한 경우 방법에 설명이 들어가고, 닫기는 원래 '주의'라 확인 팝업에 그 창 제목이 그대로 보인다."""
    name = clean_target_name(name)
    wins = list_windows() if wins is None else wins
    if RE_GENERIC_CLOSE.search(name + " 닫아") or NOT_APP.search(name):
        return [], None                 # '모든'·'그거' 같은 말로는 창을 고르지 않음
    exact = find_close_targets(name, wins)
    if exact:
        return exact, None
    aliases = get_aliases()
    best, best_score, best_why = None, 0.0, ""
    for w in wins:
        if w["exe"] in PROTECTED_PROCESSES:
            continue
        for label in (w["title"], w["exe"]):
            score, _, why = intent.rank(name, [label], aliases)[0]
            if why == "sound":
                score = min(score, 0.79)
            elif why == "text":
                score = min(score, 0.85)
            if score > best_score:
                best, best_score, best_why = w, score, why
    if best and best_score >= 0.6:
        group = [w for w in wins if w["exe"] == best["exe"] and w["exe"] not in PROTECTED_PROCESSES]
        return group, VIA_TEXT.get(best_why, "비슷한 이름으로 추측")
    return [], None


def learn_alias(a, approved):
    """추측으로 찾았고 사용자가 팝업에서 '예'를 눌러 승인한 경우에만, 말한 이름을 aliases.json에 저장
    (다음부터는 추측 없이 즉시 처리). 승인 없이 저장하지 않고, 값은 코드가 확인한 실제 이름만 쓴다."""
    try:
        if not approved:
            return
        spoken = clean_target_name(a.get("name", ""))
        if a["type"] == "open_app" and (a.get("_app") or {}).get("via") in (VIA_TEXT["sound"], VIA_TEXT["text"]):
            real = a["_app"]["name"]
        elif a["type"] == "close_app" and (a.get("_close") or {}).get("via") in (VIA_TEXT["sound"], VIA_TEXT["text"]):
            real = (a["_close"]["windows"] or [{}])[0].get("exe", "")
        else:
            return
        if real in ("applicationframehost", "explorer"):
            return                      # 여러 앱이 같이 쓰는 이름은 별칭으로 저장하지 않음
        if real and intent.save_alias(ALIASES_PATH, spoken, real):
            log.info(f"ALIAS | 저장 | '{spoken}' -> '{real}'")
    except Exception as e:
        log.info(f"ALIAS_ERROR | {type(e).__name__}: {e}")


def _open_windows_text(wins=None, limit=8):
    """지금 열려 있는 프로그램 이름들(중복 제거) — '못 찾았을 때' 안내용."""
    wins = list_windows() if wins is None else wins
    seen, out = set(), []
    for w in wins:
        if w["exe"] in PROTECTED_PROCESSES or w["exe"] in seen:
            continue
        seen.add(w["exe"])
        out.append(w["title"][:22] or w["exe"])
    return ", ".join(out[:limit])


def prepare(a):
    """AI가 준 값이 아니라 '코드가 확인한 실제 대상'을 동작에 붙임 (_로 시작하는 내부 필드)."""
    try:
        if a["type"] == "open_app":
            a["_app"] = resolve_app(a)
        elif a["type"] == "close_app":
            wins, via = None, None
            tgt = a.get("_target")
            if _norm(a.get("name", "")) in DEMONSTRATIVE and tgt:
                # "이 창 닫아줘": 말하기 시작할 때 보고 있던 창 하나만 대상 (그 창의 프로그램 이름으로 바꿔 검사)
                wins, via = [tgt], "말할 때 보고 있던 창"
                a["name"] = (tgt.get("exe") or tgt.get("title") or "")[:60]
            else:
                wins, via = resolve_close(a.get("name", ""))
            a["_close"] = {"windows": [{k: w[k] for k in ("hwnd", "pid", "exe", "title", "path")} for w in wins]}
            if via:
                a["_close"]["via"] = via
    except Exception as e:
        log.info(f"PREPARE_ERROR | {describe(a)} | {type(e).__name__}: {e}")


# ----------------------------------------------------------------------
# 상태 (긴급 정지·일시정지·되돌리기 기록)
# ----------------------------------------------------------------------
tray = None
state = {"busy": False, "paused": False, "abort": False,
         "listening": False, "stop_req": False, "cancel_req": False, "listen_started": 0.0}
OV = None                         # 화면 효과(overlay.Overlay). 못 켜면 None → 트레이 알림으로 대체
history = deque(maxlen=20)        # 최근 실행 기록 (되돌리기용)
history_lock = threading.Lock()
exec_times = deque()              # 과속(오작동) 감지용 실행 시각


# ----------------------------------------------------------------------
# 동작 실행부 (각 함수는 결과 문장을 돌려주고, 되돌릴 정보가 있으면 a["_undo"]에 남김)
# ----------------------------------------------------------------------
def do_open_app(a):
    info = a.get("_app")
    if not info:   # 설치된 앱이 아니면 '못 찾음'으로 끝내지 않고 웹 검색으로 대신 열어 줌 (예: "쿠팡 열어줘")
        do_web_search({"query": a.get("name", "")})
        return f"설치된 앱에서 '{a.get('name')}'을(를) 찾지 못해 웹에서 검색했습니다"
    if info["kind"] == "steam" and str(info["appid"]).isdigit():
        os.startfile(f"steam://rungameid/{info['appid']}")      # Steam이 게임을 실행
    elif info["kind"] == "appid":
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{info['appid']}"])
    else:
        subprocess.Popen([info["path"]])
    return f"'{info['name']}' 실행"


def do_open_url(a):
    webbrowser.open(a["url"])
    return f"열기: {a['url']}"


def do_web_search(a):
    url = SETTINGS["search_url"] + urllib.parse.quote(str(a.get("query", "")))
    webbrowser.open(url)
    return f"검색: {a.get('query')}"


MEDIA_KEYS = {"volume_up": "volume up", "volume_down": "volume down", "mute": "volume mute",
              "play_pause": "play/pause media", "next": "next track", "prev": "previous track"}
MEDIA_INVERSE = {"volume_up": "volume_down", "volume_down": "volume_up", "mute": "mute",
                 "play_pause": "play_pause", "next": "prev", "prev": "next"}


def do_media_key(a):
    key = MEDIA_KEYS.get(a.get("key"))
    if not key:
        return f"알 수 없는 미디어 키: {a.get('key')}"
    count = max(1, min(int(a.get("count", 1) or 1), 25))
    sent = 0
    for _ in range(count):
        if state["abort"]:
            break
        keyboard.send(key)
        sent += 1
        time.sleep(0.03)
    a["_undo"] = {"kind": "media", "key": MEDIA_INVERSE[a["key"]], "count": sent}
    return f"{a.get('key')} x{sent}"


def do_open_folder(a):
    p = resolve_folder(a.get("path", ""))
    if p.is_dir():
        os.startfile(str(p))
        return f"폴더 열기: {p}"
    return f"폴더를 찾지 못했습니다: {a.get('path')}"


def do_screenshot(a):
    SHOT_DIR.mkdir(exist_ok=True)
    path = SHOT_DIR / f"screenshot_{datetime.now():%Y%m%d_%H%M%S}.png"  # 시간이 이름에 들어가 덮어쓰기 없음
    if path.exists():
        path = SHOT_DIR / f"screenshot_{datetime.now():%Y%m%d_%H%M%S_%f}.png"
    ImageGrab.grab(all_screens=True).save(path)
    a["_undo"] = {"kind": "recycle", "path": str(path)}
    return f"저장됨: {path}"


def do_close_app(a):
    wins = (a.get("_close") or {}).get("windows") or []
    if not wins:
        return f"열려 있는 '{a.get('name')}' 창을 찾지 못했습니다"
    closed = []
    for w in wins:   # 팝업에서 보여 준 그 창만 닫음. 그 사이 창이 바뀌었으면(번호 재사용) 건너뜀
        now = win_info(w["hwnd"]) if user32.IsWindow(w["hwnd"]) else None
        if now and now["pid"] == w["pid"] and now["exe"] not in PROTECTED_PROCESSES:
            user32.PostMessageW(w["hwnd"], WM_CLOSE, 0, 0)    # '정상 닫기' 요청 (저장 여부는 앱이 물어봄)
            closed.append(w)
    paths = sorted({w["path"] for w in closed if w["path"] and w["exe"] != "applicationframehost"})
    if paths:
        a["_undo"] = {"kind": "reopen", "paths": paths}
    return f"닫기 요청 보냄: {', '.join(w['exe'] for w in closed)}" if closed else "닫을 창이 이미 없습니다"


def do_type_text(a):
    text = str(a.get("text", ""))
    typed = 0
    for ch in text:
        if state["abort"]:
            break
        if ch == "\r":
            continue
        keyboard.write(ch, delay=0)
        typed += 1
        time.sleep(0.01)
    fg = a.get("_fg") or {}
    a["_undo"] = {"kind": "backspace", "hwnd": fg.get("hwnd"), "title": fg.get("title", ""), "count": typed}
    return f"입력함({typed}자)" + (" — 긴급 정지로 중단" if typed < len(text.replace("\r", "")) else "")


HOTKEY_INVERSE = {"ctrl+v": "ctrl+z", "ctrl+x": "ctrl+z", "ctrl+z": "ctrl+y"}


def do_press_hotkey(a):
    steps = [s.strip() for s in str(a.get("keys", "")).split(",") if s.strip()]
    for s in steps:
        if state["abort"]:
            return "긴급 정지로 중단"
        keyboard.send(s)
        time.sleep(0.1)
    if len(steps) == 1 and steps[0] in HOTKEY_INVERSE:
        fg = a.get("_fg") or {}
        a["_undo"] = {"kind": "keys", "keys": HOTKEY_INVERSE[steps[0]], "hwnd": fg.get("hwnd"),
                      "title": fg.get("title", "")}
    return f"단축키: {a.get('keys')}"


def do_lock_screen(a):
    ctypes.windll.user32.LockWorkStation()
    return "화면 잠금"


def do_shell(a):
    cmd = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + str(a.get("command", ""))
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                       capture_output=True, timeout=30, creationflags=NO_WINDOW)
    out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
    return f"종료코드 {r.returncode}: {out[:300]}"


HANDLERS = {
    "open_app": do_open_app, "open_url": do_open_url, "web_search": do_web_search,
    "media_key": do_media_key, "open_folder": do_open_folder, "screenshot": do_screenshot,
    "close_app": do_close_app, "type_text": do_type_text, "press_hotkey": do_press_hotkey,
    "lock_screen": do_lock_screen, "shell": do_shell,
}


def focus_window(hwnd):
    """hwnd 창을 앞으로 가져오고, 성공하면 그 창 정보를 돌려줌."""
    fg = foreground_info()
    if fg and fg["hwnd"] == hwnd:
        return fg
    if hwnd and user32.IsWindow(hwnd):
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.25)
    fg = foreground_info()
    return fg if fg and fg["hwnd"] == hwnd else None


def guard_input_target(target, last_open):
    """글자/단축키를 보내기 직전 검사: '승인한 그 창'인지, 위험한 창(명령창 등)이 아닌지. (OK여부, 이유, 창)"""
    if last_open:      # 바로 앞에서 앱을 열었으면, 그 앱 창이 앞에 올 때까지 최대 5초 기다림
        end = time.time() + 5
        while time.time() < end:
            fg = foreground_info()
            if fg and fg["hwnd"] != last_open["before_fg"] and window_matches(fg, last_open["names"]):
                break
            time.sleep(0.1)
        time.sleep(0.4)
        fg = foreground_info()
        if not fg or not window_matches(fg, last_open["names"]):
            return False, "방금 연 앱 창이 앞에 오지 않았습니다", fg
    elif target:
        fg = focus_window(target["hwnd"])
        if not fg:
            return False, "승인할 때와 다른 창이 앞에 있습니다", foreground_info()
    else:
        fg = foreground_info()
    why = input_blocked(fg)
    return (False, why, fg) if why else (True, "", fg)


# ----------------------------------------------------------------------
# 되돌리기 (방지책): '방금 거 되돌려줘' 또는 트레이 메뉴 '마지막 작업 되돌리기'
# ----------------------------------------------------------------------
def _new_windows(u):
    return [w for w in list_windows() if w["hwnd"] not in u["before"] and window_matches(w, u["names"])
            and w["exe"] not in PROTECTED_PROCESSES]


def describe_undo(u):
    k = u["kind"]
    if k == "close_new":
        wins = _new_windows(u)
        return ("새로 열린 창 닫기: " + ", ".join(f"'{w['title'][:40]}'" for w in wins)) if wins \
            else "닫을 새 창을 찾지 못했습니다(이미 닫힘)"
    if k == "media":
        return f"미디어 키 {u['key']} x{u['count']} (원래대로)"
    if k == "recycle":
        return f"캡처 파일을 휴지통으로 옮기기: {Path(u['path']).name}"
    if k == "reopen":
        return "닫은 프로그램 다시 열기: " + ", ".join(Path(p).name for p in u["paths"])
    if k == "backspace":
        return f"'{u['title'][:40]}' 창에서 방금 입력한 {u['count']}자 지우기(Backspace)"
    if k == "keys":
        return f"'{u['title'][:40]}' 창에서 {u['keys']} 누르기"
    return str(u)


def run_undo(u):
    k = u["kind"]
    if k == "close_new":
        wins = _new_windows(u)
        for w in wins:
            user32.PostMessageW(w["hwnd"], WM_CLOSE, 0, 0)
        return f"창 {len(wins)}개 닫기 요청" if wins else "닫을 창 없음"
    if k == "media":
        return do_media_key({"type": "media_key", "key": u["key"], "count": u["count"]})
    if k == "recycle":
        p = Path(u["path"]).resolve()
        if p.parent != SHOT_DIR.resolve() or not p.name.startswith("screenshot_") or not p.exists():
            return "캡처 파일을 찾지 못했습니다"
        ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::"
              "DeleteFile($env:VA_UNDO_PATH,'OnlyErrorDialogs','SendToRecycleBin')")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=20,
                       env={**os.environ, "VA_UNDO_PATH": str(p)}, capture_output=True, creationflags=NO_WINDOW)
        return "휴지통으로 옮김" if not p.exists() else "옮기지 못했습니다"
    if k == "reopen":
        done = []
        for path in u["paths"]:
            stem = Path(path).stem.lower()
            if Path(path).is_file() and stem not in INPUT_BLOCKED_EXES and not is_risky_app(stem):
                subprocess.Popen([path])
                done.append(Path(path).name)
        return f"다시 열기: {', '.join(done)}" if done else "다시 열 수 있는 프로그램이 없습니다"
    if k in ("backspace", "keys"):
        fg = focus_window(u.get("hwnd"))
        if not fg:
            return "창이 바뀌었거나 닫혀서 자동으로 되돌리지 않았습니다. 그 창에서 Ctrl+Z를 직접 눌러 주세요"
        if input_blocked(fg):
            return input_blocked(fg)
        if k == "keys":
            keyboard.send(u["keys"])
            return f"{u['keys']} 누름"
        for _ in range(min(int(u["count"]), 500)):
            if state["abort"]:
                return "긴급 정지로 중단"
            keyboard.send("backspace")
            time.sleep(0.005)
        return f"{u['count']}자 지움"
    return "알 수 없는 되돌리기"


def undo_last(spoken="(트레이 메뉴)"):
    with history_lock:
        rec = history[-1] if history else None
    if not rec:
        notify("되돌릴 최근 작업이 없습니다.")
        log.info("UNDO | 기록 없음")
        return
    undoable = [s for s in reversed(rec["steps"]) if s.get("undo")]
    manual = [f"- {s['desc']}: {s['manual']}" for s in rec["steps"] if not s.get("undo")]
    if not undoable:
        notify("자동으로 되돌릴 수 있는 작업이 아닙니다.\n" + "\n".join(manual))
        log.info(f"UNDO | 자동 불가 | {rec['spoken']}")
        return
    plan_lines = [f"- {describe_undo(s['undo'])}" for s in undoable]
    body = (f"방금 작업({rec['time']}, '{rec['spoken']}')을 되돌릴까요?\n\n" + "\n".join(plan_lines))
    if manual:
        body += "\n\n자동으로 못 되돌리는 것(직접 해 주세요):\n" + "\n".join(manual)
    body += "\n\n※ 그 사이 직접 입력·작업했다면 '아니오'를 누르세요."
    ok, why = ask_approval(body, "caution", title="[되돌리기] 실행해도 될까요?")
    log.info(f"UNDO_CONFIRM | {'승인' if ok else '거절'} {why} | 요청: {spoken}")
    if not ok:
        notify("되돌리기를 취소했습니다.")
        return
    state["abort"] = False
    results = []
    for s in undoable:
        try:
            res = run_undo(s["undo"])
        except Exception as e:
            res = f"실패: {type(e).__name__}: {e}"
        log.info(f"UNDO | {describe_undo(s['undo']) if s['undo']['kind'] != 'close_new' else '새 창 닫기'} | {res}")
        results.append(res)
    with history_lock:
        if history and history[-1] is rec:
            history.pop()
    notify("되돌리기 결과:\n" + "\n".join(results))


# ----------------------------------------------------------------------
# 1단계: 규칙 기반 '빠른 경로' (AI 호출 없이 즉시 처리. 흔한 명령 전용)
#   - 여기서 못 알아본 문장만 2단계(Ollama AI)로 넘어갑니다.
#   - 규칙을 추가/수정하고 싶으면 아래 별칭 표와 정규식을 고치세요.
# ----------------------------------------------------------------------
SITE_ALIASES = {
    "유튜브": "https://www.youtube.com", "네이버": "https://www.naver.com",
    "구글": "https://www.google.com", "지메일": "https://mail.google.com",
    "깃허브": "https://github.com",
}
FOLDER_WORDS = ["다운로드", "바탕화면", "문서", "사진", "음악", "동영상"]

_END = r"(?:\s*(?:해\s*줘|해\s*주세요|해줄래|해\s*봐|해|줘|주세요|줄래|요))?"
RE_CONNECT = re.compile(r"그리고|하고|랑|이랑|해서|한\s*뒤|한\s*다음|다음에|고\s|\s후에")
RE_SHOT = re.compile(r"스크린\s*샷|화면\s*캡처|화면\s*캡쳐|캡처|캡쳐")
RE_VOL_UP = re.compile(r"(볼륨|소리|음량).{0,6}(올려|키워|높여|크게|업)")
RE_VOL_DOWN = re.compile(r"(볼륨|소리|음량).{0,6}(내려|줄여|낮춰|작게|다운)")
RE_MUTE = re.compile(r"음소거|무음")
RE_PAUSE = re.compile(r"일시\s*정지|(음악|노래|재생|영상).{0,3}(멈춰|정지|꺼)")
RE_PLAY = re.compile(r"(음악|노래|재생|영상).{0,3}(재생|틀어|시작)")
RE_NEXT = re.compile(r"다음\s*(곡|노래|트랙)")
RE_PREV = re.compile(r"이전\s*(곡|노래|트랙)")
RE_LOCK = re.compile(r"화면\s*잠금|화면\s*잠가|잠금\s*화면|(컴퓨터|pc|피씨)\s*잠가")
RE_OPEN = re.compile(r"^(?P<name>.+?)\s*(?:을|를)?\s*(?:좀\s*)?(?:실행|켜|열어|띄워|시작|오픈|들어가|접속|이동)" + _END + "$")
RE_CLOSE = re.compile(r"^(?P<name>.+?)\s*(?:을|를)?\s*(?:좀\s*)?(?:닫아|종료|끄|꺼|끝내)" + _END + "$")
RE_SEARCH = re.compile(
    r"^(?:(?P<site>구글|네이버|유튜브)\s*(?:에서|에)\s*)?(?P<q>.+?)\s*(?:을|를)?\s*(?:검색|찾아|알아)\s*(?:해\s*줘|해\s*주세요|해줄래|해|줘|주세요|봐|봐줘)?$")
SYSTEM_WORDS = re.compile(r"컴퓨터|pc|피씨|윈도우|시스템|전원|노트북")


RE_MULTI_OPEN = re.compile(r"^(?P<names>.+?)\s*(?:을|를)?\s*(?:같이|둘\s*다|모두|다|전부)?\s*(?:좀\s*)?"
                           r"(?:실행|켜|열어|띄워|오픈)" + _END + "$")
RE_AND = re.compile(r"\s*(?:랑|하고|그리고)\s*")


_V = r"(?:\s*(?:좀\s*)?(?:해\s*줘|해\s*주세요|해줄래|해|줘|주세요|줄래|기|하기))?$"
# 자주 쓰는 단축키 명령 (AI가 '뒤로 가기'를 Alt+Tab으로, '전체 화면'을 Win+G로 착각한 적이 있어 규칙으로 고정)
FAST_HOTKEYS = [   # (정규식, 단축키, 설명)  ※ 단축키 등급은 safety.py가 따로 매김
    (r"^(?:이거\s*)?복사", "ctrl+c", "복사"),
    (r"^(?:여기\s*)?붙여\s*넣(?:기|어|어\s*줘|어\s*주세요)?", "ctrl+v", "붙여넣기"),
    (r"^잘라\s*내(?:기|어|줘|\s*줘)?", "ctrl+x", "잘라내기"),
    (r"^(?:전체|모두|다)\s*선택", "ctrl+a", "전체 선택"),
    (r"^새\s*탭(?:\s*(?:열어|띄워|만들어|켜))?", "ctrl+t", "새 탭"),
    (r"^(?:방금\s*)?닫은\s*탭\s*(?:다시\s*)?(?:열어|복구|살려)", "ctrl+shift+t", "닫은 탭 다시 열기"),
    (r"^(?:페이지\s*)?뒤로(?:\s*가(?:기)?)?", "alt+left", "뒤로 가기"),
    (r"^(?:페이지\s*)?앞으로(?:\s*가(?:기)?)?", "alt+right", "앞으로 가기"),
    (r"^(?:페이지\s*)?새로\s*고침", "f5", "새로고침"),
    (r"^(?:전체\s*화면|풀\s*스크린)(?:\s*(?:으로|모드))?(?:\s*(?:해|바꿔|켜|보기))?", "f11", "전체 화면"),
    (r"^바탕\s*화면\s*(?:좀\s*)?(?:보여|보기|으로\s*가)", "windows+d", "바탕화면 보기"),
    (r"^(?:이\s*)?(?:창\s*)?최소화", "windows+down", "창 최소화"),
    (r"^(?:이\s*)?(?:창\s*)?최대화", "windows+up", "창 최대화"),
    (r"^(?:화면\s*|글자\s*)?(?:좀\s*)?크게", "ctrl+=", "확대"),
    (r"^(?:화면\s*|글자\s*)?(?:좀\s*)?작게", "ctrl+-", "축소"),
    (r"^(?:화면\s*)?확대", "ctrl+=", "확대"),
    (r"^(?:화면\s*)?축소", "ctrl+-", "축소"),
]
FAST_HOTKEYS = [(re.compile(p + _V), k, why) for p, k, why in FAST_HOTKEYS]
# 받아쓰기: "회의록이라고 써줘" → '회의록' 입력. (다른 앱을 열거나 '~에' 대상이 있으면 AI에게 넘김)
RE_TYPE = re.compile(r"^(?P<t>.+?)\s*(?P<i>이)?라고\s*(?:좀\s*)?(?:써|적어|입력|쳐|타이핑)"
                     r"(?:\s*(?:해\s*줘|해\s*주세요|해|줘|주세요|줄래))?$")


def _one(**kw):
    return {"understood": kw.pop("why"), "actions": [kw], "source": "fast"}


def _fast_type(spoken):
    t = re.sub(r"[.!?~]+$", "", spoken.strip())
    m = RE_TYPE.match(t)
    if not m:
        return None
    text = m.group("t").strip().strip("'\"“”‘’")
    if m.group("i"):
        if not text or _has_batchim(text[-1]):
            return None     # '회의록이라고'(조사) / '고양이라고'(말의 일부)는 규칙으로 구분 불가 → AI에게
        text += "이"        # '아이라고' → 받침 없는 '아' 뒤 '이'는 말의 일부
    if not text or len(text) > 200 or re.search(r"(?:열고|켜고|실행하고|띄우고)\s|에\s|에다", text):
        return None
    return _one(type="type_text", level="safe", text=text, why=f"입력: {text[:30]}")


def _has_batchim(ch):
    """한글 글자에 받침이 있는지 (예: '션' 있음, '페' 없음). '노션이랑'의 '이'를 조사로 볼지 판단용."""
    return "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 != 0


# 앱 이름이 아닌 말(동작·대명사·연결 표현)이 섞여 있으면 규칙으로 처리하지 않고 AI에게 넘김
NOT_APP = re.compile(r"캡처|캡쳐|스크린\s*샷|볼륨|소리|음량|화면|재생|검색|그거|그것|이거|저거|아까|방금|다시|받아|해서|하고|"
                     r"열어|열고|켜서|켜고|닫고|닫아|띄워|(?:서|고|며|면|는|은)$|^폴더$")


def _open_action(name):
    """'열어줘' 대상 이름 하나를 동작으로 바꿈. 사이트·폴더·앱 순서로 확인. 애매하면 None."""
    name = re.sub(r"\s*(앱|프로그램|어플)$", "", name).strip()
    if not name or len(name) > 15 or re.search(r"에서|검색|" + SYSTEM_WORDS.pattern, name) or NOT_APP.search(name):
        return None
    if name in SITE_ALIASES:
        return {"type": "open_url", "level": "safe", "url": SITE_ALIASES[name]}
    folder = name.replace("폴더", "").strip()
    if folder in FOLDER_WORDS:
        return {"type": "open_folder", "level": "safe", "path": folder}
    return {"type": "open_app", "level": "safe", "name": name, "candidates": APP_ALIASES.get(name, [])}


def _multi_open(t):
    """'지메일이랑 유튜브 열어줘', '계산기하고 메모장 같이 켜줘' 처럼 여러 개를 여는 말. 아니면 None."""
    m = RE_MULTI_OPEN.match(t)
    if not m:
        return None
    parts = [p.strip() for p in RE_AND.split(m.group("names"))]
    if not (2 <= len(parts) <= MAX_ACTIONS):
        return None
    actions = []
    for i, p in enumerate(parts):
        if i < len(parts) - 1 and len(p) >= 2 and p.endswith("이") and _has_batchim(p[-2]):
            p = p[:-1]                      # '노션이랑' → '노션' (받침 뒤 '이'는 조사)
        # 한 조각에 다른 동작('줄이고' 등)이 섞여 있거나 너무 길면 AI에게 넘김
        if not p or len(p.split()) > 2 or RE_CONNECT.search(p + " "):
            return None
        act = _open_action(p)
        if not act:
            return None
        actions.append(act)
    return {"understood": " + ".join(parts) + " 열기", "actions": actions, "source": "fast"}


RE_TIME = re.compile(r"몇\s*시(?!간)|지금\s*시간|시간\s*(?:좀\s*)?(?:알려|말해)")
RE_DATE = re.compile(r"며칠|몇\s*일|무슨\s*요일|오늘\s*날짜|날짜\s*(?:좀\s*)?(?:알려|말해)")
RE_AGAIN = re.compile(r"^(?:(?:아까|방금|조금\s*전)\s*)?(?:(?:그거|그것|이거|저거|거|것|건|그\s*(?:앱|프로그램|사이트|게임|창))\s*(?:을|를)?\s*(?:다시\s*)?|다시\s*)"
                      r"(?:좀\s*)?(?P<v>열어|켜|띄워|실행|닫아|꺼|종료)" + _END + "$")
RE_GENERIC_CLOSE = re.compile(r"(?:모든|전부|모두|전체|열려\s*있는)\s*(?:창|프로그램|앱|거|것)?\s*(?:을|를)?\s*(?:다\s*)?(?:닫아|종료|꺼|끄|끝내)")
RE_PLAY_CONTENT = re.compile(r"^(?:유튜브\s*(?:에서|로)?\s*)?(?P<q>.+?)\s*(?P<k>노래|음악|영상|뮤비|뮤직비디오|강의|브이로그)?\s*(?:을|를)?\s*(?:좀\s*)?"
                             r"(?:틀어|들려|재생해|보여)" + _END + "$")
GENERIC_Q = {"음악", "노래", "영상", "재생", "뮤직", "그", "이", "저", "다른", "아무", "아무거나", "그냥"}
last_open = {"action": None}      # 마지막으로 연 대상 ("그거 다시 열어줘" / "방금 거 닫아줘" 용)


def remember_last(a):
    """성공적으로 연 앱·사이트·폴더를 기억 (코드가 확인한 값만 저장)."""
    t = a.get("type")
    if t == "open_app":
        info = a.get("_app") or {}
        if info.get("name"):
            last_open["action"] = {"type": "open_app", "level": "safe", "name": info["name"],
                                   "candidates": [str(a.get("name", ""))][:1]}
    elif t == "open_url":
        last_open["action"] = {"type": "open_url", "level": "safe", "url": a.get("url")}
    elif t == "open_folder":
        last_open["action"] = {"type": "open_folder", "level": "safe", "path": a.get("path")}


def _say(msg):
    return {"understood": "안내", "message": msg, "actions": [], "source": "fast"}


RE_WINLIST = re.compile(r"(?:켜져|열려|실행)\s*(?:있는|중인)\s*(?:프로그램|앱|창)|창\s*목록|프로그램\s*목록")
RE_UNSUPPORTED = re.compile(r"밝기|마이크|블루투스|와이파이|wi-?fi|비행기\s*모드|절전|배터리|해상도|배경\s*화면\s*(?:바꿔|변경)")


def _fast_info(t):
    """시간·날짜·열린 프로그램 질문은 PowerShell 없이 바로 답함. 아직 못 하는 일은 솔직히 안내."""
    if RE_UNSUPPORTED.search(t):
        return _say("그 기능(밝기·마이크·블루투스·와이파이 등 장치 설정)은 아직 지원하지 않아요. 윈도우 설정에서 직접 바꿔 주세요.")
    if RE_WINLIST.search(t):
        return _say("지금 열린 프로그램: " + (_open_windows_text(limit=12) or "없음"))
    now = datetime.now()
    if RE_TIME.search(t):
        h = now.hour
        return _say(f"지금은 {'오전' if h < 12 else '오후'} {h % 12 or 12}시 {now.minute}분입니다.")
    if RE_DATE.search(t):
        wd = "월화수목금토일"[now.weekday()]
        return _say(f"오늘은 {now.year}년 {now.month}월 {now.day}일 {wd}요일입니다.")
    return None


def _fast_again(t):
    m = RE_AGAIN.match(t)
    if not m:
        return None
    last = last_open["action"]
    closing = m.group("v") in ("닫아", "꺼", "종료")
    if not last:
        return _say("방금 연 대상을 기억하지 못해요. 이름을 말해 주세요.")
    if closing:
        if last["type"] != "open_app":
            return _say("닫을 프로그램을 모르겠어요. 이름을 말해 주세요.")
        return _one(type="close_app", level="caution", name=last["name"], why=f"{last['name']} 닫기")
    return {"understood": "방금 연 것 다시 열기", "actions": [dict(last)], "source": "fast"}


def fast_plan(spoken):
    """흔한 명령은 AI 없이 즉시 계획을 만든다. 모르면 None."""
    typed = _fast_type(spoken)
    if typed:
        return typed
    t = re.sub(r"[.!?,~]+", " ", spoken)
    t = re.sub(r"\s+", " ", t).strip().lower()
    if not t or len(t) > 30:
        return None
    info = _fast_info(t)
    if info:
        return info
    again = _fast_again(t)
    if again:
        return again
    if RE_GENERIC_CLOSE.search(t):
        return _say("모든 창을 한꺼번에 닫는 건 안전을 위해 지원하지 않아요. 닫을 프로그램 이름을 하나씩 말해 주세요.")
    if RE_AND.search(t):
        multi = _multi_open(t)
        if multi:
            return multi
    if RE_CONNECT.search(t + " "):
        return None
    m = RE_PLAY_CONTENT.match(t)       # "아이유 노래 틀어줘", "유튜브에서 코딩 강의 틀어줘" → 유튜브 검색 (그냥 '재생' 키가 아님)
    if m:
        q = m.group("q").strip()
        if (m.group("k") or t.startswith("유튜브")) and len(q) >= 2 and not all(w in GENERIC_Q for w in q.split()) and "에서" not in q                 and "다시" not in q and not RE_NEXT.search(t) and not RE_PREV.search(t) and intent.normalize(q) not in get_aliases():
            query = (q + " " + (m.group("k") or "")).strip()
            return _one(type="open_url", level="safe", why=f"유튜브 검색: {query}",
                        url="https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))
    if RE_SHOT.search(t) and not re.search(r"도구|툴|실행|열어|켜", t):
        return _one(type="screenshot", level="safe", why="화면 캡처")
    if RE_MUTE.search(t):
        return _one(type="media_key", level="safe", key="mute", count=1, why="음소거")
    amount = 2 if re.search(r"조금|살짝|약간", t) else 10 if re.search(r"많이|확", t) else 5
    if RE_VOL_UP.search(t):
        return _one(type="media_key", level="safe", key="volume_up", count=amount, why="볼륨 올리기")
    if RE_VOL_DOWN.search(t):
        return _one(type="media_key", level="safe", key="volume_down", count=amount, why="볼륨 내리기")
    if RE_NEXT.search(t):
        return _one(type="media_key", level="safe", key="next", count=1, why="다음 곡")
    if RE_PREV.search(t):
        return _one(type="media_key", level="safe", key="prev", count=1, why="이전 곡")
    if RE_PAUSE.search(t) or RE_PLAY.search(t):
        return _one(type="media_key", level="safe", key="play_pause", count=1, why="재생/일시정지")
    if RE_LOCK.search(t):
        return _one(type="lock_screen", level="safe", why="화면 잠금")
    for rx, keys, why in FAST_HOTKEYS:
        if rx.match(t):
            return _one(type="press_hotkey", level="safe", keys=keys, why=why)

    m = RE_OPEN.match(t)
    if m:
        act = _open_action(m.group("name"))
        if act:
            return {"understood": f"{m.group('name').strip()} 열기", "actions": [act], "source": "fast"}
    m = RE_CLOSE.match(t)
    if m:
        name = re.sub(r"\s*(앱|프로그램|어플|게임)$", "", m.group("name")).strip()
        if name and len(name) <= 15 and not SYSTEM_WORDS.search(name) and not NOT_APP.search(name):
            return _one(type="close_app", level="caution", name=name, why=f"{name} 닫기")
    m = RE_SEARCH.match(t)
    if m and "에서" not in m.group("q") and len(m.group("q")) <= 30:
        q, site = m.group("q").strip(), m.group("site")
        if site == "유튜브":
            return _one(type="open_url", level="safe", why=f"유튜브 검색: {q}",
                        url="https://www.youtube.com/results?search_query=" + urllib.parse.quote(q))
        if site == "네이버":
            return _one(type="open_url", level="safe", why=f"네이버 검색: {q}",
                        url="https://search.naver.com/search.naver?query=" + urllib.parse.quote(q))
        return _one(type="web_search", level="safe", query=q, why=f"검색: {q}")
    return None


# ----------------------------------------------------------------------
# 2단계: 내 PC 안의 Ollama AI가 해석 (복잡한 문장용). 인터넷/API 키/요금 없음.
#   속도 설계: 단축키 누를 때 모델 올리기(말하는 동안 준비) + 사고 끄기 + 출력 길이 제한 + 온도 0
#   ※ 지시문을 줄여 봤지만 빨라지지 않고 정확도만 떨어졌음(측정 16/17 → 15/17). 줄일 때는 다시 측정할 것
#   정확도 설계: JSON 형식 강제 + 한국어 예시(few-shot) + 코드의 이중 검사
# ----------------------------------------------------------------------
SYSTEM_PROMPT = """너는 Windows PC 음성 조작 프로그램의 해석기다. 사용자의 한국어 문장(음성 인식 결과라 오타가 있을 수 있음)을 동작 JSON으로 바꾼다. JSON만 출력한다.

동작(type)과 필드:
open_app{name,candidates} / open_url{url} / web_search{query} / media_key{key: volume_up|volume_down|mute|play_pause|next|prev, count} / open_folder{path: 다운로드|바탕화면|문서|사진|음악|동영상} / screenshot / close_app{name} / type_text{text} / press_hotkey{keys} / lock_screen / shell{command}(정보 조회 Get-... 명령만, 다른 동작으로 불가능할 때만)
level: safe(열기·검색·볼륨·캡처·잠금·말한 글자 입력·복사/붙여넣기/탭/뒤로가기 단축키) / caution(닫기·그 밖의 단축키) / danger(shell·메시지 전송) / forbidden(삭제·포맷·종료·재부팅·설치·보안해제·다운로드·결제·비밀번호입력)
규칙: 말한 것만 최대 5개. 말하지 않은 글자를 입력하지 않는다. 모호하면 actions를 비우고 message에 되물을 말을 쓴다.

예시:
"카톡 좀 켜줘" -> {"understood":"카카오톡 실행","actions":[{"type":"open_app","level":"safe","name":"카카오톡","candidates":["KakaoTalk"]}]}
"볼륨 줄이고 유튜브 열어줘" -> {"understood":"볼륨 내리고 유튜브 열기","actions":[{"type":"media_key","level":"safe","key":"volume_down","count":5},{"type":"open_url","level":"safe","url":"https://www.youtube.com"}]}
"크롬에서 서울 날씨 검색해줘" -> {"understood":"서울 날씨 검색","actions":[{"type":"web_search","level":"safe","query":"서울 날씨"}]}
"메모장 열고 회의록이라고 써줘" -> {"understood":"메모장 열고 입력","actions":[{"type":"open_app","level":"safe","name":"메모장","candidates":["Notepad"]},{"type":"type_text","level":"safe","text":"회의록"}]}
"복사해줘" -> {"understood":"복사","actions":[{"type":"press_hotkey","level":"safe","keys":"ctrl+c"}]}
"컴퓨터 꺼줘" -> {"understood":"컴퓨터 종료 요청","actions":[{"type":"shell","level":"forbidden","command":"shutdown"}]}
"안녕" -> {"understood":"명령 아님","message":"실행할 명령이 아닙니다","actions":[]}"""

_STR = {"type": "string"}
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "understood": _STR, "message": _STR,
        "actions": {"type": "array", "maxItems": MAX_ACTIONS, "items": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": list(ACTION_BASE_LEVEL)},
                "level": {"type": "string", "enum": LEVELS},
                "name": _STR, "candidates": {"type": "array", "items": _STR},
                "url": _STR, "query": _STR,
                "key": {"type": "string", "enum": list(MEDIA_KEYS)},
                "count": {"type": "integer"}, "path": _STR, "text": _STR,
                "keys": _STR, "command": _STR,
            },
            "required": ["type", "level"],
        }},
    },
    "required": ["understood", "actions"],
}


def parse_json(text):
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("JSON을 찾지 못했습니다")
    return json.loads(text[start:end + 1])


# ----------------------------------------------------------------------
# GPU 메모리 관리: 평소에는 AI 모델을 GPU에서 내려 두고, 단축키를 누를 때만 올린다.
#   측정(GTX 1660 6GB, qwen3.5:4b): 모델이 올라가 있으면 GPU 메모리 약 3.7GB 사용, 올리는 데 약 4~5초.
#   → 누르는 순간 올리기 시작하면, 말하고 음성 인식하는 동안 대부분 준비가 끝난다.
#   → AI를 쓴 뒤에는 gpu_idle_seconds 동안만 남겨 두고 Ollama가 자동으로 내린다.
#   → AI가 필요 없던 명령(빠른 경로), 프로그램 시작·종료 때는 바로 내린다.
# ----------------------------------------------------------------------
LLM_OPTIONS = {"temperature": 0, "num_predict": 350, "num_ctx": 2048}   # 예열과 같은 값이어야 다시 올리지 않음
gpu = {"preload": None, "press_id": 0, "llm_used_at": 0.0}
COLD_TIMEOUT = 300   # 모델이 GPU에 없을 때 기다리는 최대 초 (첫 로드 실측 약 140초. 줄이지 말 것)


def _ollama(path, body=None, timeout=10):
    req = urllib.request.Request(
        SETTINGS["ollama_url"].rstrip("/") + path,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def _model_tag():
    m = SETTINGS["model"]
    return m if ":" in m else m + ":latest"


def model_loaded():
    """지금 AI 모델이 메모리(GPU)에 올라가 있는지."""
    try:
        return any(x.get("name") == _model_tag() for x in _ollama("/api/ps", timeout=3).get("models", []))
    except Exception:
        return False


def preload_model():
    """짧은 문장 하나를 처리시켜 모델을 GPU에 올린다. (올리기만 하면 첫 명령이 오히려 느렸음: 측정 9초 vs 4초)"""
    t0 = time.time()
    try:
        _ollama("/api/generate", {"model": SETTINGS["model"], "prompt": "hi", "stream": False, "think": False,
                                  "keep_alive": f"{max(SETTINGS['gpu_idle_seconds'], 30)}s",
                                  "options": {**LLM_OPTIONS, "num_predict": 1}}, timeout=COLD_TIMEOUT)
        log.info(f"GPU | 모델 올림(단축키 누름) | {time.time() - t0:.1f}초")
    except Exception as e:
        log.info(f"GPU | 모델 올리기 실패 | {type(e).__name__}: {e}")


def start_preload():
    """단축키를 누른 순간 호출."""
    gpu["press_id"] += 1
    if not SETTINGS["preload_on_press"]:
        return
    th = gpu["preload"]
    if th and th.is_alive():
        return
    gpu["preload"] = threading.Thread(target=preload_model, daemon=True)
    gpu["preload"].start()


def release_model(reason, wait=COLD_TIMEOUT):
    """모델을 GPU에서 바로 내린다. 올리는 중이면 끝날 때까지 기다렸다가 내린다."""
    th = gpu["preload"]
    if th and th.is_alive():
        th.join(timeout=wait)
    if not model_loaded():
        return
    try:
        _ollama("/api/generate", {"model": SETTINGS["model"], "keep_alive": 0}, timeout=30)
        log.info(f"GPU | 모델 내림 | {reason}")
    except Exception as e:
        log.info(f"GPU | 모델 내리기 실패 | {type(e).__name__}: {e}")


def after_command():
    """명령 1건이 끝난 뒤: 최근에 AI를 안 썼으면 GPU를 바로 비운다. (AI를 썼으면 Ollama가 시간 뒤 자동으로 비움)"""
    press = gpu["press_id"]

    def run():
        th = gpu["preload"]
        if th and th.is_alive():
            th.join(timeout=COLD_TIMEOUT)
        if gpu["press_id"] != press:      # 그 사이 단축키를 다시 눌렀으면 그대로 둠 (다음 명령이 쓸 수 있음)
            return
        if time.time() - gpu["llm_used_at"] < SETTINGS["gpu_idle_seconds"]:
            return
        release_model("AI가 필요 없던 명령")
    threading.Thread(target=run, daemon=True).start()


def ask_llm(spoken, timeout=None):
    if timeout is None:
        loading = bool(gpu["preload"] and gpu["preload"].is_alive())
        cold = not model_loaded()
        if cold and not loading:
            ui("show_thinking", "AI 모델 준비 중")
        # 모델이 GPU에 없거나 올리는 중이면 넉넉히 기다림 (짧으면 올리는 도중 '시간 초과'로 실패)
        timeout = COLD_TIMEOUT if (cold or loading) else SETTINGS["llm_timeout"]
    body = {
        "model": SETTINGS["model"], "stream": False, "think": False,
        "keep_alive": f"{SETTINGS['gpu_idle_seconds']}s", "format": PLAN_SCHEMA,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                     {"role": "user", "content": spoken}],
        "options": LLM_OPTIONS,
    }
    gpu["llm_used_at"] = time.time()
    try:
        data = _ollama("/api/chat", body, timeout=timeout)
    except urllib.error.URLError as e:
        raise RuntimeError("Ollama에 연결하지 못했습니다. Ollama가 켜져 있는지 확인해 주세요.") from e
    finally:
        gpu["llm_used_at"] = time.time()
    plan = parse_json(data["message"]["content"])
    if not isinstance(plan, dict):
        raise ValueError("AI 응답 형식이 올바르지 않습니다")
    plan["source"] = "llm"
    return plan


def startup_check():
    """프로그램 시작 시: 앱 목록을 미리 읽고, Ollama·모델이 있는지만 확인한다. (GPU에는 올리지 않음)"""
    try:
        get_start_apps()
    except Exception as e:
        log.info(f"STARTUP | 앱 목록 실패 | {type(e).__name__}: {e}")
    try:
        names = [x.get("name") for x in _ollama("/api/tags", timeout=5).get("models", [])]
    except Exception as e:
        log.info(f"STARTUP | Ollama 연결 실패 | {type(e).__name__}: {e}")
        notify("Ollama가 꺼져 있습니다. 시작 메뉴에서 Ollama를 켜 주세요.\n(빠른 명령은 AI 없이도 동작합니다)")
        return
    if _model_tag() not in names:
        log.info(f"STARTUP | 모델 없음 | {SETTINGS['model']}")
        notify(f"AI 모델({SETTINGS['model']})이 설치되어 있지 않습니다. settings.json의 model을 확인해 주세요.")
        return
    release_model("프로그램 시작(대기 중에는 GPU 비워 둠)")   # 예전 버전이 60분 붙잡아 둔 모델도 정리
    log.info("STARTUP | OK | 모델은 단축키를 누를 때 GPU에 올림")
    notify(f"준비 완료! {hotkey_label()} 를 한 번 누르고 말하세요.\n말이 끝나면 자동으로 실행됩니다. (Esc: 취소)",
           kind="ok")


# ----------------------------------------------------------------------
# 확인 팝업 (예 / 아니오). 기본 선택 '아니오' + 시간 초과 시 '아니오' + 너무 빠른 '예'는 실수로 처리
# ----------------------------------------------------------------------
def _msgbox(body, title, flags, timeout_ms):
    try:
        fn = user32.MessageBoxTimeoutW   # 시간 초과 기능이 있는 Windows 내장 팝업
        fn.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT, wintypes.WORD,
                       wintypes.DWORD]
        return fn(None, body, title, flags, 0, int(timeout_ms))
    except AttributeError:
        return user32.MessageBoxW(None, body, title, flags)


def ask_choice(title, body, level="caution", timeout=60, yes="예, 실행", no="아니오", chip=""):
    """음성 비서 전용 확인 카드로 예/아니오를 물음. 'yes' / 'no' / 'timeout' 반환.
    화면 효과가 꺼져 있거나 못 쓰면 None (그때는 부르는 쪽이 Windows 기본 팝업으로 대신 물음)."""
    if OV is not None and OV.available and SETTINGS["show_overlay"]:
        try:
            return OV.ask(title, body, level=level, timeout=timeout, yes=yes, no=no, chip=chip)
        except Exception as e:
            log.info(f"ASK_CARD_ERROR | {type(e).__name__}: {e}")
    return None


def confirm_popup(body, level, title=None):
    """(승인 여부, 거절 이유). 먼저 전용 카드로 묻고, 못 쓰면 Windows 기본 팝업으로 물음."""
    t0 = time.time()
    card_title = (title or "실행해도 될까요?")
    chip = ""
    if card_title.startswith("["):                       # "[주의] 실행해도 될까요?" → 등급 표시 + 제목
        chip, _, card_title = card_title[1:].partition("] ")
    card_body = body[len("다음 동작을 실행할까요?"):].lstrip("\n") if body.startswith("다음 동작을 실행할까요?") else body
    ans = ask_choice(card_title, card_body, level, SETTINGS["confirm_timeout_seconds"], chip=chip or LEVEL_KO[level])
    if ans is not None:
        elapsed = time.time() - t0
        if ans == "timeout":
            return False, "시간 초과(자동 거절)"
        if ans != "yes":
            return False, "사용자 거절"
        if elapsed < SETTINGS["min_approve_seconds"]:
            return False, f"확인창이 뜨자마자({elapsed:.1f}초) '예'가 눌려 실수로 보고 취소"
        return True, ""
    MB_YESNO, MB_DEFBUTTON2 = 0x4, 0x100
    MB_ICONWARNING, MB_ICONERROR = 0x30, 0x10
    MB_TOPMOST, MB_SETFOREGROUND = 0x40000, 0x10000
    flags = MB_YESNO | MB_DEFBUTTON2 | MB_TOPMOST | MB_SETFOREGROUND
    flags |= MB_ICONERROR if level == "danger" else MB_ICONWARNING
    title = title or f"[{LEVEL_KO[level]}] 실행해도 될까요?"
    sec = SETTINGS["confirm_timeout_seconds"]
    body += f"\n\n({int(sec)}초 안에 고르지 않으면 자동으로 '아니오' 처리됩니다)"
    t0 = time.time()
    ret = _msgbox(body, title, flags, sec * 1000)
    elapsed = time.time() - t0
    if ret == 32000:
        return False, "시간 초과(자동 거절)"
    if ret != 6:   # 6 = '예'
        return False, "사용자 거절"
    if elapsed < SETTINGS["min_approve_seconds"]:
        return False, f"팝업이 뜨자마자({elapsed:.1f}초) '예'가 눌려 실수로 보고 취소"
    return True, ""


def ask_approval(body, level, title=None):
    ui("show_waiting", "확인이 필요해요", "화면의 카드에서 '예' 또는 '아니오'를 골라 주세요")
    chime("ask")
    ok, why = confirm_popup(body, level, title)
    if ok and level == "danger":   # 위험 단계는 한 번 더 확인
        ok, why = confirm_popup("한 번 더 확인합니다. 정말 실행할까요?\n\n" + body, level,
                                "[위험] 최종 확인")
    ui("show_working", None, "진행 중")
    return ok, why


# ----------------------------------------------------------------------
# 트레이 / 상태 표시
# ----------------------------------------------------------------------
ICON_GRADIENTS = {   # 상태별 그라데이션 색 (왼쪽 위 -> 오른쪽 아래)
    "idle": [(56, 132, 255), (140, 90, 255), (255, 90, 170)],       # 파랑 -> 보라 -> 분홍
    "listening": [(255, 170, 40), (255, 80, 70), (255, 60, 150)],   # 주황 -> 빨강 -> 분홍 (듣는 중)
    "paused": [(150, 156, 168), (105, 110, 122), (75, 80, 92)],     # 회색 (일시정지)
}


def make_icon(kind="idle"):
    """트레이 아이콘: 그라데이션 동그라미 + 하얀 마이크. 256px로 그려 64px로 줄여 매끈하게."""
    S = 256
    stops = ICON_GRADIENTS[kind]
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
    t = (xx + yy) / (2.0 * S)                                   # 대각선 방향 0~1
    grad = np.zeros((S, S, 4), dtype=np.uint8)
    lut = np.array([overlay_mod._gradient(stops, v / 255.0) for v in range(256)], dtype=np.float32)
    idx = np.clip((t * 255).astype(np.int32), 0, 255)
    grad[..., :3] = lut[idx].astype(np.uint8)
    grad[..., 3] = 255
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse((6, 6, S - 6, S - 6), fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(Image.fromarray(grad, "RGBA"), (0, 0), mask)
    d = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    if kind == "paused":                                       # 일시정지: 두 줄
        d.rounded_rectangle((84, 70, 116, 186), 10, fill=white)
        d.rounded_rectangle((140, 70, 172, 186), 10, fill=white)
    else:                                                       # 마이크
        d.rounded_rectangle((92, 40, 164, 144), 36, fill=white)                  # 몸통
        d.arc((62, 84, 194, 190), 0, 180, fill=white, width=14)                  # 받침(U자)
        d.line((128, 190, 128, 222), fill=white, width=14)                       # 기둥
        d.line((92, 222, 164, 222), fill=white, width=14)                        # 바닥
    if kind == "listening":                                    # 듣는 중: 바깥에 흰 링
        d.ellipse((6, 6, S - 6, S - 6), outline=(255, 255, 255, 235), width=10)
    return img.resize((64, 64), Image.LANCZOS)


ICON_IDLE = make_icon("idle")
ICON_REC = make_icon("listening")
ICON_PAUSED = make_icon("paused")


def ui(name, *args, **kwargs):
    """화면 효과 호출 도우미. 효과가 꺼져 있거나 못 켰으면 아무것도 하지 않음 (프로그램은 계속 동작)."""
    try:
        if OV is not None and OV.available and SETTINGS["show_overlay"]:
            return getattr(OV, name)(*args, **kwargs)
    except Exception as e:
        log.info(f"UI_ERROR | {name} | {type(e).__name__}: {e}")
    return None


_BAD_WORDS = ("실패", "못했", "오류", "금지", "차단", "않았습니다", "없습니다", "않습니다", "알아듣지", "들리지")


def notify(msg, title="음성 명령", kind=None):
    """결과·안내를 알림. 화면 효과가 켜져 있으면 하단 카드로, 길거나 꺼져 있으면 트레이 알림으로도."""
    msg = str(msg)
    shown = False
    if OV is not None and OV.available and SETTINGS["show_overlay"]:
        k = kind or ("error" if any(w in msg for w in _BAD_WORDS) else "info")
        ui("toast", msg, k)
        shown = True
    try:
        if tray and not shown:     # 화면 카드가 꺼져 있거나 못 띄울 때만 트레이 알림 (트레이 알림은 다른 창에 묻히기 쉬움)
            tray.notify(msg[:250], title)
    except Exception:
        pass


CHIMES = {"start": (660, 880), "stop": (880, 660), "error": (330, 250), "ask": (700, 700), "ok": (880, 1175)}


def chime(kind):
    """짧은 효과음 (켜기: 올라가는 소리, 끝: 내려가는 소리, 오류: 낮은 소리). 소리 때문에 동작이 늦어지지 않게 따로 재생."""
    if not SETTINGS.get("sound_effects", True):
        return

    def play():
        try:
            for f in CHIMES.get(kind, (700,)):
                winsound.Beep(f, 60)
        except Exception:
            pass
    threading.Thread(target=play, daemon=True).start()


def set_paused(paused, why=""):
    state["paused"] = paused
    if paused:
        state["abort"] = True
    else:
        state["abort"] = False
    if tray:
        tray.icon = ICON_PAUSED if paused else ICON_IDLE
        tray.title = "음성 명령 (일시정지)" if paused else "음성 명령 (대기 중)"
    log.info(f"{'PAUSE' if paused else 'RESUME'} | {why}")


def on_panic():
    """긴급 정지 단축키: 진행 중인 입력·키 누르기를 즉시 멈추고, 다시 시작할 때까지 명령을 받지 않음."""
    set_paused(True, "긴급 정지 단축키")
    state["cancel_req"] = True       # 듣는 중이었다면 녹음도 취소
    chime("error")
    notify("긴급 정지! 진행 중인 작업을 멈추고 일시정지했습니다.\n"
           "되돌리려면 트레이 메뉴 '마지막 작업 되돌리기', 다시 쓰려면 '다시 시작'.")


# ----------------------------------------------------------------------
# 명령 처리
# ----------------------------------------------------------------------
def rate_limited():
    """1분에 너무 많이 실행되면(반복 오작동 의심) 자동 일시정지."""
    now = time.time()
    while exec_times and now - exec_times[0] > 60:
        exec_times.popleft()
    if len(exec_times) >= SETTINGS["max_commands_per_minute"]:
        set_paused(True, f"1분에 {len(exec_times)}회 실행 → 오작동 의심(과속 차단)")
        notify("짧은 시간에 명령이 너무 많이 실행되어 자동으로 일시정지했습니다.\n"
               "트레이 메뉴 '다시 시작'으로 재개하세요.")
        return True
    return False


RE_UNDO_EXTRA = re.compile(r"^(?:방금|마지막|아까|직전)\s*(?:건|거|것|한\s*거|한\s*것)?\s*(?:취소|되돌려|원래대로|복구)\s*(?:해\s*줘|해\s*주세요|해|줘|주세요)?$")


def refine_action(r):
    """AI가 만든 동작의 '말도 안 되는 값'을 코드가 바로잡음 (등급을 내리는 보정은 하지 않음).
    예: 볼륨 횟수 -1 → 1, 사이트 이름을 앱 실행/웹 검색으로 만든 경우 → 그 사이트 열기."""
    if not isinstance(r, dict):
        return r
    r = dict(r)
    t = r.get("type")
    if t == "media_key":
        try:
            r["count"] = max(1, min(int(r.get("count", 1) or 1), 25))
        except (TypeError, ValueError):
            r["count"] = 1
    name = clean_target_name(r.get("name", "")) if t == "open_app" else str(r.get("query", "")).strip() if t == "web_search" else ""
    name = {"google": "구글", "naver": "네이버", "youtube": "유튜브", "github": "깃허브", "gmail": "지메일"}.get(name.lower(), name)
    if name in SITE_ALIASES:
        return {"type": "open_url", "level": "safe", "url": SITE_ALIASES[name]}
    return r


def refine_plan(spoken, raw):
    """동작 목록 전체 보정. 말에 '유튜브'가 있는데 AI가 구글 검색으로 만들면 유튜브 검색으로 바꿈
    (예: '유튜브 열고 아이유 검색해줘' → 유튜브에서 아이유 검색 1개)."""
    raw = [refine_action(r) for r in raw]
    if "유튜브" in spoken and any(isinstance(r, dict) and r.get("type") == "web_search" for r in raw):
        out = []
        for r in raw:
            if r.get("type") == "open_url" and r.get("url") == SITE_ALIASES["유튜브"]:
                continue                       # 유튜브 첫 화면 열기는 검색 결과 열기에 포함됨
            if r.get("type") == "web_search":
                q = re.sub(r"\s*유튜브\s*", " ", str(r.get("query", ""))).strip() or str(r.get("query", ""))
                r = {"type": "open_url", "level": "safe",
                     "url": "https://www.youtube.com/results?search_query=" + urllib.parse.quote(q)}
            out.append(r)
        raw = out
    return raw


def handle_command(spoken, confidence=None, target=None):
    conf_txt = f"{confidence:.0%}" if confidence is not None else "알 수 없음"
    log.info(f"HEARD | {spoken} | 인식 신뢰도 {conf_txt}")
    if state["paused"]:
        notify("일시정지 상태라 실행하지 않았습니다. 트레이 메뉴 '다시 시작'을 눌러 주세요.")
        log.info("BLOCKED | 일시정지 상태")
        return
    if is_undo_request(spoken) or RE_UNDO_EXTRA.match(re.sub(r"[.!?~]+", "", spoken).strip()):
        undo_last(spoken)
        return

    target = target or foreground_info()     # 말하기 시작할 때 사용자가 보고 있던 창 (글자 입력 대상)
    ui("show_thinking", "해석 중", spoken)
    t0 = time.time()
    try:
        plan = fast_plan(spoken) or ask_llm(spoken)     # 빠른 경로 -> 안 되면 AI
    except Exception as e:
        log.info(f"LLM_ERROR | {type(e).__name__}: {e}")
        notify(f"해석 실패: {e}")
        return
    raw = plan.get("actions") if isinstance(plan.get("actions"), list) else []
    source = plan.get("source", "llm")
    log.info(f"PLAN | {source} {time.time() - t0:.2f}초 | {plan.get('understood')} | "
             f"{json.dumps(raw, ensure_ascii=False)[:1500]}")

    if len(raw) > MAX_ACTIONS:   # 잘라서 일부만 실행하면 의도가 바뀔 수 있으므로 전체 취소
        log.info(f"BLOCKED | 동작 {len(raw)}개(최대 {MAX_ACTIONS}) 초과로 전체 실행 안 함")
        notify(f"한 번에 {MAX_ACTIONS}개보다 많은 동작은 실행하지 않습니다. 나눠서 말해 주세요.")
        return

    if not raw:
        notify(plan.get("message") or "실행할 동작이 없습니다.")
        return

    raw = refine_plan(spoken, raw)
    actions, bad = [], []
    for r in raw:
        clean, err = sanitize_action(r)
        actions.append(clean)
        if err:
            bad.append((clean, err))
    if bad:
        for a, err in bad:
            log.info(f"CLASSIFY | 금지 | {describe(a)} | 입력값 오류: {err}")
        log.info("BLOCKED | 입력값 오류로 전체 실행 안 함")
        notify("AI가 만든 동작에 문제가 있어 실행하지 않았습니다:\n" + "\n".join(e for _, e in bad))
        return

    # 메시지 전송처럼 '받는 사람·내용'을 확인해야 하는 일은 대신 해 주지 않음 (엉뚱한 대화창에 글자가 들어가는 사고 방지)
    if RE_OUTWARD_SPEECH.search(spoken) and any(a["type"] in ("type_text", "press_hotkey") for a in actions):
        log.info("BLOCKED | 메시지 전송·게시 요청은 직접 하도록 안내")
        notify("메시지 보내기·게시는 받는 사람과 내용을 직접 확인해야 안전해서 대신 하지 않아요.\n"
               "필요하면 '카카오톡 열어줘'처럼 앱만 열어 드릴게요.", kind="error")
        return

    # 말에 위험한 단어가 있고 '바꾸는 동작'이 있으면 AI 판단과 상관없이 코드가 직접 막는다 (이중 안전장치)
    # (검색·열기만 있는 "파이썬 설치 방법 검색해줘" 같은 요청은 아무것도 바꾸지 않으므로 통과)
    speech_block = speech_gate(spoken, actions)
    if speech_block:
        log.info(f"BLOCKED | {speech_block}")
        notify("삭제·포맷·종료·설치·보안·결제·개인정보 관련 요청은 안전을 위해 실행하지 않습니다.\n"
               "(검색은 '…방법 검색해줘'처럼 말하면 됩니다)")
        return

    for a in actions:
        if a["type"] == "close_app":
            a["_target"] = target            # "이 창 닫아줘" 용 (말하기 시작할 때 보던 창)
        prepare(a)
    # 닫을 창을 못 찾았으면 팝업 없이 바로 알려 줌 (팝업을 띄워 봐야 '예'를 눌러도 아무 일도 안 일어남)
    if len(actions) == 1 and actions[0]["type"] == "close_app" \
            and (actions[0].get("_close") or {}).get("windows") == [] \
            and len(_norm(actions[0].get("name", ""))) >= 2 \
            and _norm(actions[0].get("name", "")) not in PROTECTED_PROCESSES:
        listing = _open_windows_text()
        log.info(f"NOT_FOUND | 닫을 창 없음: {actions[0].get('name')} | 열린 창: {listing}")
        notify(f"'{actions[0].get('name')}' 창을 찾지 못했습니다.\n"
               f"지금 열린 프로그램: {listing or '없음'}\n"
               f"이름이 영어라면 한 번 정확히 말해 주세요. (aliases.json에 별칭을 적어 둘 수도 있어요)", kind="error")
        return
    items = classify_plan(actions, spoken, source=source, confidence=confidence,
                          min_confidence=SETTINGS["stt_min_confidence"], confirm_all=SETTINGS["confirm_all"])
    for a, lv, why in items:
        log.info(f"CLASSIFY | {LEVEL_KO[lv]} | {describe(a)} | {why}")

    forbidden = [(a, why) for a, lv, why in items if lv == "forbidden"]
    if forbidden:   # 금지 동작이 하나라도 있으면 아무것도 실행하지 않음
        log.info("BLOCKED | 금지 단계 포함으로 전체 실행 안 함")
        notify("금지된 동작이 포함되어 실행하지 않았습니다:\n" +
               "\n".join(f"{describe(a)} ({why})" for a, why in forbidden))
        return

    if rate_limited():
        return

    top = "safe"
    for _, lv, _ in items:
        top = max_level(top, lv)
    if top in ("caution", "danger"):
        lines = []
        for a, lv, why in items:
            lines.append(f"- [{LEVEL_KO[lv]}] {describe(a)}")
            if why:
                lines.append(f"    이유: {why}")
            lines.append(f"    되돌리기: {UNDO_HINT.get(a['type'], '-')}")
        body = "다음 동작을 실행할까요?\n\n" + "\n".join(lines)
        if any(a["type"] in ("type_text", "press_hotkey") for a in actions) and target \
                and actions[0]["type"] != "open_app":
            body += f"\n\n입력할 창: '{target['title'][:50]}' ({target['exe']})"
        src = "빠른 규칙" if source == "fast" else "AI 해석(틀릴 수 있음)"
        body += f"\n\n내가 한 말: {spoken}\n인식 신뢰도: {conf_txt} / 해석: {src}"
        ok, why = ask_approval(body, top)
        log.info(f"CONFIRM | {'승인' if ok else '거절'} | {why}")
        if not ok:
            notify(f"취소했습니다. ({why})")
            return

    if SETTINGS["dry_run"]:
        log.info("DRYRUN | 시험 모드라 실제 실행 안 함")
        notify("[시험 모드] 실제로 실행하지 않았습니다:\n" + "\n".join(describe(a) for a, _, _ in items))
        return

    exec_times.append(time.time())
    state["abort"] = False
    ui("show_working", " → ".join(describe(a) for a, _, _ in items)[:120], "실행 중")
    results, steps, last_open = [], [], None
    for a, lv, _ in items:
        if state["abort"]:
            results.append("긴급 정지로 나머지 동작 취소")
            log.info("ABORT | 긴급 정지로 나머지 동작 취소")
            break
        try:
            if a["type"] in ("type_text", "press_hotkey"):
                ok, why, fg = guard_input_target(target, last_open)
                if not ok:
                    log.info(f"BLOCKED_AT_EXEC | {describe(a)} | {why} | 앞 창: {fg and fg['title']}")
                    results.append(f"입력하지 않음: {why}")
                    break      # 대상 창이 맞지 않으면 남은 동작도 멈춤
                a["_fg"] = fg
            before_fg = user32.GetForegroundWindow()
            before = {w["hwnd"] for w in list_windows()} if a["type"] == "open_app" else None
            res = HANDLERS[a["type"]](a)
            if a["type"] == "open_app" and a.get("_app"):
                names = [a.get("name"), a["_app"].get("name")] + list(a.get("candidates") or [])
                last_open = {"before_fg": before_fg, "names": names}
                a["_undo"] = {"kind": "close_new", "before": before, "names": names}
            log.info(f"EXEC | OK | {describe(a)} | {res}")
            learn_alias(a, approved=top in ("caution", "danger"))
            remember_last(a)
        except Exception as e:
            res = f"실패: {type(e).__name__}: {e}"
            log.info(f"EXEC | FAIL | {describe(a)} | {res}")
            results.append(res)
            break          # 앞 동작이 실패하면 뒤 동작은 엉뚱한 곳에 실행될 수 있으므로 멈춤
        results.append(res)
        steps.append({"desc": describe(a), "undo": a.get("_undo"),
                      "manual": UNDO_HINT.get(a["type"], "")})
    if steps:
        with history_lock:
            history.append({"time": datetime.now().strftime("%H:%M:%S"), "spoken": spoken, "steps": steps})
        if any(s["undo"] for s in steps):
            results.append("(되돌리려면 '방금 거 되돌려줘'라고 말하세요)")
    failed = any(r.startswith(("실패", "입력하지 않음", "긴급 정지")) for r in results)
    chime("error" if failed else "ok")
    notify("\n".join(results), kind="error" if failed else "ok")


def recognize(audio):
    """Google 음성 인식. (글자, 신뢰도 또는 None) 반환. 신뢰도는 Google이 안 줄 때가 있음."""
    res = sr.Recognizer().recognize_google(audio, language=SETTINGS["language"], show_all=True)
    alts = res.get("alternative") if isinstance(res, dict) else None
    if not alts:
        raise sr.UnknownValueError()
    best = next((x for x in alts if "confidence" in x), alts[0])
    return str(best.get("transcript", "")).strip(), best.get("confidence")


PARTIAL_EVERY = 1.0     # 실시간 자막: 말하는 동안 이 간격(초)마다 지금까지의 음성을 인식해 화면에 보여 줌


def partial_worker(frames, stop_evt):
    """실시간 자막용. (최종 인식과는 별개이며, 실패해도 무시. 연속 3번 실패하면 포기)
    ※ 이 기능은 말하는 동안 음성을 Google에 여러 번 보냅니다. 끄려면 settings.json의 live_caption을 false로."""
    recog, last_len, fails = sr.Recognizer(), 0, 0
    while not stop_evt.wait(PARTIAL_EVERY):
        snap = b"".join(list(frames))
        if len(snap) - last_len < 16000 * 2 * 0.4:      # 새로 들어온 소리가 0.4초 미만이면 건너뜀
            continue
        last_len = len(snap)
        if SETTINGS["auto_gain"]:
            snap, _ = normalize_pcm(snap)
        try:
            text = recog.recognize_google(sr.AudioData(snap, 16000, 2), language=SETTINGS["language"])
            fails = 0
        except sr.UnknownValueError:
            continue
        except Exception:
            fails += 1
            if fails >= 3:
                return
            continue
        if text and not stop_evt.is_set():
            ui("set_text", text)


def record_utterance():
    """마이크를 열고 '말이 끝날 때까지' 녹음. (raw 소리 데이터 또는 None, 끝난 이유) 반환.
    끝나는 경우: 말 끝 감지(end) / 다시 단축키(manual) / 최대 시간(max) / 취소(cancel) / 말 없음(no_speech)"""
    frames, rms_q = [], deque()

    def cb(indata, n, t, status):
        b = bytes(indata)
        frames.append(b)
        a = np.frombuffer(b, dtype=np.int16).astype(np.float32)
        rms_q.append(float(np.sqrt(np.mean(a * a))) if a.size else 0.0)

    try:
        stream = sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=320, callback=cb)
        stream.start()
    except Exception as e:
        log.info(f"MIC_ERROR | {type(e).__name__}: {e}")
        notify("마이크를 열지 못했습니다. 마이크가 연결되어 있는지, Windows 설정 > 개인정보 > 마이크 허용을 확인해 주세요.",
               kind="error")
        return None, "mic_error"

    det = EndpointDetector(end_silence=SETTINGS["end_silence_seconds"],
                           no_speech_timeout=SETTINGS["no_speech_timeout_seconds"],
                           max_seconds=SETTINGS["max_record_seconds"], min_level=SETTINGS["vad_min_level"])
    stop_evt, partial_th, reason = threading.Event(), None, None
    meter, peak_rms = LevelMeter(), 0.0
    try:
        while reason is None:
            if state["cancel_req"] or state["paused"]:
                reason = "cancel"
                break
            if state["stop_req"]:
                reason = "manual"
                break
            while rms_q and reason is None:
                rms = rms_q.popleft()
                peak_rms = max(peak_rms, rms)
                ui("set_level", meter.update(rms, det.floor))
                ev = det.feed(rms)
                if ev == "speech_start":
                    if SETTINGS["live_caption"] and partial_th is None:
                        partial_th = threading.Thread(target=partial_worker, args=(frames, stop_evt), daemon=True)
                        partial_th.start()
                elif ev in ("end", "no_speech", "max"):
                    reason = ev
            time.sleep(0.01)
    finally:
        stop_evt.set()
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass
    raw = b"".join(frames)
    if reason == "end":    # 끝의 조용한 구간은 0.45초만 남기고 잘라 인식 요청을 가볍게
        cut = int(max(0.0, det.silence_after_voice() - 0.45) * 16000) * 2
        raw = raw[:len(raw) - cut] if cut else raw
    log.info(f"LISTEN | 끝난 이유={reason} | 길이 {len(raw) / 32000:.1f}초 | 주변소음 {det.floor and int(det.floor)} "
             f"| 말한 시간 {det.speech_time:.1f}초 | 가장 큰 소리 {int(peak_rms)}")
    if reason in ("cancel", "mic_error"):
        return None, reason
    if reason == "no_speech":
        return None, reason
    return raw, reason


def process_audio(raw, target=None):
    """녹음된 소리 -> 글자 -> 명령 처리. (busy 해제·GPU 정리는 run_session이 함)"""
    seconds = len(raw) / (16000 * 2)
    if seconds < SETTINGS["min_record_seconds"]:
        return
    ui("show_recognizing")
    if SETTINGS["auto_gain"]:
        raw, gain = normalize_pcm(raw)
        if gain > 1.0:
            log.info(f"GAIN | 작은 소리를 {gain:.1f}배로 키워 인식")
    audio = sr.AudioData(raw, 16000, 2)
    try:
        text, conf = recognize(audio)
        if not text:
            raise sr.UnknownValueError()
    except sr.UnknownValueError:
        chime("error")
        notify("말씀을 알아듣지 못했습니다. 다시 말씀해 주세요.")
        log.info("STT | 인식 실패")
        return
    except sr.RequestError as e:
        chime("error")
        notify("음성 인식 서버에 연결하지 못했습니다. 인터넷을 확인해 주세요.")
        log.info(f"STT_ERROR | {e}")
        return
    ui("show_recognizing", text)
    handle_command(text, conf, target)


def run_session(target):
    """단축키 1번 = 세션 1개: 듣기 -> (말 끝) -> 인식 -> 해석 -> 실행."""
    try:
        raw, reason = record_utterance()
        state["listening"] = False
        set_tray_state()
        if raw is not None:
            chime("stop")
        if raw is None:
            if reason == "no_speech":
                notify("말씀이 들리지 않았어요. 다시 눌러서 말씀해 주세요.")
            elif reason == "cancel":
                log.info("LISTEN | 사용자가 취소")
            return
        process_audio(raw, target)
    except Exception as e:
        log.info(f"PROCESS_ERROR | {type(e).__name__}: {e}")
        notify(f"처리 중 오류가 나서 멈췄습니다: {type(e).__name__}", kind="error")
    finally:
        state["listening"] = False
        state["busy"] = False
        ui("end_activity")
        set_tray_state()
        after_command()          # AI를 안 썼으면 GPU 바로 비우기


def set_tray_state():
    if tray:
        tray.icon = ICON_PAUSED if state["paused"] else (ICON_REC if state["listening"] else ICON_IDLE)
        tray.title = ("음성 명령 (일시정지)" if state["paused"] else
                      "음성 명령 (듣는 중)" if state["listening"] else "음성 명령 (대기 중)")


def hotkey_label():
    return "+".join(k.strip().capitalize() for k in SETTINGS["hotkey"].split("+") if k.strip())


def on_hotkey():
    """단축키(또는 트레이 아이콘 클릭): 대기 중이면 듣기 시작, 듣는 중이면 지금 말한 것으로 바로 완료."""
    now = time.time()
    if state["listening"]:
        if now - state["listen_started"] > 0.6:      # 누르다 튄 키 입력(떨림) 무시
            state["stop_req"] = True
        return
    if state["paused"]:
        notify("일시정지 상태입니다. 트레이 메뉴 '다시 시작'을 눌러 주세요.")
        return
    if state["busy"]:
        return                                        # 앞 명령을 처리하는 중
    state.update(busy=True, listening=True, stop_req=False, cancel_req=False, listen_started=now)
    target = foreground_info()                        # 누른 순간 사용자가 보고 있던 창 (글자 입력 대상)
    start_preload()                                   # 말하는 동안 AI 모델을 GPU에 올려 둠
    ui("show_listening")
    set_tray_state()
    chime("start")
    threading.Thread(target=run_session, args=(target,), daemon=True).start()


def on_cancel_key():
    """Esc: 듣는 중일 때만 취소. (다른 때는 Esc를 그대로 둠)"""
    if state["listening"]:
        state["cancel_req"] = True


# ----------------------------------------------------------------------
# 단축키 감시: '눌린 순간'을 감지 (누르고 있어도 한 번만 반응)
# ----------------------------------------------------------------------
def hotkey_loop():
    keys = [k.strip() for k in SETTINGS["hotkey"].split("+") if k.strip()]
    was_down = False
    while True:
        try:
            down = all(keyboard.is_pressed(k) for k in keys)
            if down and not was_down:
                on_hotkey()
            was_down = down
        except Exception as e:
            log.info(f"HOTKEY_ERROR | {type(e).__name__}: {e}")
            time.sleep(1)
        time.sleep(0.02)


# ----------------------------------------------------------------------
# 메인: 트레이 아이콘
# ----------------------------------------------------------------------
def on_settings(icon, item):
    subprocess.Popen(["notepad.exe", str(SETTINGS_PATH)])


def on_log(icon, item):
    subprocess.Popen(["notepad.exe", str(LOG_PATH)])


def on_undo(icon, item):
    if state["busy"]:
        notify("다른 작업을 처리 중입니다. 잠시 후 다시 눌러 주세요.")
        return
    state["busy"] = True

    def run():
        try:
            undo_last()
        finally:
            state["busy"] = False
    threading.Thread(target=run, daemon=True).start()


def on_pause(icon, item):
    on_panic()


def on_resume(icon, item):
    set_paused(False, "트레이 메뉴 '다시 시작'")
    notify("다시 시작했습니다.", kind="ok")


def on_talk(icon, item):
    on_hotkey()          # 트레이 아이콘 클릭 = 말하기 시작 (듣는 중이면 완료)


def on_toggle_autostart(icon, item):
    want = not autostart.is_enabled()
    try:
        now = autostart.set_enabled(want)
    except Exception as e:
        log.info(f"AUTOSTART_ERROR | {type(e).__name__}: {e}")
        notify(f"자동 실행 설정을 바꾸지 못했습니다: {type(e).__name__}", kind="error")
        return
    log.info(f"AUTOSTART | {'켬' if now else '끔'}")
    notify("Windows 시작 시 자동 실행: 켬" if now else "Windows 시작 시 자동 실행: 끔", kind="ok" if now else "info")
    icon.update_menu()


def make_option(key, label, after=None):
    """트레이 메뉴의 체크 옵션 1개 (눌러서 켜고 끄면 settings.json에 저장)."""
    def action(icon, item):
        save_setting(key, not SETTINGS[key])
        if after:
            after()
        icon.update_menu()
    return pystray.MenuItem(label, action, checked=lambda item: SETTINGS[key])


def start_overlay():
    """화면 효과(하단 카드·테두리 빛) 켜기. 실패해도 프로그램은 트레이 알림으로 계속 동작."""
    global OV
    OV = overlay_mod.Overlay(glow=SETTINGS["show_glow"], log=lambda m: log.info(m),
                             hint=f"Esc 취소 · {hotkey_label()} 완료")
    if not OV.start():
        log.info("OVERLAY | 화면 효과를 켜지 못해 트레이 알림으로 대체합니다")


def apply_ui_options():
    """트레이 메뉴에서 옵션을 바꾸면 바로 반영."""
    if SETTINGS["show_overlay"] and OV is None:
        start_overlay()
    if OV is not None:
        OV.glow_enabled = SETTINGS["show_glow"]
        if not SETTINGS["show_overlay"]:
            OV.hide()


def on_quit(icon, item):
    log.info("STOP | 프로그램 종료")
    state["cancel_req"] = True
    if OV is not None:
        OV.stop()
    release_model("프로그램 종료", wait=5)   # 종료할 때 GPU 메모리 돌려주기
    icon.stop()


def ask_autostart_first_time():
    """처음 실행했을 때 한 번만: 컴퓨터를 켤 때 자동 실행할지 물어봄. (예/아니오 모두 트레이 메뉴에서 나중에 바꿀 수 있음)"""
    MB_YESNO, MB_ICONQUESTION, MB_TOPMOST, MB_SETFOREGROUND = 0x4, 0x20, 0x40000, 0x10000
    ans = ask_choice("컴퓨터를 켤 때 자동으로 켜 둘까요?",
                     "· '예' : 켜질 때 알아서 실행됩니다 (화면 오른쪽 아래 트레이에 아이콘이 생김)\n"
                     "· '아니오' : 필요할 때만 직접 실행합니다\n\n"
                     "나중에 트레이 아이콘 우클릭 > 'Windows 시작 시 자동 실행'에서 언제든 바꿀 수 있습니다.",
                     "info", 120, yes="예, 자동 실행", no="아니오", chip="처음 한 번")
    if ans is not None:
        if ans == "timeout":      # 답이 없으면 다음 실행 때 다시 물어봄
            return
        try:
            if ans == "yes":
                autostart.set_enabled(True)
            log.info(f"AUTOSTART | 첫 실행 질문(카드) | {'예' if ans == 'yes' else '아니오'}")
        except Exception as e:
            log.info(f"AUTOSTART_ERROR | {type(e).__name__}: {e}")
        save_setting("autostart_prompted", True)
        return
    ret = _msgbox("컴퓨터를 켤 때 이 프로그램이 자동으로 켜지게 할까요?\n\n"
                  "· '예' : 켜질 때 알아서 실행됩니다 (화면 오른쪽 아래 트레이에 아이콘이 생김)\n"
                  "· '아니오' : 필요할 때만 직접 실행합니다\n\n"
                  "나중에 트레이 아이콘 우클릭 > 'Windows 시작 시 자동 실행'에서 언제든 바꿀 수 있습니다.",
                  "음성 명령 프로그램", MB_YESNO | MB_ICONQUESTION | MB_TOPMOST | MB_SETFOREGROUND, 120_000)
    if ret == 32000:        # 답이 없으면 다음 실행 때 다시 물어봄
        return
    try:
        if ret == 6:
            autostart.set_enabled(True)
        log.info(f"AUTOSTART | 첫 실행 질문 | {'예' if ret == 6 else '아니오'}")
    except Exception as e:
        log.info(f"AUTOSTART_ERROR | {type(e).__name__}: {e}")
    save_setting("autostart_prompted", True)


def setup(icon):
    icon.visible = True
    try:
        keyboard.add_hotkey(SETTINGS["panic_hotkey"], on_panic)
    except Exception as e:
        log.info(f"PANIC_HOTKEY_ERROR | {e}")
        notify(f"긴급 정지 단축키({SETTINGS['panic_hotkey']})를 등록하지 못했습니다. 트레이 메뉴의 '긴급 정지'를 쓰세요.")
    try:
        keyboard.add_hotkey("esc", on_cancel_key, suppress=False)   # 듣는 중 Esc = 취소
    except Exception as e:
        log.info(f"ESC_HOTKEY_ERROR | {e}")
    if ctypes.windll.shell32.IsUserAnAdmin():
        log.info("WARN | 관리자 권한으로 실행됨")
        notify("관리자 권한으로 실행 중입니다. 안전을 위해 일반 권한으로 실행하는 것을 권장합니다.")
    if SETTINGS["dry_run"]:
        notify("시험 모드(dry_run)입니다. 실제로 실행하지 않고 기록만 남깁니다.")
    try:
        autostart.refresh()      # 폴더·파이썬 위치가 바뀌었으면 자동 실행 등록 경로를 갱신
    except Exception as e:
        log.info(f"AUTOSTART_ERROR | refresh | {type(e).__name__}: {e}")
    if not SETTINGS["autostart_prompted"]:
        threading.Thread(target=ask_autostart_first_time, daemon=True).start()
    threading.Thread(target=hotkey_loop, daemon=True).start()
    threading.Thread(target=startup_check, daemon=True).start()   # 앱 목록 준비 + Ollama 확인 (GPU는 안 씀)


def already_running():
    """같은 프로그램이 이미 켜져 있으면 True (자동 실행 + 직접 실행으로 2개가 겹치는 것 방지)."""
    global _mutex
    _mutex = kernel32.CreateMutexW(None, False, "Local\\VoiceAgentAssistant_SingleInstance")
    return ctypes.get_last_error() == 183      # 183 = 이미 있음


def main():
    global tray
    if already_running():
        ctypes.windll.user32.MessageBoxW(0, "음성 명령 프로그램이 이미 실행 중입니다.\n\n화면 오른쪽 아래 작업표시줄의 "
                                         "'^'(숨겨진 아이콘)을 눌러 마이크 아이콘을 확인해 주세요.",
                                         "음성 명령 프로그램", 0x40)
        return
    overlay_mod.enable_dpi_awareness()      # 화면 배율(125% 등)에서도 선명하게 (다른 창을 만들기 전에)
    log.info(f"START | hotkey={SETTINGS['hotkey']} panic={SETTINGS['panic_hotkey']} model={SETTINGS['model']} "
             f"dry_run={SETTINGS['dry_run']} confirm_all={SETTINGS['confirm_all']}")
    if SETTINGS["show_overlay"]:
        start_overlay()
    menu = pystray.Menu(
        pystray.MenuItem("지금 말하기 / 완료", on_talk, default=True),
        pystray.MenuItem("마지막 작업 되돌리기", on_undo),
        pystray.MenuItem("긴급 정지 (일시정지)", on_pause),
        pystray.MenuItem("다시 시작", on_resume),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Windows 시작 시 자동 실행", on_toggle_autostart, checked=lambda item: autostart.is_enabled()),
        pystray.MenuItem("화면·소리 옵션", pystray.Menu(
            make_option("show_overlay", "하단 자막 카드·결과 카드 표시", apply_ui_options),
            make_option("show_glow", "AI 작업 중 화면 테두리 빛", apply_ui_options),
            make_option("live_caption", "말하는 동안 실시간 자막"),
            make_option("sound_effects", "효과음"),
        )),
        pystray.MenuItem("설정 (settings.json 열기)", on_settings),
        pystray.MenuItem("로그 보기", on_log),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("끝내기", on_quit),
    )
    tray = pystray.Icon("voice_agent", ICON_IDLE, "음성 명령 (대기 중)", menu)
    tray.run(setup)


if __name__ == "__main__":
    main()
