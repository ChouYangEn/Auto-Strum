<#
.SYNOPSIS
  Installs AutoStrum-Setup-*.exe silently into a throw-away folder, exercises it, uninstalls it.

.DESCRIPTION
  Everything happens under -WorkDir, in folders whose names contain Chinese characters and spaces
  (like a Taiwanese user profile): the program folder (/DIR=), %LOCALAPPDATA%\AutoStrum (AUTOSTRUM_LOCAL)
  and the library (AUTOSTRUM_DATA). The real Documents\AutoStrum and %LOCALAPPDATA%\AutoStrum are never
  touched; Start menu / desktop shortcuts are not created (/NOICONS). Child processes get TEMP in -WorkDir.
  By default the computer is treated as having no NVIDIA card (AUTOSTRUM_FAKE_GPU=none; -RealGpu keeps it,
  and then installs what the setup page recommends for this computer: the NVIDIA build + Whisper large-v3
  on a card with 8 GB or more).

  Steps: silent install -> launcher.pyw (hidden window, no browser) -> API / page checks -> first-run
  setup of the "base" component (yt-dlp, imageio-ffmpeg; ~40 MB download)
  [-Full: + analysis component (CPU PyTorch) + models (Whisper medium ...), ~4 GB download (NVIDIA: ~7 GB),
   the install job's self-check (every import, ffmpeg, PyTorch / CUDA, each model run once: listed item by
   item), tests\deps_check.py --align zh and the import line in the installed env, then the synthetic test
   song is analysed through the API (nothing may be downloaded during the analysis) and scored with
   tests\evaluate.py]
  -> browser checks (tests\setup_e2e.py --url, needs selenium + Chrome in -Python) -> launcher --stop ->
  silent uninstall -> the program folder and AUTOSTRUM_LOCAL are gone, the library is still there.
  Like any per-user install it registers itself for uninstalling (HKCU ...\Uninstall\{AppId}_is1) and puts
  AutoStrum.lnk in the Start menu while installed; both are checked to be gone afterwards. It refuses to
  run when AutoStrum is really installed on this computer.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\smoke_test.ps1 -Installer packaging\dist\AutoStrum-Setup-0.2.0.exe
  powershell -ExecutionPolicy Bypass -File packaging\smoke_test.ps1 -Full -SongMp3 library\test_song\test_song.mp3
