@echo off
rem 음성 명령 프로그램을 '창 없이' 시작합니다. (시작하면 이 검은 창은 바로 사라지고, 오른쪽 아래 트레이에 마이크 아이콘이 생깁니다)
rem 종료: 트레이 아이콘 우클릭 - 끝내기
rem 컴퓨터를 켤 때 자동으로 켜지게 하려면: 트레이 아이콘 우클릭 - 'Windows 시작 시 자동 실행' 체크 (이 파일을 매번 누를 필요가 없어집니다)
rem 오류 메시지를 보고 싶으면 '실행(오류확인용).bat'을 쓰세요.
chcp 65001 >nul
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw voice_agent.py
) else (
    start "" python voice_agent.py
)
