# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Build the Windows (x64, MSVC) PG-extension bundle: what PostgreSQL's own meson build makes with
# MSVC. The tree has scripts/ci/build_pg_extensions.sh's layout (lib/<name>.dll,
# share/extension/*, manifest.json), so the same smoke test, collect step and installers read it.
#
# Members: file_fdw, postgres_fdw, fuzzystrmatch (contrib, no external runtime dependency).
# Not built for Windows, each for its upstream's reason:
#   sqlite_fdw, mysql_fdw  PGXS makefiles only; no MSVC build exists upstream.
#   pg_clickhouse          PGXS makefile only; no MSVC build exists upstream.
#   pg_duckdb              upstream supports Linux and macOS only.
#   plpython3              staging links the interpreter's libpython by a Unix name (REQ-1494);
#                          the Windows path for that does not exist.
#
# Env: PG_VERSION (pgserver's: 16.11). Output: dist/pg-ext/windows-x64, dist/provisa-pg-ext-windows-x64.tar.gz.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

$pgVersion = $env:PG_VERSION
if (-not $pgVersion) { throw 'PG_VERSION is not set' }
$pgMajor = $pgVersion.Split('.')[0]
$root = (Resolve-Path "$PSScriptRoot/../..").Path
$cache = Join-Path $HOME '.cache/provisa-fdw'
$src = Join-Path $cache "postgresql-$pgVersion"
$build = Join-Path $src 'build-msvc'
# "pgsql" in the prefix: modules install to lib/ and extension files to share/extension/, the
# layout of a Windows PostgreSQL (and pgserver's), not lib/postgresql/.
$prefix = Join-Path $cache "pgsql-win-$pgVersion"
$out = Join-Path $root 'dist/pg-ext/windows-x64'
New-Item -ItemType Directory -Force -Path $cache | Out-Null

Write-Host "== MSVC developer environment (x64) =="
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
Import-Module (Join-Path $vs 'Common7/Tools/Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -DevCmdArguments '-arch=x64 -host_arch=x64' -SkipAutomaticLocation

Write-Host "== PostgreSQL $pgVersion with meson + MSVC =="
if (-not (Test-Path (Join-Path $prefix 'bin/pg_config.exe'))) {
  if (-not (Test-Path $src)) {
    # The release tag's source, not the release tarball: a PostgreSQL 16 tarball carries the
    # parser and catalog files configure's distprep generated (gram.c, postgres.bki, ...), and
    # meson refuses a source tree holding them ("Conflicting files in source directory", dry run
    # 46717409445). meson generates them itself (winflexbison3, the workflow's flex and bison).
    $tag = 'REL_' + $pgVersion.Replace('.', '_')
    git clone -q --depth 1 --branch $tag https://github.com/postgres/postgres.git $src
  }
  python -m pip install -q meson ninja
  meson setup $build $src --prefix=$prefix --buildtype=release `
    -Dssl=none -Dnls=disabled -Dicu=disabled -Dzlib=disabled -Dreadline=disabled `
    -Dlz4=disabled -Dzstd=disabled -Dplpython=disabled -Dplperl=disabled -Dpltcl=disabled `
    -Dtap_tests=disabled
  ninja -C $build
  ninja -C $build install
}

Write-Host "== collect into $out =="
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force -Path (Join-Path $out 'lib'), (Join-Path $out 'share/extension') | Out-Null
$rows = @()
foreach ($name in 'file_fdw', 'postgres_fdw', 'fuzzystrmatch') {
  $dll = Join-Path $prefix "lib/$name.dll"
  if (-not (Test-Path $dll)) { throw "the build made no $name.dll under $prefix/lib" }
  Copy-Item $dll (Join-Path $out 'lib')
  Copy-Item (Join-Path $prefix "share/extension/$name.control") (Join-Path $out 'share/extension')
  Get-ChildItem (Join-Path $prefix "share/extension/$name--*.sql") | Copy-Item -Destination (Join-Path $out 'share/extension')
  $sha = (Get-FileHash -Algorithm SHA256 (Join-Path $out "lib/$name.dll")).Hash.ToLower()
  $rows += [ordered]@{ name = $name; key = $name; file = "lib/$name.dll"; sha256 = $sha; redistribution = 'bundled'; runtime_deps = '' }
}
$manifest = [ordered]@{ os = 'windows'; arch = 'x64'; pg_major = $pgMajor; artifacts = $rows }
# UTF-8 without a byte-order mark: the readers are json.loads on a decoded file.
[System.IO.File]::WriteAllText((Join-Path $out 'manifest.json'), ($manifest | ConvertTo-Json -Depth 4))

Write-Host "== package =="
$tarballOut = Join-Path $root 'dist/provisa-pg-ext-windows-x64.tar.gz'
tar -czf $tarballOut -C $out .
$hash = (Get-FileHash -Algorithm SHA256 $tarballOut).Hash.ToLower()
[System.IO.File]::WriteAllText("$tarballOut.sha256", "$hash  provisa-pg-ext-windows-x64.tar.gz`n")
Get-Content (Join-Path $out 'manifest.json')
