@echo off
REM ============================================================
REM  Сборка pdf_extract.exe из pdf_extract.py (запускать на Windows)
REM  Требуется установленный Python 3.8+ (в PATH).
REM  Двойной клик по файлу ИЛИ запуск в cmd: build_exe.bat
REM ============================================================

setlocal
cd /d "%~dp0"

echo [1/4] Проверка Python...
python --version || (echo Не найден python. Установите Python и повторите. & pause & exit /b 1)

echo [2/4] Создание виртуального окружения .venv_build ...
if not exist ".venv_build" python -m venv .venv_build
call ".venv_build\Scripts\activate.bat"

echo [3/4] Установка PyInstaller...
python -m pip install --upgrade pip
python -m pip install pyinstaller

echo [4/4] Сборка одного .exe ...
pyinstaller --clean --noconfirm pdf_extract.spec

echo.
echo ============================================================
if exist "dist\pdf_extract.exe" (
    echo ГОТОВО! Файл: %cd%\dist\pdf_extract.exe
) else (
    echo ОШИБКА: dist\pdf_extract.exe не найден. Смотрите лог выше.
)
echo Проверка запуска:  dist\pdf_extract.exe ваш_файл.pdf out.txt
echo ============================================================
pause
