import asyncio, base64, concurrent.futures, ipaddress, json, ssl, threading, socket, re, time
from urllib.parse import urlsplit, unquote
import win32crypt, httpx
from python_socks import ProxyType
from python_socks.async_.asyncio.v2 import Proxy

MODES = ("跟随系统", "直接连接", "固定代理", "API 提取")


class Problem(ValueError):
    pass


def load(path):
    if not path.exists():
        return {}
    raw = json.loads(path.read_text("utf8"))
    out = {}
    for k, v in raw.items():
        try:
            c = json.loads(
                win32crypt.CryptUnprotectData(
                    base64.b64decode(v), k.encode(), None, None, 1
                )[1]
            )
            validate(c)
            out[k] = c
        except Exception:
            out[k] = {"mode": "需重新设置", "locked": v}
    return out


def save(path, configs):
    raw = {}
    for k, c in configs.items():
        if "locked" in c:
            raw[k] = c["locked"]
            continue
        validate(c)
        raw[k] = base64.b64encode(
            win32crypt.CryptProtectData(
                json.dumps(c).encode(), "pw", k.encode(), None, None, 1
            )
        ).decode()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(raw), "utf8")
    tmp.replace(path)


def validate(c):
    if c["mode"] not in MODES:
        raise Problem("代理配置无法解密，请重新设置")
    if c["mode"] == MODES[2]:
        parse(c["value"], c)
    if c["mode"] == MODES[3]:
        u = urlsplit(c["value"])
        if u.scheme not in ("http", "https") or not u.hostname:
            raise Problem("提取 URL 无效")
    if c.get("probe"):
        u = urlsplit(c["probe"])
        if u.scheme not in ("http", "https") or not u.hostname:
            raise Problem("检测地址无效")
    if not 1 <= int(c.get("timeout", 10)) <= 60 or not 0 <= int(c.get("retry", 2)) <= 5:
        raise Problem("超时 1–60 秒，重试 0–5 次")


def _message(x):
    for k in ("msg", "message", "info", "error", "errmsg", "err"):
        if isinstance(x, dict) and isinstance(x.get(k), str) and x[k].strip():
            return "：" + x[k].strip()[:60]
    return ""


def parse(text, c):
    x = text.strip()
    user = c.get("user", "")
    pw = c.get("password", "")
    scheme = c.get("protocol", "http")
    if x.startswith(("{", "[")):
        try:
            root = x = json.loads(x)
        except ValueError:
            raise Problem("接口返回的 JSON 无效") from None
        if isinstance(x, dict) and x.get("success") is False:
            raise Problem("接口返回失败" + _message(x))
        try:
            if c.get("path"):
                for k in c["path"].split("."):
                    x = x[int(k)] if isinstance(x, list) else x[k]
            for _ in range(6):
                if isinstance(x, list):
                    x = x[0]
                    continue
                if not isinstance(x, dict):
                    break
                if "port" in x:
                    user = x.get("username", x.get("user", user))
                    pw = x.get("password", x.get("pass", pw))
                    host = x.get("ip") or x.get("host") or ""
                    x = f"{host}:{x['port']}"
                    break
                x = next(
                    x[k]
                    for k in ("data", "result", "list", "proxy", "proxies")
                    if k in x
                )
            if not isinstance(x, str):
                raise TypeError
        except (LookupError, StopIteration, TypeError, ValueError):
            raise Problem("接口未返回可用代理" + _message(root)) from None
    x = x.strip().splitlines()[0] if x.strip() else ""
    if "://" not in x and x.count(":") >= 3 and "@" not in x and not x.startswith("["):
        h, p, user, pw = x.split(":", 3)
        x = h + ":" + p
    try:
        u = urlsplit(x if "://" in x else scheme + "://" + x)
        port = u.port
    except ValueError:
        raise Problem("代理地址格式错误") from None
    if (
        u.scheme not in ("http", "https", "socks5")
        or not u.hostname
        or not port
        or u.path not in ("", "/")
        or u.query
        or u.fragment
        or re.search(r"[\\\s]", u.hostname)
    ):
        raise Problem("代理地址格式错误")
    return (
        u.scheme,
        u.hostname,
        port,
        unquote(u.username) if u.username else str(user or ""),
        unquote(u.password) if u.password else str(pw or ""),
    )


PROBES = (
    "https://www.cloudflare.com/cdn-cgi/trace",
    "https://api-ipv4.ip.sb/ip",
    "https://ipv4.icanhazip.com",
    "https://r.inews.qq.com/api/ip2city",
    "https://myip.ipip.net",
)


def find_ip(text):
    for token in re.findall(r"[0-9A-Fa-f:.]{2,45}", text):
        token = token.strip(".:") if token.count(":") < 2 else token.rstrip(".")
        try:
            ip = ipaddress.ip_address(token)
        except ValueError:
            continue
        if ip.is_global:
            return str(ip)
    return None


