@echo off
setlocal
cd /d "%~dp0"

echo Building Danbooru Watcher as a single Windows executable...
py -m pip install --upgrade pyinstaller
if errorlevel 1 goto failed

py -m PyInstaller --noconfirm --clean --onefile --name DanbooruWatcher_Folder --add-data "danbooru_gallery.html;." danbooru_gallery.py
if errorlevel 1 goto failed

echo.
echo Build complete: %~dp0dist\DanbooruWatcher_Folder.exe
echo Copy the EXE to a writable folder and double-click it.
pause
exit /b 0

:failed
echo.
echo Build failed. Confirm Python 3 and pip are installed, and internet access is available for PyInstaller.
pause
exit /b 1
