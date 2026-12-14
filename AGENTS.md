# AGENTS.md

## Project Scope

This is a Windows desktop launcher for persistent multi-account Chrome Profiles. The main implementation is `app.py`; packaging uses `多账号站点_快速版.spec`.

## Local Commands

Run the application:

```powershell
python app.py
```

Run the checks:

```powershell
python -m py_compile app.py
python -m unittest -v
python offline_check.py
```

Build the distributable:

```powershell
python -m PyInstaller --noconfirm --clean '多账号站点_快速版.spec'
```

## Data Safety

- Treat `data/` as private local state. It contains account names, browser Profiles, cookies, login sessions, and backups; never add it to Git or public issues.
- Preserve an account's `profile` value when changing its display name. Renaming must not move or recreate the Profile directory.
- Do not remove Profile data unless the user explicitly confirms a destructive action.
- Full backups exclude historic backup archives. Restore first creates a safety backup and keeps the backup directory intact.

## Implementation Notes

- Keep Tk UI changes on the Tk main thread. Background workers should marshal UI changes through `root.after`.
- The tray icon runs outside Tk. Tray callbacks must schedule window actions with `root.after`.
- Keep the Windows single-instance mutex in place so a second launch cannot use the same local state concurrently.
- If a packaged dependency loads runtime assets, add them to the PyInstaller spec and verify the built `dist/` contents.
- Browser instances must stay independent: own `--user-data-dir`, own Job Object, own forwarder port, config snapshot at launch. Never kill browsers by image name and never fall back to a direct connection when a configured proxy fails.
- Tk callbacks that touch `proxies.json` must catch `routes.Problem` and show a message; uncaught callback exceptions are silent.
- Verify the frozen build with `多账号站点_快速版.exe --self-test <absolute json path>` and read the JSON result.

## Release

- Package output is `dist/多账号站点_快速版/`.
- When deploying over an existing installation, update only the EXE and `_internal/` directory. Never replace the target `data/` directory.