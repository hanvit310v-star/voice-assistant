# -*- coding: utf-8 -*-
"""
말한 이름을 '실제 대상(창·앱·게임)'에 연결하는 도우미 (순수 계산 + 별칭 파일). 하드웨어·네트워크 없음.

왜 필요한가
  "이터널 리턴 꺼 줘"처럼 한글로 말해도, 실제 창 제목/프로그램 이름은 영어(Eternal Return)인 경우가 많습니다.
  글자가 하나도 겹치지 않아 단순 비교로는 못 찾습니다. 그래서 아래 4가지를 순서대로 씁니다.
    1) 별칭: 내가 알려 준 이름 (aliases.json) + 자주 쓰는 앱·게임 기본 목록  → 가장 정확, 즉시
    2) 정확/부분 일치: 공백·대소문자·기호 무시 (예: '카카오 톡' = '카카오톡')
    3) 발음 비교: 한글을 영어 소리의 '자음 뼈대'로 바꿔 영어 이름과 비교 (예: 이터널 리턴 ≈ Eternal Return)
    4) (voice_agent.py에서) 그래도 애매하면 내 PC의 AI(Ollama)에게 후보 중 고르게 함
  추측으로 찾은 경우에는 항상 사용자에게 보여 주고(확인 팝업), 승인하면 별칭에 저장해 다음부터는 1번으로 즉시 처리합니다.

[직접 고칠 수 있는 곳] aliases.json (말한 이름 → 실제 이름들), 또는 아래 BUILTIN_ALIASES
"""
import difflib
import json
import re
from pathlib import Path

# ----------------------------------------------------------------------
# 기본 별칭: 말한 이름(한글/줄임말) -> 실제 이름(영어 창 제목·프로그램 이름·시작 메뉴 이름)
# 모든 키는 normalize()한 모양(공백·기호 제거, 소문자)으로 비교하므로 '이터널 리턴'과 '이터널리턴'은 같음
# ----------------------------------------------------------------------
BUILTIN_ALIASES = {
    "이터널리턴": ["Eternal Return"], "이리": ["Eternal Return"],
    "롤": ["League of Legends"], "리그오브레전드": ["League of Legends"],
    "발로란트": ["VALORANT"], "배그": ["PUBG", "BATTLEGROUNDS"], "배틀그라운드": ["PUBG", "BATTLEGROUNDS"],
    "오버워치": ["Overwatch"], "마인크래프트": ["Minecraft"], "마크": ["Minecraft"],
    "로블록스": ["Roblox"], "피파": ["FC Online", "FIFA"], "서든어택": ["Sudden Attack"],
    "스팀": ["Steam"], "디스코드": ["Discord"], "슬랙": ["Slack"], "줌": ["Zoom"], "노션": ["Notion"],
    "스포티파이": ["Spotify"], "넷플릭스": ["Netflix"], "트위치": ["Twitch"], "오베에스": ["OBS Studio", "obs64"],
    "포토샵": ["Photoshop"], "일러스트레이터": ["Illustrator"], "프리미어": ["Premiere Pro"], "피그마": ["Figma"],
    "카톡": ["카카오톡", "KakaoTalk"], "카카오톡": ["KakaoTalk"],
    "크롬": ["Chrome", "Google Chrome"], "엣지": ["Edge", "Microsoft Edge", "msedge"],
    "파이어폭스": ["Firefox"], "웨일": ["Whale", "Naver Whale"],
    "레이저코텍스": ["Razer Cortex"], "레이저시냅스": ["Razer Synapse"],
    "클로드": ["Claude"], "챗지피티": ["ChatGPT"], "비주얼스튜디오코드": ["Visual Studio Code", "Code"],
    "브이에스코드": ["Visual Studio Code", "Code"], "엔비디아": ["NVIDIA"],
    "디코": ["Discord"], "한글": ["Hwp", "한글"], "탐색기": ["File Explorer", "explorer"], "캡처도구": ["Snipping Tool"],
    "원노트": ["OneNote"], "팀즈": ["Teams", "Microsoft Teams"], "라인": ["LINE"], "텔레그램": ["Telegram"],
    "팟플레이어": ["PotPlayer"], "곰플레이어": ["GOM Player"], "반디집": ["Bandizip"], "알집": ["ALZip"],
    "에픽게임즈": ["Epic Games Launcher"], "배틀넷": ["Battle.net"], "유튜브뮤직": ["YouTube Music"],
}


def normalize(s):
    """공백·기호를 없애고 소문자로 (예: 'Eternal-Return' == 'eternal return')."""
    return re.sub(r"[\s\-_.()·,:'\"!?\[\]{}]+", "", str(s)).lower()


# ----------------------------------------------------------------------
# 발음 비교: '자음 뼈대'
#   한글/영어 모두 모음을 버리고 비슷한 소리끼리 같은 글자로 묶는다 (예: ㅂ·p·f·v → p, ㄹ·l·r → l)
# ----------------------------------------------------------------------
_INITIAL = "k k n t t l m p p s s - s s s k t p h"      # ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ ('-' = 소리 없음)
_FINAL = ["", "k", "k", "k", "n", "n", "n", "t", "l", "l", "m", "l", "l", "l", "p", "l", "m", "p", "p", "t", "t",
          "n", "t", "t", "k", "t", "p", "t"]
