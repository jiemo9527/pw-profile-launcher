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
- 每个账号可单独设置代理：跟随系统、直接连接、固定代理或 API 提取，支持批量设置、批量导入和测试。

## 代理

在账号列表中选中一个或多个账号（Ctrl / Shift 多选，Ctrl+A 全选当前站点），点击“代理设置”或右键菜单。要给所选浏览器统一配置提取链接，点击“批量 API 提取”，填好 URL 后保存。保存不会调用 API；每个浏览器在下次启动时各自提取，已运行的实例不受影响。

| 模式 | 说明 |
| --- | --- |
| 跟随系统 | 默认值，保持 Chrome 原有网络行为 |
| 直接连接 | 启动参数 `--no-proxy-server`，不使用系统代理 |
| 固定代理 | `host:port`、`http://`、`https://`、`socks5://`，可带用户名密码；也支持 `host:port:user:pass` |
| API 提取 | 每次启动请求提取 URL；支持纯文本和 JSON，可用 `data.0` 形式的 JSON 路径，自动跟随跳转 |

- 每个运行中的浏览器有独立的 `--user-data-dir`、进程树（Windows Job Object）和本地转发端口（仅监听 `127.0.0.1`）。上游认证由转发器处理，凭据不出现在 Chrome 命令行中。
- 代理不可用时启动失败或请求返回错误，不会回退到直连或系统代理。
- 启用代理时会禁用 QUIC、浏览器扩展和非代理 UDP（WebRTC），并阻止 Chrome 本地 DNS 解析。
- 启动前默认检测出口 IP：并发请求 Cloudflare、ip.sb、icanhazip、腾讯、IPIP，按此顺序取第一个成功结果；可为账号单独指定检测地址。可选“禁止共用出口 IP”。
- 修改代理配置在账号下次启动时生效，不影响正在运行的实例。
- 代理配置保存在 `data/proxies.json`，使用 Windows DPAPI 按当前用户加密；换电脑或换用户还原后需重新设置。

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
- `data/proxies.json`：按账号保存的代理配置（DPAPI 加密）。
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
routes.py                 Proxy parsing, encrypted storage, API extraction, per-instance forwarder
owned.py                  Profile directory lock and Job Object browser launch
proxy_ui.py               Proxy dialogs and batch actions
offline_check.py          Offline multi-instance self-test (also `--self-test` in the EXE)
test_proxy.py             Unit and regression tests
assets/launcher.ico       Application and tray icon
requirements.txt          Python dependencies
多账号站点_快速版.spec      PyInstaller build definition
AGENTS.md                 Contributor and agent guidance
```

## 验证

```powershell
python -m py_compile app.py
python -m unittest -v
python offline_check.py
```

`offline_check.py` 使用临时 Profile、本地测试服务器和本机 Chrome 同时启动 10 个无头实例，验证代理、Cookie/LocalStorage 隔离与单实例故障互不影响，不会读取 `data/`。打包后可运行 `多账号站点_快速版.exe --self-test <结果.json>` 做同样的检查。