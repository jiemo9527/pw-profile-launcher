import unittest, tempfile, pathlib, threading, socket, http.server, time
import routes as R


class Checks(unittest.TestCase):
    def test_store(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "proxies.json"
            c = dict(
                mode="固定代理",
                value="socks5://alice:" + "testpass" + "@localhost:1234",
            )
            R.save(p, {"abc": c})
            self.assertNotIn("testpass", p.read_text())
            self.assertEqual(R.load(p)["abc"], c)
            self.assertEqual(
                R.parse(c["value"], c),
                ("socks5", "localhost", 1234, "alice", "testpass"),
            )
            self.assertEqual(
                R.parse('{"data":[{"ip":"localhost","port":2345}]}', {})[2], 2345
            )
            with self.assertRaises(ValueError):
                R.parse("garbage", {})
            p.write_text("{")
            self.assertRaises(ValueError, R.load, p)

    def test_routes(self):
        import httpx

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/api":
                    msg = f"127.0.0.1:{self.server.server_port}"
                else:
                    msg = self.server.tag
                self.send_response(200)
                self.end_headers()
                self.wfile.write(msg.encode())

            def do_CONNECT(self):
                self.send_response(200)
                self.end_headers()
                self.rfile.read(1)
                self.wfile.write(self.server.tag.encode())

        sessions = []
        for tag in ["a", "b"]:
            h = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            h.tag = tag
            threading.Thread(target=h.serve_forever, daemon=True).start()
            self.addCleanup(h.server_close)
            self.addCleanup(h.shutdown)
            t = R.Route(
                dict(
                    mode="API 提取",
                    value=f"http://127.0.0.1:{h.server_port}/api",
                    check=False,
                ),
                threading.Event(),
            )
            t.start()
            self.addCleanup(t.close)
            sessions.append(t)
        self.assertNotEqual(sessions[0].url, sessions[1].url)
        for t, tag in zip(sessions, ["a", "b"], strict=True):
            with httpx.Client(proxy=t.url, trust_env=False) as client:
                self.assertEqual(client.get("http://test.invalid/").text, tag)
            with socket.create_connection(("127.0.0.1", t.port), 2) as sock:
                sock.sendall(
                    b"CONNECT test.invalid:443 HTTP/1.1\r\nHost: test.invalid\r\n\r\n"
                )
                f = sock.makefile("rb")
                self.assertIn(b"200", f.readline())
                f.readline()
                sock.sendall(b"x")
                self.assertEqual(f.read(1), tag.encode())
                f.close()
            t.close()

    def test_instance(self):
        import app

        with tempfile.TemporaryDirectory() as d:
            app.PROFILES_DIR = pathlib.Path(d)
            app.SITES = {"local": {"url": "about:blank"}}
            a = dict(site="local", name="a", profile="a")
            t = app.SessionThread(a, {}, dict(mode="直接连接"))
            t.extra = ["--headless=new", "--disable-background-networking"]
            t.start()
            self.addCleanup(t.stop)
            import time

            for _ in range(80):
                if t.started_ok or t.error:
                    break
                time.sleep(0.1)
            self.assertTrue(t.started_ok, t.error)
            other = app.SessionThread(a, {}, dict(mode="跟随系统"))
            other.start()
            other.join(2)
            self.assertIn("占用", other.error)
            t.stop()
            t.join(7)
            self.assertFalse(t.is_alive())

    def test_ui(self):
        import app

        self.assertTrue(callable(app.App.proxy_dialog))

    def test_auth_and_dedup(self):
        import socketserver, httpx

        class Socks(socketserver.StreamRequestHandler):
            def handle(self):
                f = self.rfile
                w = self.wfile.write
                assert f.read(1) == bytes([5])
                f.read(f.read(1)[0])
                w(bytes([5, 2]))
                f.read(1)
                user = f.read(f.read(1)[0])
                pw = f.read(f.read(1)[0])
                w(bytes([1, 0]))
                assert f.read(4) == bytes([5, 1, 0, 3])
                host = f.read(f.read(1)[0])
                f.read(2)
                w(bytes([5, 0, 0, 1, 127, 0, 0, 1, 0, 80]))
                headers = []
                while (line := f.readline()) not in [b"\r\n", b""]:
                    headers.append(line)
                self.server.observed = (
                    user,
                    pw,
                    host,
                    any(l.lower().startswith(b"proxy-authorization:") for l in headers),
                )
                w(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

        with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Socks) as srv:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                c = dict(
                    mode=R.MODES[2],
                    protocol="socks5",
                    value="127.0.0.1:" + str(srv.server_address[1]),
                    user="alice",
                    password="demo",
                    unique=True,
                    retry=0,
                )

                class Fixture(R.Route):
                    def probe(self):
                        self.ip = "192.0.2.2"

                t = Fixture(c, threading.Event())
                t.start()
                self.addCleanup(t.close)
                with self.assertRaises(R.Problem):
                    Fixture(c, threading.Event()).start()
                with httpx.Client(proxy=t.url, trust_env=False) as client:
                    self.assertEqual(
                        client.get(
                            "http://test.invalid",
                            headers={"Proxy-Authorization": "dummy"},
                        ).text,
                        "ok",
                    )
                self.assertEqual(
                    srv.observed, (b"alice", b"demo", b"test.invalid", False)
                )
            finally:
                srv.shutdown()


class ReviewFixes(unittest.TestCase):
    def _socks_to(self, origin_addr):
        import socketserver

        class Socks(socketserver.StreamRequestHandler):
            def handle(self):
                f, w = self.rfile, self.wfile.write
                f.read(1)
                f.read(f.read(1)[0])
                w(b"\x05\x00")
                f.read(3)
                at = f.read(1)[0]
                f.read(f.read(1)[0]) if at == 3 else f.read(4 if at == 1 else 16)
                f.read(2)
                w(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50")
                up = socket.create_connection(origin_addr)

                def pump(a, b):
                    try:
                        while d := a.recv(65536):
                            b.sendall(d)
                    except OSError:
                        pass
                    finally:
                        try:
                            b.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass

                t = threading.Thread(
                    target=pump, args=(up, self.connection), daemon=True
                )
                t.start()
                pump(self.connection, up)
                t.join(2)

        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Socks)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _keepalive_origin(self, seen):
        import socketserver

        class Origin(socketserver.StreamRequestHandler):
            def handle(self):
                while line := self.rfile.readline():
                    hdrs = []
                    while (h := self.rfile.readline()) not in (b"\r\n", b""):
                        hdrs.append(h)
                    get = lambda n, hdrs=hdrs: next(
                        (
                            h.split(b":", 1)[1].strip()
                            for h in hdrs
                            if h.lower().startswith(n + b":")
                        ),
                        b"",
                    )
                    body = self.rfile.read(int(get(b"content-length") or 0))
                    seen.append((line.strip().decode(), get(b"host").decode(), body))
                    self.wfile.write(
                        b"HTTP/1.1 200 OK\r\nKeep-Alive: timeout=5\r\nContent-Length: 2\r\n\r\nok"
                    )

        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Origin)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address

    def test_plain_http_one_request_per_connection(self):
        seen = []
        port = self._socks_to(self._keepalive_origin(seen))
        t = R.Route(
            {
                "mode": R.MODES[2],
                "protocol": "socks5",
                "value": f"127.0.0.1:{port}",
                "check": False,
                "retry": 0,
            },
            threading.Event(),
        )
        t.start()
        self.addCleanup(t.close)
        with socket.create_connection(("127.0.0.1", t.port), 3) as c:
            c.settimeout(3)
            c.sendall(
                b"POST http://first.test/a?q=1 HTTP/1.1\r\nHost: first.test\r\nProxy-Connection: keep-alive\r\nContent-Length: 5\r\n\r\nhello"
            )
            data = b""
            while b"ok" not in data:
                data += c.recv(4096)
            c.sendall(b"GET http://second.test/b HTTP/1.1\r\nHost: second.test\r\n\r\n")
            try:
                rest = c.recv(4096)
            except OSError:
                rest = b""
        self.assertIn(b"connection: close", data.lower())
        self.assertNotIn(b"keep-alive", data.lower())
        self.assertEqual(rest, b"")
        time.sleep(0.3)
        self.assertEqual(seen, [("POST /a?q=1 HTTP/1.1", "first.test", b"hello")])

    def test_api_redirect_and_codes(self):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/old":
                    self.send_response(302)
                    self.send_header("Location", "/new")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(
                        b'{"code":10001,"data":{"ip":"1.1.1.1","port":8080}}'
                    )

        h = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=h.serve_forever, daemon=True).start()
        self.addCleanup(h.server_close)
        self.addCleanup(h.shutdown)
        self.assertEqual(
            R.extract(
                {"mode": R.MODES[3], "value": f"http://127.0.0.1:{h.server_port}/old"}
            )[1:3],
            ("1.1.1.1", 8080),
        )
        with self.assertRaisesRegex(R.Problem, "余额不足"):
            R.parse('{"code":1,"msg":"余额不足"}', {})
        with self.assertRaises(R.Problem):
            R.parse('{"code":0,"data":[]}', {})

    def test_exit_ip_parsing(self):
        cases = {
            "fl=1\nh=www.cloudflare.com\nip=9.9.9.9\nts=1797235837.000\n": "9.9.9.9",
            "当前 IP：1.1.1.1  来自于：中国 江苏": "1.1.1.1",
            'QZOutputJson={"s":"o","t":1797235838,"ip":"8.8.4.4","rand":"B9Ce=="};': "8.8.4.4",
            '{"ret":0,"ip":"2606:4700:4700::1111","city":"x"}': "2606:4700:4700::1111",
            "Current IP Address: 1.0.0.1": "1.0.0.1",
        }
        for text, ip in cases.items():
            self.assertEqual(R.find_ip(text), ip)
        self.assertIsNone(R.find_ip("ip=192.168.1.2 ts=1797235837.000"))
        self.assertNotIn("ipify", " ".join(R.PROBES))

    def test_probe_fallback_and_custom(self):
        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if "fail" in self.path:
                    self.send_response(500)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    (
                        "当前 IP：1.1.1.1" if "a.test" in self.path else "ip=9.9.9.9"
                    ).encode()
                )

        h = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=h.serve_forever, daemon=True).start()
        self.addCleanup(h.server_close)
        self.addCleanup(h.shutdown)
        old = R.PROBES
        R.PROBES = ("http://fail.test/x", "http://a.test/ip", "http://b.test/lower")
        self.addCleanup(setattr, R, "PROBES", old)
        base = {"mode": R.MODES[2], "value": f"127.0.0.1:{h.server_port}", "retry": 0}
        t = R.Route(base, threading.Event())
        t.start()
        self.addCleanup(t.close)
        self.assertEqual(t.ip, "1.1.1.1")
        t2 = R.Route(dict(base, probe="http://b.test/custom"), threading.Event())
        t2.start()
        self.addCleanup(t2.close)
        self.assertEqual(t2.ip, "9.9.9.9")
        R.PROBES = ("http://fail.test/1", "http://fail.test/2")
        with self.assertRaisesRegex(R.Problem, "检测"):
            R.Route(base, threading.Event()).start()
        with self.assertRaises(R.Problem):
            R.validate(dict(base, probe="ftp://x"))