_INITIAL = _INITIAL.split()


def korean_skeleton(text):
    out = []
    for ch in str(text):
        if "가" <= ch <= "힣":
            code = ord(ch) - 0xAC00
            ini, fin = code // 588, code % 28
            if _INITIAL[ini] != "-":
                out.append(_INITIAL[ini])
            out.append(_FINAL[fin])
        elif ch.isascii() and ch.isalpha():
            out.append(english_skeleton(ch))
    return _collapse("".join(out))


def english_skeleton(text):
    s = str(text).lower()
    for a, b in (("ph", "p"), ("th", "t"), ("ch", "s"), ("sh", "s"), ("ck", "k"), ("tion", "sn"), ("ng", "n"),
                 ("qu", "k"), ("x", "ks")):
        s = s.replace(a, b)
    table = {"b": "p", "p": "p", "f": "p", "v": "p", "d": "t", "t": "t", "g": "k", "k": "k", "q": "k", "c": "k",
             "j": "s", "z": "s", "s": "s", "r": "l", "l": "l", "m": "m", "n": "n", "h": "h"}
    return _collapse("".join(table.get(c, "") for c in s))


def _collapse(s):
    return re.sub(r"(.)\1+", r"\1", s)       # 같은 글자 연속은 하나로


def has_hangul(s):
    return bool(re.search(r"[가-힣]", str(s)))


def phonetic_score(spoken, name):
    """한글로 말한 이름(spoken)과 영어 이름(name)이 '비슷하게 들리는'정도 0~1. 뼈대가 너무 짧으면 0."""
    a = korean_skeleton(spoken) if has_hangul(spoken) else english_skeleton(spoken)
    b = korean_skeleton(name) if has_hangul(name) else english_skeleton(name)
    if len(a) < 3 or len(b) < 3:
        return 0.0
    sm = difflib.SequenceMatcher(None, a, b)
    ratio = sm.ratio()
    if len(b) > len(a):           # 창 제목에 'Eternal Return - Steam'처럼 단어가 더 붙은 경우: 말한 부분이 얼마나 들어 있나
        covered = sum(m.size for m in sm.get_matching_blocks()) / len(a)
        ratio = max(ratio, covered * 0.9)
    return round(ratio, 3)


def text_score(spoken, name):
    """글자 비교 점수 (공백·대소문자·기호 무시). 같으면 1, 한쪽이 다른 쪽에 들어 있으면 0.9 근처."""
    x, y = normalize(spoken), normalize(name)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    if min(len(x), len(y)) >= 2 and (x in y or y in x):
        return 0.9 - min(abs(len(x) - len(y)), 20) * 0.005
    return round(difflib.SequenceMatcher(None, x, y).ratio() * 0.85, 3)


# ----------------------------------------------------------------------
# 별칭 파일 (aliases.json): {"이터널 리턴": ["Eternal Return"], ...}  내가 직접 고칠 수 있음
# ----------------------------------------------------------------------
def load_aliases(path):
    table = {normalize(k): list(v) for k, v in BUILTIN_ALIASES.items()}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else {}
        for k, v in (data or {}).items():
            if isinstance(v, str):
                v = [v]
            if isinstance(v, list):
                table[normalize(k)] = [str(x) for x in v if str(x).strip()] + table.get(normalize(k), [])
    except Exception:
        pass
    return table


def save_alias(path, spoken, real_name):
    """말한 이름 -> 실제 이름을 aliases.json에 추가 (이미 있으면 그대로). 이름 길이 제한으로 엉뚱한 값 방지."""
    spoken, real_name = str(spoken).strip()[:40], str(real_name).strip()[:80]
    if len(normalize(spoken)) < 2 or not real_name:
        return False
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    names = data.get(spoken, [])
    if isinstance(names, str):
        names = [names]
    if real_name in names:
        return False
    data[spoken] = names + [real_name]
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def rank(spoken, names, aliases=None):
    """names(실제 이름 목록)를 말한 이름과 비슷한 순서로. [(점수, 이름, 이유)] 내림차순.
    이유: 'alias'(별칭) / 'text'(글자) / 'sound'(발음)"""
    alias_names = (aliases or {}).get(normalize(spoken), [])
    out = []
    for n in names:
        best = (text_score(spoken, n), "text")
        for an in alias_names:
            s = text_score(an, n)
            if s > best[0] or (s == best[0] and s >= 0.9):
                best = (max(s, 0.97) if s >= 0.9 else s, "alias")
        # 발음 비교는 '영어 이름'에만 (한글 제목끼리는 글자 비교로 충분하고, 긴 한글 제목이 우연히 비슷하게 잡히는 것 방지)
        if best[0] < 0.9 and has_hangul(spoken) and not has_hangul(n) and len(normalize(n)) <= 40:
            ps = phonetic_score(spoken, n) * 0.89    # 발음 점수는 확실한 일치(0.9~)보다 낮게
            if ps > best[0]:
                best = (round(ps, 3), "sound")
        out.append((best[0], n, best[1]))
    out.sort(key=lambda x: -x[0])
    return out
