import routes, owned
from proxy_ui import ProxyUI
import ctypes
import json
import shutil
import tempfile
import threading
import time
import tkinter as tk
import zipfile
import sys
from datetime import datetime
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, simpledialog

import pystray
import ttkbootstrap as ttk
from PIL import Image
from playwright.sync_api import sync_playwright


APP_TITLE = "多账号站点"
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
DATA_DIR = BASE_DIR / "data"
PROFILES_DIR = DATA_DIR / "profiles"
ACCOUNTS_FILE = DATA_DIR / "accounts.json"
SITES_FILE = DATA_DIR / "sites.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
BACKUPS_DIR = DATA_DIR / "backups"
ICON_FILE = RESOURCE_DIR / "assets" / "launcher.ico"
INSTANCE_MUTEX_NAME = "Local\\pw_profile_launcher_single_instance"
INSTANCE_MUTEX = None

DEFAULT_SITES = {
    "xianyu": {
        "label": "闲鱼",
        "url": "https://seller.goofish.com/?site=COMMONPRO&spm=a21107h.42826273.0.0#/im",
        "launch_mode": "native_chrome",
    },
}

SITES = dict(DEFAULT_SITES)

DEFAULT_SETTINGS = {
    "browser_channel": "chrome",
    "page_timeout_sec": 90,
    "stop_wait_sec": 8,
}


def sanitize_name(value: str) -> str:
    value = str(value).strip().rstrip(". ")
    for ch in '<>:"/\\|?*':
        value = value.replace(ch, "_")
    return value or "account"


def profile_name(site_id: str, account_name: str) -> str:
    return f"{site_id}__{sanitize_name(account_name)}"


def account_key(account: dict) -> str:
    return f"{account['site']}::{account['name']}"


def acquire_single_instance() -> bool:
    global INSTANCE_MUTEX
    if sys.platform != "win32":
        return True

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)

    handle = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX_NAME)
    if not handle:
        return True
    if ctypes.get_last_error() == 183:
        kernel32.CloseHandle(handle)
        ctypes.windll.user32.MessageBoxW(None, "程序已在系统托盘运行，请勿重复打开。", APP_TITLE, 0x30)
        return False

    INSTANCE_MUTEX = handle
    return True


def load_accounts() -> list[dict]:
    if not ACCOUNTS_FILE.exists():
        return []
    try:
        raw = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []

    seen = set()
    out = []
    for item in raw:
        if isinstance(item, str):
            item = {"name": item, "site": "xianyu"}
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        site = str(item.get("site", "xianyu")).strip()
        if not name or site not in SITES:
            continue
        p = str(item.get("profile") or profile_name(site, name)).strip()
        account = {"name": name, "site": site, "profile": sanitize_name(p)}
        k = account_key(account)
        if k in seen:
            continue
        seen.add(k)
        out.append(account)
    return out


