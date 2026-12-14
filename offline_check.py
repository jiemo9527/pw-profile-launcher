import http.server, tempfile, time, threading, pathlib, socket, contextlib


def exercise(app, n=10):
    import routes as R
    from playwright.sync_api import sync_playwright, Error as PlaywrightError

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_CONNECT(self):
            self.send_error(502)

        def do_GET(self):
            if self.path == "/api":
                msg = f"127.0.0.1:{self.server.server_port}"
            elif self.path.startswith("http://probe.invalid/"):
                msg = f"<html><body>{self.server.tag}</body></html>"
            else:
                return self.send_error(403)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(msg.encode())

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        d = pathlib.Path(td)
        app.DATA_DIR = d
        app.PROFILES_DIR = d / "profiles"
        app.PROFILES_DIR.mkdir()
        app.ACCOUNTS_FILE = d / "accounts.json"
        app.SITES_FILE = d / "sites.json"
        app.SETTINGS_FILE = d / "settings.json"
        app.SITES = {"local": dict(label="test", url="http://probe.invalid/")}
        accounts = [
            dict(name=str(i), site="local", profile="test" + str(i)) for i in range(n)
        ]
        app.save_accounts(accounts)
        root = app.ttk.Window(themename="litera")
        root.withdraw()
        app.App._create_tray_icon = lambda self: None
        gui = app.App(root)
        gui.tree.selection_set(gui.tree.get_children())
        gui.refresh_tree()
        assert len(gui.selected_accounts()) == n
        dialog = gui.proxy_dialog()
        dialog.update_idletasks()
        dialog.destroy()
        batch_dialog = gui.batch_api_dialog()
        batch_dialog.update_idletasks()
        assert batch_dialog.title() == "批量 API 提取"
        batch_dialog.destroy()
        root.withdraw()
        servers = []
        threads = []
        cfg = {}
        for i, a in enumerate(accounts):
            h = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            h.tag = str(i)
            threading.Thread(target=h.serve_forever, daemon=True).start()
            servers.append(h)
            stack.callback(h.server_close)
            stack.callback(h.shutdown)
            addr = f"127.0.0.1:{h.server_port}"
            cfg[a["profile"]] = dict(
                mode=R.MODES[2 + i % 2],
                value="http://" + addr + "/api" if i % 2 else addr,
                check=False,
                retry=0,
            )
        gui.store(cfg)
        gui.reload_routes()
        assert gui.configs == cfg

        def cleanup():
            for t in threads:
                t.stop()
            for t in threads:
                t.join(10)
            root.destroy()

        stack.callback(cleanup)
        for a in accounts:
            t = app.SessionThread(a, {}, gui.config(a))
            t.extra = [
                "--headless=new",
                "--remote-debugging-port=0",
                "--disable-background-networking",
                "--disable-component-update",
            ]
            threads.append(t)
            t.start()
        with sync_playwright() as pw:
            pages = []
            for i, t in enumerate(threads):
                marker = (
                    app.PROFILES_DIR / accounts[i]["profile"] / "DevToolsActivePort"
                )
                for _ in range(300):
                    if t.error:
                        raise RuntimeError(t.error)
                    if marker.exists() and marker.stat().st_size and t.started_ok:
                        break
                    time.sleep(0.1)
                port, path = marker.read_text().splitlines()[:2]
                browser = pw.chromium.connect_over_cdp(
                    f"ws://127.0.0.1:{port}{path}", timeout=15000
                )
                page = browser.contexts[0].pages[0]
                page.set_default_timeout(8000)
                pages.append(page)
                page.goto("http://probe.invalid/start")
                assert page.locator("body").inner_text() == str(i), page.locator(
                    "body"
                ).inner_text()[:100]
                page.evaluate("i=>{localStorage.id=i;document.cookie='id='+i}", str(i))
            assert (
                len({t.pid for t in threads})
                == len({t.route.port for t in threads})
                == n
            )
            servers[0].shutdown()
            servers[0].server_close()
            try:
                resp = pages[0].goto("http://probe.invalid/failure")
                assert resp.status == 502
            except PlaywrightError:
                pass
            threads[0].stop()
            threads[0].join(8)
            assert not threads[0].is_alive()
            for i, p in enumerate(pages[1:], 1):
                p.reload()
                assert p.locator("body").inner_text() == str(i)
                assert p.evaluate("[localStorage.id,document.cookie]") == [
                    str(i),
                    "id=" + str(i),
                ]
            for t in threads[1:]:
                t.stop()
            for t in threads:
                t.join(8)
                assert not t.is_alive()
                assert not t.error, t.error
            for t in threads:
                with socket.socket() as sk:
                    sk.settimeout(0.5)
                    assert sk.connect_ex(("127.0.0.1", t.route.port)) != 0
            return dict(
                instances=n,
                remaining_verified=len(pages) - 1,
                ports_closed=n,
                ui=True,
                dpapi=True,
            )


if __name__ == "__main__":
    import app

    print(exercise(app))
