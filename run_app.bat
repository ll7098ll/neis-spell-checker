@echo off
chcp 65001 > nul
cd /d "%~dp0"
echo 학교생활기록부 오탈자 점검기(100%% 오프라인)를 실행합니다...
uv run saenggibu-gui
if errorlevel 1 (
    echo.
    echo 실행 중 오류가 발생했습니다.
    pause
)
