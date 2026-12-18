@echo off
rem Puts Seeed's I2S master (48 kHz) firmware on a reSpeaker XVF3800's audio chip (XMOS).
rem Room units need it: with any other firmware the speaker and mics get no clock and the
rem unit can't hear its wake word ("Partial DMA write (0 of ... bytes)" in its log).
rem
rem Put this file in a folder that also has, anywhere inside it:
rem   - dfu-util 0.11 for Windows (dfu-util-0.11-binaries, fully extracted: ...\win64\dfu-util.exe)
rem   - Seeed's reSpeaker_XVF3800_USB_4MIC_ARRAY repo, downloaded as ZIP and extracted
rem Then double-click it.
setlocal
cd /d "%~dp0"

set "DFU="
for /f "delims=" %%f in ('where /r "%~dp0." dfu-util.exe 2^>nul ^| findstr /i "win64"') do if not defined DFU set "DFU=%%f"
if not defined DFU (
  echo Couldn't find dfu-util.exe ^(win64^) in this folder.
  echo Download dfu-util-0.11-binaries.tar.xz from dfu-util.sourceforge.net and extract it
  echo here completely ^(with 7-Zip: the .tar.xz, then the .tar inside it^).
  goto :end
)
set "BIN="
for /f "delims=" %%f in ('where /r "%~dp0." "respeaker_xvf3800_i2s_master_*_48k.bin" 2^>nul ^| findstr /v /i "old_firmwares"') do set "BIN=%%f"
if not defined BIN (
  echo Couldn't find respeaker_xvf3800_i2s_master_..._48k.bin in this folder.
  echo Download github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY as ZIP ^(Code, Download ZIP^)
  echo and extract it here.
  goto :end
)
echo Tool:     %DFU%
echo Firmware: %BIN%
echo.
echo Put the unit's audio chip in recovery mode:
echo   1. Unplug every cable from the unit.
echo   2. Hold the Mute button.
echo   3. Still holding it, plug a USB-C cable from this PC into the port NEXT TO THE 3.5 mm JACK.
echo   4. Let go when the red LED blinks.
echo.
pause

"%DFU%" -l 2>&1 | findstr /i /c:"reSpeaker DFU" >nul
if errorlevel 1 (
  echo.
  "%DFU%" -l
  echo.
  echo The chip isn't showing up for flashing.
  echo  - If you see LIBUSB_ERROR_NOT_SUPPORTED: run Zadig ^(zadig.akeo.ie^) as administrator,
  echo    Options - List All Devices, pick the reSpeaker ^(USB ID 2886 001A^), install WinUSB.
  echo    ^(Once per PC.^) Then unplug, recovery mode again, and run this again.
  echo  - Otherwise: recovery mode again ^(the red blink^), and run this again straight away.
  goto :end
)

echo Flashing... don't unplug it.
"%DFU%" -R -e -a 1 -D "%BIN%"
if errorlevel 1 (
  echo.
  echo Flashing failed. Recovery mode again and run this again: the chip can't be bricked this way.
  goto :end
)
echo.
echo Done. Unplug it, and power the unit from the XIAO's port as usual.

:end
echo.
pause