def save_accounts(accounts: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ACCOUNTS_FILE.write_text(json.dumps(accounts, ensure_ascii=False, indent=2), encoding="utf-8")


def load_sites() -> dict:
    sites = dict(DEFAULT_SITES)
    if not SITES_FILE.exists():
        return sites
    try:
        raw = json.loads(SITES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return sites
    if not isinstance(raw, dict):
        return sites

    # 新格式：{"sites": {...}}
    if isinstance(raw.get("sites"), dict):
        source = raw["sites"]
        sites = {}
    else:
        # 兼容旧格式：直接存自定义站点（自动并入默认站点）
        source = raw

    for site_id, cfg in source.items():
        if not isinstance(site_id, str) or not isinstance(cfg, dict):
            continue
        sid = site_id.strip()
        if not sid:
            continue
        label = str(cfg.get("label", "")).strip()
        url = str(cfg.get("url", "")).strip()
        if (not label) or (not url):
            continue
        launch_mode = str(cfg.get("launch_mode", "native_chrome")).strip() or "native_chrome"
        sites[sid] = {"label": label, "url": url, "launch_mode": launch_mode}
    return sites


def save_sites(sites: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"sites": sites}
    SITES_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    if not SETTINGS_FILE.exists():
        return settings
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return settings
    if not isinstance(raw, dict):
        return settings

    channel = str(raw.get("browser_channel", settings["browser_channel"]))
    if channel in {"chrome", "msedge", "chromium"}:
        settings["browser_channel"] = channel

    for key in ("page_timeout_sec", "stop_wait_sec"):
        try:
            value = int(raw.get(key, settings[key]))
            settings[key] = max(5, min(value, 300))
        except Exception:
            pass
    return settings


def save_settings(settings: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")


class SessionThread(threading.Thread):
    def __init__(self, account: dict, settings: dict, config: dict):
        super().__init__(daemon=True)
        self.account = dict(account)
        self.settings = dict(settings)
        self.stop_event = threading.Event()
        self.started_ok = False
        self.error = ""
        self.route = routes.Route(config,self.stop_event)
        self.site = dict(SITES[account["site"]])
        self.extra = []

    def stop(self):
        self.stop_event.set()

    @staticmethod
    def _chrome_path() -> str | None:
        paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
        ]
        for p in paths:
            if Path(p).exists():
                return p
        return None

    def run(self):
        try:
            path = (PROFILES_DIR / self.account['profile']).resolve()
            if path.parent != PROFILES_DIR.resolve() or path.name.casefold()!=self.account['profile'].casefold():
                raise routes.Problem('Profile 路径异常')
            path.mkdir(parents=True, exist_ok=True)
            with owned.reserve(path):
                self.route.start()
                if self.stop_event.is_set():
                    return
                flags = self.route.flags()
                if not self.site['url'].lower().startswith(('http://','https://','about:blank')):
                    raise routes.Problem('站点 URL 无效')
                if self.site.get('launch_mode','native_chrome')=='native_chrome':
                    chrome = self._chrome_path()
                    if not chrome:
                        raise routes.Problem('未找到 Chrome')
                    owned.launch(self,[chrome, f'--user-data-dir={path}', '--profile-directory=Default',
                        '--no-first-run','--no-default-browser-check','--disable-background-mode',
                        *flags,*self.extra,self.site['url']])
                else:
                    self.play(self.site,path,flags)
        except routes.Problem as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = '启动异常：'+type(exc).__name__
            if isinstance(exc, ModuleNotFoundError):
                self.error += ' ' + str(exc.name)
        finally:
            self.route.close()

    def play(self,site,user_data_dir,flags):
        try:
            with sync_playwright() as p:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(user_data_dir),
                    channel=self.settings.get("browser_channel", "chrome"),
                    headless=False,
                    args=["--new-window",*flags],
                )
                page = context.pages[0] if context.pages else context.new_page()
                timeout_ms = int(self.settings.get("page_timeout_sec", 90)) * 1000
                page.goto(site["url"], wait_until="domcontentloaded", timeout=timeout_ms)
                self.started_ok = True
                probe_failures = 0

                while not self.stop_event.is_set():
                    try:
                        # 手动关闭所有窗口时，persistent context 的 pages 会变空
                        pages = [pg for pg in context.pages if not pg.is_closed()]
                        if not pages:
                            self.error = "浏览器窗口已手动关闭"
                            break

                        # 只做窗口存活探测，不因页面跳转目标变化判定为异常
                        probe_failures = 0
                    except Exception:
                        probe_failures += 1
                        if probe_failures >= 8:
                            self.error = "浏览器实例已退出"
                            break

                    time.sleep(0.6)

                try:
                    context.close()
                except Exception:
                    pass
        except Exception as e:
            self.error = (str(e).strip().splitlines() or [type(e).__name__])[0][:200]


class App(ProxyUI):
    key = staticmethod(account_key)
    def __init__(self, root: ttk.Window):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1240x800")
        self.root.minsize(1040, 680)

        style = ttk.Style()
        style.configure("Treeview", rowheight=34, font=("Microsoft YaHei UI", 10))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))

        self.proxy_path = DATA_DIR / 'proxies.json'
        self.reload_routes()
        self.accounts = load_accounts()
        self.settings = load_settings()
        self.sessions: dict[str, SessionThread] = {}
        self.current_site = tk.StringVar(value=next(iter(SITES)))
        self.current_view = tk.StringVar(value="main")
        self.backup_in_progress = False
        self.restore_in_progress = False
        self.clone_in_progress = False
        self.tray_icon: pystray.Icon | None = None
        self.tray_ready = threading.Event()
        self.tray_tip_shown = False
        self.data_task_progress = tk.DoubleVar(value=0)
        self.data_task_status = tk.StringVar(value="等待操作")

        self.settings_vars: dict[str, tk.StringVar] = {}

        self.render()
        self._create_tray_icon()
        self._refresh_ui_loop()

        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)

    def _create_tray_icon(self):
        try:
            image = Image.open(ICON_FILE).convert("RGBA")
        except Exception:
            image = Image.new("RGBA", (64, 64), "#0d6efd")

        self.tray_icon = pystray.Icon(
            "pw_profile_launcher",
            icon=image,
            title=APP_TITLE,
            menu=pystray.Menu(
                pystray.MenuItem("显示主窗口", self._show_window_from_tray, default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出程序", self._quit_from_tray),
            ),
        )
        self.tray_icon.run_detached(setup=self._mark_tray_ready)

    def _mark_tray_ready(self, icon):
        icon.visible = True
        self.tray_ready.set()

    def _show_window_from_tray(self, icon, item):
        self.root.after(0, self.show_window)

    def _quit_from_tray(self, icon, item):
        self.root.after(0, self.quit_app)

    def hide_window(self):
        if self.tray_icon and self.tray_ready.is_set():
            try:
                self.tray_icon.visible = True
                if not self.tray_tip_shown:
                    self.tray_icon.notify("程序已最小化到系统托盘，可右键图标唤起或退出。", APP_TITLE)
                    self.tray_tip_shown = True
            except Exception:
                pass
        self.root.withdraw()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def render(self):
        for w in self.root.winfo_children():
            w.destroy()
        if self.current_view.get() == "settings":
            self._build_settings_ui()
        else:
            self._build_ui()

    def _build_ui(self):
        shell = ttk.Frame(self.root, padding=14)
        shell.pack(fill="both", expand=True)

        side = ttk.Labelframe(shell, text="站点菜单", padding=12, width=250)
        side.pack(side="left", fill="y", padx=(0, 12))
        side.pack_propagate(False)

        ttk.Label(side, text="Multi-Site Launcher", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        ttk.Label(side, text="企业工作台", bootstyle="secondary", font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(0, 10))

        for site_id, site in SITES.items():
            active = site_id == self.current_site.get()
            ttk.Button(
                side,
                text=f"◉ {site['label']}" if active else f"○ {site['label']}",
                bootstyle="primary" if active else "light",
                command=lambda s=site_id: self.switch_site(s),
                width=20,
            ).pack(fill="x", pady=4)

        ttk.Separator(side).pack(fill="x", pady=10)
        ttk.Button(side, text="⚙ 设置中心", command=self.show_settings, bootstyle="secondary-outline", width=20).pack(fill="x", pady=4)
        ttk.Button(side, text="＋ 新增站点", command=self.add_site, bootstyle="info-outline", width=20).pack(fill="x", pady=4)
        ttk.Button(side, text="✎ 重命名站点", command=self.rename_site, bootstyle="info-outline", width=20).pack(fill="x", pady=4)
        ttk.Button(side, text="－ 删除站点", command=self.delete_site, bootstyle="danger-outline", width=20).pack(fill="x", pady=4)
        ttk.Button(side, text="⏻ 全局停止并退出", command=self.quit_app, bootstyle="danger", width=20).pack(fill="x", pady=(12, 4))

        content = ttk.Frame(shell)
        content.pack(side="left", fill="both", expand=True)

        site_id = self.current_site.get()
        site = SITES[site_id]

        heading = ttk.Frame(content)
        heading.pack(fill="x", pady=(0, 8))
        ttk.Label(heading, text=site["label"], font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w")
        site_url = ttk.Label(heading, text=site["url"], bootstyle="secondary", font=("Consolas", 9))
        site_url.pack(fill="x", pady=(3, 0))
        site_url.bind("<Configure>", lambda event: site_url.configure(wraplength=max(1, event.width)))

        def actions(title, buttons):
            group = ttk.Labelframe(content, text=title, padding=(6, 4))
            group.pack(fill="x", pady=(0, 6))
            controls = [ttk.Button(group, text=label, command=command, bootstyle=style)
                        for label, command, style in buttons]
            columns = 0

            def arrange(width):
                nonlocal columns
                widths = [button.winfo_reqwidth() + 6 for button in controls]
                count = len(widths)
                while count > 1 and sum(max(widths[i::count]) for i in range(count)) > width - 20:
                    count -= 1
                if count != columns:
                    columns = count
                    for i, button in enumerate(controls):
                        button.grid(row=i // columns, column=i % columns, sticky="ew", padx=(0, 6), pady=2)

            arrange(1_000_000)
            group.bind("<Configure>", lambda event: arrange(event.width))

        actions("浏览器运行", [
            ("启动选中", self.launch_selected, "success"),
            ("停止选中", self.stop_selected, "danger-outline"),
            ("全部启动", self.launch_all_site, "success-outline"),
            ("全部停止", self.stop_all_site, "danger-outline"),
        ])
        actions("账号管理", [
            ("新建账号", self.add_account, "primary-outline"),
            ("重命名账号", self.rename_account, "secondary-outline"),
            ("克隆账号配置", self.clone_account, "secondary-outline"),
            ("删除账号", self.delete_account, "danger-outline"),
        ])
        actions("代理管理", [
            ("代理设置", self.proxy_dialog, "secondary-outline"),
            ("批量 API 提取", self.batch_api_dialog, "primary-outline"),
            ("批量导入固定代理", self.import_routes, "secondary-outline"),
            ("测试所选代理", self.batch_test, "secondary-outline"),
            ("清除代理", self.clear_routes, "danger-outline"),
        ])
        ttk.Label(content, text="账号列表 · Ctrl / Shift 多选，Ctrl+A 全选 · “全部”仅作用于当前站点", bootstyle="secondary").pack(anchor="w", pady=(2, 4))
        table = ttk.Frame(content)
        table.pack(fill="both", expand=True)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            table, columns=("name", "status", "mode", "ip", "profile"), show="headings", height=10
        )
        scroll_y = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scroll_x = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")

        def select_all_accounts(_event):
            self.tree.selection_set(self.tree.get_children())
            return 'break'

        self.tree.bind('<Control-a>', select_all_accounts)
        self.tree.bind("<Button-3>", self.popup)
        for key, label, width, anchor in (
            ("name", "账号", 160, "w"),
            ("status", "运行状态", 150, "center"),
            ("mode", "代理模式", 108, "center"),
            ("ip", "出口 IP", 135, "center"),
            ("profile", "Profile", 160, "w"),
        ):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=80, anchor=anchor)

        self.refresh_tree()

    def switch_site(self, site_id: str):
        self.current_site.set(site_id)
        self.render()

    def show_settings(self):
        self.current_view.set("settings")
        self.render()

    def show_main(self):
        self.current_view.set("main")
        self.render()

    def site_accounts(self) -> list[dict]:
        return [a for a in self.accounts if a["site"] == self.current_site.get()]

    def refresh_tree(self):
        selected = self.tree.selection()
        selected_id = selected[0] if selected else None

        for i in self.tree.get_children():
            self.tree.delete(i)
        for acc in self.site_accounts():
            k = account_key(acc)
            t = self.sessions.get(k)
            alive = t and t.is_alive()
            status = ('运行中' if t.started_ok else '准备中') if alive else (t.error if t and t.error else '离线')
            mode = t.route.c['mode'] if alive else self.config(acc)['mode'] if self.configs is not None else '配置损坏'
            ip = t.route.ip if alive else ''
            self.tree.insert('', 'end', iid=k, values=(acc['name'],status,mode,ip,acc['profile']))
        self.tree.selection_set([k for k in selected if self.tree.exists(k)])
        if selected_id and self.tree.exists(selected_id):
            self.tree.focus(selected_id)

    def selected_key(self) -> str | None:
        selected = self.tree.selection()
        return selected[0] if selected else None

    def add_account(self):
        if self._block_data_task("新建账号"):
            return
        name = simpledialog.askstring("新建账号", f"当前站点：{SITES[self.current_site.get()]['label']}\n请输入账号名", parent=self.root)
        if not name:
            return
        name = name.strip()
        if not name:
            return
        account = {
            "name": name,
            "site": self.current_site.get(),
            "profile": profile_name(self.current_site.get(), name),
        }
        if any(account_key(a) == account_key(account) for a in self.accounts):
            messagebox.showwarning("提示", "该站点下已存在同名账号")
            return
        if any(a['profile'].casefold()==account['profile'].casefold() for a in self.accounts) or (PROFILES_DIR/account['profile']).exists():
            return messagebox.showerror('目录冲突','Profile 已存在，请换一个名称')
        self.accounts.append(account)
        save_accounts(self.accounts)
        self.refresh_tree()

    def rename_account(self):
        if self._block_data_task("重命名账号"):
            return
        k = self.selected_key()
        if not k:
            return
        account = next((a for a in self.accounts if account_key(a) == k), None)
        if not account:
            return

        name = simpledialog.askstring(
            "重命名账号",
            "请输入新的账号显示名称（浏览器 Profile 和登录态不会变）",
            initialvalue=account["name"],
            parent=self.root,
        )
        if name is None:
            return
        name = name.strip()
        if not name:
            messagebox.showwarning("提示", "账号名称不能为空")
            return
        if name == account["name"]:
            return

        renamed = {**account, "name": name}
        if any(account_key(a) == account_key(renamed) for a in self.accounts):
            messagebox.showwarning("提示", "该站点下已存在同名账号")
            return
        session = self.sessions.get(k)
        if session and session.is_alive():
            if not messagebox.askyesno("重命名账号", "该账号正在运行，需先停止后才能重命名。是否停止并继续？"):
                return
            self.stop_session(k)
            if session.is_alive():
                return messagebox.showwarning("等待停止","请在完全停止后重试")

        account["name"] = name
        save_accounts(self.accounts)
        self.refresh_tree()

    def clone_account(self):
        if self._block_data_task("克隆账号配置"):
            return
        if self.clone_in_progress:
            messagebox.showinfo("提示", "账号配置正在克隆中。")
            return
        k = self.selected_key()
        if not k:
            return
        source = next((a for a in self.accounts if account_key(a) == k), None)
        if not source:
            return

        name = simpledialog.askstring(
            "克隆账号配置",
            "请输入新账号名称\n将复制源账号的浏览器 Profile、Cookie 和登录态。",
            parent=self.root,
        )
        if name is None:
            return
        name = name.strip()
        if not name:
            messagebox.showwarning("提示", "账号名称不能为空")
            return

        cloned = {
            "name": name,
            "site": source["site"],
            "profile": profile_name(source["site"], name),
        }
        if any(account_key(a) == account_key(cloned) for a in self.accounts):
            messagebox.showwarning("提示", "该站点下已存在同名账号")
            return

        source_dir = PROFILES_DIR / source["profile"]
        target_dir = PROFILES_DIR / cloned["profile"]
        if not source_dir.is_dir():
            messagebox.showwarning("提示", "源账号还没有浏览器 Profile，无法克隆配置")
            return
        if target_dir.exists():
            messagebox.showwarning("提示", "新账号的 Profile 目录已存在，请使用其他名称")
            return

        session = self.sessions.get(k)
        if session and session.is_alive():
            if not messagebox.askyesno("克隆账号配置", "源账号正在运行，需先停止后才能复制完整配置。是否停止并继续？"):
                return
            self.stop_session(k)

        if not messagebox.askyesno("克隆账号配置", f"确认将“{source['name']}”的配置复制为“{name}”？"):
            return

        if session and session.is_alive():
            return messagebox.showwarning('等待停止','请在完全停止后重试')
        if not self.proxy_ready():
            return
        cfg = self.config(source)
        self.clone_cfg = cfg if cfg['mode']!=routes.MODES[0] and messagebox.askyesno('克隆','同时复制代理配置？选择否将跟随系统。') else None
        self.clone_in_progress = True
        threading.Thread(
            target=self._copy_profile,
            args=(source_dir, target_dir, cloned),
            daemon=True,
        ).start()

    def _copy_profile(self, source_dir: Path, target_dir: Path, cloned: dict):
        try:
            # Chromium 的锁文件不能复制，否则新 Profile 可能无法启动。
            shutil.copytree(
                source_dir,
                target_dir,
                ignore=shutil.ignore_patterns("SingletonLock", "SingletonCookie", "SingletonSocket", "LOCK"),
            )
        except Exception as e:
            shutil.rmtree(target_dir, ignore_errors=True)
            error = str(e)
            self.root.after(0, lambda: self._finish_clone(error=error))
            return

        self.root.after(0, lambda: self._finish_clone(cloned=cloned))

    def _finish_clone(self, cloned: dict | None = None, error: str = ""):
        self.clone_in_progress = False
        if error:
            messagebox.showerror("克隆失败", f"无法复制账号配置：\n{error}")
            return
        if not cloned:
            return
        if not self.safe_store({cloned['profile']: self.clone_cfg}):
            shutil.rmtree(PROFILES_DIR / cloned["profile"], ignore_errors=True)
            return
        self.accounts.append(cloned)
        save_accounts(self.accounts)
        self.refresh_tree()
        messagebox.showinfo("克隆完成", f"已创建账号“{cloned['name']}”，其 Profile 已独立保存。")

    def add_site(self):
        if self._block_data_task("新增站点"):
            return
        site_id = simpledialog.askstring(
            "新增站点",
            "请输入站点ID（英文/数字/下划线），例如：my_site",
            parent=self.root,
        )
        if not site_id:
            return
        site_id = sanitize_name(site_id).lower()
        if site_id in SITES:
            messagebox.showwarning("提示", "该站点ID已存在")
            return

        label = simpledialog.askstring("新增站点", "请输入站点显示名称", parent=self.root)
        if not label:
            return
        label = label.strip()
        if not label:
            return

        url = simpledialog.askstring("新增站点", "请输入站点 URL（https://...）", parent=self.root)
        if not url:
            return
        url = url.strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            messagebox.showwarning("提示", "URL 需以 http:// 或 https:// 开头")
            return

        SITES[site_id] = {"label": label, "url": url, "launch_mode": "native_chrome"}
        save_sites(SITES)
        self.current_site.set(site_id)
        self.render()

    def rename_site(self):
        if self._block_data_task("重命名站点"):
            return
        site_id = self.current_site.get()
        site = SITES.get(site_id)
        if not site:
            return
        label = simpledialog.askstring(
            "重命名站点",
            "请输入新的站点显示名称（站点 ID、账号和 Profile 不会变）",
            initialvalue=site["label"],
            parent=self.root,
        )
        if label is None:
            return
        label = label.strip()
        if not label:
            messagebox.showwarning("提示", "站点名称不能为空")
            return
        if label == site["label"]:
            return
        site["label"] = label
        save_sites(SITES)
        self.render()

    def delete_site(self):
        if self._data_task_active() or self.clone_in_progress:
            messagebox.showwarning("提示", "备份或克隆进行中，请完成后再删除站点。")
            return
        site_id = self.current_site.get()
        site_label = SITES.get(site_id, {}).get("label", site_id)
        if len(SITES) <= 1:
            messagebox.showwarning("提示", "至少需要保留一个站点")
            return
        if not self.proxy_ready():
            return
        if not messagebox.askyesno("删除站点", f"确认删除站点“{site_label}”？\n该站点下账号会一并删除。"):
            return

        site_account_keys = [account_key(a) for a in self.accounts if a["site"] == site_id]
        for k in site_account_keys:
            self.stop_session(k)

        if any(self.sessions[k].is_alive() for k in site_account_keys if k in self.sessions):
            return messagebox.showwarning('等待停止','请在完全停止后重试')
        if not self.safe_store({a['profile']: None for a in self.accounts if a['site'] == site_id}):
            return
        self.accounts = [a for a in self.accounts if a["site"] != site_id]
        save_accounts(self.accounts)

        if site_id in SITES:
            del SITES[site_id]
        save_sites(SITES)

        self.current_site.set(next(iter(SITES.keys())))
        self.render()

    def delete_account(self):
        if self._data_task_active() or self.clone_in_progress:
            messagebox.showwarning("提示", "备份或克隆进行中，请完成后再删除账号。")
            return
        k = self.selected_key()
        if not k:
            return
        target = next((a for a in self.accounts if account_key(a) == k), None)
        if not target or not self.proxy_ready():
            return
        if not messagebox.askyesno('删除确认','将删除该账号、代理配置与浏览器数据，是否继续？'):
            return
        if sum(a['profile'].casefold()==target['profile'].casefold() for a in self.accounts)!=1:
            return messagebox.showerror('不能删除','存在共享目录')
        self.stop_session(k)
        if k in self.sessions and self.sessions[k].is_alive():
            return messagebox.showwarning('等待停止','请在完全停止后重试')
        if not self.safe_store({target['profile']: None}):
            return
        if target:
            profile_dir = PROFILES_DIR / target["profile"]
            try:
                if profile_dir.exists():
                    shutil.rmtree(profile_dir, ignore_errors=True)
            except Exception:
                pass
        self.accounts = [a for a in self.accounts if account_key(a) != k]
        save_accounts(self.accounts)
        self.refresh_tree()

    def launch_session(self, account: dict):
        if self._block_data_task("启动账号"):
            return
        if self.clone_in_progress:
            messagebox.showwarning("提示", "账号配置正在克隆中，请完成后再启动账号。")
            return
        k = account_key(account)
        t = self.sessions.get(k)
        if t and t.is_alive():
            return
        if sum(a['profile'].casefold()==account['profile'].casefold() for a in self.accounts)!=1:
            return messagebox.showerror('目录冲突','多个账号引用相同 Profile，启动已阻止')
        try:
            t = SessionThread(account,self.settings,self.config(account))
        except routes.Problem as exc:
            return messagebox.showerror('无法启动',str(exc))
        self.sessions[k] = t
        t.start()

    def stop_session(self, key: str):
        t = self.sessions.get(key)
        if not t:
            return
        t.stop()
        wait_sec = int(self.settings.get("stop_wait_sec", 8))
        t.join(timeout=wait_sec)

    def launch_selected(self):
        for acc in self.selected_accounts():
            self.launch_session(acc)

    def stop_selected(self):
        for acc in self.selected_accounts():
            self.stop_session(account_key(acc))

    def launch_all_site(self):
        for acc in self.site_accounts():
            self.launch_session(acc)

    def stop_all_site(self):
        for acc in self.site_accounts():
            self.stop_session(account_key(acc))

    def _data_task_active(self) -> bool:
        return self.backup_in_progress or self.restore_in_progress

    def _block_data_task(self, action: str) -> bool:
        if not self._data_task_active():
            return False
        task = "还原" if self.restore_in_progress else "备份"
        messagebox.showwarning("提示", f"数据{task}进行中，请完成后再{action}。")
        return True

    def _set_data_task_progress(self, value: float, status: str):
        self.data_task_progress.set(max(0, min(value, 100)))
        self.data_task_status.set(status)

    def _queue_data_task_progress(self, value: float, status: str):
        self.root.after(0, lambda: self._set_data_task_progress(value, status))

    def cleanup_junk(self):
        if self._data_task_active() or self.clone_in_progress:
            messagebox.showwarning("提示", "备份或克隆进行中，请完成后再清理。")
            return
        running = any(t.is_alive() for t in self.sessions.values())
        if running:
            messagebox.showwarning("提示", "请先停止所有运行中的账号，再执行清理。")
            return

        removed_dirs = 0
        removed_files = 0
        cache_dir_names = {
            "Code Cache",
            "GPUCache",
            "ShaderCache",
            "GrShaderCache",
            "DawnCache",
            "Crashpad",
            "Crash Reports",
        }

        for profile_dir in PROFILES_DIR.glob("*"):
            if not profile_dir.is_dir():
                continue
            for item in list(profile_dir.rglob("*")):
                try:
                    if item.is_dir() and item.name in cache_dir_names:
                        shutil.rmtree(item, ignore_errors=True)
                        removed_dirs += 1
                    elif item.is_file() and item.suffix.lower() in {".log", ".tmp"}:
                        item.unlink(missing_ok=True)
                        removed_files += 1
                except Exception:
                    pass

        messagebox.showinfo("清理完成", f"已清理目录 {removed_dirs} 个，文件 {removed_files} 个。")

    def cleanup_orphan_profiles(self):
        if self._data_task_active() or self.clone_in_progress:
            messagebox.showwarning("提示", "备份或克隆进行中，请完成后再清理。")
            return
        running = any(t.is_alive() for t in self.sessions.values())
        if running:
            messagebox.showwarning("提示", "请先停止所有运行中的账号，再执行清理。")
            return

        expected = {a["profile"] for a in self.accounts}
        removed = 0
        for p in PROFILES_DIR.glob("*"):
            if p.is_dir() and p.name not in expected:
                try:
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
                except Exception:
                    pass
        messagebox.showinfo("清理完成", f"已清理孤立 profile 目录 {removed} 个。")

    def backup_data(self):
        if self._block_data_task("开始新的备份"):
            return
        if self.clone_in_progress:
            messagebox.showwarning("提示", "账号配置正在克隆中，请完成后再备份。")
            return
        running = any(t.is_alive() for t in self.sessions.values())
        if running:
            messagebox.showwarning("提示", "请先停止所有运行中的账号，再执行备份。")
            return

        BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"pw_launcher_backup_{ts}.zip"
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="选择备份文件位置",
            defaultextension=".zip",
            initialdir=str(BACKUPS_DIR),
            initialfile=default_name,
            filetypes=[("Zip 文件", "*.zip")],
        )
        if not target:
            return

        self.backup_in_progress = True
        self._set_data_task_progress(0, "正在准备备份...")
        threading.Thread(target=self._create_backup, args=(Path(target),), daemon=True).start()

    def _backup_files(self, target: Path) -> list[Path]:
        return sorted(
            (
                path
                for path in DATA_DIR.rglob("*")
                if path.is_file()
                and path != target
                and not path.is_relative_to(BACKUPS_DIR)
                and not (path.parent == DATA_DIR and path.suffix == ".tmp")
            ),
            key=lambda path: str(path),
        )

    def _write_backup_archive(self, target: Path, status: str, start: float, end: float):
        temp_path = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix=".backup_", suffix=".zip", dir=target.parent, delete=False) as temp_file:
                temp_path = Path(temp_file.name)
            files = self._backup_files(target)
            total = max(len(files), 1)
            with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for index, path in enumerate(files, start=1):
                    zf.write(path, arcname=str(path.relative_to(DATA_DIR)))
                    if index == len(files) or index % 50 == 0:
                        progress = start + (end - start) * index / total
                        self._queue_data_task_progress(progress, f"{status}（{index}/{len(files)} 个文件）")
            temp_path.replace(target)
        except Exception as e:
            if temp_path:
                temp_path.unlink(missing_ok=True)
            raise RuntimeError(str(e)) from e
        self._queue_data_task_progress(end, status)

    def _create_backup(self, target: Path):
        try:
            self._write_backup_archive(target, "正在备份数据", 0, 100)
        except Exception as e:
            error = str(e)
            self.root.after(0, lambda: self._finish_backup(error=error))
            return
        self.root.after(0, lambda: self._finish_backup(target=target))

    def _finish_backup(self, target: Path | None = None, error: str = ""):
        self.backup_in_progress = False
        if error:
            self._set_data_task_progress(0, "备份失败")
            messagebox.showerror("备份失败", f"无法完成数据备份：\n{error}")
            return
        self._set_data_task_progress(100, "备份完成")
        messagebox.showinfo("备份完成", f"备份文件已生成：\n{target}")

    def _restore_members(self, archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, Path]]:
        members = []
        has_accounts = False
        allowed_roots = {"accounts.json", "sites.json", "settings.json", "proxies.json", "profiles"}
        for info in archive.infolist():
            if info.is_dir():
                continue
            relative = PurePosixPath(info.filename.replace("\\", "/"))
            if relative.is_absolute() or not relative.parts or ".." in relative.parts:
                raise ValueError("备份包包含不安全的文件路径")
            top_level = relative.parts[0]
            if top_level == "backups":
                continue
            if top_level not in allowed_roots:
                raise ValueError(f"备份包包含不支持的文件：{info.filename}")
            if top_level != "profiles" and len(relative.parts) != 1:
                raise ValueError(f"备份包配置文件路径无效：{info.filename}")
            if top_level == "profiles" and len(relative.parts) < 2:
                raise ValueError(f"备份包 Profile 路径无效：{info.filename}")
            has_accounts = has_accounts or top_level == "accounts.json"
            members.append((info, Path(*relative.parts)))
        if not has_accounts:
            raise ValueError("备份包中缺少 accounts.json")
        return members

    def restore_data(self):
        if self._block_data_task("还原备份"):
            return
        if self.clone_in_progress:
            messagebox.showwarning("提示", "账号配置正在克隆中，请完成后再还原备份。")
            return
        running = any(t.is_alive() for t in self.sessions.values())
        if running:
            messagebox.showwarning("提示", "请先停止所有运行中的账号，再执行还原。")
            return

        source = filedialog.askopenfilename(
            parent=self.root,
            title="选择要覆盖还原的数据备份",
            initialdir=str(BACKUPS_DIR),
            filetypes=[("Zip 文件", "*.zip")],
        )
        if not source:
            return
        source_path = Path(source)
        try:
            with zipfile.ZipFile(source_path) as archive:
                members = self._restore_members(archive)
        except Exception as e:
            messagebox.showerror("无法还原", f"备份包无效：\n{e}")
            return

        if not messagebox.askyesno(
            "覆盖还原",
            f"确认用此备份覆盖当前账号配置和 Profiles 吗？\n\n将先自动创建还原前安全备份。\n备份文件：{source_path.name}\n待还原文件：{len(members)} 个",
        ):
            return

        self.restore_in_progress = True
        self._set_data_task_progress(0, "正在准备覆盖还原...")
        threading.Thread(target=self._restore_data, args=(source_path,), daemon=True).start()

    def _restore_data(self, source: Path):
        safety_target = BACKUPS_DIR / f"before_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        safety_created = False
        try:
            self._write_backup_archive(safety_target, "正在创建还原前安全备份", 0, 30)
            safety_created = True
            with tempfile.TemporaryDirectory(prefix=".restore_", dir=DATA_DIR.parent) as staging_dir:
                staging = Path(staging_dir)
                with zipfile.ZipFile(source) as archive:
                    members = self._restore_members(archive)
                    total = max(len(members), 1)
                    for index, (info, relative_path) in enumerate(members, start=1):
                        target = staging / relative_path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(info) as input_file, target.open("wb") as output_file:
                            shutil.copyfileobj(input_file, output_file)
                        if index == len(members) or index % 50 == 0:
                            progress = 30 + 55 * index / total
                            self._queue_data_task_progress(progress, f"正在解压备份（{index}/{len(members)} 个文件）")

                self._queue_data_task_progress(90, "正在覆盖现有数据...")
                for item in DATA_DIR.iterdir():
                    if item == BACKUPS_DIR:
                        continue
                    if item.is_dir():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
                for item in staging.iterdir():
                    shutil.move(str(item), str(DATA_DIR / item.name))
        except Exception as e:
            error = str(e)
            self.root.after(
                0,
                lambda: self._finish_restore(safety_target=safety_target, safety_created=safety_created, error=error),
            )
            return
        self.root.after(0, lambda: self._finish_restore(safety_target=safety_target, safety_created=True))

    def _finish_restore(self, safety_target: Path, safety_created: bool, error: str = ""):
        global SITES
        self.restore_in_progress = False
        self.reload_routes()
        self.sessions.clear()
        if error:
            self._set_data_task_progress(0, "还原失败")
            safety_note = f"\n还原前安全备份：{safety_target}" if safety_created else ""
            messagebox.showerror("还原失败", f"无法完成覆盖还原：\n{error}{safety_note}")
            return

        SITES = load_sites()
        self.proxy_path = DATA_DIR / 'proxies.json'
        self.reload_routes()
        self.accounts = load_accounts()
        self.settings = load_settings()
        if self.current_site.get() not in SITES:
            self.current_site.set(next(iter(SITES)))
        self._set_data_task_progress(100, "还原完成")
        self.render()
        messagebox.showinfo("还原完成", f"已覆盖还原数据。\n还原前安全备份：\n{safety_target}")

    def open_data_folder(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            import os

            os.startfile(str(DATA_DIR))
        except Exception as e:
            messagebox.showwarning("提示", f"打开目录失败：{e}")

    def save_settings_from_form(self):
        if self._block_data_task("保存设置"):
            return
        browser_channel = self.settings_vars["browser_channel"].get().strip()
        if browser_channel not in {"chrome", "msedge", "chromium"}:
            messagebox.showwarning("提示", "浏览器通道仅支持 chrome / msedge / chromium")
            return

        try:
            page_timeout_sec = int(self.settings_vars["page_timeout_sec"].get().strip())
            stop_wait_sec = int(self.settings_vars["stop_wait_sec"].get().strip())
        except Exception:
            messagebox.showwarning("提示", "超时参数必须是整数")
            return

        page_timeout_sec = max(5, min(page_timeout_sec, 300))
        stop_wait_sec = max(5, min(stop_wait_sec, 300))

        self.settings["browser_channel"] = browser_channel
        self.settings["page_timeout_sec"] = page_timeout_sec
        self.settings["stop_wait_sec"] = stop_wait_sec
        save_settings(self.settings)
        messagebox.showinfo("设置已保存", "新设置会在下次启动账号时生效。")

    def _build_settings_ui(self):
        top = ttk.Frame(self.root, padding=16)
        top.pack(fill="x")

        title_bar = ttk.Frame(top)
        title_bar.pack(fill="x", pady=(0, 10))
        ttk.Label(title_bar, text="设置中心", font=("Microsoft YaHei UI", 14, "bold")).pack(side="left")
        ttk.Button(title_bar, text="全局停止并退出", command=self.quit_app, bootstyle="danger", width=14).pack(side="right", padx=(8, 0))
        ttk.Button(title_bar, text="返回面板", command=self.show_main, bootstyle="secondary-outline", width=12).pack(side="right")

        base = ttk.Labelframe(self.root, text="基础设置", padding=14)
        base.pack(fill="x", padx=16, pady=(0, 10))

        self.settings_vars = {
            "browser_channel": tk.StringVar(value=str(self.settings.get("browser_channel", "chrome"))),
            "page_timeout_sec": tk.StringVar(value=str(self.settings.get("page_timeout_sec", 90))),
            "stop_wait_sec": tk.StringVar(value=str(self.settings.get("stop_wait_sec", 8))),
        }

        ttk.Label(base, text="浏览器通道").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Combobox(base, textvariable=self.settings_vars["browser_channel"], values=["chrome", "msedge", "chromium"], state="readonly", width=14).grid(row=0, column=1, sticky="w", pady=6)

        ttk.Label(base, text="页面加载超时（秒）").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(base, textvariable=self.settings_vars["page_timeout_sec"], width=16).grid(row=1, column=1, sticky="w", pady=6)

        ttk.Label(base, text="停止等待时长（秒）").grid(row=2, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(base, textvariable=self.settings_vars["stop_wait_sec"], width=16).grid(row=2, column=1, sticky="w", pady=6)

        ttk.Button(base, text="保存设置", command=self.save_settings_from_form, bootstyle="primary").grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))

        tools = ttk.Labelframe(self.root, text="数据维护", padding=14)
        tools.pack(fill="x", padx=16, pady=(0, 10))
        ttk.Button(tools, text="清理垃圾文件", command=self.cleanup_junk, bootstyle="secondary-outline", width=16).pack(side="left")
        ttk.Button(tools, text="清理孤立 Profiles", command=self.cleanup_orphan_profiles, bootstyle="secondary-outline", width=18).pack(side="left", padx=(8, 0))
        ttk.Button(tools, text="备份数据", command=self.backup_data, bootstyle="info-outline", width=12).pack(side="left", padx=(8, 0))
        ttk.Button(tools, text="覆盖还原备份", command=self.restore_data, bootstyle="danger-outline", width=14).pack(side="left", padx=(8, 0))
        ttk.Button(tools, text="打开数据目录", command=self.open_data_folder, bootstyle="light", width=14).pack(side="left", padx=(8, 0))

        progress = ttk.Labelframe(self.root, text="备份与还原进度", padding=14)
        progress.pack(fill="x", padx=16, pady=(0, 10))
        ttk.Label(progress, textvariable=self.data_task_status, bootstyle="secondary").pack(anchor="w", pady=(0, 6))
        ttk.Progressbar(progress, variable=self.data_task_progress, maximum=100, bootstyle="info-striped").pack(fill="x")

        note = ttk.Labelframe(self.root, text="说明", padding=14)
        note.pack(fill="x", padx=16, pady=(0, 16))
        ttk.Label(note, text="- 清理、克隆、备份与还原建议在所有账号停止后执行", bootstyle="secondary").pack(anchor="w")
        ttk.Label(note, text="- 完整备份包含 accounts.json / sites.json / settings.json / profiles 目录，不包含历史备份包", bootstyle="secondary").pack(anchor="w", pady=(4, 0))
        ttk.Label(note, text="- 覆盖还原会先在 data/backups 自动生成还原前安全备份，再替换当前账号配置和 Profiles", bootstyle="secondary").pack(anchor="w", pady=(4, 0))
        ttk.Label(note, text="- 重命名只修改显示名称，已有 Profile 和登录态保持不变", bootstyle="secondary").pack(anchor="w", pady=(4, 0))

    def _refresh_ui_loop(self):
        dead = [k for k, t in self.sessions.items() if not t.is_alive()]
        for k in dead:
            t = self.sessions.get(k)
            if t and t.error:
                print(f"[{k}] {t.error}")
        if self.current_view.get() == "main":
            self.refresh_tree()
        self.root.after(1000, self._refresh_ui_loop)

    def quit_app(self):
        if self._data_task_active():
            messagebox.showwarning("提示", "数据备份或还原进行中，请完成后再退出。")
            return
        if self.clone_in_progress:
            messagebox.showwarning("提示", "账号配置正在克隆中，请完成后再退出。")
            return
        for t in self.sessions.values():
            t.stop()
        for key in list(self.sessions.keys()):
            self.stop_session(key)
        if self.tray_icon:
            self.tray_icon.stop()
        self.root.destroy()


def main():
    global SITES
    if not acquire_single_instance():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    SITES = load_sites()
    root = ttk.Window(themename="litera")
    App(root)
    root.mainloop()


if __name__ == "__main__":
    if len(sys.argv)==3 and sys.argv[1]=='--self-test':
        import traceback
        try:
            import offline_check
            result=offline_check.exercise(sys.modules[__name__])
        except Exception:
            result={'error':traceback.format_exc()}
        Path(sys.argv[2]).write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
    else:
        main()