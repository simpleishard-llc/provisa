# Provisa macOS DMG — Phase AF2a

`Provisa.dmg` is the one macOS installer. It has two tiers and no VM:

- **Native tier (default):** a python-build-standalone interpreter with provisa already
  installed. First launch copies it to `~/.provisa/venv`. No Docker needed.
- **Docker tier (the Trino engine, or observability or the demo on Docker):** runs
  `docker compose` on the user's own Docker (Docker Desktop or colima). The DMG doesn't carry
  its files. First launch takes them from beside the installer, or downloads them from the
  release.

## Files the Docker tier needs

Each is an asset of the same release. First launch looks beside `Provisa.app`, in
`~/Downloads` and on mounted volumes, and downloads what it doesn't find.

| Asset | Needed for |
|---|---|
| `provisa-compose-<version>.tar.gz` | any Docker deployment: compose files and their config (`build-compose-asset.sh`) |
| `provisa-trino-plugins-<version>.tar.gz` | any Docker deployment: the Trino connectors the stack mounts |
| `provisa-trino-image-<version>.tar.gz` | any Docker deployment: the Trino engine image |
| `provisa-trino-tier-images-<version>.tar.gz` | any Docker deployment: the Hive metastore, MinIO and MinIO client images |
| `provisa-core-images-arm64-<version>.sha256` and each asset it lists | any Docker deployment: the app and service images |
| `provisa-obs-images-<version>.tar.gz` | observability on Docker |
| `provisa-demo-images-<version>.tar.gz` | the demo on Docker |

## What's inside the DMG

```
Provisa.app/
  Contents/
    Info.plist                   macOS app metadata
    MacOS/
      ProvisaLauncher            Native Swift launcher (handles first-launch)
      first-launch.sh            Tier setup (native venv or Docker image load)
    Resources/
      provisa-cli                The provisa start/stop/status/... CLI
      VERSION                    Release version stamped into the installed tier
runtime/                         Hidden DMG content: prebuilt interpreter
```

## Building

### Prerequisites (build host only)

- macOS on Apple Silicon
- `uv`, Node.js and the Rust toolchain
- `hdiutil` (built into macOS)
- `codesign` + `xcrun` (Xcode Command Line Tools)
- `curl`, `tar`

### Local build (no signing)

```bash
packaging/macos/build-dmg.sh
# Output: packaging/macos/dist/Provisa.dmg
```

Signing and notarization are skipped automatically when the env vars below are absent.

### Signed + notarized build (CI / release)

Set these env vars before running `build-dmg.sh`:

| Variable | Description |
|---|---|
| `APPLE_DEVELOPER_ID` | Developer ID Application cert name, e.g. `Developer ID Application: Acme Corp (TEAMID)` |
| `APPLE_NOTARYTOOL_APPLE_ID` | Apple ID used for notarization |
| `APPLE_NOTARYTOOL_PASSWORD` | App-specific password for the Apple ID |
| `APPLE_NOTARYTOOL_TEAM_ID` | 10-character Apple Team ID |

### The compose asset

```bash
packaging/macos/build-compose-asset.sh <version> <out-dir>
# Output: <out-dir>/provisa-compose-<version>.tar.gz, from the files of HEAD
```

## First-launch flow

1. User drags `Provisa.app` → `/Applications`, double-clicks.
2. `provisa-launcher` detects `~/.provisa/.first-launch-complete` is absent.
3. `first-launch.sh` runs:
   - Native tier: copies the bundled runtime to `~/.provisa/venv`
   - Docker tier: checks Docker is running, stages the compose files to
     `~/.provisa/compose/` and the Trino plugins to `~/.provisa/compose/trino/plugins/`,
     acquires the Trino image and the core image assets (listed in `provisa-core-images-arm64-<version>.sha256`)
     and loads them with `docker load`. Observability and the demo on Docker each add
     `~/.provisa/extensions/<name>/docker-compose.<name>.yml`, which the CLI adds to the stack
   - Writes `~/.provisa/config.yaml` (`runtime: native` or `runtime: docker`)
   - Installs `/usr/local/bin/provisa` CLI (prompts for password via osascript if needed)
   - Writes sentinel file `~/.provisa/.first-launch-complete`
4. Subsequent launches skip setup and delegate directly to the `provisa` CLI.

## CLI commands (unchanged from standard install)

```
provisa start       Start all services
provisa stop        Stop all services
provisa restart     Restart
provisa status      Service health
provisa open        Open UI in browser
provisa logs        Tail logs
provisa upgrade     Pull latest version
provisa uninstall   Remove Provisa
```

## GitHub Actions

`.github/workflows/build-dmg.yml` triggers on `v*` tag pushes, builds on `macos-15` (arm64), and uploads the DMG as a GitHub Release asset.

Required repository secrets: `APPLE_DEVELOPER_ID`, `APPLE_NOTARYTOOL_APPLE_ID`, `APPLE_NOTARYTOOL_PASSWORD`, `APPLE_NOTARYTOOL_TEAM_ID`.
