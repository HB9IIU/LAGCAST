# Builds dist_app\LAGCAST\LAGCAST.exe, with VLC included.
# Run:  pwsh -File build_exe.ps1      (needs PyInstaller in .venv, and 64-bit VLC installed)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$vlc  = "$env:ProgramFiles\VideoLAN\VLC"
$out  = "$root\dist_app\LAGCAST"
$work = Join-Path ([IO.Path]::GetTempPath()) "lagcast_build"

if (-not (Test-Path "$vlc\libvlc.dll")) { throw "64-bit VLC not found in $vlc" }
if (Get-Process LAGCAST -ErrorAction SilentlyContinue) { throw "Close LAGCAST first" }
New-Item -ItemType Directory -Force $work | Out-Null

# PyInstaller empties the output folder, so keep the user's own files
$keep = @('settings.json', 'audio_calibration.json') | Where-Object { Test-Path "$out\_internal\$_" }
foreach ($f in $keep) { Copy-Item "$out\_internal\$f" "$work\$f" -Force }

# runs inside the exe before anything else: point python-vlc at the VLC we ship
@'
import os, sys
_vlc = os.path.join(sys._MEIPASS, "vlc")
os.environ["PYTHON_VLC_MODULE_PATH"] = _vlc
os.environ["PYTHON_VLC_LIB_PATH"] = os.path.join(_vlc, "libvlc.dll")
os.environ["VLC_PLUGIN_PATH"] = os.path.join(_vlc, "plugins")
'@ | Set-Content "$work\use_bundled_vlc.py"

& "$root\.venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --log-level ERROR --windowed `
    --name LAGCAST --icon "$root\lagcast.ico" `
    --runtime-hook "$work\use_bundled_vlc.py" `
    --add-data "$root\lagcast.ico;." --add-data "$root\lagcast.png;." `
    --add-data "$root\tuner_helper\dist;tuner_helper/dist" `
    --add-data "$root\tuner_helper\LICENSE;tuner_helper" --add-data "$root\tuner_helper\NOTICE.md;tuner_helper" `
    --workpath "$work\build" --specpath $work --distpath "$root\dist_app" "$root\latency_lab.py"
if ($LASTEXITCODE) { throw "PyInstaller failed" }

$dst = "$out\_internal\vlc"
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item "$vlc\libvlc.dll", "$vlc\libvlccore.dll", "$vlc\COPYING.txt", "$vlc\AUTHORS.txt" $dst
Copy-Item "$vlc\plugins" $dst -Recurse

foreach ($f in $keep) { Copy-Item "$work\$f" "$out\_internal\$f" -Force }

$mb = [math]::Round((Get-ChildItem $out -Recurse -File | Measure-Object Length -Sum).Sum / 1MB)
"Done: $out\LAGCAST.exe  ($mb MB)"