#>
param(
  [string]$Installer = "",
  [string]$WorkDir = "",
  [switch]$Full,
  [string]$SongMp3 = "",
  [switch]$RealGpu,
  [switch]$Keep,
  [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
if (-not $Installer) {
  $Installer = (Get-ChildItem (Join-Path $PSScriptRoot "dist") -Filter "AutoStrum-Setup-*.exe" | Sort-Object LastWriteTime | Select-Object -Last 1).FullName
}
if (-not $Installer -or -not (Test-Path $Installer)) { throw "installer not found (build it with packaging\build.ps1)" }
$Installer = (Resolve-Path $Installer).Path
if (-not $WorkDir) { $WorkDir = Join-Path $env:TEMP "autostrum-smoke" }
$WorkDir = [IO.Path]::GetFullPath($WorkDir)
if (-not $Python) { $Python = Join-Path $Root ".venv\Scripts\python.exe" }

# folder names with Chinese characters + spaces, written as code points so this file stays ASCII
function Z([int[]]$c) { -join ($c | ForEach-Object { [char]$_ }) }
$User  = Join-Path $WorkDir ((Z 0x6E2C,0x8A66) + " " + (Z 0x4F7F,0x7528,0x8005))       # test user
$App   = Join-Path $User ("AutoStrum " + (Z 0x7A0B,0x5F0F))                             # AutoStrum program
$Local = Join-Path $User ((Z 0x672C,0x6A5F) + " " + (Z 0x8CC7,0x6599) + "\AutoStrum")   # local data\AutoStrum
$Data  = Join-Path $User ((Z 0x6587,0x4EF6) + " " + (Z 0x8CC7,0x6599,0x593E) + "\AutoStrum")  # documents folder\AutoStrum
$Library = Join-Path $Data "library"
$Ascii = Join-Path $WorkDir "ascii"   # instead of %ProgramData%: torch hub files when the profile path is not ASCII
$Tmp = Join-Path $WorkDir "tmp"
if (-not $App -or -not $App.StartsWith($WorkDir) -or -not $Local.StartsWith($WorkDir)) { throw "bad paths (is this file saved as ASCII?)" }
if (Test-Path $User) { throw "$User exists - remove it or use another -WorkDir" }
# a real AutoStrum installation would have its Start menu entry / uninstall registration replaced by ours
$UninstKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8C1B3E52-6F4A-4C1E-9B7A-2D5E7A1F0C43}_is1"
$StartLnk = Join-Path ([Environment]::GetFolderPath("Programs")) "AutoStrum.lnk"
if ((Test-Path $UninstKey) -or (Test-Path $StartLnk)) { throw "AutoStrum is installed on this computer - uninstall it first (the smoke test installs and uninstalls the same AppId)" }
New-Item -ItemType Directory -Force $Tmp | Out-Null
$env:AUTOSTRUM_LOCAL = $Local
$env:AUTOSTRUM_DATA = $Data
$env:AUTOSTRUM_ASCII_DIR = $Ascii
Remove-Item Env:AUTOSTRUM_LIBRARY -ErrorAction SilentlyContinue
if (-not $RealGpu) { $env:AUTOSTRUM_FAKE_GPU = "none" }
$env:TEMP = $Tmp; $env:TMP = $Tmp

$fails = New-Object System.Collections.Generic.List[string]
function Check([string]$name, [bool]$ok, [string]$detail = "") {
  if ($ok) { Write-Host "PASS $name" -ForegroundColor Green }
  else { Write-Host "FAIL $name  $detail" -ForegroundColor Red; $fails.Add($name) }
}
function Api([string]$Path, $Body = $null, [int]$Timeout = 60) {
  $u = "http://127.0.0.1:$script:Port$Path"
  if ($null -eq $Body) { return Invoke-RestMethod -UseBasicParsing -Uri $u -TimeoutSec $Timeout }
  $json = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Compress -Depth 5))
  return Invoke-RestMethod -UseBasicParsing -Uri $u -Method Post -ContentType "application/json" -Body $json -TimeoutSec $Timeout
}
function Status([string]$Path, [hashtable]$Headers = @{}, [string]$Method = "GET", [string]$Body = $null) {
  try {
    $u = "http://127.0.0.1:$script:Port$Path"
    if ($Method -eq "GET") { $r = Invoke-WebRequest -UseBasicParsing -Uri $u -Headers $Headers -TimeoutSec 30 }
    else { $r = Invoke-WebRequest -UseBasicParsing -Uri $u -Method $Method -Headers $Headers -ContentType "application/json" -Body $Body -TimeoutSec 30 }
    return [int]$r.StatusCode
  } catch { if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode } return 0 }
}
function WaitJob([string]$Id, [int]$Minutes) {
  $t0 = Get-Date; $last = ""
  while (((Get-Date) - $t0).TotalMinutes -lt $Minutes) {
    $j = Api "/api/jobs/$Id"
    $line = ($j.log | Select-Object -Last 1)
    if ($line -and $line -ne $last) { Write-Host ("    {0,5:P0}  {1}" -f $j.progress, $line); $last = $line }
    if ($j.status -in "done", "error", "cancelled") { return $j }
    Start-Sleep -Seconds 3
  }
  throw "job $Id did not finish in $Minutes minutes"
}
# native programs that write to stderr (warnings, a failed import): with $ErrorActionPreference = "Stop",
# PowerShell 5.1 turns "2>&1" stderr lines into terminating errors - run them with "Continue", judge by exit code
function Run-Native([scriptblock]$Block) {
  $saved = $ErrorActionPreference; $ErrorActionPreference = "Continue"
  try { & $Block } finally { $ErrorActionPreference = $saved }
}
function DirBytes([string]$p) { if (Test-Path $p) { (Get-ChildItem $p -Recurse -File -Force | Measure-Object Length -Sum).Sum } else { 0 } }

