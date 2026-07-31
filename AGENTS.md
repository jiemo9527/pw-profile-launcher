# AGENTS.md

## Project Scope

This is a Windows desktop launcher for persistent multi-account Chrome Profiles. The main implementation is `app.py`; packaging uses `多账号站点_快速版.spec`.

## Local Commands

Run the application:

```powershell
python app.py
```

Run the available static check:

```powershell
python -m py_compile app.py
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

## Release

- Package output is `dist/多账号站点_快速版/`.
- When deploying over an existing installation, update only the EXE and `_internal/` directory. Never replace the target `data/` directory.
