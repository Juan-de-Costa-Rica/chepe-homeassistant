"""The wire between a client's Home Assistant and the box, with no Home Assistant in it.

This module is the integration's long connection. It dials out to the box's link
address, speaks the HTTP Upgrade by hand, then trades one JSON object per line
(`modules/device-homeassistant/LINK.md` §3). It imports nothing from
`homeassistant`, so the whole wire runs, and is tested, in plain Python. The thin
glue in `__init__.py` gives it two things: a `handler` that answers one `call`
(see `allow.py`) and a `describe` that says what this house looks like.

Why by hand and not a library: the Upgrade must go over TLS with ALPN
`http/1.1` only, because an h2 connection cannot Upgrade through Tailscale
Funnel, and the lines after the 101 need nothing more than `asyncio` streams.

Example, with a handler that answers every call with `null`::

    async def answer(msg):
        return None

    link = Link(
        "https://box.example.ts.net:10000/h/ABCD",
        secret="K7QM3XRP...",          # first time; `key=` every time after
        handler=answer,
        describe=lambda: {"ha_version": "2026.11.0", "time_zone": "UTC", "locks": []},
        on_paired=save_key,            # called with (key, house)
        on_unauthorized=start_reauth,  # called once, then the link stops
    )
    link.start()                       # in a running loop
    ...
    await link.stop()

>>> parse_pairing_code("chepe1:https://b.example:10000/h/AB#" + "A" * 32).address
'https://b.example:10000/h/AB'
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import ssl
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

_LOGGER = logging.getLogger(__name__)

#: One line from either side is at most this many bytes (LINK.md §3).
MAX_LINE = 1 << 20

#: The token both sides put in `Upgrade` (LINK.md §3).
UPGRADE_TOKEN = "chepe-link/1"

_CODE_RE = re.compile(r"^chepe1:(https://[^#\s]+)#([A-Z2-7]{32})$")


class CallError(Exception):
    """A `call` that fails with a plain one-line reason (`not allowed`, `offline`, ...).

    The message goes to the box as the `error` of the `reply`.
    """


class Unauthorized(Exception):
    """The box answered 401: the key or the pairing code is no good. Retrying cannot help."""


class LinkError(Exception):
    """The connection failed in a way worth a retry (bad status, bad reply, closed early)."""


@dataclass(frozen=True)
class Pairing:
    """What a pairing code holds: the link's https address and the one-time secret."""

    address: str
    secret: str


def parse_pairing_code(code: str) -> Pairing:
    """Check a pairing code by its shape and split it.

    The code is `chepe1:` then the https address, then `#`, then 32 base32
    characters (20 random bytes). Surrounding spaces are ignored, so a pasted code
    with a trailing newline works.

    Returns a `Pairing`. Raises `ValueError` when the shape is wrong, with a
    message safe to show.

    >>> parse_pairing_code(" chepe1:https://b.example/h/AB#" + "A" * 32 + "\\n").secret == "A" * 32
    True
    >>> parse_pairing_code("hello")
    Traceback (most recent call last):
    ValueError: not a pairing code
    """
    m = _CODE_RE.match(code.strip())
    if not m:
        raise ValueError("not a pairing code")
    parts = urlsplit(m.group(1))
    if not parts.hostname or not parts.path or parts.path == "/":
        raise ValueError("not a pairing code")
    try:
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError as err:
        raise ValueError("not a pairing code") from err
    return Pairing(address=m.group(1), secret=m.group(2))