Write-Host "installer: $Installer"
Write-Host "program:   $App"
Write-Host "local:     $Local"
Write-Host "library:   $Library"

# ---- install
$t0 = Get-Date
$p = Start-Process -FilePath $Installer -Wait -PassThru -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
      "/NOICONS", "/MERGETASKS=`"!desktopicon`"", "/DIR=`"$App`"", "/LOG=`"$WorkDir\install.log`"")
Check "silent install (exit $($p.ExitCode), $([int]((Get-Date) - $t0).TotalSeconds) s)" ($p.ExitCode -eq 0)
foreach ($f in "python\pythonw.exe", "app\server.py", "app\launcher.pyw", "app\packaging\components.json",
               "app\packaging\requirements-base.txt", "app\vendor\signalsmith-stretch\SignalsmithStretch.mjs",
               "app\packaging\licenses.json", "LICENSE.md", "THIRD-PARTY-NOTICES.txt", "unins000.exe") {
  Check "installed $f" (Test-Path (Join-Path $App $f))
}
$notices = [IO.File]::ReadAllText((Join-Path $App "THIRD-PARTY-NOTICES.txt"), [Text.Encoding]::UTF8)
Check "notices: vendor\signalsmith-stretch + the locked packages (python-pptx, torch, whisperx)" (
  $notices.Contains("signalsmith-stretch - LICENSE.txt") -and $notices -match "(?m)^  python-pptx\s" -and
  $notices -match "(?m)^  torch\s" -and $notices -match "(?m)^  whisperx\s")
Write-Host ("    program folder: {0:N1} MB" -f ((DirBytes $App) / 1MB))

# ---- launcher
$launcher = Start-Process -FilePath (Join-Path $App "python\pythonw.exe") -PassThru -WorkingDirectory (Join-Path $App "app") `
            -ArgumentList @("`"$(Join-Path $App 'app\launcher.pyw')`"", "--no-browser", "--hidden")
$runFile = Join-Path $Local "run\launcher.json"
$t0 = Get-Date; $run = $null
while (((Get-Date) - $t0).TotalSeconds -lt 180) {
  if (Test-Path $runFile) { try { $run = Get-Content $runFile -Raw -Encoding UTF8 | ConvertFrom-Json; break } catch { } }
  if ($launcher.HasExited) { break }
  Start-Sleep -Milliseconds 500
}
Check "launcher started the server ($([int]((Get-Date) - $t0).TotalSeconds) s, first start creates the env)" ($null -ne $run)
if ($null -eq $run) {
  Get-Content (Join-Path $Local "logs\*.log") -ErrorAction SilentlyContinue | Select-Object -Last 30
  throw "no server"
}
$script:Port = [int]$run.port
Write-Host "    port $Port, launcher pid $($run.launcher_pid), server pid $($run.server_pid)"
Check "env created in AUTOSTRUM_LOCAL" (Test-Path (Join-Path $Local "env\Scripts\python.exe"))

