@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

if not exist data mkdir data
if not exist schemas mkdir schemas
if not exist state mkdir state
if not exist screenshots mkdir screenshots

set "SCHEMA=schemas\schema.json"
set "DATA=data\data.csv"

:menu
call :setstate
echo.
echo ============================================================
echo   AutoFormCLI  -  Tu dong dien bieu mau
echo ============================================================
echo   Schema: %SCHEMA%
echo   Du lieu: %DATA%
echo   Trang thai: %STATE%
echo ------------------------------------------------------------
echo   1. Quet form moi (tao schema)
echo   2. Ghep cot du lieu voi cau hoi
echo   3. Chay THU (dry-run, KHONG gui)
echo   4. Chay THAT (gui form)
echo   5. Xem trang thai cac dong
echo   6. Chay lai cac dong that bai
echo   7. Doi file schema / file du lieu
echo   0. Thoat
echo ------------------------------------------------------------
set "CHOICE="
set /p "CHOICE=Chon (0-7): "

if "%CHOICE%"=="1" goto scan
if "%CHOICE%"=="2" goto map
if "%CHOICE%"=="3" goto dry
if "%CHOICE%"=="4" goto real
if "%CHOICE%"=="5" goto status
if "%CHOICE%"=="6" goto retry
if "%CHOICE%"=="7" goto setfiles
if "%CHOICE%"=="0" goto end
echo Lua chon khong hop le.
goto menu

:setstate
for %%F in ("%SCHEMA%") do set "STATE=state\%%~nF.json"
exit /b

:scan
echo.
echo Dan link form Google (link /edit se tu dong doi thanh /viewform).
set "URL="
set /p "URL=URL: "
if "!URL!"=="" goto menu
set "URL=!URL:/edit=/viewform!"
set "NEWSCHEMA="
set /p "NEWSCHEMA=Ten schema se luu trong schemas\ [%SCHEMA%]: "
if not "!NEWSCHEMA!"=="" (
  set "X=!NEWSCHEMA!"
  if "!X:\=!"=="!X!" if "!X::=!"=="!X!" set "X=schemas\!X!"
  if /i not "!X:~-5!"==".json" set "X=!X!.json"
  set "SCHEMA=!X!"
)
python main.py scan --url "!URL!" --out "%SCHEMA%"
pause
goto menu

:map
echo.
python main.py map --schema "%SCHEMA%" --data "%DATA%"
pause
goto menu

:dry
echo.
set "N="
set /p "N=Chay thu bao nhieu dong? [1]: "
if "!N!"=="" set "N=1"
python main.py run --schema "%SCHEMA%" --data "%DATA%" --state "%STATE%" --dry-run --limit !N! --headless
echo.
echo Anh chup trang cuoi nam trong thu muc screenshots\
pause
goto menu

:real
echo.
set "DMIN="
set "DMAX="
set /p "DMIN=Nghi toi thieu giua 2 lan gui (giay) [45]: "
set /p "DMAX=Nghi toi da (giay) [180]: "
if "!DMIN!"=="" set "DMIN=45"
if "!DMAX!"=="" set "DMAX=180"
set "HL=--headless"
set "SHOW="
set /p "SHOW=Hien trinh duyet khi chay? (y/N): "
if /i "!SHOW!"=="y" set "HL=--headed"
echo.
echo CANH BAO: se GUI THAT. Co the nhan Ctrl+C de dung va chay lai de tiep tuc.
python main.py run --schema "%SCHEMA%" --data "%DATA%" --state "%STATE%" --delay-min !DMIN! --delay-max !DMAX! !HL!
pause
goto menu

:status
echo.
python status.py "%STATE%"
pause
goto menu

:retry
echo.
set "DMIN="
set "DMAX="
set /p "DMIN=Nghi toi thieu (giay) [45]: "
set /p "DMAX=Nghi toi da (giay) [180]: "
if "!DMIN!"=="" set "DMIN=45"
if "!DMAX!"=="" set "DMAX=180"
echo Luu y: hay kiem tra tay cac dong "da bam Submit nhung khong xac nhan" truoc, tranh gui trung.
python main.py run --schema "%SCHEMA%" --data "%DATA%" --state "%STATE%" --retry-failed --delay-min !DMIN! --delay-max !DMAX! --headless
pause
goto menu

:setfiles
echo.
echo --- File du lieu trong data\ ---
dir /b data
echo --- Schema trong schemas\ ---
dir /b schemas
echo.
set "S="
set "D="
set /p "S=Ten schema (trong schemas\) [%SCHEMA%]: "
set /p "D=Ten file du lieu (trong data\) [%DATA%]: "
if not "!S!"=="" (
  set "X=!S!"
  if "!X:\=!"=="!X!" if "!X::=!"=="!X!" set "X=schemas\!X!"
  if /i not "!X:~-5!"==".json" set "X=!X!.json"
  set "SCHEMA=!X!"
)
if not "!D!"=="" (
  set "X=!D!"
  if "!X:\=!"=="!X!" if "!X::=!"=="!X!" set "X=data\!X!"
  set "DATA=!X!"
)
goto menu

:end
endlocal
