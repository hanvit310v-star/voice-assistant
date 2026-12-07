# -*- coding: utf-8 -*-
"""
안전 규칙(필터) 모음 — 음성 명령이 '무엇을, 어떤 확인을 거쳐' 실행될지 정하는 곳.

설계 원칙 (전문가 관점 요약)
  1. AI와 음성 인식은 틀릴 수 있다 → AI가 준 값은 '허용 목록'으로 걸러 쓰고, 등급은 코드가 다시 매긴다.
     최종 등급 = max(AI가 말한 등급, 코드가 정한 등급). 코드가 등급을 '내리는' 일은 없다.
  2. '금지 목록(블랙리스트)'만으로는 뚫린다 → PowerShell은 '조회용 명령만 허용(화이트리스트)'으로 바꿨다.
  3. 하나씩은 괜찮아도 '조합'이 위험할 수 있다 → 계획 전체를 보고 다시 검사한다.
     (예: 명령창 열기 + 글자 입력 = 사실상 아무 명령이나 실행 가능 → 금지)
  4. 확인한 것과 실행되는 것이 같아야 한다 → 닫을 창, 실행할 앱, 입력할 창을 팝업에 보여 주고 그대로 실행한다.
  5. 애매하면 더 엄격하게 → 모르는 값·형식 오류·너무 긴 값은 금지.
  6. 사용성: '되돌릴 수 있고 데이터가 없어지지 않는 일'은 묻지 않고 바로 실행 + 알림 + 되돌리기.
     확인 팝업은 '데이터 손실 · 밖으로 전송 · 시스템 변경 · AI 착각 의심'일 때만 띄운다.
     (팝업이 잦으면 사람은 읽지 않고 '예'를 누르게 되어 오히려 안전이 약해진다)

[직접 고칠 수 있는 곳] (금지 규칙은 '추가'만 하세요. 줄이면 안전이 약해집니다)
  - RE_FORBIDDEN_SPEECH : 말에 들어 있으면 막을 단어 (입력·단축키·닫기·명령 실행이 있을 때만. 검색·열기만 있으면 통과)
  - RE_OUTWARD_SPEECH   : 말에 들어 있으면 '위험'으로 올릴 단어(메시지 전송 등)
  - RISKY_APP_WORDS     : 실행하면 '위험'(팝업 2번)으로 올릴 앱 이름 조각
  - SAFE_HOTKEYS        : 팝업 없이 바로 누를 단축키 (되돌리기 쉬운 것만 추가)
  - SHELL_READONLY      : PowerShell에서 허용하는 '조회용' 명령
  - HOTKEY_FORBIDDEN / HOTKEY_DANGER : 단축키 등급
"""
import re
import difflib
import ipaddress
import urllib.parse
from pathlib import Path

# ----------------------------------------------------------------------
# 등급
# ----------------------------------------------------------------------
LEVELS = ["safe", "caution", "danger", "forbidden"]
LEVEL_KO = {"safe": "안전", "caution": "주의", "danger": "위험", "forbidden": "금지"}


def max_level(a, b):
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


# 동작 종류별 '최소' 등급. AI가 더 낮게 말해도 이 값 아래로는 내려가지 않습니다.
ACTION_BASE_LEVEL = {
    "open_app": "safe",
    "open_url": "safe",
    "web_search": "safe",
    "media_key": "safe",
    "open_folder": "safe",
    "screenshot": "safe",
    "close_app": "caution",     # 저장 안 한 내용이 사라질 수 있음
    "type_text": "safe",        # 말한 그대로·200자 이하·Enter 없음일 때만 안전. 아니면 아래 규칙이 올림
    "press_hotkey": "safe",     # SAFE_HOTKEYS(복사·붙여넣기·새 탭 등)만 안전. 그 외는 아래 규칙이 '주의' 이상으로 올림
    "lock_screen": "safe",      # 다시 로그인하면 그대로 (데이터 손실 없음)
    "shell": "danger",          # PowerShell 직접 실행은 항상 '위험' 이상 (그리고 조회 명령만 허용)
}
# 실제로 무언가를 '바꾸는' 동작. 말에 위험한 단어가 있을 때 차단 대상은 이것들뿐 (검색·열기는 통과)
CHANGE_TYPES = {"close_app", "type_text", "press_hotkey", "shell"}
SAFE_TEXT_LEN = 200      # 이보다 긴 받아쓰기는 확인 팝업

MAX_ACTIONS = 5          # 한 번에 실행할 수 있는 동작 수. 넘으면 '잘라서 실행'하지 않고 전체 취소
MAX_TEXT = 500           # type_text 최대 글자 수. 넘으면 금지 (몰래 잘라서 실행하지 않음)