# ---- API checks
Check "GET /api/library" ((Status "/api/library") -eq 200)
$st = Api "/api/setup/status"
Check "setup status: installed mode, can install" ($st.installed -and $st.can_install)
Check "setup status: CPU only without NVIDIA" (($RealGpu) -or ($st.hardware.recommend.variant -eq "cpu" -and $st.hardware.recommend.asr -eq "medium"))
Check "setup status: base component missing at first" ($st.components.base.state -eq "missing")
foreach ($pg in "/", "/setup.html", "/about.html", "/player.html", "/show.html", "/export.html") { Check "GET $pg" ((Status $pg) -eq 200) }
Check "GET /server.py is not served" ((Status "/server.py") -eq 404)
Check "GET /vendor/signalsmith-stretch/SignalsmithStretch.mjs" ((Status "/vendor/signalsmith-stretch/SignalsmithStretch.mjs") -eq 200)
$ab = Api "/api/about"
Check "about: version + models listed" ($ab.version -and $ab.models.Count -ge 7)
Check "about: third-party notices" ((Status "/api/about/notices") -eq 200)
Check "POST /api/quit without token -> 403" ((Status "/api/quit" @{} "POST" "{}") -eq 403)
Check "POST /api/quit with a wrong token -> 403" ((Status "/api/quit" @{"X-AutoStrum-Control" = "x"} "POST" "{}") -eq 403)
Check "cu126 refused without NVIDIA" (($RealGpu) -or ((Status "/api/setup/install" @{} "POST" '{"components":["analysis"],"variant":"cu126"}') -eq 400))
Check "install from another origin -> 403" ((Status "/api/setup/install" @{"Origin" = "http://evil.example"} "POST" '{"components":["base"]}') -eq 403)

# ---- first-run setup: base (+ analysis + models with -Full)
$comps = @("base")
if ($Full) { $comps = @("base", "analysis", "models") }
$t0 = Get-Date
$Variant = "cpu"; $Asr = "medium"
if ($RealGpu) { $Variant = $st.hardware.recommend.variant; $Asr = $st.hardware.recommend.asr }
Write-Host "    plan: $($comps -join ' + '), variant $Variant, Whisper $Asr"
$r = Api "/api/setup/install" @{ components = $comps; variant = $Variant; asr = $Asr; english = $false }
$j = WaitJob $r.job ($(if ($Full) { 150 } else { 15 }))
$mins = [math]::Round(((Get-Date) - $t0).TotalMinutes, 1)
Check "setup job ($($comps -join ' + '), $mins min): $($j.status) $($j.error)" ($j.status -eq "done")
foreach ($s in @($j.result.steps)) { if ($s) { Write-Host ("    step {0,-10} {1}" -f $s.state, $s.label) } }
$st = Api "/api/setup/status"
# the install's self-check, item by item (imports, native parts, models loaded and run once)
if ($st.check) {
  foreach ($c in $st.check.checks) { Check ("self-check: " + $c.label + $(if ($c.detail) { "  [" + $c.detail + "]" } else { "" })) ([bool]$c.ok) $c.error }
  Check "self-check is current and complete" ($st.check.ok -and -not $st.check.stale -and (($st.check.full) -or (-not $Full)))
} else { Check "self-check ran" $false }
Check "base component installed" ($st.components.base.state -eq "ok")
Check "pip cache removed after install" (-not (Test-Path (Join-Path $Local "cache\pip")))
Write-Host ("    env: {0:N0} MB, models: {1:N0} MB" -f ((DirBytes (Join-Path $Local "env")) / 1MB), ((DirBytes (Join-Path $Local "models")) / 1MB))

