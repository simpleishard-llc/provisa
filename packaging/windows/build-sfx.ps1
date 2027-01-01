# Build the Provisa Windows base installer (native tier, REQ-979) using Inno Setup.
# The native tier runs Provisa on a self-contained standalone Python interpreter
# (python-build-standalone + provisa wheel + duckdb/pg_duckdb) with NO
# Docker, VM, or container images. Mirrors macOS build-dmg.sh bundle_native_runtime.
# The compute/container tier (WSL2 + Trino) is a separate on-demand download, not
# bundled here - the base installer ships no container images (REQ-889, REQ-979).
#Requires -Version 5.1
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent (Split-Path -Parent $ScriptDir)

Write-Host '[build-sfx] Preparing build directory...' -ForegroundColor Cyan

# -- Assemble build tree -------------------------------------------------------
$BuildDir = Join-Path $ScriptDir 'build'
if (Test-Path $BuildDir) { Remove-Item $BuildDir -Recurse -Force }
New-Item -ItemType Directory -Path $BuildDir -Force | Out-Null

# Launch + lifecycle scripts for the native tier (no VirtualBox, no compose).
Copy-Item (Join-Path $ScriptDir 'setup-wizard.ps1')        $BuildDir
Copy-Item (Join-Path $ScriptDir 'startup-monitor.ps1')     $BuildDir
Copy-Item (Join-Path $ScriptDir 'first-launch-native.ps1') $BuildDir
Copy-Item (Join-Path $ScriptDir 'provisa-native.ps1')      $BuildDir
Copy-Item (Join-Path $ScriptDir 'launch-gui.vbs')          $BuildDir
Copy-Item (Join-Path $ScriptDir 'stop-gui.vbs')            $BuildDir
Copy-Item (Join-Path $ScriptDir 'provisa.cmd')             $BuildDir
Copy-Item (Join-Path $ScriptDir 'uninstall.ps1')           $BuildDir
Copy-Item (Join-Path $ScriptDir 'provisa.ico')             $BuildDir
Copy-Item (Join-Path $ScriptDir 'provisa-mark.png')        $BuildDir

# Windows PowerShell 5.1 reads a BOM-less .ps1 as the ANSI codepage (Windows-1252), NOT UTF-8. A
# non-ASCII byte inside a double-quoted string (e.g. an em-dash) then decodes to a stray quote and
# the whole script fails to PARSE - no line runs, no error surfaces, the launcher hangs. Fail the
# build if any bundled script carries a non-ASCII byte rather than ship an installer that never runs.
foreach ($ps1 in (Get-ChildItem $BuildDir -Filter '*.ps1')) {
  $bytes = [System.IO.File]::ReadAllBytes($ps1.FullName)
  # A leading UTF-8 BOM (EF BB BF) is fine - it makes PS 5.1 decode the file as UTF-8. Skip it and
  # scan the actual content, since a BOM'd file is safe regardless of what bytes follow.
  $start = if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { 3 } else { 0 }
  for ($i = $start; $i -lt $bytes.Length; $i++) {
    if ($bytes[$i] -gt 127) {
      throw "$($ps1.Name): non-ASCII byte at offset $i. A BOM-less .ps1 with non-ASCII is mis-decoded by Windows PowerShell 5.1 as Windows-1252, which breaks parsing. Replace it with ASCII (em-dash -> -, ellipsis -> ...) or save the file with a UTF-8 BOM."
    }
  }
}
Write-Host '[build-sfx] Verified bundled scripts are pure ASCII.' -ForegroundColor Cyan

# -- React UI (served from <site-packages>/static by ui_server) ----------------
# The UI is built on Linux and delivered to this job as a prebuilt dist - the
# provisa-ui toolchain (rolldown) pins non-optional darwin native bindings that
# npm refuses to install on win32 (EBADPLATFORM), so it cannot be built here.
# CI stages provisa-ui/dist before running; a local build can populate it too.
$UiDist = Join-Path $RepoRoot 'provisa-ui\dist'
if (-not (Test-Path $UiDist)) {
  throw "provisa-ui\dist not found. CI must build the UI on Linux and stage it into provisa-ui\dist before running build-sfx.ps1."
}
Write-Host '[build-sfx] Using prebuilt provisa-ui\dist.' -ForegroundColor Cyan

