"""The wire, against a fake box that speaks LINK.md over real TLS on localhost.

The fake box checks what the integration must do: ALPN `http/1.1` only, the
handshake headers, `Pair` first then `Bearer`, the first lines, pings, the idle
close, reconnect with backoff, and a stop on 401. Times are shortened through the
`Link` parameters, so the whole file runs in a few seconds.
"""

import asyncio
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import unittest

import link

SECRET = "A" * 32
CERT_DIR = None


def setUpModule():
    """Make a throwaway self signed certificate for `localhost` with the openssl tool."""
    global CERT_DIR
    CERT_DIR = tempfile.mkdtemp(prefix="chepe-test-")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost", "-keyout", f"{CERT_DIR}/k.pem", "-out", f"{CERT_DIR}/c.pem"],
        check=True, capture_output=True,
    )


def tearDownModule():
    shutil.rmtree(CERT_DIR, ignore_errors=True)


class Conn:
    """One connection the fake box accepted."""

    def __init__(self, writer, headers, alpn, request_line):
        self.writer, self.headers, self.alpn, self.request_line = writer, headers, alpn, request_line
        self.lines = []  # JSON lines the integration sent
        self.closed = asyncio.Event()
        self.changed = asyncio.Condition()

    async def send(self, obj):
        self.writer.write((json.dumps(obj) + "\n").encode())
        await self.writer.drain()

    async def wait_line(self, t, timeout=3):
        """The first line of kind `t` not yet returned, waiting up to `timeout` seconds."""
        async def find():
            async with self.changed:
                while True:
                    for i, ln in enumerate(self.lines):
                        if ln.get("t") == t:
                            return self.lines.pop(i)
                    await self.changed.wait()
        return await asyncio.wait_for(find(), timeout)


class FakeBox:
    """The module's side of LINK.md, just enough to prove the integration."""

    def __init__(self):
        self.key = "KEY-ONE"
        self.secret_used = False
        self.script = []  # (status, reason) answers to give before behaving, one per connection
        self.conns = []
        self.times = []
        self.on_conn = asyncio.Queue()

    async def start(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(f"{CERT_DIR}/c.pem", f"{CERT_DIR}/k.pem")
        ctx.set_alpn_protocols(["http/1.1"])
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0, ssl=ctx)
        self.port = self.server.sockets[0].getsockname()[1]
        return f"https://localhost:{self.port}/h/HOUSE"

    async def stop(self):
        self.server.close()
        for c in self.conns:
            c.writer.close()
        await self.server.wait_closed()

    async def _serve(self, reader, writer):
        loop = asyncio.get_running_loop()
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        except (asyncio.IncompleteReadError, ConnectionError):
            return
        headers = {h.split(":", 1)[0].lower(): h.split(":", 1)[1].strip() for h in head[1:] if ":" in h}
        alpn = writer.get_extra_info("ssl_object").selected_alpn_protocol()
        conn = Conn(writer, headers, alpn, head[0])
        self.times.append(loop.time())
        auth = headers.get("authorization", "")
        if self.script:
            status, reason = self.script.pop(0)
        elif auth == f"Pair {SECRET}" and not self.secret_used:
            status, reason = 101, ""
            self.secret_used = True
            conn.pairing = True
        elif auth == f"Bearer {self.key}":
            status, reason = 101, ""
        else:
            status, reason = 401, "unknown key"
        self.conns.append(conn)
        if status != 101:
            body = reason.encode()
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await writer.drain()
            writer.close()
            conn.closed.set()
            await self.on_conn.put(conn)
            return
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: chepe-link/1\r\n\r\n")
        if auth.startswith("Pair "):
            writer.write((json.dumps({"t": "paired", "key": self.key, "house": "house-1"}) + "\n").encode())
        await writer.drain()
        await self.on_conn.put(conn)
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                async with conn.changed:
                    conn.lines.append(json.loads(raw))
                    conn.changed.notify_all()
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            conn.closed.set()

    async def next_conn(self, timeout=3):
        return await asyncio.wait_for(self.on_conn.get(), timeout)


LOCKS = [{"entity_id": "lock.front", "name": "Front", "platform": "schlage", "device_id": "d1", "state": "locked"}]


def make_link(address, box_ctx=None, **kw):
    ctx = ssl.create_default_context(cafile=f"{CERT_DIR}/c.pem")
    ctx.set_alpn_protocols(["http/1.1"])
    events = {"paired": [], "unauthorized": 0, "locks": list(LOCKS)}

    async def handler(msg):
        if msg["op"] == "slow":
            await asyncio.sleep(0.2)
            return "slow"
        if msg["op"] == "boom":
            raise RuntimeError("HA said no")
        if msg["op"] == "refuse":
            raise link.CallError("not allowed")
        return {"echo": msg["op"]}

    def unauthorized():
        events["unauthorized"] += 1

    args = dict(
        handler=handler,
        describe=lambda: {"ha_version": "2026.11.0", "time_zone": "America/Costa_Rica", "locks": events["locks"]},
        on_paired=lambda key, house: events["paired"].append((key, house)),
        on_unauthorized=unauthorized,
        ssl_context=ctx,
        ping_every=30, idle_limit=30, backoff_start=0.05, backoff_max=0.4, stable_after=5, rng=lambda: 0.0,
    )
    args.update(kw)
    return link.Link(address, **args), events


