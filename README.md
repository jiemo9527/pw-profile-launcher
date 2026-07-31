# 多账号站点启动器

用于在 Windows 上管理多个站点和多个独立 Chrome Profile 的本地桌面启动器。每个账号都有独立的浏览器数据目录，因此登录态不会相互干扰。

## 功能

- 管理多个站点及其账号，支持单个或当前站点全部启动、停止。
- 每账号使用固定的持久化 Chrome Profile，保留 Cookie 和登录态。
- 安全重命名账号或站点显示名称，不移动已有 Profile。
- 克隆账号配置，复制 Profile、Cookie 和登录态，并自动跳过 Chromium 锁文件。
- 完整备份账号配置、站点、设置和 Profiles；备份进度可见，历史备份不会被嵌套打包。
- 选择备份 ZIP 覆盖还原；还原前自动创建安全备份。
- 点击窗口关闭按钮后最小化到系统托盘，可从托盘菜单恢复窗口或退出。
- 使用 Windows 命名互斥锁，避免同一程序多开并同时访问同一份数据。

## 安装与运行

需要 Python 3.12+ 和 Windows。

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

程序默认使用本机 Chrome。若需要 Playwright 托管的 Chromium，可额外运行：

```powershell
python -m playwright install chromium
```

## 使用说明

1. 选择或新增站点。
2. 在站点内新增账号；首次启动后完成相应站点登录。
3. 后续启动会使用同一账号的 Profile，保持独立登录态。
4. 在“设置中心”使用“备份数据”创建 ZIP，或使用“覆盖还原备份”恢复历史备份。
5. 点击 X 后可在 Windows 系统托盘找到程序，右键选择“显示主窗口”或“退出程序”。

## 数据与安全

运行时数据位于程序目录的 `data/`：

- `data/accounts.json`：账号显示名称和 Profile 映射。
- `data/sites.json`：站点配置。
- `data/settings.json`：本地设置。
- `data/profiles/`：浏览器 Profile、Cookie 和登录态。
- `data/backups/`：备份 ZIP 和还原前安全备份。

`data/` 已被 Git 忽略，绝不能提交到公开仓库或分享给他人，因为它可能包含账号信息和登录凭据。

## 打包

```powershell
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean '多账号站点_快速版.spec'
```

输出目录为 `dist/多账号站点_快速版/`。部署更新时只替换 EXE 和 `_internal/`，保留原有 `data/`。

## 项目结构

```text
app.py                    Main application
assets/launcher.ico       Application and tray icon
requirements.txt          Python dependencies
多账号站点_快速版.spec      PyInstaller build definition
AGENTS.md                 Contributor and agent guidance
```

## 验证

```powershell
python -m py_compile app.py
```