# -- Bundle the standalone native Python runtime (REQ-979) ---------------------
# python-build-standalone (relocatable CPython for Windows x86_64) at the build Provisa pins
# (provisa/runtime_deps/python_runtime_wheels.py), taken out of the provisa-python-runtime wheel
# this release's run built (release-prebuilt.yml) and publishes to PyPI -- never a GitHub release.
# build_wheels.py extract checks the wheel's pinned SHA-256, then the archive's. CI stages the
# wheels into packaging\python-runtime\dist; a local build makes them with build_wheels.py build.
# Then pip-install provisa + uvicorn INTO it, and drop the built UI where ui_server
# resolves it (<site-packages>\static). first-launch-native.ps1 stages this to
# %USERPROFILE%\.provisa\runtime and provisa-native.ps1 runs uvicorn against it.
$RuntimeDst = Join-Path $BuildDir 'runtime'
$PbsWheels  = Join-Path $RepoRoot 'packaging\python-runtime\dist'
$Tmp        = Join-Path $ScriptDir 'tmp-pbs'
if (Test-Path $Tmp) { Remove-Item $Tmp -Recurse -Force }
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
if (-not (Test-Path $PbsWheels)) {
  throw "packaging\python-runtime\dist not found. CI must stage this run's provisa-python-runtime wheels there before running build-sfx.ps1."
}

Write-Host '[build-sfx] Taking python-build-standalone (Windows x86_64) out of its provisa-python-runtime wheel...' -ForegroundColor Cyan
$TarballPath = & python (Join-Path $RepoRoot 'packaging\python-runtime\build_wheels.py') extract $PbsWheels win_amd64 $Tmp | Select-Object -Last 1
if ($LASTEXITCODE -ne 0) { throw "the provisa-python-runtime wheel was refused" }
# bsdtar (bundled with Windows 10+) extracts .tar.gz natively.
& tar -xzf $TarballPath -C $Tmp
if ($LASTEXITCODE -ne 0) { throw "tar extraction failed for $TarballPath" }

$PbsPy = Join-Path $Tmp 'python\python.exe'   # PBS extracts to $Tmp\python\
if (-not (Test-Path $PbsPy)) { throw "python-build-standalone extraction failed (no python\python.exe)" }
Move-Item (Join-Path $Tmp 'python') $RuntimeDst
$RuntimePy = Join-Path $RuntimeDst 'python.exe'

Write-Host '[build-sfx] Installing provisa + deps into the native runtime...' -ForegroundColor Cyan
& $RuntimePy -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
# The native tier's control plane is an embedded PostgreSQL (pgserver, REQ-2014), reached through
# psycopg; both are provisa dependencies and checked below.
# mcp-proxy (REQ-1104): the Node-free stdio<->Streamable-HTTP bridge Claude Desktop launches to
# reach the local MCP server. Bundled INTO the runtime so the connector is fully airgapped (no npx,
# no user pip). The Explore/MCP panel emits a config whose command is this runtime's own python.
# REQ-2071: provisa's pinned provisa-notebook (the Data Science area's Pyodide), built here from the
# repository: PyPI has this version only once the release publishes it.
$NotebookDir = Join-Path $RepoRoot 'dist\notebook'
if (Test-Path $NotebookDir) { Remove-Item -Recurse -Force $NotebookDir }
& $RuntimePy -m pip install --quiet build
if ($LASTEXITCODE -ne 0) { throw "pip install build failed" }
Push-Location (Join-Path $RepoRoot 'provisa-notebook')
& $RuntimePy -m provisa_notebook.build | Out-Null
$NotebookBuilt = $LASTEXITCODE
Pop-Location
if ($NotebookBuilt -ne 0) { throw "provisa-notebook assets build failed" }
& $RuntimePy -m build --wheel (Join-Path $RepoRoot 'provisa-notebook') --outdir $NotebookDir
if ($LASTEXITCODE -ne 0) { throw "provisa-notebook wheel build failed" }
# REQ-2194: installing provisa compiles its Rust encoders (provisa._encoders) with setuptools-rust,
# with the toolchain every recipe names.
$env:RUSTUP_TOOLCHAIN = '1.95.0'
# The runtime is exactly uv.lock's set, the one CI tests, never whatever PyPI has newest at build
# time. The export is hash-pinned and installed with nothing resolved beyond it (--no-deps), so every
# package is the locked version for win_amd64; provisa and provisa-notebook go in on top without
# deps, and pip check proves the set is whole. The vector extra: the default config's embedding
# model runs on sentence-transformers over torch (PyPI's win_amd64 torch is the CPU-only build).
# The desktop extra is mcp-proxy.
$Locked = Join-Path $Tmp 'uv-lock-requirements.txt'
Push-Location $RepoRoot
& uv export --frozen --no-dev --no-header --no-annotate `
  --no-emit-project --no-emit-package provisa-notebook --extra vector --extra desktop `
  --format requirements-txt -o $Locked | Out-Null