if ($Full) {
  Check "analysis component installed ($Variant)" ($st.components.analysis.state -eq "ok" -and $st.components.analysis.variant -eq $Variant)
  Check "models complete, ready" ($st.models_ok -and $st.ready)
  Check "torch hub checkpoint (beat_this) in the ASCII folder" (@(Get-ChildItem (Join-Path $Ascii "AutoStrum") -Recurse -Filter "beat_this-final0.ckpt" -ErrorAction SilentlyContinue).Count -ge 1)
  Check "settings.json asr_model=$Asr" ((Get-Content (Join-Path $Local "settings.json") -Raw | ConvertFrom-Json).asr_model -eq $Asr)
  $envPy = Join-Path $Local "env\Scripts\python.exe"
  $hfHome = Join-Path $Local "models\huggingface"
  $torchHome = @(Get-ChildItem (Join-Path $Ascii "AutoStrum") -Directory -ErrorAction SilentlyContinue | ForEach-Object { Join-Path $_.FullName "torch" })[0]
  if (-not $torchHome) { $torchHome = Join-Path $Local "models\torch" }
  Write-Host "    model caches: HF_HOME=$hfHome"
  Write-Host "                  TORCH_HOME=$torchHome"
  $saved = @{ HF_HOME = $env:HF_HOME; TORCH_HOME = $env:TORCH_HOME; PYTHONIOENCODING = $env:PYTHONIOENCODING }
  $env:HF_HOME = $hfHome; $env:TORCH_HOME = $torchHome; $env:PYTHONIOENCODING = "utf-8"
  $code = "import torch, torchaudio, demucs, whisperx, beat_this, librosa, soundfile, pptx; print('imports ok', torch.__version__, torch.cuda.is_available())"
  $out = Run-Native { & $envPy -X utf8 -c $code 2>&1 | Out-String }
  Write-Host "    $($out.Trim())"
  Check "installed env: import torch, torchaudio, demucs, whisperx, beat_this, librosa, soundfile, pptx" ($LASTEXITCODE -eq 0)
  $out = Run-Native { & $envPy -X utf8 -c "import swift_f0" 2>&1 | ForEach-Object { "$_" } | Out-String }
  Write-Host ("    import swift_f0 (not in requirements.lock.txt yet): " + $(if ($LASTEXITCODE -eq 0) { "ok" } else { ($out.Trim() -split "`n")[-1] }))
  Run-Native { & $envPy -X utf8 (Join-Path $Root "tests\deps_check.py") --align zh 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath (Join-Path $WorkDir "deps_check.txt") | Select-Object -Last 6 | ForEach-Object { Write-Host "    $_" } }
  Check "installed env: tests\deps_check.py --align zh (nothing re-downloaded)" ($LASTEXITCODE -eq 0)
  foreach ($k in $saved.Keys) { Set-Item "Env:$k" $saved[$k] -ErrorAction SilentlyContinue; if ($null -eq $saved[$k]) { Remove-Item "Env:$k" -ErrorAction SilentlyContinue } }
  if (-not $SongMp3) { $SongMp3 = Join-Path $Root "library\test_song\test_song.mp3" }
  if (Test-Path $SongMp3) {
    $slug = "test_song"
    $sd = Join-Path $Library $slug
    New-Item -ItemType Directory -Force $sd | Out-Null
    Copy-Item $SongMp3 (Join-Path $sd "$slug.mp3")
    [IO.File]::WriteAllText((Join-Path $sd "meta.json"), '{"slug":"test_song","title":"test song","duration":60}', (New-Object Text.UTF8Encoding $false))
    $lyrics = [IO.File]::ReadAllText((Join-Path $Root "tests\data\test_song.lyrics.txt"), [Text.Encoding]::UTF8)
    $before = (DirBytes (Join-Path $Local "models")) + (DirBytes (Join-Path $Ascii "AutoStrum"))
    $t0 = Get-Date
    $r = Api "/api/analyze" @{ slug = $slug; lyrics = $lyrics }   # no "lang": automatic, like the page's default
    $j = WaitJob $r.job 60
    $mins = [math]::Round(((Get-Date) - $t0).TotalMinutes, 1)
    $j.log | Out-File -Encoding utf8 (Join-Path $WorkDir "analyze_log.txt")
    Check "analysis of the synthetic song ($Variant, $mins min): $($j.status) $($j.error)" ($j.status -eq "done")
    $after = (DirBytes (Join-Path $Local "models")) + (DirBytes (Join-Path $Ascii "AutoStrum"))
    Check "nothing downloaded during the analysis (model folders $([int](($after - $before) / 1KB)) KB larger)" ($after - $before -lt 1MB)
    $bad = @($j.log | Where-Object { $_ -cmatch "Traceback|Python \u932F\u8AA4|^ERROR" })
    Check "analysis log has no Python errors" ($bad.Count -eq 0) ($bad -join " | ")
    $tl = Join-Path $sd "$slug.timeline.json"
    Check "timeline.json written in the library" (Test-Path $tl)
    $other = if ($Asr -eq "medium") { "large-v3" } else { "medium" }
    Check "Whisper $Asr used (no $other download)" (-not (Test-Path (Join-Path $Local "models\huggingface\hub\models--Systran--faster-whisper-$other")))
    if (Test-Path $tl) {
      Run-Native { & $envPy (Join-Path $Root "tests\evaluate.py") $tl (Join-Path $Root "tests\data\test_song.truth.json") (Join-Path $Root "tests\data\test_song.lyrics.txt") 2>&1 |
        ForEach-Object { "$_" } | Tee-Object -FilePath (Join-Path $WorkDir "evaluate.txt") | Select-Object -Last 25 }
      Check "tests\evaluate.py ran" ($LASTEXITCODE -eq 0)
    }
    Write-Host ("    after analysis - env: {0:N0} MB, models: {1:N0} MB" -f ((DirBytes (Join-Path $Local "env")) / 1MB), ((DirBytes (Join-Path $Local "models")) / 1MB))
  } else { Check "test song mp3 ($SongMp3)" $false "not found" }
}