class AppFixes(unittest.TestCase):
    def setUp(self):
        import app
        from tkinter import messagebox

        self.app = app
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = pathlib.Path(self.tmp.name)
        self.saved = {
            k: getattr(app, k)
            for k in (
                "DATA_DIR",
                "PROFILES_DIR",
                "ACCOUNTS_FILE",
                "SITES_FILE",
                "SETTINGS_FILE",
                "BACKUPS_DIR",
                "SITES",
            )
        }
        self.addCleanup(lambda: [setattr(app, k, v) for k, v in self.saved.items()])
        app.DATA_DIR = d
        app.PROFILES_DIR = d / "profiles"
        app.PROFILES_DIR.mkdir()
        app.BACKUPS_DIR = d / "backups"
        app.ACCOUNTS_FILE = d / "accounts.json"
        app.SITES_FILE = d / "sites.json"
        app.SETTINGS_FILE = d / "settings.json"
        app.SITES = {
            "local": {"label": "t", "url": "https://example.invalid"},
            "other": {"label": "o", "url": "https://example.invalid"},
        }
        app.save_accounts([{"name": "a", "site": "local", "profile": "pa"}])
        (app.PROFILES_DIR / "pa").mkdir()
        self.msgs = []
        patches = {
            n: getattr(messagebox, n)
            for n in ("askyesno", "showerror", "showwarning", "showinfo")
        }
        self.addCleanup(lambda: [setattr(messagebox, n, f) for n, f in patches.items()])
        messagebox.askyesno = lambda *a, **k: True
        messagebox.showerror = messagebox.showwarning = messagebox.showinfo = (
            lambda *a, **k: self.msgs.append(a[:2])
        )
        self.d = d

    def gui(self):
        root = self.app.ttk.Window(themename="litera")
        root.withdraw()

        def cleanup_root():
            import gc

            root.update_idletasks()
            root.destroy()
            gc.collect()

        self.addCleanup(cleanup_root)
        self.app.App._create_tray_icon = lambda self: None
        g = self.app.App(root)
        g.current_site.set("local")
        g.refresh_tree()
        g.tree.selection_set(g.tree.get_children())
        return g

    def test_fresh_install_has_only_xianyu(self):
        sites = self.app.load_sites()
        self.assertEqual(list(sites), ["xianyu"])
        self.assertEqual(sites["xianyu"]["label"], "闲鱼")

    def test_existing_custom_sites_are_preserved(self):
        sites = {
            "other": {
                "label": "自定义",
                "url": "https://example.invalid",
                "launch_mode": "native_chrome",
            }
        }
        self.app.save_sites(sites)
        self.assertEqual(self.app.load_sites(), sites)

    def test_main_actions_are_grouped_and_fit_at_minimum_width(self):
        import tkinter as tk
        from tkinter import ttk

        g = self.gui()
        root = g.root
        width, height = root.minsize()
        root.geometry(f"{width}x{height}-0-0")
        root.attributes("-alpha", 0.0)
        root.deiconify()
        root.update()

        def widgets(parent):
            for child in parent.winfo_children():
                yield child
                yield from widgets(child)

        groups = {
            w.cget("text"): w for w in widgets(root) if isinstance(w, ttk.Labelframe)
        }
        expected = {
            "账号管理": {"新建账号", "重命名账号", "克隆账号配置", "删除账号"},
            "浏览器运行": {"启动选中", "停止选中", "全部启动", "全部停止"},
            "代理管理": {
                "代理设置",
                "批量 API 提取",
                "批量导入固定代理",
                "测试所选代理",
                "清除代理",
            },
        }
        for title, names in expected.items():
            self.assertIn(title, groups)
            panel = groups[title]
            buttons = [w for w in widgets(panel) if isinstance(w, ttk.Button)]
            self.assertEqual({w.cget("text") for w in buttons}, names)
            boxes = []
            for w in buttons:
                x, y = w.winfo_rootx(), w.winfo_rooty()
                right, bottom = x + w.winfo_width(), y + w.winfo_height()
                self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth())
                self.assertLessEqual(right, panel.winfo_rootx() + panel.winfo_width())
                self.assertLessEqual(bottom, panel.winfo_rooty() + panel.winfo_height())
                self.assertTrue(
                    all(
                        right <= l or x >= r or bottom <= t or y >= b
                        for l, t, r, b in boxes
                    )
                )
                boxes.append((x, y, right, bottom))
        self.assertGreater(g.tree.winfo_height(), 200)
        self.assertIn(
            tk.VERTICAL,
            [
                str(w.cget("orient"))
                for w in widgets(g.tree.master)
                if isinstance(w, ttk.Scrollbar)
            ],
        )

    def test_batch_api_button_saves_only_selected_accounts(self):
        from unittest.mock import patch

        self.app.save_accounts(
            [
                {"name": name, "site": site, "profile": name}
                for name, site in (
                    ("a", "local"),
                    ("b", "local"),
                    ("c", "local"),
                    ("d", "other"),
                )
            ]
        )
        g = self.gui()
        g.tree.selection_remove(g.key(g.accounts[2]))
        g.store({"c": {"mode": R.MODES[1]}, "d": {"mode": R.MODES[1]}})

        def widgets(parent):
            for child in parent.winfo_children():
                yield child
                yield from widgets(child)

        button = next(
            (
                w
                for w in widgets(g.root)
                if isinstance(w, self.app.ttk.Button)
                and w.cget("text") == "批量 API 提取"
            ),
            None,
        )
        self.assertIsNotNone(button, "需要一个直接打开 API 提取配置的批量入口")
        with patch.object(
            R, "extract", side_effect=AssertionError("保存不应消耗 API 额度")
        ) as extract:
            button.invoke()
            dialog = g.root.grab_current()
            controls = list(widgets(dialog))
            mode = next(w for w in controls if isinstance(w, self.app.ttk.Combobox))
            self.assertEqual(mode.get(), R.MODES[3])
            address = next(
                w
                for w in controls
                if isinstance(w, self.app.ttk.Entry) and w.cget("show") == "•"
            )
            address.insert(0, "https://proxy.invalid/extract")
            next(
                w
                for w in controls
                if isinstance(w, self.app.ttk.Button) and w.cget("text") == "保存"
            ).invoke()
        extract.assert_not_called()
        saved = R.load(g.proxy_path)
        for profile in ("a", "b"):
            self.assertEqual(saved[profile]["mode"], R.MODES[3])
            self.assertEqual(saved[profile]["value"], "https://proxy.invalid/extract")
        self.assertEqual(saved["c"], {"mode": R.MODES[1]})
        self.assertEqual(saved["d"], {"mode": R.MODES[1]})

    def test_corrupt_config_actions_report_errors(self):
        (self.d / "proxies.json").write_text("{broken", "utf8")
        g = self.gui()
        for action in (g.delete_account, g.batch_test, g.clear_routes, g.delete_site):
            self.msgs.clear()
            action()
            self.assertTrue(
                any("proxies.json" in str(m) for m in self.msgs),
                (action.__name__, self.msgs),
            )
        self.assertEqual(len(g.accounts), 1)
        self.assertTrue((self.app.PROFILES_DIR / "pa").is_dir())

    def test_clone_store_failure_cleans_profile(self):
        g = self.gui()
        target = self.app.PROFILES_DIR / "pb"
        target.mkdir()
        g.clone_cfg = {"mode": R.MODES[1]}
        g.configs = None
        g._finish_clone(cloned={"name": "b", "site": "local", "profile": "pb"})
        self.assertFalse(target.exists())
        self.assertEqual([a["name"] for a in g.accounts], ["a"])
        self.assertTrue(self.msgs)

    def test_backup_excludes_unrestorable_files(self):
        (self.d / "proxies.json.tmp").write_text("x")
        (self.d / "proxies.tmp").write_text("x")
        files = {p.name for p in self.app.App._backup_files(None, self.d / "out.zip")}
        self.assertIn("accounts.json", files)
        self.assertFalse({"proxies.json.tmp", "proxies.tmp"} & files)