$Exported = $LASTEXITCODE
Pop-Location
if ($Exported -ne 0) { throw "uv export of uv.lock's set failed" }
& $RuntimePy -m pip install --quiet --require-hashes --no-deps -r $Locked
if ($LASTEXITCODE -ne 0) { throw "pip install of uv.lock's set failed" }
$NotebookWheel = (Get-ChildItem (Join-Path $NotebookDir 'provisa_notebook-*.whl')).FullName
& $RuntimePy -m pip install --quiet --no-deps $RepoRoot $NotebookWheel
if ($LASTEXITCODE -ne 0) { throw "pip install provisa failed" }
# `build` is a build-host tool, and so is what it brought that the lock does not hold.
& $RuntimePy -m pip uninstall --quiet --yes build pyproject_hooks
if ($LASTEXITCODE -ne 0) { throw "pip uninstall build failed" }
& $RuntimePy -m pip check
if ($LASTEXITCODE -ne 0) { throw "the bundled native runtime is not a consistent environment after installing uv.lock's set" }
& $RuntimePy -I -c "import sentence_transformers, torch; assert torch.version.cuda is None" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "the embedding library (sentence-transformers, CPU torch) missing from the bundled native runtime" }
# -I: from the repository root, -c would import the checkout's provisa (no compiled module)
# in place of the runtime's.
& $RuntimePy -I -c "import provisa, provisa._encoders.pgwire, pathlib; assert all((pathlib.Path(provisa.__file__).parent / name).is_file() for name in ('_encoders.THIRD_PARTY_NOTICES', 'provisa-connectors.exe'))" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "provisa._encoders, provisa-connectors (or their notices) missing from the bundled native runtime" }
& $RuntimePy -I -c "import provisa_notebook; provisa_notebook.pyodide_dir()" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "provisa-notebook assets missing from the bundled native runtime" }
& $RuntimePy -I -c "import mcp_proxy" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "mcp-proxy missing from the bundled native runtime after install" }
# Fail the build loudly if the control plane (pixeltable-pgserver) or its driver (psycopg) is missing.
& $RuntimePy -I -c "import pixeltable_pgserver, psycopg" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "pgserver/psycopg missing from the bundled native runtime" }

# Place the built UI where ui_server resolves it: <site-packages>\static.
$Site = & $RuntimePy -c "import sysconfig; print(sysconfig.get_paths()['purelib'])"
if ($LASTEXITCODE -ne 0 -or -not $Site) { throw "could not resolve site-packages purelib" }
$StaticDst = Join-Path $Site 'static'
New-Item -ItemType Directory -Path $StaticDst -Force | Out-Null
Copy-Item -Path (Join-Path $UiDist '*') -Destination $StaticDst -Recurse -Force

Remove-Item $Tmp -Recurse -Force
Write-Host '[build-sfx] Native runtime bundled.' -ForegroundColor Green

