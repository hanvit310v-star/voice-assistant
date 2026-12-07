@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 음성 명령 프로그램을 시작합니다. (오류 확인용: 이 창을 닫으면 프로그램도 종료됩니다)
echo 평소에는 '실행.bat'을 쓰면 창 없이 켜집니다. 종료는 트레이 아이콘 우클릭 - 끝내기
python voice_agent.py
pause