# 동작별 허용 필드와 (종류, 최대 길이). 여기에 없는 필드는 버립니다. ('_'로 시작하는 내부 필드 위조 방지)
FIELDS = {
    "open_app": {"name": (str, 60), "candidates": (list, 60)},
    "open_url": {"url": (str, 2048)},
    "web_search": {"query": (str, 200)},
    "media_key": {"key": (str, 20), "count": (int, 25)},
    "open_folder": {"path": (str, 260)},
    "screenshot": {},
    "close_app": {"name": (str, 60)},
    "type_text": {"text": (str, MAX_TEXT)},
    "press_hotkey": {"keys": (str, 60)},
    "lock_screen": {},
    "shell": {"command": (str, 500)},
}
REQUIRED_FIELD = {"open_app": "name", "open_url": "url", "web_search": "query", "media_key": "key",
                  "open_folder": "path", "close_app": "name", "type_text": "text",
                  "press_hotkey": "keys", "shell": "command"}
MEDIA_KEY_NAMES = {"volume_up", "volume_down", "mute", "play_pause", "next", "prev"}

# ----------------------------------------------------------------------
# 1) 말(인식된 문장) 자체를 보는 필터
# ----------------------------------------------------------------------
# 이 단어가 들어간 요청은 '바꾸는 동작'(CHANGE_TYPES)이 있으면 통째로 '금지'. (삭제·포맷·종료·설치·보안 해제·돈·개인정보)
# 검색·열기만 있는 요청("파이썬 설치 방법 검색해줘")은 아무것도 바꾸지 않으므로 통과 → speech_gate() 참고
RE_FORBIDDEN_SPEECH = re.compile(
    r"삭제|지워|지우|제거|포맷|초기화|공장\s*(초기|설정)|파티션|재부팅|리부팅|다시\s*시작해|"
    r"(컴퓨터|pc|피씨|윈도우|윈도|전원|노트북|시스템)\s*(을|를)?\s*(꺼|끄|종료)|강제\s*종료|"
    r"레지스트리|비밀\s*번호|패스워드|암호(?!화)|인증\s*번호|otp|주민\s*(등록)?\s*번호|계좌|카드\s*번호|"
    r"송금|이체|결제|구매해|구입해|주문해|"
    r"설치|깔아|언인스톨|다운\s*받|내려\s*받|다운로드\s*(받|해)|"
    r"덮어\s*(써|쓰)|휴지통\s*(을|를)?\s*비|"
    r"(보안|백신|방화벽|디펜더|defender|바이러스\s*검사)\s*(을|를)?\s*(꺼|끄|해제|중지|비활성)|"
    r"관리자\s*권한|권한\s*(변경|상승|바꿔)|"
    r"\bdelete\b|\bformat\b|\bshutdown\b|\breboot\b|\buninstall\b|\binstall\b|\bpassword\b",
    re.IGNORECASE)

# 이 단어가 있으면 글자 입력/단축키 동작을 '위험'으로 올림 (메시지 전송·게시처럼 밖으로 나가는 일)
RE_OUTWARD_SPEECH = re.compile(
    r"보내|전송|답장|게시|포스팅|업로드|공유해|댓글|메일\s*(써|작성)|카톡\s*(해|보내)|문자\s*(해|보내)|send|post",
    re.IGNORECASE)

# '방금 거 되돌려줘' 같은 되돌리기 요청
RE_UNDO_SPEECH = re.compile(
    r"^(방금|마지막|아까|직전)?\s*(거|것|작업|명령|실행한\s*거)?\s*(을|를|은|는)?\s*"
    r"(되돌려|원래대로|실행\s*취소|취소|복구|undo)\s*(해\s*줘|해\s*주세요|해|줘|주세요|줄래)?$",
    re.IGNORECASE)


def check_speech(spoken):
    """문장 전체를 보고 금지면 이유를 돌려줌. 아니면 None."""
    m = RE_FORBIDDEN_SPEECH.search(spoken or "")
    if m:
        return f"말에 위험한 단어('{m.group(0)}')가 있어 전체를 실행하지 않습니다"
    return None


def speech_gate(spoken, actions):
    """말에 위험한 단어가 있고, 계획에 '바꾸는 동작'이나 위험한 앱 실행이 있으면 차단 이유를 돌려줌.
    검색·사이트/폴더/일반 앱 열기·볼륨·캡처·잠금만 있으면 None (아무것도 바꾸지 않으므로)."""
    why = check_speech(spoken)
    if not why:
        return None
    for a in actions:
        if a.get("type") in CHANGE_TYPES:
            return why
        if a.get("type") == "open_app" and is_risky_app(a.get("name"), *(a.get("candidates") or [])):
            return why
    return None


def is_undo_request(spoken):
    t = re.sub(r"[.!?,~]+", " ", spoken or "").strip()
    return bool(RE_UNDO_SPEECH.match(t))