# -- Demo assets (native, no-Docker) -------------------------------------------
# The native demo runs the petstore (OpenAPI) and shelter (GraphQL) mock servers as host
# Python processes off the bundled runtime (strawberry/starlette/uvicorn are runtime deps),
# federated with two embedded SQLite files. provisa-install.yaml is the native demo config
# (engine: duckdb, auth: none). Bundled under {app}\demo and {app}\config so the config's
# relative ./demo/files/*.sqlite paths resolve when the app runs with CWD={app}.
$DemoDst = Join-Path $BuildDir 'demo'
New-Item -ItemType Directory -Path $DemoDst -Force | Out-Null
foreach ($d in @('petstore_server', 'graphql_server', 'files')) {
  Copy-Item -Path (Join-Path $RepoRoot "demo\$d") -Destination $DemoDst -Recurse -Force
}
Get-ChildItem $DemoDst -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
$CfgDst = Join-Path $BuildDir 'config'
New-Item -ItemType Directory -Path $CfgDst -Force | Out-Null
Copy-Item -Path (Join-Path $RepoRoot 'config\provisa-install.yaml') -Destination $CfgDst -Force
if (-not (Test-Path (Join-Path $DemoDst 'files\pet_store.sqlite'))) {
  throw "demo\files\pet_store.sqlite missing - the native demo dataset was not bundled."
}
Write-Host '[build-sfx] Demo assets bundled (mock servers + SQLite + native config).' -ForegroundColor Green

# -- Install Inno Setup via chocolatey -----------------------------------------
Write-Host '[build-sfx] Installing Inno Setup...' -ForegroundColor Cyan
choco install innosetup --no-progress -y
if ($LASTEXITCODE -ne 0) { throw "choco install innosetup failed" }

# Find ISCC.exe
$IsccCandidates = @(
  'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
  'C:\Program Files\Inno Setup 6\ISCC.exe',
  'C:\Program Files (x86)\Inno Setup 7\ISCC.exe',
  'C:\Program Files\Inno Setup 7\ISCC.exe'
)
$Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
  $Iscc = Get-ChildItem 'C:\Program Files (x86)' -Filter 'ISCC.exe' -Recurse -ErrorAction SilentlyContinue |
          Select-Object -First 1 -ExpandProperty FullName
}
if (-not $Iscc) { throw "ISCC.exe not found after installing Inno Setup" }
Write-Host "[build-sfx] Found ISCC.exe: $Iscc" -ForegroundColor Cyan

# -- Create dist dir -----------------------------------------------------------
$DistDir = Join-Path $ScriptDir 'dist'
New-Item -ItemType Directory -Path $DistDir -Force | Out-Null

$Version       = if ($env:VERSION) { $env:VERSION } else { 'dev' }
$InstallerPath = Join-Path $DistDir 'Provisa-Setup.exe'

[System.IO.File]::WriteAllText((Join-Path $BuildDir 'VERSION'), $Version, [System.Text.Encoding]::ASCII)

# -- Generate Inno Setup script ------------------------------------------------
$IssPath = Join-Path $env:TEMP 'provisa-installer.iss'

# Inno Setup uses ; for comments, not //
$IssContent = @"
[Setup]
AppName=Provisa
AppVersion=$Version
AppPublisher=Provisa
DefaultDirName={userappdata}\Programs\Provisa
DefaultGroupName=Provisa
OutputDir=$DistDir
OutputBaseFilename=Provisa-Setup
Compression=lzma2/ultra64
SolidCompression=yes
PrivilegesRequired=lowest
SetupIconFile=$BuildDir\provisa.ico
UninstallDisplayName=Provisa
UninstallDisplayIcon={app}\provisa.ico

[Files]
Source: "$BuildDir\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Provisa"; Filename: "wscript.exe"; Parameters: "/nologo ""{app}\launch-gui.vbs"""; IconFilename: "{app}\provisa.ico"
; Provisa's servers are background processes with no window, so there is nothing to close to stop
; them; without this entry the only ways out are a terminal or the uninstaller.
Name: "{group}\Stop Provisa"; Filename: "wscript.exe"; Parameters: "/nologo ""{app}\stop-gui.vbs"""; IconFilename: "{app}\provisa.ico"

