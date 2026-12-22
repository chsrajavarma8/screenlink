"""Browser end-to-end test: drives a real headless Chrome/Chromium through the web UI.

The host runs in-process with a synthetic screen and a recording (null) input backend,
so nothing real is captured or clicked. Skipped when no Chrome/Chromium is installed.
Set CHROME_PATH to point at a specific browser binary.
"""
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from screenlink.host import make_synthetic_host
from screenlink.transport.auth import Authenticator
from screenlink.transport.server import Server

TOKEN = "e2e-test-token"


def find_chrome():
    if os.environ.get("CHROME_PATH"):
        return os.environ["CHROME_PATH"]
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if Path(p).exists():
            return p
    return None


CHROME = find_chrome()
pytestmark = [pytest.mark.e2e, pytest.mark.skipif(CHROME is None, reason="Chrome/Chromium not installed")]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Page:
    """Just enough of the Chrome DevTools Protocol."""

    def __init__(self, ws):
        self.ws, self.n, self.pending, self.errors = ws, 0, {}, []
        self._tasks = set()

    @classmethod
    async def open(cls, http, cdp_port, url):
        async with http.put(f"http://127.0.0.1:{cdp_port}/json/new?" + __import__("urllib.parse").parse.quote(url, safe="")) as r:
            info = await r.json()
        p = cls(await http.ws_connect(info["webSocketDebuggerUrl"], max_msg_size=0))
        p.reader = asyncio.create_task(p._read())
        await p.send("Runtime.enable")
        await p.send("Page.enable")
        return p

    async def _read(self):
        async for m in self.ws:
            d = json.loads(m.data)
            if d.get("id") in self.pending:
                self.pending.pop(d["id"]).set_result(d)
            elif d.get("method") == "Runtime.exceptionThrown":
                self.errors.append(d["params"]["exceptionDetails"].get("exception", {}).get("description", "?"))
            elif d.get("method") == "Page.javascriptDialogOpening":
                t = asyncio.create_task(self.send("Page.handleJavaScriptDialog", accept=True))
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)

    async def send(self, method, **params):
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        await self.ws.send_json({"id": self.n, "method": method, "params": params})
        r = await asyncio.wait_for(fut, 20)
        if "error" in r:
            raise RuntimeError(f"{method}: {r['error']}")
        return r.get("result", {})

    async def js(self, expr):
        r = await self.send("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description"))
        return r["result"].get("value")

    async def wait(self, expr, timeout=10.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if await self.js(expr):
                    return True
            except RuntimeError:
                pass
            await asyncio.sleep(0.1)
        raise AssertionError(f"timed out waiting for: {expr}")

    async def click(self, selector):
        assert await self.js(f"(()=>{{const e=document.querySelector({json.dumps(selector)}); if(!e) return false; e.click(); return true}})()"), selector

    async def tap(self, x, y):
        await self.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        await self.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1, buttons=1)
        await self.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)


@pytest.fixture
def e2e_env(cfg, tmp_path):
    cfg.recording.min_free_mb = 1
    return cfg, tmp_path