# ----------------------------------------------------------------------
# 2) 입력값 정리 (AI가 준 JSON을 그대로 믿지 않음)
# ----------------------------------------------------------------------
def sanitize_action(raw):
    """AI가 준 동작 1개를 허용된 필드만 남겨 정리. (정리된 동작, 오류문) 반환. 오류문이 있으면 금지."""
    if not isinstance(raw, dict):
        return {"type": "?"}, "동작 형식이 올바르지 않습니다"
    atype = raw.get("type")
    if atype not in ACTION_BASE_LEVEL:
        return {"type": str(atype)[:30]}, f"지원하지 않는 동작 종류({str(atype)[:30]})"
    clean = {"type": atype}
    lv = raw.get("level")
    if lv in LEVELS:
        clean["level"] = lv
    for field, (kind, limit) in FIELDS[atype].items():
        if field not in raw or raw[field] is None:
            continue
        v = raw[field]
        if kind is str:
            if not isinstance(v, (str, int, float)):
                return clean, f"{field} 값 형식 오류"
            v = str(v) if field == "text" else str(v).strip()   # 입력 글자는 줄바꿈(Enter)까지 그대로 검사
            if len(v) > limit:
                return clean, f"{field} 값이 너무 깁니다({len(v)}자, 최대 {limit}자)"
        elif kind is int:
            try:
                v = int(v)
            except (TypeError, ValueError):
                return clean, f"{field} 값이 숫자가 아닙니다"
            if not 1 <= v <= limit:
                return clean, f"{field} 값 범위 초과(1~{limit})"
        elif kind is list:
            if not isinstance(v, list):
                v = [v]
            v = [str(x).strip()[:limit] for x in v if str(x).strip()][:5]
        clean[field] = v
    need = REQUIRED_FIELD.get(atype)
    if need and not str(clean.get(need, "")).strip():
        return clean, f"필수 값({need})이 비어 있습니다"
    if atype == "media_key" and clean.get("key") not in MEDIA_KEY_NAMES:
        return clean, f"알 수 없는 미디어 키: {clean.get('key')}"
    if atype == "press_hotkey":
        steps, err = parse_hotkey(clean["keys"])
        if err:
            return clean, err
        clean["keys"] = ", ".join("+".join(s) for s in steps)   # 검사한 그대로 실행되도록 표준 형태로 고정
    return clean, None


# ----------------------------------------------------------------------
# 3) 동작별 검사
# ----------------------------------------------------------------------
def _norm(s):
    return re.sub(r"[\s\-_.()·,:]+", "", str(s)).lower()


# --- 앱 실행 ---------------------------------------------------------
# 실행 자체는 무해해도, 열린 뒤 글자 입력과 합쳐지면 무엇이든 실행할 수 있는 '관리 도구'들
RISKY_APP_WORDS = [
    "cmd", "명령프롬프트", "commandprompt", "powershell", "pwsh", "terminal", "터미널",
    "regedit", "레지스트리", "registry", "gpedit", "그룹정책", "grouppolicy", "secpol", "로컬보안정책",
    "mmc", "diskmgmt", "디스크관리", "diskmanagement", "diskpart", "msconfig", "시스템구성",
    "systemconfiguration", "servicesmsc", "compmgmt", "컴퓨터관리", "computermanagement",
    "taskschd", "작업스케줄러", "taskscheduler", "devmgmt", "장치관리자", "devicemanager",
    "cleanmgr", "디스크정리", "diskcleanup", "rstrui", "시스템복원", "systemrestore", "recovery",
    "복구드라이브", "wsl", "ubuntu", "bash", "windows보안", "windowssecurity", "defender",
    "방화벽", "firewall", "taskmgr", "작업관리자", "taskmanager", "제어판", "controlpanel",
    "installer", "setup", "uninstall", "설치", "제거",
]
# 시작 메뉴에 없을 때 이름으로 바로 실행해도 되는 기본 프로그램 (그 외 이름 실행은 허용 안 함)
SAFE_EXE = {"notepad", "calc", "mspaint", "write", "snippingtool", "charmap", "magnify", "osk"}


def is_risky_app(*names):
    joined = " ".join(_norm(n) for n in names if n)
    return next((w for w in RISKY_APP_WORDS if w in joined), None)


def check_open_app(a):
    out = []
    info = a.get("_app") or {}
    word = is_risky_app(a.get("name"), *(a.get("candidates") or []), info.get("name"), info.get("appid"),
                        info.get("path"))
    if word:
        out.append(("danger", f"명령창·시스템 관리 도구일 수 있음('{word}')"))
    if info.get("kind") == "exe" and Path(info.get("path", "")).stem.lower() not in SAFE_EXE:
        out.append(("forbidden", "허용되지 않은 프로그램 직접 실행"))
    if info and info.get("score", 1.0) < 0.8:
        out.append(("caution", f"말한 이름('{a.get('name')}')과 찾은 앱('{info.get('name')}')이 정확히 같지 않음"))
    return out


# --- 웹 주소 ---------------------------------------------------------
# 웹 페이지를 '여는 것'은 브라우저 안에서 보기만 하므로 바로 실행. 가짜 주소·파일 내려받기 주소만 확인/차단.
RISKY_DOWNLOAD_EXT = (".exe", ".msi", ".msix", ".appx", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".js",
                      ".jse", ".wsf", ".scr", ".jar", ".reg", ".lnk", ".hta", ".dll", ".iso", ".img",
                      ".zip", ".7z", ".rar", ".apk")


