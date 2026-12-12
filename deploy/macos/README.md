# Taiyi for macOS

Taiyi.app runs a local gateway and opens its web UI in your default browser.
The Mac running the app does not need Python, Node or a terminal.

## Install and start

1. Open the DMG for your Mac's architecture and drag **Taiyi** to **Applications**.
2. Open **Taiyi**. The default address is [http://127.0.0.1:8080/](http://127.0.0.1:8080/).
3. Try `commit my changes`. The offline defaults use a mock executor. A
   `SIMULATED` result means no real commit was made.

This build has no Developer ID signature or Apple notarization. Gatekeeper may
block downloaded builds. Use a trusted local build for testing. Public
distribution still needs signing, notarization, and testing on a clean Mac.

The desktop app accepts only `127.0.0.1` or `localhost` and binds IPv4 loopback.
If port 8080 is busy, quit the program using it or change `port` in the config
file and reopen Taiyi. The app will never open an unverified listener there.

## Configure and upgrade

The first launch creates `~/Library/Application Support/Taiyi/taiyi.yaml`.
In Finder use **Go → Go to Folder** to open the directory. Relative paths
in desktop settings resolve from this folder. The folder also contains
`taiyi.db` (memory), `iteration.db` (task history) and the governance log
`audit.jsonl`. Task checkpoints under `runs/` can contain private conversation data.

To connect a model, use **Config** in the web UI or edit the YAML. The live
provider is bundled. Restart Taiyi to load saved changes. Closing the browser
tab leaves the gateway running. Quit Taiyi from the Dock or Activity Monitor
before restarting, replacing or removing the app.

To upgrade, quit Taiyi, back up the support directory, then replace
`/Applications/Taiyi.app`. Restoring a previous build may also require restoring
its matching backup. Removing the app preserves the support directory, which
can include private credentials. Delete that directory only if you also want
to erase your settings and history.

## Build and verify

On a Mac with Python 3.11+ from the repository root, run

```bash
bash deploy/macos/build.sh --dmg
python3 deploy/macos/smoke.py
```

The script installs `.[live]` and PyInstaller in `.build-venv`, builds
`dist/Taiyi.app` for the build interpreter's architecture, packages
`dist/Taiyi.dmg`, and verifies the disk image. Omit `--dmg` to build just the
app. Use `python3 deploy/macos/smoke.py --app /path/to/Taiyi.app` to test a
copy installed elsewhere.

The smoke test launches the actual app executable three times with an isolated
temporary home and `TAIYI_NO_BROWSER=1`. It checks the health endpoint, UI
assets, first-run config, a built-in Skill, an offline task, persistence of
settings and history, approval recovery and consumption, and exit on SIGTERM. To exercise just the launcher from
a development environment on Linux or macOS, run
`python3 deploy/macos/smoke.py --source`. That check excludes the frozen
binary and DMG.
