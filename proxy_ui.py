import tkinter as tk
from tkinter import messagebox
import threading, time, queue
import ttkbootstrap as ttk
import routes as R

BROKEN = "proxies.json 无法读取，已阻止相关操作。请从备份还原或修复该文件后重试。"


class ProxyUI:
    def reload_routes(self):
        try:
            self.configs = R.load(self.proxy_path)
        except Exception:
            self.configs = None

    def proxy_ready(self):
        if self.configs is None:
            messagebox.showerror("代理配置", BROKEN)
            return False
        return True

    def safe_store(self, changes):
        try:
            self.store(changes)
            return True
        except R.Problem as e:
            messagebox.showerror("代理配置", str(e))
        except Exception as e:
            messagebox.showerror("代理配置", f"保存代理配置失败：{type(e).__name__}")
        return False

    def config(self, acc):
        if self.configs is None:
            raise R.Problem(BROKEN)
        return self.configs.get(acc["profile"], {"mode": R.MODES[0]})

    def store(self, changes):
        if self.configs is None:
            raise R.Problem(BROKEN)
        if self._data_task_active() or self.clone_in_progress:
            raise R.Problem("备份、还原或克隆进行中，请完成后再修改代理配置")
        new = self.configs.copy()
        for k, c in changes.items():
            if c is None:
                new.pop(k, None)
            else:
                new[k] = c
        R.save(self.proxy_path, new)
        self.configs = new

    def selected_accounts(self):
        from_key = set(self.tree.selection())
        return [a for a in self.site_accounts() if self.key(a) in from_key]

    def popup(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():
            self.tree.selection_set(row)
        menu = tk.Menu(self.root, tearoff=0)
        for name, cmd in [
            ("代理设置 / 复制首项到所选", self.proxy_dialog),
            ("批量 API 提取", self.batch_api_dialog),
            ("测试所选代理", self.batch_test),
            ("重新提取为固定代理", lambda: self.proxy_dialog(True)),
            ("逐行导入", self.import_routes),
            ("清除所选代理", self.clear_routes),
        ]:
            menu.add_command(label=name, command=cmd)
        menu.tk_popup(event.x_root, event.y_root)

    def clear_routes(self):
        rows = self.selected_accounts()
        if not rows or not self.proxy_ready():
            return
        if messagebox.askyesno(
            "清除代理", f"所选 {len(rows)} 个账号下次启动跟随系统？"
        ):
            if self.safe_store({a["profile"]: None for a in rows}):
                self.refresh_tree()

    def import_routes(self):
        rows = self.selected_accounts()
        if not rows:
            return messagebox.showinfo("导入", "请先选中账号")
        if not self.proxy_ready():
            return
        w = ttk.Toplevel(self.root)
        w.title("按列表顺序导入固定代理")
        w.grab_set()
        ttk.Label(
            w, text=f"已选 {len(rows)} 项 · 每行一个地址（含凭据时注意遮挡屏幕）"
        ).pack(pady=10)
        box = tk.Text(w, width=65, height=12)
        box.pack(padx=16)

        def apply():
            lines = [x.strip() for x in box.get("1.0", "end").splitlines() if x.strip()]
            if len(lines) != len(rows):
                return messagebox.showerror("导入", "行数与选中账号数不一致", parent=w)
            try:
                self.store(
                    {
                        a["profile"]: {"mode": R.MODES[2], "value": x}
                        for a, x in zip(rows, lines, strict=True)
                    }
                )
            except R.Problem as e:
                return messagebox.showerror("导入", str(e), parent=w)
            except Exception:
                return messagebox.showerror(
                    "导入", "保存失败，请检查文件权限", parent=w
                )
            w.destroy()
            self.refresh_tree()

        ttk.Button(w, text="校验并保存", command=apply).pack(pady=12)

    def batch_test(self):
        selected = self.selected_accounts()
        if not selected:
            return messagebox.showinfo("测试代理", "请先选中账号")
        if not self.proxy_ready():
            return
        rows = [(a["name"], self.config(a)) for a in selected]
        w = ttk.Toplevel(self.root)
        w.title("测试配置 · API 会消耗提取次数")
        out = tk.Listbox(w, width=65, height=14)
        out.pack(padx=12, pady=12)
        q = queue.Queue()
        cancel = threading.Event()

        def run():
            for name, c in rows:
                if cancel.is_set():
                    break
                t = R.Route(dict(c, check=True, unique=False), cancel)
                try:
                    t.start()
                    msg = t.ip or "未设代理"
                except R.Problem as e:
                    msg = str(e)
                except Exception:
                    msg = "检测失败"
                finally:
                    t.close()
                q.put(name + "    " + msg)
            q.put(None)

        def poll():
            while not q.empty():
                x = q.get()
                if x is None:
                    return
                out.insert("end", x)
            w.after(150, poll)

        w.protocol("WM_DELETE_WINDOW", lambda: (cancel.set(), w.destroy()))
        threading.Thread(target=run, daemon=True).start()
        poll()

    def batch_api_dialog(self):
        return self.proxy_dialog(api_only=True)

    def proxy_dialog(self, manual=False, *, api_only=False):
        rows = self.selected_accounts()
        if not rows:
            return messagebox.showinfo(
                "代理设置", "请先选中账号，可用 Ctrl / Shift 多选"
            )
        try:
            c = self.config(rows[0])
        except R.Problem as e:
            return messagebox.showerror("代理设置", str(e))
        if api_only and c["mode"] != R.MODES[3]:
            c = {"mode": R.MODES[3]}
        w = ttk.Toplevel(self.root)
        w.title("批量 API 提取" if api_only else "代理设置 · " + rows[0]["name"])
        w.transient(self.root)
        w.grab_set()
        f = ttk.Frame(w, padding=18)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        ttk.Label(
            f,
            text=(
                f"统一配置所选 {len(rows)} 个账号 · 下次启动各自提取"
                if api_only
                else f"首项配置 → 所选 {len(rows)} 个账号 · 下次启动生效"
            ),
            bootstyle="primary",
        ).grid(row=0, columnspan=2, sticky="w", pady=6)
        fields = {}
        for i, (key, label, default, choices) in enumerate(
            [
                (
                    "mode",
                    "代理模式",
                    R.MODES[0],
                    (R.MODES[3],) if api_only else R.MODES,
                ),
                ("protocol", "默认协议", "http", ("http", "https", "socks5")),
                ("value", "代理地址 / 提取 URL", "", None),
                ("user", "用户名", "", None),
                ("password", "密码", "", None),
                ("path", "JSON 路径（选填）", "", None),
                ("probe", "检测地址（选填）", "", None),
                ("timeout", "超时秒数", 10, None),
                ("retry", "失败重试", 2, None),
            ],
            1,
        ):
            var = fields[key] = tk.StringVar(value=c.get(key, default))
            ttk.Label(f, text=label).grid(row=i, column=0, sticky="w", padx=(0, 12))
            entry = (
                ttk.Combobox(f, textvariable=var, values=choices, state="readonly")
                if choices
                else ttk.Entry(
                    f,
                    textvariable=var,
                    width=47,
                    show="•" if key in ("password", "value") else "",
                )
            )
            entry.grid(row=i, column=1, sticky="ew", pady=4)
            if key == "value":
                address = entry
        show = tk.BooleanVar()
        ttk.Checkbutton(
            f,
            text="显示地址",
            variable=show,
            command=lambda: address.configure(show="" if show.get() else "•"),
        ).grid(row=10, column=0, sticky="w")
        for i, (k, title) in enumerate(
            [
                ("check", "启动前检测出口 IP"),
                ("unique", "禁止和已检测实例共用出口 IP"),
            ],
            10,
        ):
            fields[k] = tk.BooleanVar(value=c.get(k, k == "check"))
            ttk.Checkbutton(f, text=title, variable=fields[k]).grid(
                row=i, column=1, sticky="w", pady=4
            )
        help_text = (
            "保存不消耗提取次数；每个账号下次启动时独立请求 API。"
            if api_only
            else "API 每次启动提取；路径示例 data.0；手动提取会转为固定地址。"
        )
        ttk.Label(
            f,
            text=help_text + "\n检测地址留空时使用内置检测服务；测试 API 可能消耗额度。"
            "\n启用代理时禁用扩展，不自动直连。",
        ).grid(row=12, columnspan=2, sticky="w", pady=8)
        status = tk.StringVar(value="需重新设置" if "locked" in c else "")
        ttk.Label(f, textvariable=status, bootstyle="info").grid(
            row=13, columnspan=2, sticky="w"
        )
        bar = ttk.Frame(f)
        bar.grid(row=14, columnspan=2, pady=10)
        q = queue.Queue()
        cancel = threading.Event()
        busy = False

        def act(action):
            nonlocal busy
            if busy:
                return
            cfg = {k: v.get() for k, v in fields.items()}
            if cfg["mode"] in R.MODES[:2]:
                cfg = {"mode": cfg["mode"]}
            cfg = {k: v for k, v in cfg.items() if v != "" or k in ("mode", "value")}
            try:
                R.validate(cfg)
                if action == "保存":
                    if len(rows) > 1 and not messagebox.askyesno(
                        "批量保存", f"覆盖 {len(rows)} 项代理设置？", parent=w
                    ):
                        return
                    self.store({a["profile"]: cfg for a in rows})
                    self.refresh_tree()
                    w.destroy()
                    return
                if cfg["mode"] not in R.MODES[2:]:
                    raise R.Problem("请选择固定代理或 API 提取")
            except R.Problem as e:
                status.set(str(e))
                return
            except (TypeError, ValueError):
                status.set("超时和重试必须是整数")
                return
            except Exception as e:
                status.set(f"保存失败：{type(e).__name__}")
                return

            def work():
                t = R.Route(dict(cfg, check=True, unique=False), cancel)
                start = time.monotonic()
                try:
                    if action == "测试代理":
                        t.start()
                        q.put(
                            (f"{t.ip} · 总耗时 {time.monotonic() - start:.2f} 秒", None)
                        )
                    else:
                        ep = R.extract(cfg)
                        q.put(
                            (
                                f"提取成功 · {ep[1]}:{ep[2]}",
                                ep if action == "提取为固定" else None,
                            )
                        )
                except R.Problem as e:
                    q.put((f"失败：{e}", None))
                except Exception as e:
                    q.put((f"失败：{type(e).__name__}，请检查代理、认证或接口", None))
                finally:
                    t.close()

            def poll():
                nonlocal busy
                if q.empty():
                    w.after(100, poll)
                    return
                busy = False
                msg, ep = q.get()
                status.set(msg)
                if ep:
                    scheme, h, p, u, pw = ep
                    h = f"[{h}]" if ":" in h else h
                    for k, x in {
                        "mode": R.MODES[2],
                        "value": f"{scheme}://{h}:{p}",
                        "user": u,
                        "password": pw,
                    }.items():
                        fields[k].set(x or "")

            busy = True
            status.set("处理中…")
            threading.Thread(target=work, daemon=True).start()
            poll()

        actions = (
            ["测试提取", "测试代理", "保存"]
            if api_only
            else ["测试提取", "提取为固定", "测试代理", "保存"]
        )
        for label in actions:
            ttk.Button(bar, text=label, command=lambda x=label: act(x)).pack(
                side="left", padx=4
            )
        w.protocol("WM_DELETE_WINDOW", lambda: (cancel.set(), w.destroy()))
        if manual:
            act("提取为固定")
        return w