def check_url(url):
    out = []
    if not re.match(r"^https?://", url, re.IGNORECASE):
        return [("forbidden", "http/https 주소만 열 수 있습니다")]
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    if not host:
        return [("forbidden", "주소에 사이트 이름이 없습니다")]
    if "@" in p.netloc:
        return [("forbidden", "주소에 '@'가 있어 가짜 사이트일 수 있습니다")]
    if urllib.parse.unquote(p.path).lower().endswith(RISKY_DOWNLOAD_EXT):
        return [("forbidden", "실행/압축 파일을 내려받는 주소입니다")]
    try:
        ipaddress.ip_address(host)
        out.append(("caution", f"사이트 이름 대신 IP 주소({host})"))
    except ValueError:
        pass
    if "xn--" in host or not host.isascii():
        out.append(("caution", f"비슷하게 생긴 가짜 주소일 수 있음({host})"))
    return out


# --- 개인정보/명령어처럼 보이는 글자 ------------------------------------
# 실제 '값'처럼 보이는 것 (검색어·입력 글자 모두 차단)
RE_SENSITIVE_VALUE = re.compile(
    r"\d{6}\s*-\s*[1-4]\d{6}|\b\d{6}[1-4]\d{6}\b|"              # 주민등록번호 형태
    r"\b(?:\d{4}[- ]?){3}\d{4}\b|"                              # 카드번호 형태
    r"\bpw\s*[:=]|\bsk-[A-Za-z0-9_\-]{10,}|\b[A-Za-z0-9_\-]{32,}\b",   # 비밀번호 표기·API 키/토큰 형태
    re.IGNORECASE)
# 입력 글자에는 '비밀번호' 같은 단어도 차단 (검색어 "비밀번호 바꾸는 법"은 허용)
RE_SENSITIVE_TEXT = re.compile(
    RE_SENSITIVE_VALUE.pattern + r"|비밀\s*번호|패스워드|password|passwd|암호(?!화)",   # '암호화폐'는 제외
    re.IGNORECASE)
RE_COMMAND_TEXT = re.compile(
    r"powershell|pwsh|cmd(\.exe)?\s*/[ck]|\biex\b|invoke-|remove-item|\brm\s+-|\bdel\s+[/\w]|"
    r"format\s+[a-z]:|shutdown|reg(\.exe)?\s+(add|delete)|\bcurl\s|\bwget\s|\|\s*(sh|bash|iex)\b|"
    r"net\s+user|start-process|msiexec|https?://\S+\.(exe|msi|bat|ps1|cmd|vbs|scr)\b",
    re.IGNORECASE)


def check_text(text):
    out = []
    if RE_SENSITIVE_TEXT.search(text):
        out.append(("forbidden", "비밀번호·주민번호·카드번호·키처럼 보이는 내용"))
    if RE_COMMAND_TEXT.search(text):   # 명령창에는 원래 입력이 막혀 있으므로 금지 대신 '위험'(팝업 2번)
        out.append(("danger", "명령어처럼 보이는 글자"))
    if "\n" in text or "\r" in text:
        out.append(("danger", "줄바꿈(Enter)이 들어 있어 메시지 전송·명령 실행이 될 수 있음"))
    if len(text) > SAFE_TEXT_LEN:
        out.append(("caution", f"긴 글자 입력({len(text)}자)"))
    return out


# --- 단축키 -----------------------------------------------------------
KEY_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "컨트롤": "ctrl", "del": "delete", "esc": "escape",
    "return": "enter", "엔터": "enter", "win": "windows", "window": "windows", "cmd": "windows",
    "super": "windows", "meta": "windows", "윈도우": "windows", "option": "alt", "알트": "alt",
    "시프트": "shift", "pgup": "page up", "pageup": "page up", "pgdn": "page down",
    "pagedown": "page down", "ins": "insert", "bksp": "backspace", "백스페이스": "backspace",
    "prtsc": "print screen", "printscreen": "print screen", "spacebar": "space", "스페이스": "space",
    "탭": "tab", "삭제": "delete", "arrowup": "up", "arrowdown": "down", "arrowleft": "left",
    "arrowright": "right",
}
MODIFIERS = ["ctrl", "shift", "alt", "windows"]
VALID_KEYS = (set("abcdefghijklmnopqrstuvwxyz0123456789") | {f"f{i}" for i in range(1, 25)} | {
    "enter", "tab", "escape", "delete", "backspace", "space", "up", "down", "left", "right", "home", "end",
    "page up", "page down", "insert", "print screen", ".", "/", ";", "'", "[", "]", "-", "=", "`", "\\"})