class PairingCodeTest(unittest.TestCase):
    def test_shape(self):
        p = link.parse_pairing_code("chepe1:https://box.example.ts.net:10000/h/ABCD#" + SECRET)
        self.assertEqual((p.address, p.secret), ("https://box.example.ts.net:10000/h/ABCD", SECRET))
        for bad in ["", "hello", "chepe1:http://x/h/A#" + SECRET, "chepe1:https://x/h/A#short",
                    "chepe1:https://x/h/A#" + "a" * 32, "chepe1:https://x#" + SECRET, "chepe1:https://x:99999/h/A#" + SECRET,
                    "chepe2:https://x/h/A#" + SECRET]:
            with self.assertRaises(ValueError, msg=bad):
                link.parse_pairing_code(bad)


class LinkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.box = FakeBox()
        self.address = await self.box.start()
        self.links = []

    async def asyncTearDown(self):
        for lk in self.links:
            await lk.stop()
        await self.box.stop()

    def start(self, **kw):
        lk, events = make_link(self.address, **kw)
        self.links.append(lk)
        lk.start()
        return lk, events

    async def test_pair_then_key(self):
        lk, ev = self.start(secret=SECRET)
        c1 = await self.box.next_conn()
        self.assertEqual(c1.alpn, "http/1.1")
        self.assertEqual(c1.request_line, "GET /h/HOUSE HTTP/1.1")
        self.assertEqual(c1.headers["upgrade"], "chepe-link/1")
        self.assertEqual(c1.headers["connection"], "Upgrade")
        self.assertEqual(c1.headers["host"], f"localhost:{self.box.port}")
        self.assertEqual(c1.headers["authorization"], f"Pair {SECRET}")
        hello = await c1.wait_line("hello")
        self.assertEqual(ev["paired"], [("KEY-ONE", "house-1")])
        self.assertEqual(hello["locks"], LOCKS)
        self.assertEqual(hello["time_zone"], "America/Costa_Rica")
        self.assertEqual(hello["ha_version"], "2026.11.0")

        # The box drops the connection; the integration returns with the saved key,
        # and never with the used secret again.
        c1.writer.close()
        c2 = await self.box.next_conn()
        self.assertEqual(c2.headers["authorization"], "Bearer KEY-ONE")
        await c2.wait_line("hello")
        self.assertEqual(len(ev["paired"]), 1)

    async def test_start_with_key_sends_hello_first(self):
        lk, ev = self.start(key="KEY-ONE")
        c = await self.box.next_conn()
        self.assertEqual(c.headers["authorization"], "Bearer KEY-ONE")
        await c.wait_line("hello")
        self.assertEqual(c.lines, [])
        self.assertEqual(ev["paired"], [])

    async def test_calls_answered_in_any_order(self):
        lk, ev = self.start(key="KEY-ONE")
        c = await self.box.next_conn()
        await c.wait_line("hello")
        await c.send({"t": "call", "id": 1, "op": "slow"})
        await c.send({"t": "call", "id": 2, "op": "state"})
        await c.send({"t": "call", "id": 3, "op": "boom"})
        await c.send({"t": "call", "id": 4, "op": "refuse"})
        r2 = await c.wait_line("reply")
        self.assertEqual(r2, {"t": "reply", "id": 2, "result": {"echo": "state"}, "ok": True})
        r3 = await c.wait_line("reply")
        self.assertEqual((r3["id"], r3["ok"], r3["error"]), (3, False, "HA said no"))
        r4 = await c.wait_line("reply")
        self.assertEqual((r4["id"], r4["ok"], r4["error"]), (4, False, "not allowed"))
        r1 = await c.wait_line("reply")
        self.assertEqual((r1["id"], r1["ok"], r1["result"]), (1, True, "slow"))

    async def test_refused_call_through_the_allow_list(self):
        import allow

        class Env:
            time_zone = "UTC"
            def platform(self, e): return "schlage"
            def device_id(self, e): return None
            def state(self, e): return {"state": "locked"}
            async def call_service(self, *a): raise AssertionError("must not run")

        h = allow.Handler(Env(), lambda: {"lock.front"})
        lk, ev = self.start(key="KEY-ONE", handler=h)
        c = await self.box.next_conn()
        await c.wait_line("hello")
        await c.send({"t": "call", "id": 7, "op": "add_code", "integration": "lock", "service": "unlock", "entity_id": "lock.front"})
        r = await c.wait_line("reply")
        self.assertEqual((r["id"], r["ok"], r["error"]), (7, False, "not allowed"))
        await c.send({"t": "call", "id": 8, "op": "config"})
        r = await c.wait_line("reply")
        self.assertEqual((r["ok"], r["result"]), (True, {"time_zone": "UTC"}))

    async def test_ping_every_interval(self):
        lk, ev = self.start(key="KEY-ONE", ping_every=0.05)
        c = await self.box.next_conn()
        await c.wait_line("hello")
        await c.wait_line("ping")
        await c.wait_line("ping")

    async def test_closes_and_reconnects_after_silence(self):
        lk, ev = self.start(key="KEY-ONE", idle_limit=0.3)
        c1 = await self.box.next_conn()
        await c1.wait_line("hello")
        # The box says nothing: the integration closes at 0.3 s and dials again.
        await asyncio.wait_for(c1.closed.wait(), 2)
        c2 = await self.box.next_conn()
        await c2.wait_line("hello")

    async def test_a_line_from_the_box_keeps_it_open(self):
        lk, ev = self.start(key="KEY-ONE", idle_limit=0.3)
        c1 = await self.box.next_conn()
        for _ in range(6):
            await asyncio.sleep(0.1)
            await c1.send({"t": "ping"})
        self.assertFalse(c1.closed.is_set())

    async def test_locks_line_on_change(self):
        lk, ev = self.start(key="KEY-ONE")
        c = await self.box.next_conn()
        await c.wait_line("hello")
        ev["locks"] = LOCKS + [{**LOCKS[0], "entity_id": "lock.back"}]
        await lk.notify_locks()
        got = await c.wait_line("locks")
        self.assertEqual([x["entity_id"] for x in got["locks"]], ["lock.front", "lock.back"])

    async def test_a_state_line_and_a_ticks_line_on_change(self):
        lk, ev = self.start(key="KEY-ONE")
        c = await self.box.next_conn()
        await c.wait_line("hello")
        st = {"entity_id": "climate.living_room", "state": "off", "attributes": {"temperature": 24},
              "last_changed": "2026-12-21T15:00:00+00:00", "last_updated": "2026-12-21T15:00:00+00:00"}
        await lk.notify_state(st)
        self.assertEqual(await c.wait_line("state"), {**st, "t": "state"})
        await lk.notify_ticks()
        self.assertEqual(await c.wait_line("ticks"), {"t": "ticks"})

    async def test_a_state_too_large_is_not_pushed_and_the_link_stays(self):
        lk, ev = self.start(key="KEY-ONE")
        c = await self.box.next_conn()
        await c.wait_line("hello")
        await lk.notify_state({"entity_id": "sensor.big", "state": "x", "attributes": {"a": "y" * link.MAX_LINE}})
        await lk.notify_ticks()
        await c.wait_line("ticks")
        self.assertEqual([ln["t"] for ln in c.lines if ln["t"] == "state"], [])
        self.assertFalse(c.closed.is_set())

    async def test_notify_while_down_is_a_noop(self):
        lk, ev = make_link(self.address, key="KEY-ONE")
        await lk.notify_locks()
        await lk.notify_state({"entity_id": "lock.front", "state": "locked"})
        await lk.notify_ticks()

    async def test_401_stops_the_loop(self):
        self.box.script = [(401, "unknown key")]
        lk, ev = self.start(key="BAD")
        await self.box.next_conn()
        await asyncio.wait_for(lk._task, 2)
        self.assertEqual(ev["unauthorized"], 1)
        await asyncio.sleep(0.3)
        self.assertEqual(len(self.box.conns), 1, "no reconnect after a 401")

    async def test_used_code_is_a_401_too(self):
        self.box.secret_used = True
        lk, ev = self.start(secret=SECRET)
        await self.box.next_conn()
        await asyncio.wait_for(lk._task, 2)
        self.assertEqual(ev["unauthorized"], 1)

    async def test_backoff_doubles_and_retries_on_other_statuses(self):
        self.box.script = [(503, "down"), (409, "busy"), (502, "bad gateway")]
        lk, ev = self.start(key="KEY-ONE")
        for _ in range(3):
            await self.box.next_conn()
        c = await self.box.next_conn()
        await c.wait_line("hello")
        gaps = [b - a for a, b in zip(self.box.times, self.box.times[1:])]
        # backoff 0.05, 0.1, 0.2 with no jitter (rng 0); connect time adds a little.
        self.assertGreaterEqual(gaps[0], 0.05)
        self.assertGreaterEqual(gaps[1], 0.1)
        self.assertGreaterEqual(gaps[2], 0.2)
        self.assertLess(gaps[2], 0.4)

    async def test_backoff_is_capped(self):
        self.box.script = [(503, "x")] * 6
        lk, ev = self.start(key="KEY-ONE", backoff_start=0.05, backoff_max=0.1)
        for _ in range(7):
            await self.box.next_conn()
        gaps = [b - a for a, b in zip(self.box.times, self.box.times[1:])]
        self.assertLess(max(gaps[3:]), 0.2)

    async def test_stop_closes_the_connection(self):
        lk, ev = self.start(key="KEY-ONE")
        c = await self.box.next_conn()
        await c.wait_line("hello")
        await lk.stop()
        await asyncio.wait_for(c.closed.wait(), 2)

    async def test_an_unreachable_box_is_retried_not_fatal(self):
        await self.box.stop()
        lk, ev = self.start(key="KEY-ONE")
        await asyncio.sleep(0.3)
        self.assertFalse(lk._task.done())
        self.box.server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)  # so asyncTearDown can stop it


if __name__ == "__main__":
    unittest.main()
