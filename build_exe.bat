@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python не найден. Установи его с python.org ^(галочка Add to PATH^) и запусти снова.
  pause
  exit /b 1
)
python -m pip install --upgrade pyinstaller pillow
python -m PyInstaller --onefile --noconsole --clean --name "VRG Launcher" --icon assets\icon.ico --add-data "assets;assets" --hidden-import PIL._tkinter_finder vrg_launcher.py
if errorlevel 1 (
  echo Сборка не удалась.
  pause
  exit /b 1
)
echo.
echo Готово: dist\VRG Launcher.exe  ^(один файл, его и раздавай^)
pause