[Run]
Filename: "wscript.exe"; Parameters: "/nologo ""{app}\launch-gui.vbs"""; Description: "Launch Provisa"; Flags: postinstall nowait

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\Provisa"; ValueType: string; ValueName: "DisplayName"; ValueData: "Provisa $Version"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\Provisa"; ValueType: string; ValueName: "DisplayVersion"; ValueData: "$Version"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\Provisa"; ValueType: string; ValueName: "Publisher"; ValueData: "Provisa"

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -File ""{app}\uninstall.ps1"""; RunOnceId: "ProvUninstall"

; -- Deployment choices, shown as wizard pages during every install (REQ-972..979) --
; These render in the Inno Setup wizard itself - no hidden window, no first-launch dialog, no
; dependency on prior %USERPROFILE%\.provisa state. The choices are written to config.yaml on
; ssPostInstall; first-launch then just stages the runtime and starts (config already present).
[Code]
var
  DemoPage: TInputOptionWizardPage;
  EnginePage: TInputOptionWizardPage;
  EngineUrlPage: TInputQueryWizardPage;
  ObsPage: TInputOptionWizardPage;
  ObsEndpointPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  { Demo first: it is a complete, curated experience, so choosing it locks a known-good deployment
    (embedded database + built-in telemetry) and the remaining choice pages are skipped. }
  DemoPage := CreateInputOptionPage(wpWelcome,
    'Demo', 'Try Provisa with sample data and a guided tour.',
    'The demo is a complete, fully functional Provisa install (embedded database, built-in telemetry)' + #13#10 +
    'with sample data and a guided tour - pick it with confidence; nothing is limited or crippled.' + #13#10 + #13#10 +
    'Checking it skips the deployment options below. To reconfigure later with other options, just run' + #13#10 +
    'this installer again and leave the demo unchecked.',
    False, False);
  DemoPage.Add('Install the demo dataset and guided tour');

  EnginePage := CreateInputOptionPage(DemoPage.ID,
    'Federation engine', 'Choose how Provisa federates your data.', '',
    True, False);
  EnginePage.Add('Embedded database - zero-config (recommended)');
  EnginePage.Add('External engine (PostgreSQL, Trino, Oracle, SQL Server, ...)');
  EnginePage.SelectedValueIndex := 0;

  EngineUrlPage := CreateInputQueryPage(EnginePage.ID,
    'External engine', 'Connection details.', '');
  EngineUrlPage.Add('Engine URL (e.g. postgresql+psycopg://user:pass@host:5432/db):', False);
  EngineUrlPage.Add('Materialization store URL (optional):', False);

  ObsPage := CreateInputOptionPage(EngineUrlPage.ID,
    'Observability', 'Where should telemetry go?',
    'Built-in telemetry is always on; this only redirects OTLP export.',
    True, False);
  ObsPage.Add('Built-in only');
  ObsPage.Add('Export to my OpenTelemetry collector');
  ObsPage.SelectedValueIndex := 0;

  ObsEndpointPage := CreateInputQueryPage(ObsPage.ID,
    'Collector endpoint', 'OTLP export target.', '');
  ObsEndpointPage.Add('OTLP endpoint (e.g. http://host:4317):', False);
  ObsEndpointPage.Values[0] := 'http://localhost:4317';
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  { Demo locks the deployment -> skip every engine/obs page. }
  if DemoPage.Values[0] then begin
    if (PageID = EnginePage.ID) or (PageID = EngineUrlPage.ID) or
       (PageID = ObsPage.ID) or (PageID = ObsEndpointPage.ID) then
      Result := True;
    exit;
  end;
  { Follow-ups only when their parent option was chosen. }
  if (PageID = EngineUrlPage.ID) and (EnginePage.SelectedValueIndex <> 1) then Result := True;
  if (PageID = ObsEndpointPage.ID) and (ObsPage.SelectedValueIndex <> 1) then Result := True;
end;

function BoolToStr2(B: Boolean): String;
begin
  if B then Result := 'true' else Result := 'false';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Dir, Cfg, Eng, EUrl, MUrl, Obs, Otlp, DemoV, S: String;
begin
  if CurStep <> ssPostInstall then exit;
  Dir := AddBackslash(GetEnv('USERPROFILE')) + '.provisa';
  if not DirExists(Dir) then CreateDir(Dir);
  Cfg := AddBackslash(Dir) + 'config.yaml';

  if DemoPage.Values[0] then begin
    { Demo locks a known-good, self-contained deployment. }
    Eng := 'duckdb'; EUrl := ''; MUrl := ''; Obs := 'none'; Otlp := ''; DemoV := 'true';
  end else begin
    if EnginePage.SelectedValueIndex = 1 then begin
      Eng := 'sqlalchemy'; EUrl := EngineUrlPage.Values[0]; MUrl := EngineUrlPage.Values[1];
    end else begin
      Eng := 'duckdb'; EUrl := ''; MUrl := '';
    end;
    if ObsPage.SelectedValueIndex = 1 then begin
      Obs := 'collector'; Otlp := ObsEndpointPage.Values[0];
    end else begin
      Obs := 'none'; Otlp := '';
    end;
    DemoV := 'false';
  end;

  S := 'hostname: localhost' + #13#10 +
    'ui_port: 3000' + #13#10 +
    'api_port: 8000' + #13#10 +
    'auto_open_browser: true' + #13#10 +
    'runtime: native' + #13#10 +
    'engine: ' + Eng + #13#10 +
    'engine_url: "' + EUrl + '"' + #13#10 +
    'materialize_url: "' + MUrl + '"' + #13#10 +
    'obs_mode: ' + Obs + #13#10 +
    'otlp_endpoint: "' + Otlp + '"' + #13#10 +
    'demo: ' + DemoV + #13#10 +
    'demo_mode: native' + #13#10;
  SaveStringToFile(Cfg, S, False);
end;
"@

[System.IO.File]::WriteAllText($IssPath, $IssContent, [System.Text.Encoding]::UTF8)

# -- Run Inno Setup compiler ----------------------------------------------------
Write-Host '[build-sfx] Compiling installer with Inno Setup...' -ForegroundColor Cyan
& $Iscc $IssPath
if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed with exit code $LASTEXITCODE" }

if (-not (Test-Path $InstallerPath)) { throw "Expected output $InstallerPath not found" }
Write-Host "[build-sfx] Installer created: $InstallerPath" -ForegroundColor Green

# -- Code signing ---------------------------------------------------------------
if ($env:WINDOWS_CERT_PFX_BASE64) {
    Write-Host '[build-sfx] Signing installer...' -ForegroundColor Cyan
    $PfxPath = [System.IO.Path]::Combine([System.IO.Path]::GetTempPath(), 'provisa-signing.pfx')
    try {
        [System.Convert]::FromBase64String($env:WINDOWS_CERT_PFX_BASE64) `
            | Set-Content -Path $PfxPath -AsByteStream
        $TimestampUrl = if ($env:WINDOWS_CERT_TIMESTAMP_URL) {
            $env:WINDOWS_CERT_TIMESTAMP_URL
        } else {
            'http://timestamp.digicert.com'
        }
        & signtool sign `
            /f  $PfxPath `
            /p  $env:WINDOWS_CERT_PFX_PASSWORD `
            /tr $TimestampUrl `
            /td sha256 `
            /fd sha256 `
            $InstallerPath
        if ($LASTEXITCODE -ne 0) { throw "signtool failed with exit code $LASTEXITCODE" }
        Write-Host '[build-sfx] Installer signed.' -ForegroundColor Green
    } finally {
        Remove-Item -Path $PfxPath -Force -ErrorAction SilentlyContinue
    }
} else {
    Write-Host '[build-sfx] WINDOWS_CERT_PFX_BASE64 not set - skipping signing.' -ForegroundColor Yellow
}

Write-Host "Output: $InstallerPath"
