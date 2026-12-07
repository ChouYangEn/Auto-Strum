<#
.SYNOPSIS
  Builds the AutoStrum Windows installer (AutoStrum-Setup-<version>.exe) with Inno Setup.

.DESCRIPTION
  1. Downloads the relocatable CPython 3.11 (python-build-standalone, install_only) and checks its SHA-256.
  2. Stages it (without *.pdb, include\, libs\, test modules) plus the program files.
  3. Generates the hash-locked requirement files of the first-run setup from requirements.lock.txt
     (packaging\make_requirements.py, which also writes licenses.json: every locked package's license from
     PyPI) and THIRD-PARTY-NOTICES.txt (packaging\make_notices.py: vendor\, CPython, the locked packages).
  4. Compiles packaging\autostrum.iss with ISCC.exe. Without -Iscc it looks in PATH and the usual install
     folders, else downloads Inno Setup 6.7.4 (SHA-256 + Authenticode checked) and unpacks it in portable
     mode into -WorkDir (no registry entries, no Start menu).
  5. Writes <installer>.sha256 and fails when the installer is bigger than -MaxMB.
  Every download is pinned (URL + SHA-256); nothing is installed on this computer.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
  powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -WorkDir D:\tmp\as-build -OutDir D:\tmp\as-dist