api_limit = threading.BoundedSemaphore(3)
active = {}
lock = threading.Lock()


def extract(c):
    if c["mode"] == MODES[2]:
        return parse(c["value"], c)
    with (
        api_limit,
        httpx.Client(
            trust_env=False,
            timeout=int(c.get("timeout", 10)),
            follow_redirects=True,
            max_redirects=5,
        ) as client,
    ):
        with client.stream("GET", c["value"]) as resp:
            resp.raise_for_status()
            b = bytearray()
            for part in resp.iter_bytes():
                b.extend(part)
                if len(b) > 65536:
                    raise Problem("提取响应过长")
    return parse(b.decode("utf-8-sig"), c)


async def pipe(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()


HOP_BY_HOP = (
    b"connection",
    b"keep-alive",
    b"proxy-connection",
    b"proxy-authorization",
    b"proxy-authenticate",
    b"te",
    b"trailer",
    b"upgrade",
)


async def copy_n(reader, writer, n):
    while n > 0:
        chunk = await reader.read(min(65536, n))
        if not chunk:
            raise ConnectionError("连接提前关闭")
        writer.write(chunk)
        n -= len(chunk)
        await writer.drain()
    await writer.drain()


async def relay_response(remote, writer, method):
    """Relay exactly one HTTP/1.x response and force the client connection closed."""
    while True:
        head = await remote.readuntil(b"\r\n\r\n")
        status, *fields = head[:-4].split(b"\r\n")
        code = int(status.split(b" ")[1])
        names = [x.partition(b":")[0].strip().lower() for x in fields]
        kept = [
            x
            for x, n in zip(fields, names, strict=True)
            if n not in HOP_BY_HOP or n == b"trailer"
        ]
        if 100 <= code < 200:
            writer.write(b"\r\n".join([status, *kept, b"", b""]))
            await writer.drain()
            continue
        writer.write(b"\r\n".join([status, *kept, b"Connection: close", b"", b""]))
        break
    value = lambda n: fields[names.index(n)].partition(b":")[2].strip().lower()
    if method == b"HEAD" or code in (204, 304):
        pass
    elif b"transfer-encoding" in names and b"chunked" in value(b"transfer-encoding"):
        while True:
            line = await remote.readuntil(b"\r\n")
            writer.write(line)
            size = int(line.split(b";")[0].strip(), 16)
            if size == 0:
                while (trailer := await remote.readuntil(b"\r\n")) != b"\r\n":
                    writer.write(trailer)
                writer.write(b"\r\n")
                break
            await copy_n(remote, writer, size + 2)
    elif b"content-length" in names:
        await copy_n(remote, writer, int(value(b"content-length")))
    else:
        await pipe(remote, writer)
    await writer.drain()


class Route:
    def __init__(self, c, stop):
        self.c = dict(c)
        self.stop = stop
        self.ip = ""
        self.thread = None
        self.url = None
        self.port = None
        self.failed = False

    def start(self):
        c = self.c
        validate(c)
        if c["mode"] in MODES[:2]:
            return
        for n in range(int(c.get("retry", 2)) + 1):
            if self.stop.wait(min(n, 2)):
                raise Problem("已取消")
            reason = "代理提取失败"
            try:
                self.endpoint = extract(c)
                reason = "代理初始化失败"
                self.ready = threading.Event()
                self.url = None
                self.failed = False
                self.thread = threading.Thread(target=self.worker, daemon=True)
                self.thread.start()
                self.ready.wait()
                if not self.url:
                    raise Problem(reason)
                if c.get("check", True) or c.get("unique"):
                    reason = "代理检测失败"
                    self.probe()
                    with lock:
                        if any(
                            ip == self.ip and (exclusive or c.get("unique"))
                            for ip, exclusive in active.values()
                        ):
                            raise Problem("出口 IP 重复")
                        active[self] = (self.ip, c.get("unique"))
                return
            except Exception as e:
                self.close()
                if isinstance(e, Problem):
                    reason = str(e)
        raise Problem(reason)

    def probe(self):
        urls = [self.c["probe"]] if self.c.get("probe") else list(PROBES)
        timeout = int(self.c.get("timeout", 10))

        def one(url):
            with httpx.Client(
                proxy=self.url,
                trust_env=False,
                timeout=timeout,
                follow_redirects=True,
                max_redirects=3,
                headers={"User-Agent": "Mozilla/5.0"},
            ) as client:
                resp = client.get(url).raise_for_status()
                ip = find_ip(resp.content[:4096].decode("utf-8", "replace"))
                if not ip:
                    raise Problem("检测结果无效")
                return ip

        # 并发请求，但按列表优先级取结果：分流型代理下各检测站可能给出不同出口，
        # 固定优先级保证同一实例、不同实例之间的检测结果可比较（用于去重）。
        pool = concurrent.futures.ThreadPoolExecutor(len(urls))
        deadline = time.monotonic() + timeout + 2
        try:
            jobs = [pool.submit(one, u) for u in urls]
            for url, job in zip(urls, jobs, strict=True):
                try:
                    self.ip = job.result(max(0.1, deadline - time.monotonic()))
                    self.probe_url = url
                    return self.ip
                except Exception:
                    continue
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        raise Problem("出口检测失败，请检查代理或更换检测地址")

    def worker(self):
        try:
            asyncio.run(self.serve())
        except Exception:
            self.failed = True
        finally:
            self.ready.set()

    async def serve(self):
        self.loop = asyncio.get_running_loop()
        self.done = asyncio.Event()
        kind, h, p, user, pw = self.endpoint
        self.tls = ssl.create_default_context() if kind == "https" else None
        self.connector = Proxy(
            ProxyType.SOCKS5 if kind == "socks5" else ProxyType.HTTP,
            h,
            p,
            user or None,
            pw or None,
            rdns=True,
            proxy_ssl=self.tls,
        )
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", 0))
            sock.setblocking(False)
            async with await asyncio.start_server(self.handle, sock=sock) as srv:
                self.port = srv.sockets[0].getsockname()[1]
                self.url = f"http://127.0.0.1:{self.port}"
                self.ready.set()
                await self.done.wait()

    def close(self):
        with lock:
            active.pop(self, None)
        if self.thread and self.thread.is_alive():
            try:
                self.loop.call_soon_threadsafe(self.done.set)
            except (RuntimeError, AttributeError):
                pass
            self.thread.join()

    def flags(self):
        if self.c["mode"] == MODES[0]:
            return []
        if self.c["mode"] == MODES[1]:
            return ["--no-proxy-server"]
        if not self.url or not self.thread or not self.thread.is_alive():
            raise Problem("代理服务不可用")
        return [
            "--proxy-server=" + self.url,
            "--proxy-bypass-list=<-loopback>",
            "--disable-quic",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--disable-extensions",
        ]

    async def handle(self, reader, writer):
        upstream = None
        tasks = []
        sent = False
        try:
            async with asyncio.timeout(int(self.c.get("timeout", 10))):
                header = await reader.readuntil(b"\r\n\r\n")
                first, *fields = header[:-4].split(b"\r\n")
                method, target, version = first.split(b" ")
                tunnel = method == b"CONNECT"
                dest = urlsplit(("//" if tunnel else "") + target.decode("ascii"))
                if (
                    not dest.hostname
                    or dest.username
                    or (not tunnel and dest.scheme != "http")
                ):
                    return
                names = [x.partition(b":")[0].strip().lower() for x in fields]
                if not tunnel and b"transfer-encoding" in names:
                    writer.write(
                        b"HTTP/1.1 501 Not Implemented\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                    )
                    sent = True
                    return
                length = 0
                if b"content-length" in names:
                    length = int(
                        fields[names.index(b"content-length")].partition(b":")[2]
                    )
                    if length < 0:
                        raise ValueError
                fields = [
                    x
                    for x, n in zip(fields, names, strict=True)
                    if n not in HOP_BY_HOP and n != b"expect"
                ]
                kind, h, p, user, pw = self.endpoint
                if not tunnel and kind != "socks5":
                    remote, upstream = await asyncio.open_connection(h, p, ssl=self.tls)
                    if user:
                        fields.append(
                            b"Proxy-Authorization: Basic "
                            + base64.b64encode(f"{user}:{pw}".encode())
                        )
                else:
                    stream = await self.connector.connect(
                        dest.hostname, dest.port or (443 if tunnel else 80)
                    )
                    remote, upstream = stream.reader, stream.writer
                    if not tunnel:
                        first = b" ".join(
                            (
                                method,
                                (
                                    (dest.path or "/")
                                    + ("?" + dest.query if dest.query else "")
                                ).encode(),
                                version,
                            )
                        )
                if tunnel:
                    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    await writer.drain()
                else:
                    upstream.write(
                        b"\r\n".join([first, *fields, b"Connection: close", b"", b""])
                    )
                    await copy_n(reader, upstream, length)
                sent = True
            if tunnel:
                tasks = [
                    asyncio.create_task(pipe(reader, upstream)),
                    asyncio.create_task(pipe(remote, writer)),
                ]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            else:
                await relay_response(remote, writer, method)
        except Exception:
            if not sent:
                writer.write(
                    b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                )
        finally:
            writer.close()
            if upstream:
                upstream.close()
            for t in tasks:
                t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