# ---- pages in a real browser (CSP, rendering, no JS errors)
if (Test-Path $Python) {
  $args2 = @((Join-Path $Root "tests\setup_e2e.py"), "--url", "http://127.0.0.1:$Port")
  if ($Full) { $args2 += @("--song", "test_song") }
  Run-Native { & $Python @args2 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath (Join-Path $WorkDir "pages.txt") | ForEach-Object { Write-Host "    $_" } }
  Check "browser checks (tests\setup_e2e.py --url)" ($LASTEXITCODE -eq 0)
} else { Write-Host "    (no ${Python}: browser checks skipped)" }
# pythonw.exe has no console: the launcher's own tracebacks land in launcher.log, the server's in server.log
foreach ($lf in "launcher.log", "server.log") {
  $hits = @(Select-String -Path (Join-Path $Local "logs\$lf") -Pattern "Traceback" -ErrorAction SilentlyContinue)
  Check "logs\$lf has no Python traceback" ($hits.Count -eq 0) $(if ($hits) { $hits[0].Line })
}

if ($Keep) { Write-Host "kept installed (-Keep): $App"; exit $fails.Count }

# ---- stop + uninstall
$t0 = Get-Date
& (Join-Path $App "python\python.exe") -I (Join-Path $App "app\launcher.pyw") --stop
$gone = $false
while (((Get-Date) - $t0).TotalSeconds -lt 30) {
  $alive = @($run.server_pid, $run.launcher_pid) | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }
  if (-not $alive) { $gone = $true; break }
  Start-Sleep -Milliseconds 500
}
Check "launcher --stop ended the server and the launcher" $gone
Check "port closed" ((Status "/api/library") -eq 0)

$p = Start-Process -FilePath (Join-Path $App "unins000.exe") -Wait -PassThru -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
$t0 = Get-Date
while ((Test-Path $App) -and ((Get-Date) - $t0).TotalSeconds -lt 120) { Start-Sleep -Milliseconds 500 }
Check "uninstall: program folder removed" (-not (Test-Path $App))
Check "uninstall: AUTOSTRUM_LOCAL (env, models, logs, settings) removed" (-not (Test-Path $Local))
Check "uninstall: ASCII torch hub folder removed" (-not (Test-Path (Join-Path $Ascii "AutoStrum")))
Check "uninstall: library kept" (Test-Path $Library)
Check "uninstall: registry entry removed" (-not (Test-Path $UninstKey))
Check "uninstall: Start menu shortcut removed" (-not (Test-Path $StartLnk))

Write-Host ""
if ($fails.Count) { Write-Host "$($fails.Count) FAIL: $($fails -join '; ')" -ForegroundColor Red } else { Write-Host "ALL PASS" -ForegroundColor Green }
exit $fails.Count