#>
param(
  [string]$Version = "",
  [string]$WorkDir = "",
  [string]$OutDir = "",
  [string]$Iscc = "",
  [int]$MaxMB = 80,
  [switch]$StageOnly
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# ---- pinned downloads
$PyBuild  = "cpython-3.11.18+20261110"
$PyUrl    = "https://github.com/astral-sh/python-build-standalone/releases/download/20261110/cpython-3.11.18%2B20261110-x86_64-pc-windows-msvc-install_only.tar.gz"
$PySha    = "5ca7e23bbcc8933a75f4ae9c3a5e5d1ffae5fd143aec9a9d77cf5124cc6e0eef"
$InnoVer  = "6.7.4"
$InnoUrl  = "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe"
$InnoSha  = "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"
$IslUrl   = "https://raw.githubusercontent.com/jrsoftware/issrc/is-6_7_4/Files/Languages/Unofficial/ChineseTraditional.isl"
$IslSha   = "ab22b0ebf82969d1c9a7208e0e9f60e5119c0c95b9dacc00eb8e5582c7d3c604"

$Pack = $PSScriptRoot
$Root = Split-Path -Parent $Pack
if (-not $WorkDir) { $WorkDir = Join-Path $Pack "_build" }
if (-not $OutDir) { $OutDir = Join-Path $Pack "dist" }
$WorkDir = [IO.Path]::GetFullPath($WorkDir)
$OutDir = [IO.Path]::GetFullPath($OutDir)
$Dl = Join-Path $WorkDir "downloads"
$Stage = Join-Path $WorkDir "stage"
New-Item -ItemType Directory -Force $Dl, $OutDir | Out-Null

function Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

if (-not $Version) {
  $m = Select-String -Path (Join-Path $Root "autostrum\__init__.py") -Pattern '__version__\s*=\s*"([^"]+)"'
  if (-not $m) { throw "__version__ not found in autostrum\__init__.py" }
  $Version = $m.Matches[0].Groups[1].Value
}

function Get-Verified([string]$Url, [string]$Sha, [string]$Dest) {
  if ((Test-Path $Dest) -and ((Get-FileHash $Dest -Algorithm SHA256).Hash -eq $Sha.ToUpper())) { return }
  $part = "$Dest.part"
  Write-Host "    download $Url"
  $curl = Join-Path $env:SystemRoot "System32\curl.exe"
  if (Test-Path $curl) {
    & $curl -fL --retry 5 --retry-delay 3 -sS -o $part $Url
    if ($LASTEXITCODE -ne 0) { throw "download failed: $Url" }
  } else {
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $part
  }
  $got = (Get-FileHash $part -Algorithm SHA256).Hash
  if ($got -ne $Sha.ToUpper()) { Remove-Item $part -Force; throw "SHA-256 mismatch for $Url`n  expected $Sha`n  got      $got" }
  Move-Item -Force $part $Dest
}

# ---- 1. CPython
Step "CPython $PyBuild"
$pyTar = Join-Path $Dl "$PyBuild-install_only.tar.gz"
Get-Verified $PyUrl $PySha $pyTar
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force $Stage | Out-Null
$tar = Join-Path $env:SystemRoot "System32\tar.exe"
& $tar -xzf $pyTar -C $Stage
if ($LASTEXITCODE -ne 0) { throw "tar failed" }
$Py = Join-Path $Stage "python"
# not needed at run time: debug symbols, C headers / import libraries, CPython's own test extensions
Get-ChildItem $Py -Recurse -Filter *.pdb | Remove-Item -Force
foreach ($d in "include", "libs", "Lib\test", "Lib\idlelib\idle_test", "Lib\tkinter\test", "Lib\lib2to3\tests") {
  $p = Join-Path $Py $d
  if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
Get-ChildItem (Join-Path $Py "DLLs") -Filter "_test*.pyd" | Remove-Item -Force
$PyExe = Join-Path $Py "python.exe"
& $PyExe -I -c "import sys, tkinter, venv, ensurepip, ssl; assert sys.version_info[:2] == (3, 11), sys.version"
if ($LASTEXITCODE -ne 0) { throw "the staged Python does not work" }

# ---- 2. program files
Step "program files"
$App = Join-Path $Stage "app"
New-Item -ItemType Directory -Force $App, (Join-Path $App "packaging") | Out-Null
$top = @("server.py", "analyze.py", "launcher.pyw", "LICENSE.md") + (Get-ChildItem $Root -Filter *.html | ForEach-Object Name)
foreach ($f in $top) { Copy-Item (Join-Path $Root $f) (Join-Path $App $f) }
foreach ($d in "autostrum", "tools") {
  Get-ChildItem (Join-Path $Root $d) -Recurse -File -Include *.py | Where-Object { $_.FullName -notmatch "\\__pycache__\\" } | ForEach-Object {
    $rel = $_.FullName.Substring($Root.Length + 1)
    $dst = Join-Path $App $rel
    New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
    Copy-Item $_.FullName $dst
  }
}
Copy-Item (Join-Path $Pack "autostrum.ico") (Join-Path $App "packaging\autostrum.ico")
# third-party files the pages and exporters load (vendor\<name>\ with LICENSE.txt + VERSION.txt, docs/licensing.md),
# as is; make_notices.py below checks them against the sha256 in their VERSION.txt
$Vendor = Join-Path $Root "vendor"
foreach ($f in "signalsmith-stretch\SignalsmithStretch.mjs",              # the player's pitch shifter
               "opensheetmusicdisplay\opensheetmusicdisplay.min.js") {    # the score export (OSMD)
  if (-not (Test-Path (Join-Path $Vendor $f))) { throw "vendor\$f is missing" }
}
Copy-Item -Recurse $Vendor (Join-Path $App "vendor")
Copy-Item (Join-Path $Root "LICENSE.md") (Join-Path $Stage "LICENSE.md")
$dirty = $null
try { $dirty = (& git -C $Root status --porcelain 2>$null) } catch { }
if ($dirty) { Write-Host "    note: the working tree has uncommitted changes; they are included" -ForegroundColor Yellow }

# ---- 3. hash-locked requirements + notices
Step "requirements (from requirements.lock.txt, with SHA-256 hashes)"
& $PyExe -I (Join-Path $Pack "make_requirements.py") --lock (Join-Path $Root "requirements.lock.txt") --out (Join-Path $App "packaging")
if ($LASTEXITCODE -ne 0) { throw "make_requirements.py failed" }
Step "THIRD-PARTY-NOTICES.txt"
# + every package of requirements.lock.txt with its license (licenses.json from make_requirements.py)
& $PyExe -I (Join-Path $Pack "make_notices.py") $Py (Join-Path $Stage "THIRD-PARTY-NOTICES.txt") --version $Version --python-build $PyBuild `
  --vendor (Join-Path $App "vendor") --packages (Join-Path $App "packaging\licenses.json") --lock (Join-Path $Root "requirements.lock.txt")
if ($LASTEXITCODE -ne 0) { throw "make_notices.py failed" }
& $PyExe -I -m compileall -q -j 0 $App | Out-Null   # syntax check of everything we ship
if ($LASTEXITCODE -ne 0) { throw "a program file does not compile" }
# running the staged Python above wrote __pycache__ folders: ship the same files as the archive
Get-ChildItem $App, $Py -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
if ($StageOnly) { Write-Host "staged: $Stage"; exit 0 }

# ---- 4. Inno Setup
Step "Inno Setup"
function Find-Iscc {
  if ($Iscc) { return $Iscc }
  $c = Get-Command ISCC.exe -ErrorAction SilentlyContinue
  if ($c) { return $c.Source }
  foreach ($k in "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1",
                 "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1",
                 "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1") {
    $loc = (Get-ItemProperty $k -ErrorAction SilentlyContinue).InstallLocation
    if ($loc -and (Test-Path (Join-Path $loc "ISCC.exe"))) { return (Join-Path $loc "ISCC.exe") }
  }
  $portable = Join-Path $WorkDir "tools\innosetup-$InnoVer\ISCC.exe"
  if (Test-Path $portable) { return $portable }
  $exe = Join-Path $Dl "innosetup-$InnoVer.exe"
  Get-Verified $InnoUrl $InnoSha $exe
  $sig = Get-AuthenticodeSignature $exe
  if ($sig.Status -ne "Valid") { throw "Inno Setup installer signature: $($sig.Status)" }
  $dir = Split-Path $portable
  # portable mode: no uninstaller, no registry entries, no Start menu / desktop icons
  $p = Start-Process -FilePath $exe -Wait -PassThru -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        "/CURRENTUSER", "/PORTABLE=1", "/NOICONS", "/DIR=`"$dir`"")
  if ($p.ExitCode -ne 0 -or -not (Test-Path $portable)) { throw "unpacking Inno Setup failed ($($p.ExitCode))" }
  return $portable
}
$IsccExe = Find-Iscc
Write-Host "    $IsccExe"
$IslDir = Join-Path $WorkDir "isl"
New-Item -ItemType Directory -Force $IslDir | Out-Null
Get-Verified $IslUrl $IslSha (Join-Path $IslDir "ChineseTraditional.isl")
# ISCC reads scripts without a BOM in the ANSI code page: compile a UTF-8-with-BOM, CRLF copy
$iss = Join-Path $WorkDir "autostrum.iss"
$text = [IO.File]::ReadAllText((Join-Path $Pack "autostrum.iss"), [Text.Encoding]::UTF8) -replace "`r?`n", "`r`n"
[IO.File]::WriteAllText($iss, $text, (New-Object Text.UTF8Encoding $true))
& $IsccExe /Qp "/DAppVersion=$Version" "/DStageDir=$Stage" "/DOutDir=$OutDir" "/DIslDir=$IslDir" `
  "/DIconFile=$(Join-Path $Pack 'autostrum.ico')" $iss
if ($LASTEXITCODE -ne 0) { throw "ISCC failed ($LASTEXITCODE)" }

# ---- 5. result
$setup = Join-Path $OutDir "AutoStrum-Setup-$Version.exe"
$sha = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$setup.sha256", "$sha *AutoStrum-Setup-$Version.exe`n", (New-Object Text.UTF8Encoding $false))
$mb = (Get-Item $setup).Length / 1MB
Write-Host ("installer: {0}  ({1:N1} MB)" -f $setup, $mb) -ForegroundColor Green
Write-Host "SHA-256:   $sha"
if ($mb -gt $MaxMB) { throw ("the installer is {0:N1} MB, more than {1} MB" -f $mb, $MaxMB) }
