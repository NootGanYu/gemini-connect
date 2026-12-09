"""Forward browser HTTP traffic to a single literal loopback origin."""
import asyncio
import contextlib
from dataclasses import dataclass
import re
from urllib.parse import urljoin, urlsplit

import h11
import httpx

AUTHORITY = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?", re.ASCII | re.IGNORECASE)
METHODS = {b"GET", b"HEAD", b"POST", b"PUT", b"PATCH", b"DELETE", b"OPTIONS"}
HOP_HEADERS = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"proxy-connection", b"te", b"trailer", b"transfer-encoding", b"upgrade",
    b"forwarded", b"alt-svc",
}
MAX_REQUEST = 1024 * 1024
MAX_RESPONSE = 24 * 1024 * 1024


@dataclass(frozen=True)
class Origin:
    host: str
    port: int

    @property
    def authority(self):
        return self.host if self.port == 80 else f"{self.host}:{self.port}"

    @classmethod
    def parse(cls, url):
        if len(url) > 4096 or "\\" in url or any(ord(c) <= 32 or ord(c) == 127 for c in url):
            raise ValueError("Invalid loopback URL.")
        value = urlsplit(url)
        match = AUTHORITY.fullmatch(value.netloc)
        if value.scheme != "http" or not match:
            raise ValueError("Use an HTTP URL on 127.0.0.1, localhost or [::1].")
        host, port = match.groups()
        port = int(port) if port is not None else 80
        if not 1 <= port <= 65535:
            raise ValueError("Invalid loopback port.")
        return cls(host.lower(), port)

    def require(self, url):
        if self.parse(url) != self:
            raise ValueError("The page must stay on the original loopback origin.")
        return url

    def upstreams(self, url):
        candidates = ("127.0.0.1", "::1") if self.host == "localhost" else (self.host.strip("[]"),)
        for address in candidates:
            yield httpx.URL(url).copy_with(host=address, port=self.port)


def end_to_end(headers):
    named = HOP_HEADERS | {
        part.strip().lower()
        for key, value in headers if key.lower() == b"connection"
        for part in value.split(b",")
    }
    return [(k, v) for k, v in headers if k.lower() not in named and not k.lower().startswith(b"x-forwarded-")]


class LoopbackProxy:
    def __init__(self, origin, authorized):
        self.origin = origin
        self.authorized = authorized
        self.server = None
        self.clients = set()
        self.http = httpx.AsyncClient(trust_env=False, timeout=8,
                                      limits=httpx.Limits(max_connections=16, max_keepalive_connections=4))

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    async def close(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
        live = tuple(self.clients)
        for task in live:
            task.cancel()
        if live:
            await asyncio.gather(*live, return_exceptions=True)
        await self.http.aclose()

    @staticmethod
    async def request(conn, reader):
        headers = None
        body = bytearray()
        while True:
            part = conn.next_event()
            if part is h11.NEED_DATA:
                data = await reader.read(16384)
                if not data:
                    return None, b""
                conn.receive_data(data)
            elif isinstance(part, h11.Request):
                headers = part
            elif isinstance(part, h11.Data):
                body.extend(part.data)
                if len(body) > MAX_REQUEST:
                    raise ValueError("Request exceeds the local preview limit.")
            elif isinstance(part, h11.EndOfMessage):
                return headers, bytes(body)
            else:
                return None, b""

    @staticmethod
    async def reject(conn, writer, status, message, head):
        payload = message.encode()
        writer.write(conn.send(h11.Response(status_code=status, headers=[
            (b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(payload)).encode()),
            (b"connection", b"close"),
        ])))
        if not head:
            writer.write(conn.send(h11.Data(data=payload)))
        writer.write(conn.send(h11.EndOfMessage()))
        await writer.drain()

    async def forward(self, req, body, conn, writer):
        if req.method not in METHODS or any(k == b"upgrade" for k, _ in req.headers):
            raise ValueError("This connection type is not available in local preview.")
        url = self.origin.require(req.target.decode("ascii"))
        if not await asyncio.to_thread(self.authorized):
            raise ValueError("Local web access for this project is no longer authorized.")
        headers = [(k, v) for k, v in end_to_end(req.headers) if k not in (b"host", b"content-length")]
        headers.append((b"host", self.origin.authority.encode()))
        for address in self.origin.upstreams(url):
            try:
                outgoing = httpx.Request(req.method.decode(), address, headers=headers, content=body or None)
                response = await self.http.send(outgoing, stream=True, follow_redirects=False)
                break
            except httpx.ConnectError:
                continue
        else:
            raise httpx.ConnectError("Local application did not accept the connection.")
        try:
            if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
                self.origin.require(urljoin(url, response.headers["location"]))
            if int(response.headers.get("content-length", 0)) > MAX_RESPONSE:
                raise ValueError("Resource exceeds the local preview limit.")
            if response.status_code < 200:
                raise ValueError("Unsupported local HTTP response.")
            writer.write(conn.send(h11.Response(status_code=response.status_code, headers=[
                *end_to_end(response.headers.raw), (b"connection", b"close"),
            ])))
            seen = 0
            async for part in response.aiter_raw():
                seen += len(part)
                if seen > MAX_RESPONSE:
                    return
                writer.write(conn.send(h11.Data(data=part)))
                await writer.drain()
            writer.write(conn.send(h11.EndOfMessage()))
            await writer.drain()
        finally:
            await response.aclose()

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        if len(self.clients) >= 16:
            writer.close()
            return
        self.clients.add(task)
        conn = h11.Connection(h11.SERVER, max_incomplete_event_size=16384)
        try:
            async with asyncio.timeout(15):
                req, body = await self.request(conn, reader)
                if req is None:
                    return
                try:
                    await self.forward(req, body, conn, writer)
                except ValueError as exc:
                    if conn.our_state == h11.SEND_RESPONSE:
                        await self.reject(conn, writer, 403, str(exc), req.method == b"HEAD")
                except httpx.HTTPError:
                    if conn.our_state == h11.SEND_RESPONSE:
                        await self.reject(conn, writer, 502, "Could not reach the local application.", req.method == b"HEAD")
        except (OSError, TimeoutError, h11.ProtocolError, ValueError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            self.clients.discard(task)