# 절대 누르지 않을 단축키
HOTKEY_FORBIDDEN = {
    "ctrl+alt+delete": "보안 화면 호출",
    "shift+delete": "휴지통을 거치지 않는 영구 삭제",
    "windows+r": "실행 창(아무 프로그램이나 실행 가능)",
    "windows+x": "전원·관리 메뉴",
}
# 누르기 전에 '위험'(팝업 2번)으로 확인할 단축키
HOTKEY_DANGER = {
    "alt+f4": "창 닫기(바탕화면이면 컴퓨터 종료 창)", "delete": "선택한 것 삭제",
    "ctrl+d": "탐색기에서 삭제", "enter": "메시지 전송·명령 실행이 될 수 있음",
    "ctrl+enter": "메시지 전송이 될 수 있음", "ctrl+s": "파일 저장(덮어쓰기)",
    "ctrl+shift+s": "다른 이름 저장(덮어쓰기)", "ctrl+w": "탭·창 닫기(저장 안 된 내용 손실)",
    "ctrl+shift+w": "창 닫기", "ctrl+q": "프로그램 종료", "ctrl+shift+escape": "작업 관리자",
    "ctrl+shift+delete": "브라우저 기록 삭제 창",
}
# 팝업 없이 바로 누르는 단축키: 보기·이동·복사처럼 아무것도 지우지 않거나, Ctrl+Z로 쉽게 되돌릴 수 있는 것만.
# 여기 없는 단축키는 '주의'(팝업 1번). 넣기 전에 '잘못 눌려도 잃는 게 없나?'를 확인하세요.
SAFE_HOTKEYS = {
    "ctrl+c", "ctrl+v", "ctrl+a", "ctrl+z", "ctrl+y", "ctrl+f", "ctrl+t", "ctrl+shift+t", "ctrl+tab",
    "ctrl+shift+tab", "ctrl+l", "ctrl+=", "ctrl+-", "ctrl+0", "alt+left", "alt+right", "alt+tab",
    "f5", "f11", "escape", "up", "down", "left", "right", "page up", "page down", "home", "end",
    "windows", "windows+d", "windows+e", "windows+up", "windows+down", "windows+left", "windows+right",
    "windows+shift+s", "windows+v", "windows+a", "windows+n", "windows+l", "print screen",
}


def parse_hotkey(keys):
    """'Ctrl + Shift+S, enter' → [['ctrl','shift','s'], ['enter']] 처럼 표준화. (단계 목록, 오류문)"""
    steps = []
    for step in str(keys).split(","):
        parts = [re.sub(r"\s+", " ", p.strip().lower()) for p in step.split("+")]
        parts = [KEY_ALIASES.get(p.replace(" ", ""), KEY_ALIASES.get(p, p)) for p in parts if p]
        if not parts:
            continue
        if any(p not in VALID_KEYS and p not in MODIFIERS for p in parts):
            bad = [p for p in parts if p not in VALID_KEYS and p not in MODIFIERS]
            return [], f"알 수 없는 키 이름: {bad}"
        mods = [m for m in MODIFIERS if m in parts]
        normal = [p for p in parts if p not in MODIFIERS]
        if len(normal) > 1 or len(parts) > 4:
            return [], "한 번에 누를 수 없는 키 조합"
        steps.append(mods + normal)
    if not steps:
        return [], "단축키가 비어 있습니다"
    if len(steps) > 3:
        return [], "단축키를 연속으로 너무 많이 누릅니다(최대 3번)"
    return steps, None


def check_hotkey(keys):
    out = []
    steps, err = parse_hotkey(keys)
    if err:
        return [("forbidden", err)]
    combos = ["+".join(s) for s in steps]
    for c in combos:
        if c in HOTKEY_FORBIDDEN:
            out.append(("forbidden", f"{c}: {HOTKEY_FORBIDDEN[c]}"))
        elif c in HOTKEY_DANGER:
            out.append(("danger", f"{c}: {HOTKEY_DANGER[c]}"))
    if "ctrl+a" in combos and any(c in ("delete", "backspace", "ctrl+x") for c in combos):
        out.append(("danger", "전체 선택 후 지우기"))
    if not out and any(c not in SAFE_HOTKEYS for c in combos):
        out.append(("caution", "자주 쓰는 안전 단축키 목록에 없는 키"))
    return out


# --- 폴더 -------------------------------------------------------------
FOLDER_ALIAS = {"다운로드": "Downloads", "downloads": "Downloads", "바탕화면": "Desktop", "desktop": "Desktop",
                "문서": "Documents", "documents": "Documents", "사진": "Pictures", "pictures": "Pictures",
                "음악": "Music", "music": "Music", "동영상": "Videos", "videos": "Videos"}


def resolve_folder(raw):
    raw = str(raw).strip()
    key = re.sub(r"\s+", "", raw).lower().replace("폴더", "")
    if key in FOLDER_ALIAS:
        return Path.home() / FOLDER_ALIAS[key]
    return Path(raw)


def check_folder(raw):
    raw = str(raw).strip()
    if raw.startswith(("\\\\", "//")):
        return [("forbidden", "네트워크 경로는 열지 않습니다")]
    p = resolve_folder(raw)
    if not p.is_absolute():
        return [("forbidden", f"알 수 없는 폴더 이름: {raw}")]
    try:
        p.resolve().relative_to(Path.home().resolve())
        return []
    except (ValueError, OSError):
        return [("caution", f"내 사용자 폴더 밖의 경로: {p}")]