class Link:
    """One house's connection to the box: connect, pair, serve calls, reconnect.

    Inputs:
        address: the link's https address from the pairing code.
        secret: the one-time pairing secret, used while there is no `key`.
        key: the house key, once the box has paired this house.
        handler: `async (msg: dict) -> Any`, answers one `call`; raises `CallError`
            for a plain refusal. Any other exception becomes its message.
        describe: `() -> dict` with `ha_version`, `time_zone` and `locks` (the
            ticked ones); sent as `hello`, and its `locks` sent as `locks`.
        on_paired: `(key, house) -> None`, called when the box hands out the key.
        on_unauthorized: `() -> None`, called once on a 401; the loop then ends.
        ssl_context: defaults to a verifying client context with ALPN `http/1.1`.
        ping_every, idle_limit, backoff_start, backoff_max: seconds; the defaults
            are LINK.md's (25, 90, 1, 60). Tests shorten them.
        rng: `() -> float` in [0, 1), the jitter source.

    Failure: `run` never raises for a network fault; it retries with backoff.
    It ends on `Unauthorized` or on cancel.
    """

    def __init__(
        self,
        address: str,
        *,
        secret: str | None = None,
        key: str | None = None,
        handler: Callable[[dict], Awaitable[Any]],
        describe: Callable[[], dict],
        on_paired: Callable[[str, str], None] = lambda key, house: None,
        on_unauthorized: Callable[[], None] = lambda: None,
        ssl_context: ssl.SSLContext | None = None,
        ping_every: float = 25.0,
        idle_limit: float = 90.0,
        backoff_start: float = 1.0,
        backoff_max: float = 60.0,
        stable_after: float = 10.0,
        rng: Callable[[], float] = random.random,
    ) -> None:
        parts = urlsplit(address)
        self._host = parts.hostname or ""
        self._port = parts.port or 443
        self._path = parts.path + (f"?{parts.query}" if parts.query else "")
        self._host_header = self._host if self._port == 443 else f"{self._host}:{self._port}"
        self._secret = secret
        self._key = key
        self._handler = handler
        self._describe = describe
        self._on_paired = on_paired
        self._on_unauthorized = on_unauthorized
        self._ssl = ssl_context or make_ssl_context()
        self._ping_every = ping_every
        self._idle_limit = idle_limit
        self._backoff_start = backoff_start
        self._backoff_max = backoff_max
        self._stable_after = stable_after
        self._rng = rng
        self._writer: asyncio.StreamWriter | None = None
        self._ready = False  # a hello has gone out on the current connection
        self._write_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._pinger: asyncio.Task | None = None

    # -- life cycle ---------------------------------------------------------

    def start(self) -> None:
        """Start `run` as a task of the running loop. Call once."""
        self._task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        """Cancel the task `start` made and wait until it is gone."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def run(self) -> None:
        """Connect, serve, and reconnect with backoff until a 401 or a cancel.

        The backoff starts at `backoff_start`, doubles to `backoff_max`, and has up
        to 25% jitter on top. It resets only after a connection stayed up for
        `stable_after` seconds, so a box that answers 101 and drops at once is not
        hammered.
        """
        delay = self._backoff_start
        loop = asyncio.get_running_loop()
        while True:
            began = loop.time()
            try:
                await self._session()
            except Unauthorized as err:
                _LOGGER.warning("chepe link: the box refused our key or code (%s); stopping", err)
                self._on_unauthorized()
                return
            except asyncio.CancelledError:
                raise
            except (OSError, LinkError, asyncio.TimeoutError, ssl.SSLError, ValueError) as err:
                _LOGGER.info("chepe link: connection ended: %s", err or type(err).__name__)
            except Exception:  # noqa: BLE001 - a bug must not end the link for good
                _LOGGER.exception("chepe link: unexpected failure")
            if loop.time() - began >= self._stable_after:
                delay = self._backoff_start
            await asyncio.sleep(delay * (1 + 0.25 * self._rng()))
            delay = min(delay * 2, self._backoff_max)

    # -- sending ------------------------------------------------------------

    async def notify_locks(self) -> None:
        """Tell the box the ticked locks changed, or a lock's state did.

        A no-op while not connected: the next `hello` carries the current locks.
        """
        if not self._ready:
            return
        try:
            await self._send({"t": "locks", "locks": self._describe()["locks"]})
        except (OSError, ssl.SSLError):
            pass  # the connection is gone; the reader ends the session and the next hello says it all

    async def notify_state(self, state: dict) -> None:
        """Push one shared entity's new state to the box, as a `state` line.

        `state` is what the `state` op answers for that entity (`entity_id`,
        `state`, `attributes`, `last_changed`, `last_updated`); the caller has
        already checked it is a ticked lock or a read tick. A no-op while not
        connected: the box reads everything again after the next `hello`.
        """
        if not self._ready:
            return
        try:
            await self._send({**state, "t": "state"})
        except CallError:
            _LOGGER.info("chepe link: a state of %s was too large to push", state.get("entity_id"))
        except (OSError, ssl.SSLError):
            pass

    async def notify_ticks(self) -> None:
        """Tell the box the client changed what is shared, with a `ticks` line: it reads it all again.

        A no-op while not connected, like `notify_locks`.
        """
        if not self._ready:
            return
        try:
            await self._send({"t": "ticks"})
        except (OSError, ssl.SSLError):
            pass

    async def _send(self, obj: dict) -> None:
        writer = self._writer
        if writer is None:
            return
        data = (json.dumps(obj, separators=(",", ":"), default=str) + "\n").encode()
        if len(data) > MAX_LINE:
            raise CallError("answer too large")
        async with self._write_lock:
            writer.write(data)
            await writer.drain()

    # -- one connection -----------------------------------------------------

    async def _session(self) -> None:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                self._host, self._port, ssl=self._ssl, server_hostname=self._host, limit=MAX_LINE + 1
            ),
            timeout=15,
        )
        self._writer = writer
        self._ready = False
        calls: set[asyncio.Task] = set()
        try:
            await self._handshake(reader, writer)
            pairing = self._key is None
            if not pairing:
                await self._hello()
            while True:
                try:
                    raw = await asyncio.wait_for(reader.readline(), timeout=self._idle_limit)
                except asyncio.TimeoutError:
                    raise LinkError(f"silent for {self._idle_limit:g}s") from None
                if not raw:
                    raise LinkError("box closed the connection")
                if not raw.endswith(b"\n"):
                    raise LinkError("line cut short")
                try:
                    msg = json.loads(raw)
                except ValueError:
                    raise LinkError("a line was not JSON") from None
                if not isinstance(msg, dict):
                    continue
                t = msg.get("t")
                if t == "paired" and pairing:
                    key, house = str(msg.get("key", "")), str(msg.get("house", ""))
                    if not key:
                        raise LinkError("paired line without a key")
                    self._key, self._secret, pairing = key, None, False
                    self._on_paired(key, house)
                    await self._hello()
                elif t == "call":
                    task = asyncio.get_running_loop().create_task(self._answer(msg))
                    calls.add(task)
                    task.add_done_callback(calls.discard)
                # `ping` needs nothing: any line already reset the idle timer.
        finally:
            self._ready = False
            self._writer = None
            if self._pinger is not None:
                self._pinger.cancel()
                self._pinger = None
            for task in calls:
                task.cancel()
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=2)
            except (OSError, asyncio.TimeoutError, ssl.SSLError):
                pass

    async def _handshake(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._key is not None:
            auth = f"Bearer {self._key}"
        elif self._secret is not None:
            auth = f"Pair {self._secret}"
        else:
            raise Unauthorized("no key and no pairing code")
        writer.write(
            (
                f"GET {self._path} HTTP/1.1\r\n"
                f"Host: {self._host_header}\r\n"
                "Connection: Upgrade\r\n"
                f"Upgrade: {UPGRADE_TOKEN}\r\n"
                f"Authorization: {auth}\r\n"
                "\r\n"
            ).encode()
        )
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
        status_line, *header_lines = head.decode("latin-1").split("\r\n")
        bits = status_line.split(" ", 2)
        if len(bits) < 2 or not bits[1].isdigit():
            raise LinkError("not an HTTP answer")
        code, reason = int(bits[1]), (bits[2] if len(bits) > 2 else "")
        headers = {}
        for line in header_lines:
            name, sep, value = line.partition(":")
            if sep:
                headers[name.strip().lower()] = value.strip()
        if code == 101:
            if headers.get("upgrade", "").lower() != UPGRADE_TOKEN:
                raise LinkError("101 without our Upgrade token")
            return
        # The 401 reason is one line: in the status text or in a short body.
        try:
            size = min(int(headers.get("content-length", "0")), 512)
            if size > 0:
                body = await asyncio.wait_for(reader.readexactly(size), timeout=5)
                reason = body.decode("utf-8", "replace").strip() or reason
        except (ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            pass
        if code == 401:
            raise Unauthorized(reason or "401")
        raise LinkError(f"box answered {code} {reason}".strip())

    async def _hello(self) -> None:
        await self._send({"t": "hello", **self._describe()})
        self._ready = True
        # Pings start after the hello: LINK.md says hello is the first line we send.
        self._pinger = asyncio.get_running_loop().create_task(self._ping_loop())

    async def _ping_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._ping_every)
                await self._send({"t": "ping"})
        except (OSError, ssl.SSLError):
            # The reader notices a dead connection by itself and ends the session.
            pass

    async def _answer(self, msg: dict) -> None:
        """Run one call and send its reply. The reply goes out whatever the call did."""
        reply: dict[str, Any] = {"t": "reply", "id": msg.get("id")}
        try:
            reply["result"] = await self._handler(msg)
            reply["ok"] = True
        except asyncio.CancelledError:
            raise
        except CallError as err:
            reply.update(ok=False, error=str(err) or "not allowed")
        except Exception as err:  # noqa: BLE001 - HA's own message goes to the box as is
            reply.update(ok=False, error=(str(err) or type(err).__name__)[:200])
        try:
            await self._send(reply)
        except CallError:
            await self._send({"t": "reply", "id": msg.get("id"), "ok": False, "error": "answer too large"})
        except (OSError, ssl.SSLError):
            pass


def make_ssl_context() -> ssl.SSLContext:
    """A verifying client TLS context that offers ALPN `http/1.1` and nothing else.

    h2 must not be offered: an h2 connection cannot Upgrade through Funnel
    (`funnel-report.md` §1). Inside HA, build this in an executor: loading the
    default CA store blocks.
    """
    ctx = ssl.create_default_context()
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx
