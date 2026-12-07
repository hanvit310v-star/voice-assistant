# -*- coding: utf-8 -*-
"""
'Windows 시작 시 자동 실행' 켜기/끄기.

원리: 윈도우에는 '로그인하면 이 프로그램을 켜 주세요' 목록이 있습니다. (레지스트리의 Run 항목)
  - 위치: HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run  (관리자 권한 불필요, 내 계정에만 적용)
  - 이 프로그램은 항목 1개(VoiceAgentAssistant)만 추가/삭제합니다. 다른 항목은 건드리지 않습니다.
  - 확인/끄기는 Windows 설정 > 앱 > 시작 프로그램, 또는 작업 관리자 > 시작 앱 에서도 할 수 있습니다.
  - 검은 콘솔 창이 뜨지 않도록 pythonw.exe(창 없는 파이썬)로 실행합니다.
"""
import sys
import winreg
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE_NAME = "VoiceAgentAssistant"
SCRIPT = Path(__file__).resolve().parent / "voice_agent.py"


def launch_command():
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    if pyw.exists():
        exe = pyw
    return f'"{exe}" "{SCRIPT}"'


def _registered():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, VALUE_NAME)[0]
    except OSError:
        return None


def _disabled_by_user():
    """작업 관리자 '시작 앱'에서 사용자가 '사용 안 함'으로 바꿨는지 (첫 바이트가 홀수면 꺼짐)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as k:
            data = winreg.QueryValueEx(k, VALUE_NAME)[0]
            return bool(data) and data[0] % 2 == 1
    except OSError:
        return False


def is_enabled():
    cmd = _registered()
    return bool(cmd) and str(SCRIPT) in cmd and not _disabled_by_user()


def enable():
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, launch_command())
    try:   # 예전에 작업 관리자에서 꺼 둔 기록이 있으면 지워서 다시 켜짐 상태로
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
    except OSError:
        pass


def disable():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
    except OSError:
        pass


def refresh():
    """이미 등록돼 있는데 경로가 다르면(폴더·파이썬 위치가 바뀜) 지금 경로로 갱신. 사용자가 꺼 둔 상태는 건드리지 않음."""
    cmd = _registered()
    if cmd and cmd != launch_command() and not _disabled_by_user():
        enable()


def set_enabled(on):
    enable() if on else disable()
    return is_enabled()