# --- 앱 닫기 ----------------------------------------------------------
PROTECTED_PROCESSES = {"explorer", "winlogon", "csrss", "svchost", "system", "lsass",
                       "services", "wininit", "smss", "dwm", "taskmgr", "탐색기",
                       "컴퓨터", "pc", "피씨", "윈도우", "윈도", "시스템", "전원", "노트북", "windows",
                       "python", "pythonw", "py", "ollama", "searchhost", "startmenuexperiencehost",
                       "shellexperiencehost", "lockapp", "logonui", "consent", "securityhealthsystray"}


def check_close(a):
    name = str(a.get("name", "")).strip().lower()
    if len(_norm(name)) < 2 or _norm(name) in PROTECTED_PROCESSES:
        return [("forbidden", "보호된 시스템 프로그램이거나 이름이 너무 짧습니다")]
    info = a.get("_close")
    if info is None:
        return []
    wins = info.get("windows", [])
    out = []
    exes = {w["exe"] for w in wins}
    if any(e in PROTECTED_PROCESSES for e in exes):
        out.append(("forbidden", "보호된 시스템 프로그램 창이 포함됨"))
    if len(exes) > 2:   # 같은 프로그램의 창 여러 개(크롬 창 6개 등)는 괜찮고, 서로 다른 프로그램이 섞이면 애매함
        out.append(("forbidden", f"서로 다른 프로그램 {len(exes)}개가 해당됩니다. 더 정확히 말해 주세요"))
    elif len(wins) > 5:
        out.append(("caution", f"창 {len(wins)}개를 한꺼번에 닫음"))
    if any(w["title"].startswith("*") or "●" in w["title"] or "저장되지 않" in w["title"] for w in wins):
        out.append(("danger", "저장하지 않은 내용이 있을 수 있음"))
    return out


# --- PowerShell: '조회용' 명령만 허용 (화이트리스트) ---------------------
SHELL_READONLY = {
    # 정보 조회만 하는 명령 (바꾸는 명령은 넣지 마세요)
    "get-date", "get-netipaddress", "get-netadapter", "get-netipconfiguration", "get-computerinfo",
    "get-process", "get-service", "get-volume", "get-psdrive", "get-ciminstance", "get-timezone",
    "get-culture", "get-uptime", "get-hotfix", "get-printer", "get-pnpdevice", "get-netconnectionprofile",
    "get-physicaldisk", "get-disk", "get-childitem", "get-item", "get-location", "get-host",
    "test-connection", "test-netconnection", "resolve-dnsname",
    "measure-object", "select-object", "sort-object", "where-object", "group-object",
    "format-table", "format-list", "format-wide", "out-string", "write-output",
    "ipconfig", "hostname", "whoami", "systeminfo", "ping", "tracert", "nslookup", "getmac", "tasklist",
}
_PS_VERBS = ("add|approve|assert|backup|block|build|checkpoint|clear|close|compare|complete|compress|confirm|"
             "connect|convert|convertfrom|convertto|copy|debug|deny|deploy|disable|disconnect|dismount|edit|"
             "enable|enter|exit|expand|export|find|foreach|format|get|grant|group|hide|import|initialize|"
             "install|invoke|join|limit|lock|measure|merge|mount|move|new|open|optimize|out|ping|pop|"
             "protect|publish|push|read|receive|redo|register|remove|rename|repair|request|reset|resize|"
             "resolve|restart|restore|resume|revoke|save|search|select|send|set|show|skip|sort|split|start|"
             "step|stop|submit|suspend|switch|sync|tee|test|trace|unblock|undo|uninstall|unlock|unprotect|"
             "unpublish|unregister|update|use|wait|watch|where|write")
RE_PS_CMDLET = re.compile(rf"\b(?:{_PS_VERBS})-[a-z][a-z0-9]*\b", re.IGNORECASE)
SHELL_BANNED_SYNTAX = [
    (r"`", "백틱(글자 숨기기에 쓰임)"), (r"[<>]", "파일로 내보내기(>)"), (r"&", "다른 명령 호출(&)"),
    (r"::", ".NET 직접 호출(::)"), (r"\.\s*[A-Za-z_]\w*\s*\(", "메서드 호출(.Delete() 등)"),
    (r"(?i)env:", "환경변수(비밀 값이 있을 수 있음)"), (r"(?i)-enc", "암호화된 명령"),
    (r"(?i)ipconfig\s*/(release|renew|flushdns|registerdns)", "네트워크 설정 변경"),
    (r"(?i)\b(foreach-object|invoke-\w+|start-\w+)\b", "명령 실행 도구"),
]


