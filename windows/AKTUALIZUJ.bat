@echo off
cd /d "%~dp0\.."
echo === Aktualizacja Clipping Factory ===
echo 1. Na GitHubie: Code - Download ZIP, rozpakuj i SKOPIUJ zawartosc do tego folderu (zastap pliki).
echo    Folder "data" i plik ".env" nie sa w ZIP-ie - Twoje dane i klucze zostaja nietkniete.
echo 2. Potem nacisnij dowolny klawisz tutaj.
pause >nul
if exist .git (git pull)
powershell -NoProfile -Command "Stop-ScheduledTask -TaskName ClippingFactory; Get-Process factory -ErrorAction SilentlyContinue | Stop-Process -Force"
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m pip install -e . --quiet
".venv\Scripts\factory.exe" init
".venv\Scripts\factory.exe" doctor --offline
powershell -NoProfile -Command "Start-ScheduledTask -TaskName ClippingFactory"
echo.
echo Gotowe - fabryka uruchomiona ponownie z nowa wersja (baza zaktualizowana automatycznie).
pause
