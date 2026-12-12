@echo off
cd /d "%~dp0\.."
echo === Aktualizacja Clipping Factory ===
if exist .git (
  echo Pobieram najnowsza wersje z GitHuba...
  git checkout -- INTEGRATION_STATUS.md 2>nul
  git pull --ff-only || (echo Nie udalo sie pobrac aktualizacji - sprawdz internet / logowanie do GitHuba. & pause & exit /b 1)
) else (
  echo 1. Na GitHubie: Code - Download ZIP, rozpakuj i SKOPIUJ zawartosc do tego folderu ^(zastap pliki^).
  echo    Folder "data" i plik ".env" nie sa w ZIP-ie - Twoje dane i klucze zostaja nietkniete.
  echo 2. Potem nacisnij dowolny klawisz tutaj.
  pause >nul
)
powershell -NoProfile -Command "Stop-ScheduledTask -TaskName ClippingFactory; Get-Process factory -ErrorAction SilentlyContinue | Stop-Process -Force"
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m pip install -e . --quiet
".venv\Scripts\factory.exe" init
".venv\Scripts\factory.exe" doctor
powershell -NoProfile -Command "Start-ScheduledTask -TaskName ClippingFactory"
echo.
echo Gotowe - fabryka dziala z nowa wersja (baza zaktualizowana automatycznie). Panel: http://127.0.0.1:8080
pause