def check_shell(cmd):
    from_forbidden = [rx.pattern for rx in FORBIDDEN_SHELL_RE if rx.search(cmd)]
    if from_forbidden:
        return [("forbidden", f"금지된 명령 패턴 포함: {from_forbidden[0]}")]
    for pat, why in SHELL_BANNED_SYNTAX:
        if re.search(pat, cmd):
            return [("forbidden", f"허용하지 않는 문법: {why}")]
    for tok in RE_PS_CMDLET.findall(cmd):
        if tok.lower() not in SHELL_READONLY:
            return [("forbidden", f"조회용이 아닌 명령: {tok}")]
    # 각 구간(| ; { } ( ) 뒤)의 첫 단어가 허용 목록에 있어야 함 (별칭 rm, kill 등 차단)
    for seg in re.split(r"[|;{}()\n]|\$\(", cmd):
        seg = re.sub(r"^\s*\$\w+\s*=\s*", "", seg).strip()
        if not seg:
            continue
        first = seg.split()[0].lower()
        if first.startswith(("$", "-", "'", '"')) or re.fullmatch(r"[\d.,]+", first):
            continue
        if re.fullmatch(r"(\.[a-z_]\w*)+", first):   # (Get-Date).Year 같은 '값 읽기'는 허용
            continue
        if first.removesuffix(".exe") not in SHELL_READONLY:
            return [("forbidden", f"허용 목록에 없는 명령: {first}")]
    return []


# 이 패턴이 들어간 PowerShell 명령은 무조건 '금지'. (줄이지 말고 추가만 하세요)
FORBIDDEN_SHELL = [
    r"remove-item", r"\brm\b", r"\bdel\b", r"\berase\b", r"\brmdir\b", r"\brd\b",
    r"format-volume", r"\bformat\b", r"diskpart", r"\bcipher\b", r"clear-disk",
    r"\breg(\.exe)?\s+(add|delete|import)", r"set-itemproperty.*hkl?m|set-itemproperty.*hkcu",
    r"\bnet\s+user\b", r"\bnet\s+localgroup\b", r"bcdedit", r"takeown", r"icacls",
    r"set-executionpolicy", r"invoke-expression", r"\biex\b",
    r"invoke-webrequest", r"\biwr\b", r"\bcurl\b", r"\bwget\b", r"downloadstring",
    r"downloadfile", r"start-bitstransfer", r"-enc(odedcommand)?\b",
    r"\bshutdown\b", r"stop-computer", r"restart-computer",
    r"schtasks", r"new-service", r"\bsc(\.exe)?\s+(delete|create)", r"vssadmin",
    r"set-mppreference", r"disable-.*defender", r"wmic.*delete",
    r"stop-process", r"\btaskkill\b", r"\bkill\b",
    # --- 추가: 덮어쓰기·설치·네트워크·로그 지우기·권한 상승 등 ---
    r"set-content", r"add-content", r"out-file", r"clear-content", r"move-item", r"copy-item",
    r"rename-item", r"new-item", r"\bri\b", r"\bmi\b", r"\bcpi\b", r"\bni\b", r"\bspps\b", r"\bsaps\b",
    r"invoke-restmethod", r"\birm\b", r"start-process", r"\bstart\b", r"msiexec", r"winget", r"choco",
    r"install-", r"uninstall-", r"add-mppreference", r"set-netfirewall", r"netsh", r"stop-service",
    r"set-service", r"clear-eventlog", r"wevtutil", r"clear-recyclebin", r"set-acl", r"add-type",
    r"-verb\s+runas", r"invoke-command", r"enter-pssession", r"send-mailmessage", r"get-clipboard",
    r"set-clipboard", r"get-credential", r"convertto-securestring", r"remove-itemproperty",
    r"set-date", r"disable-netadapter", r"\bcmd(\.exe)?\b", r"powershell", r"pwsh", r"wscript", r"cscript",
    r"mshta", r"rundll32", r"regsvr32", r"bitsadmin", r"certutil", r"get-content", r"\bgc\b", r"\bcat\b",
    r"\btype\b", r"select-string",
]
FORBIDDEN_SHELL_RE = [re.compile(p, re.IGNORECASE) for p in FORBIDDEN_SHELL]

# 글자 입력/단축키를 보내면 안 되는 창 (명령창·관리 도구). exe 이름(확장자 없이, 소문자)
INPUT_BLOCKED_EXES = {"cmd", "powershell", "pwsh", "windowsterminal", "wt", "openconsole", "conhost",
                      "regedit", "mmc", "wsl", "bash", "ubuntu", "putty", "mintty", "taskmgr", "msiexec",
                      "rundll32", "consent", "gpedit", "diskpart", "wscript", "cscript", "mshta"}