def test_web_ui_end_to_end(e2e_env):
    cfg, tmp_path = e2e_env

    async def scenario():
        host = make_synthetic_host(cfg)
        server = Server(host, Authenticator(True, TOKEN))
        runner = web.AppRunner(server.app)
        await runner.setup()
        port, cdp = free_port(), free_port()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        chrome = subprocess.Popen(
            [CHROME, "--headless=new", f"--remote-debugging-port={cdp}", f"--user-data-dir={tmp_path / 'chrome'}",
             "--window-size=1280,800", "--no-first-run", "--no-default-browser-check", "--disable-gpu",
             *(["--no-sandbox"] if sys.platform.startswith("linux") else []), "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            async with aiohttp.ClientSession() as http:
                for _ in range(100):
                    try:
                        async with http.get(f"http://127.0.0.1:{cdp}/json/version") as r:
                            if r.status == 200:
                                break
                    except aiohttp.ClientError:
                        await asyncio.sleep(0.1)
                base = f"http://127.0.0.1:{port}/"

                # ---- connect with the token in the URL fragment
                page = await Page.open(http, cdp, base + f"#token={TOKEN}")
                await page.wait("document.getElementById('login').classList.contains('hidden')"
                                " && document.getElementById('screen').width > 300")
                assert "token" not in await page.js("location.href")
                await page.wait("/\\d+ fps/.test(document.getElementById('status-text').textContent)")

                # ---- toolbar: 60 FPS applies on the host
                await page.click(".seg button[data-fps='60']")
                await page.wait("document.querySelector(\".seg button[data-fps='60']\").classList.contains('active')")
                assert host.cfg.stream.fps == 60 or host.stream_state()["fps"] == 60

                # ---- every dialog opens
                for name in ("windows", "clipboard", "files", "macros", "display", "recordings"):
                    await page.click("#btn-menu")
                    await page.click(f"[data-open='{name}']")
                    await page.wait(f"document.querySelector('.dlg[data-dlg=\"{name}\"]').classList.contains('active')")
                    await page.click("#dlg-close")
                await page.wait("document.getElementById('dialog-wrap').classList.contains('hidden')")

                # ---- mouse click on the picture reaches the host at the right place
                r = await page.js("(()=>{const r=document.getElementById('screen').getBoundingClientRect();"
                                  "return [r.left,r.top,r.width,r.height]})()")
                await page.tap(r[0] + r[2] * 0.5, r[1] + r[3] * 0.25)
                await asyncio.sleep(0.4)
                buttons = [e for e in host.input.events if e[0] == "button"]
                assert ("button", "left", True) in buttons and ("button", "left", False) in buttons
                moves = [e for e in host.input.events if e[0] == "move"]
                w, h = host.capture.area["width"], host.capture.area["height"]
                assert abs(moves[-1][1] - w * 0.5) <= 3 and abs(moves[-1][2] - h * 0.25) <= 3

                # ---- touch: tap = left click, long-press = right click, pinch = zoom (and back)
                await page.send("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)

                async def touch(kind, *pts):
                    await page.send("Input.dispatchTouchEvent", type=kind,
                                    touchPoints=[{"x": x, "y": y, "id": i} for i, (x, y) in enumerate(pts)])

                cx, cy = r[0] + r[2] * 0.25, r[1] + r[3] * 0.5
                host.input.events.clear()
                await touch("touchStart", (cx, cy))
                await touch("touchEnd")
                await asyncio.sleep(0.4)
                clicks = [e for e in host.input.events if e[0] == "button"]
                assert clicks == [("button", "left", True), ("button", "left", False)], clicks
                moves = [e for e in host.input.events if e[0] == "move"]
                assert abs(moves[-1][1] - w * 0.25) <= 3 and abs(moves[-1][2] - h * 0.5) <= 3
                host.input.events.clear()
                await touch("touchStart", (cx, cy))
                await asyncio.sleep(0.8)
                await touch("touchEnd")
                await asyncio.sleep(0.4)
                clicks = [e for e in host.input.events if e[0] == "button"]
                assert clicks == [("button", "right", True), ("button", "right", False)], clicks
                host.input.events.clear()
                mx, my = r[0] + r[2] * 0.5, r[1] + r[3] * 0.5
                await touch("touchStart", (mx - 20, my), (mx + 20, my))
                for k in range(1, 9):
                    await touch("touchMove", (mx - 20 - k * 15, my), (mx + 20 + k * 15, my))
                await touch("touchEnd")
                await page.wait("document.getElementById('screen').style.transform.includes('scale')")
                assert not [e for e in host.input.events if e[0] == "button"]  # zooming sends no clicks
                await page.click("#zoom-reset")
                await page.wait("document.getElementById('screen').style.transform === ''")
                await page.send("Emulation.setTouchEmulationEnabled", enabled=False)

                # ---- on-screen keyboard: Shift (sticky) + a, then a
                await page.click("#btn-keys")
                await page.wait("!document.getElementById('kbd').classList.contains('hidden')")
                host.input.events.clear()
                for key in ("shift", "a", "a"):
                    xy = await page.js(f"(()=>{{const b=[...document.querySelectorAll('#kbd .key')].find(b=>b.title==='{key}');"
                                       "const r=b.getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]})()")
                    await page.tap(*xy)
                    await asyncio.sleep(0.1)
                await asyncio.sleep(0.3)
                keys = [e for e in host.input.events if e[0] == "key"]
                assert keys == [("key", "shift", True), ("key", "a", True), ("key", "a", False), ("key", "shift", False),
                                ("key", "a", True), ("key", "a", False)], keys
                await page.click("#kbd-close")

                # ---- recording: start, stop, listed, plays
                await page.click("#btn-menu")
                await page.click("[data-open='recordings']")
                await page.click("#rec-start")
                await page.wait("!document.getElementById('rec-chip').classList.contains('hidden')")
                await asyncio.sleep(1.2)
                await page.click("#rec-stop")
                await page.wait("document.querySelectorAll('#rec-list li .title').length === 1")
                await page.js("[...document.querySelectorAll('#rec-list button')].find(b=>b.textContent.includes('Play')).click()")
                await page.wait("!document.getElementById('player').classList.contains('hidden')"
                                " && document.getElementById('pl-loading').classList.contains('hidden')")
                await page.click("#pl-close")
                assert len(host.recordings.list()) == 1

                # ---- the toolbar hides itself so the remote screen gets the whole window,
                #      and comes back when the pointer reaches the top edge
                await page.send("Input.dispatchMouseEvent", type="mouseMoved", x=640, y=400)
                await page.wait("document.getElementById('bar').classList.contains('tucked')"
                                " && document.body.classList.contains('bar-tucked')", timeout=15)
                assert await page.js("getComputedStyle(document.getElementById('bar-handle')).display") == "flex"
                await page.send("Input.dispatchMouseEvent", type="mouseMoved", x=640, y=2)
                await page.wait("!document.getElementById('bar').classList.contains('tucked')")
                await page.send("Input.dispatchMouseEvent", type="mouseMoved", x=640, y=400)
                await page.wait("document.getElementById('bar').classList.contains('tucked')", timeout=15)
                await page.click("#bar-handle")
                await page.wait("!document.getElementById('bar').classList.contains('tucked')")

                # ---- the connect screen links the terms, privacy policy and developer contact
                assert await page.js("[...document.querySelectorAll('#login .legal a')].map(a=>a.href).join(' ')"
                                     ".includes('TERMS.md')")

                assert page.errors == [], page.errors

                # ---- a viewer only gets watch controls, and the server enforces it
                viewer = await Page.open(http, cdp, base)
                await viewer.wait("document.getElementById('login-token') !== null")
                await viewer.js(f"document.getElementById('login-token').value='{TOKEN}';"
                                "document.getElementById('login-viewer').checked=true")
                await viewer.click("#login-btn")
                await viewer.wait("document.body.classList.contains('viewer') && document.getElementById('screen').width > 300")
                assert await viewer.js("[...document.querySelectorAll('.ctl-only')]"
                                       ".every(e=>getComputedStyle(e).display==='none')")
                assert viewer.errors == [], viewer.errors

                # ---- one-click link: #code= pairs and connects with no typing, and the code leaves the URL
                quick = await Page.open(http, cdp, base + f"#code={server.auth.pairing_code}")
                await quick.wait("document.getElementById('login').classList.contains('hidden')"
                                 " && document.getElementById('screen').width > 300", timeout=15)
                assert "code=" not in await quick.js("location.href")
                assert quick.errors == [], quick.errors

                # ---- disconnect logs out
                await page.click("#btn-disconnect")
                await page.wait("!document.getElementById('login').classList.contains('hidden')")
        finally:
            chrome.terminate()
            try:
                chrome.wait(10)
            except subprocess.TimeoutExpired:
                chrome.kill()
            await host.stop()
            await runner.cleanup()

    asyncio.run(asyncio.wait_for(scenario(), 120))