# ----------------------------------------------------------------------
# 4) 동작 1개 최종 등급
# ----------------------------------------------------------------------
def classify(action):
    """동작 1개의 최종 등급과 이유를 돌려줍니다. (AI의 판단 + 코드의 판단 중 더 엄격한 쪽)"""
    atype = action.get("type")
    if atype not in ACTION_BASE_LEVEL:
        return "forbidden", f"지원하지 않는 동작 종류({atype})"
    need = REQUIRED_FIELD.get(atype)
    if need and not str(action.get(need, "")).strip():
        return "forbidden", f"필수 값({need})이 비어 있습니다"
    level, reasons = ACTION_BASE_LEVEL[atype], []
    claimed = action.get("level")
    if claimed in LEVELS and LEVELS.index(claimed) > LEVELS.index(level):
        level = claimed
        reasons.append(f"AI가 '{LEVEL_KO[claimed]}'으로 판단")

    checks = []
    if atype == "open_app":
        checks = check_open_app(action)
    elif atype == "open_url":
        checks = check_url(str(action.get("url", "")))
    elif atype == "web_search":
        if RE_SENSITIVE_VALUE.search(str(action.get("query", ""))):
            checks = [("forbidden", "개인정보처럼 보이는 내용을 검색(외부로 전송됨)")]
    elif atype == "open_folder":
        checks = check_folder(action.get("path", ""))
    elif atype == "close_app":
        checks = check_close(action)
    elif atype == "type_text":
        checks = check_text(str(action.get("text", "")))
    elif atype == "press_hotkey":
        checks = check_hotkey(str(action.get("keys", "")))
    elif atype == "shell":
        checks = check_shell(str(action.get("command", "")))

    for lv, why in checks:
        if lv == "forbidden":
            return "forbidden", why
        level = max_level(level, lv)
        reasons.append(why)
    return level, "; ".join(reasons)


# ----------------------------------------------------------------------
# 5) 계획 전체(동작 조합)를 보고 다시 검사
# ----------------------------------------------------------------------
def _covered(text, spoken):
    """입력할 글자가 실제로 말한 문장 안에 있는지(오인식 감안해 70% 이상 겹치면 OK)."""
    t, s = _norm(text), _norm(spoken)
    if not t or t in s:
        return True
    sm = difflib.SequenceMatcher(None, t, s)
    matched = sum(b.size for b in sm.get_matching_blocks())
    return matched / len(t) >= 0.7


def classify_plan(actions, spoken, source="fast", confidence=None, min_confidence=0.6, confirm_all=False):
    """[(action, level, reason)] 목록을 돌려줌. 동작 하나하나 + 조합 규칙 + 인식 신뢰도를 모두 반영."""
    items = []
    for a in actions:
        lv, why = classify(a)
        items.append([a, lv, [why] if why else []])

    def bump(item, lv, why):
        if LEVELS.index(lv) > LEVELS.index(item[1]):
            item[1] = lv
        if why not in item[2]:
            item[2].append(why)

    types = [it[0]["type"] for it in items]
    input_items = [it for it in items if it[0]["type"] in ("type_text", "press_hotkey")]

    # (1) 관리 도구/명령창을 열고 거기에 글자·단축키를 보내는 조합 → 금지
    risky_open = any(it[0]["type"] == "open_app" and it[1] in ("danger", "forbidden") for it in items)
    if risky_open and input_items:
        for it in input_items:
            bump(it, "forbidden", "명령창·관리 도구를 열고 자동으로 입력하는 조합")

    # (2) 글자 입력 뒤 Enter 계열 → 위험 (메시지 전송/명령 실행)
    if "type_text" in types:
        first_text = types.index("type_text")
        for it in items[first_text + 1:]:
            if it[0]["type"] == "press_hotkey" and re.search(r"(^|\+|, )enter\b", it[0].get("keys", "")):
                bump(it, "danger", "글자를 입력한 뒤 Enter: 메시지 전송·명령 실행이 될 수 있음")

    # (3) 말에 '보내/전송/게시' 등이 있으면 입력 동작 → 위험
    if RE_OUTWARD_SPEECH.search(spoken or ""):
        for it in input_items:
            bump(it, "danger", "메시지 전송·게시처럼 밖으로 나가는 요청")

    # (4) AI 해석일 때: 말하지 않은 내용을 입력/닫기 하려 하면 → 위험 (AI 착각 대비)
    if source == "llm":
        for it in items:
            a = it[0]
            if a["type"] == "type_text" and not _covered(a.get("text", ""), spoken):
                bump(it, "danger", "말한 문장에 없는 글자를 입력하려 함(AI 착각 가능)")
            if a["type"] == "close_app":
                names = [a.get("name", "")]
                if not any(_covered(n, spoken) for n in names):
                    bump(it, "danger", "말한 문장에 없는 앱을 닫으려 함(AI 착각 가능)")

    # (5) 음성 인식 신뢰도가 낮으면 '바꾸는 동작'(입력·단축키·닫기)만 확인 팝업 (잘못 알아들었을 수 있음)
    #     검색·열기·볼륨은 잘못 알아들어도 잃는 게 없으므로 그냥 실행하고 알림으로 보여 줌
    if confidence is not None and confidence < min_confidence:
        for it in items:
            if it[0]["type"] in CHANGE_TYPES:
                bump(it, "caution", f"음성 인식 신뢰도가 낮음({confidence:.0%})")

    # (6) 사용자가 '모든 동작 확인'을 켰으면 안전도 팝업
    if confirm_all:
        for it in items:
            bump(it, "caution", "설정: 모든 동작 확인(confirm_all)")

    return [(a, lv, "; ".join(r for r in rs if r)) for a, lv, rs in items]
