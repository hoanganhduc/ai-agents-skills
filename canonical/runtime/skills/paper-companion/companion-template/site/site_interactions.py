# SPDX-License-Identifier: GPL-3.0-or-later
"""Interaction checks of a built companion site in a headless Chromium, recorded as a report.

The site is served from a local address under a subpath, as GitHub Pages serves a project site, and driven
through the Chrome DevTools Protocol, with a small WebSocket client of the standard library. The checks follow
the companion design (Appendix A, item 15): the /lean/ page without JavaScript lists every card with its page;
a deep link #m<n> pins the card of passage n and shows its region, and #p<n> shows page n; moving the pointer
over a region lights its card; the Details button pins and unpins a card; the keyboard reaches a region, which
lights its card, and Enter on it pins the card; on a narrow screen each card sits under the page of its passage;
every request of the pages is answered, under the subpath; regions, buttons and drawings carry the attributes a
screen reader uses; and the /visual/ pages run no script. No screen reader runs, and no browser other than
Chromium.
"""
from __future__ import annotations

import base64
import functools
import http.server
import json
import os
import secrets
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

SUBPATH = "/companion-site/"
# Seconds to wait for a page to load and its script to draw: used by the headless browser checks.
WAIT = 30
# The checks that use the page's script. Hover, Details, the keyboard and deep links are tried in the two-column
# view, which a window of 1280 by 900 pixels shows (headless Chromium's own 800 by 600 shows the narrow one).
INTERACTIVE = ("hover", "pin", "keyboard", "deep_links", "narrow")
WIDE = ("!matchMedia('(max-width: 900px)').matches && document.getElementById('rail') !== null"
        " && document.getElementById('rail').getClientRects().length > 0"
        " && document.querySelector('#rail .page-group .card') !== null"
        " && [...document.querySelectorAll('#rail .page-group .card')]"
        ".every(c => c.style.getPropertyValue('--row') && c.closest('.page-group').clientHeight > 0)")


class BrowserUnavailable(OSError):
    """The browser could not be started or reached: the checks did not run."""


class Session:
    """A Chrome DevTools Protocol client over the WebSocket of one page target."""

    def __init__(self, url: str) -> None:
        rest = url.removeprefix("ws://")
        address, _, path = rest.partition("/")
        host, _, port = address.partition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=WAIT)
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        self.sock.sendall((f"GET /{path} HTTP/1.1\r\nHost: {address}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("the browser closed the WebSocket handshake")
            head += chunk
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            raise OSError(f"the browser refused the WebSocket: {status!r}")
        self.buffer = head.split(b"\r\n\r\n", 1)[1]
        self.next_id = 0
        self.events: list[dict] = []

    def _read(self, size: int) -> bytes:
        while len(self.buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("the browser closed the WebSocket")
            self.buffer += chunk
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def _send(self, opcode: int, payload: bytes) -> None:
        mask = secrets.token_bytes(4)
        size = len(payload)
        header = bytes([0x80 | opcode])
        if size < 126:
            header += bytes([0x80 | size])
        elif size < 1 << 16:
            header += bytes([0x80 | 126]) + struct.pack(">H", size)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", size)
        self.sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _message(self) -> dict:
        parts = []
        while True:
            first, second = self._read(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if second & 0x80 else b""
            payload = self._read(size)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = first & 0x0F
            if opcode == 9:
                self._send(10, payload)
                continue
            if opcode == 8:
                raise OSError("the browser closed the WebSocket")
            if opcode in (0, 1, 2):
                parts.append(payload)
                if first & 0x80:
                    return json.loads(b"".join(parts).decode("utf-8"))

    def call(self, method: str, **params) -> dict:
        self.next_id += 1
        ident = self.next_id
        self._send(1, json.dumps({"id": ident, "method": method, "params": params}).encode("utf-8"))
        while True:
            message = self._message()
            if message.get("id") == ident:
                if "error" in message:
                    raise OSError(f"{method}: {message['error'].get('message')}")
                return message.get("result", {})
            self.events.append(message)

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if result.get("exceptionDetails"):
            raise OSError(f"the page script failed: {result['exceptionDetails'].get('text')}")
        return result.get("result", {}).get("value")

    def wait(self, expression: str) -> bool:
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            if self.evaluate(expression):
                return True
            time.sleep(0.2)
        return False

    def goto(self, url: str) -> bool:
        self.call("Page.navigate", url=url)
        return self.wait("document.readyState === 'complete'")

    def close(self) -> None:
        self.sock.close()


class _Site(http.server.SimpleHTTPRequestHandler):
    """The site's files under SUBPATH, and nothing anywhere else."""

    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".mjs": "text/javascript"}

    def send_head(self):
        if not self.path.startswith(SUBPATH):
            self.send_error(404)
            return None
        return super().send_head()

    def translate_path(self, path: str) -> str:
        return super().translate_path("/" + path[len(SUBPATH):])

    def log_message(self, *args) -> None:
        pass


def stop(process: subprocess.Popen) -> None:
    """Stop the browser, and on POSIX every process of its group: Chromium's helpers outlive it for a moment and
    would still write into the profile while it is removed."""
    process.terminate()
    try:
        process.wait(timeout=WAIT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    deadline = time.monotonic() + WAIT
    while os.name == "posix" and time.monotonic() < deadline:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            break
        time.sleep(0.1)


def browser_session(browser: str, profile: Path) -> tuple[subprocess.Popen, Session]:
    """A headless browser and a session on its page; the browser is stopped again when either cannot be had."""
    # The site is local, so no proxy: an http_proxy of the environment would otherwise catch these requests.
    try:
        process = subprocess.Popen([browser, "--headless=new", "--remote-debugging-port=0",
                                    f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                                    "--no-proxy-server", "--window-size=1280,900", "about:blank"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as error:
        raise BrowserUnavailable(f"{browser} could not be started: {error}") from error
    try:
        deadline = time.monotonic() + WAIT
        port_file = profile / "DevToolsActivePort"
        parts: list[str] = []
        while not parts and time.monotonic() < deadline:
            if process.poll() is not None:
                raise BrowserUnavailable(f"{browser} exited with status {process.returncode}")
            if port_file.is_file():
                parts = port_file.read_text(encoding="ascii").split()
            if not parts:
                time.sleep(0.1)
        if not parts or not parts[0].isdigit():
            raise BrowserUnavailable(f"{browser} wrote no DevTools port in {WAIT} seconds")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{parts[0]}/json/list", timeout=WAIT) as response:
                targets = json.load(response)
            page = next((t for t in targets if isinstance(t, dict) and t.get("type") == "page"), None)
            if page is None:
                raise BrowserUnavailable("the browser opened no page")
            return process, Session(page["webSocketDebuggerUrl"])
        except (OSError, ValueError, KeyError) as error:
            raise BrowserUnavailable(f"the browser could not be reached: {error}") from error
    except BaseException:
        stop(process)
        raise


LEAN_STATE = """(() => {
  const data = JSON.parse(document.getElementById('companion-data').textContent);
  return {marks: data.marks.map((m) => ({number: m.number, page: (m.regions[0] || {}).page || 0}))};
})()"""


def check(site: Path, browser: str) -> list[tuple[str, str, str]]:
    """Run the checks on the built site ``site``; (name, status, detail) for each."""
    results: list[tuple[str, str, str]] = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Site, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}{SUBPATH}"
    try:
        # A browser that just stopped may still write into its profile while the folder is removed.
        with tempfile.TemporaryDirectory(prefix="site-browser-", ignore_cleanup_errors=True) as profile:
            process, page = browser_session(browser, Path(profile))
            try:
                for domain in ("Page.enable", "Runtime.enable", "Network.enable"):
                    page.call(domain)
                lean = base + "lean/index.html"
                results.append(_no_js(page, lean))
                page.call("Emulation.setScriptExecutionDisabled", value=False)
                ready = page.goto(lean) and page.wait(
                    "document.documentElement.classList.contains('js') && document.querySelector('canvas') !== null")
                results.append(_drawing(page, ready))
                state = page.evaluate(LEAN_STATE) if ready else None
                if not ready:
                    results += [(name, "fail", "the page's script did not run") for name in INTERACTIVE]
                elif not state["marks"]:
                    results += [(name, "not_run", "the paper has no marked passage") for name in INTERACTIVE]
                else:
                    placed = [m for m in state["marks"] if m["page"]]
                    if not page.evaluate(WIDE):
                        results += [(name, "fail", "the two-column view with the rail of cards is not shown at "
                                                   "1280 pixels") for name in INTERACTIVE[:4]]
                    else:
                        results.append(_hover(page, placed[0]["number"]) if placed else
                                       ("hover", "not_run", "no region"))
                        results.append(_pin(page, state["marks"][0]["number"]))
                        results.append(_keyboard(page))
                        results.append(_deep_links(page, lean, placed[-1] if placed else None))
                    results.append(_narrow(page, lean, state["marks"]))
                results.append(_accessibility(page, lean))
                results.append(_visual_without_scripts(page, base, site))
                results.append(_requests(page, base, site))
            finally:
                page.close()
                stop(process)
    finally:
        server.shutdown()
        server.server_close()
    return results


def _drawing(page: Session, ready: bool) -> tuple[str, str, str]:
    """A page of the paper is drawn and the viewer reports no error."""
    if not ready:
        return "drawing", "fail", "the page's script did not run"
    page.wait("document.querySelector('.page[data-drawn]') !== null"
              " || (document.getElementById('viewer-status') || {}).textContent !== ''")
    drawn, status = page.evaluate("[document.querySelector('.page[data-drawn]') !== null,"
                                  " (document.getElementById('viewer-status') || {}).textContent || '']")
    ok = drawn and not status
    return ("drawing", "pass" if ok else "fail",
            "the pages of the paper are drawn" if ok else status or "no page was drawn")


def _no_js(page: Session, url: str) -> tuple[str, str, str]:
    page.call("Emulation.setScriptExecutionDisabled", value=True)
    if not page.goto(url):
        return "no_js", "fail", "the page did not load"
    found = page.evaluate("""(() => {
      const cards = [...document.querySelectorAll('#cards > .card')];
      const note = document.querySelector('.nojs-only');
      return {cards: cards.length,
              without: cards.filter((c) => !c.querySelector('a[href*="paper.pdf#page="]')
                                     && !/not located/.test(c.textContent)).map((c) => c.id),
              marks: JSON.parse(document.getElementById('companion-data').textContent).marks.length,
              note: note !== null && getComputedStyle(note).display !== 'none',
              viewer: document.getElementById('viewer').hidden};
    })()""")
    problems = []
    if found["cards"] != found["marks"]:
        problems.append(f"{found['cards']} cards for {found['marks']} marked passages")
    if found["without"]:
        problems.append("cards without a page link: " + ", ".join(found["without"]))
    if not found["note"] or not found["viewer"]:
        problems.append("the note for readers without JavaScript is hidden or the viewer is shown")
    return ("no_js", "fail" if problems else "pass", "; ".join(problems) or
            f"{found['cards']} cards, each with its page and a link into the PDF")


def _center(page: Session, selector: str) -> tuple[float, float]:
    box = page.evaluate(f"""(() => {{
      const e = document.querySelector({json.dumps(selector)});
      e.scrollIntoView({{block: 'center'}});
      const r = e.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2];
    }})()""")
    return box[0], box[1]


def _mouse(page: Session, kind: str, x: float, y: float) -> None:
    page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)


def _hover(page: Session, mark: int) -> tuple[str, str, str]:
    x, y = _center(page, f'a.region[data-mark="{mark}"]')
    # Keep the expected declaration independent of the element the pointer hits.
    # A nested passage may take precedence, but the original must remain selectable.
    _mouse(page, "mouseMoved", x, y)
    lit = page.evaluate("document.querySelector('.card.preview')?.dataset.mark")
    if not lit:
        return "hover", "fail", f"no preview over passage {mark}"
    if int(lit) != mark:
        _mouse(page, "mousePressed", x, y)
        _mouse(page, "mouseReleased", x, y)
        offered = page.evaluate(f"!!document.querySelector('.pinned select option[value=\"{mark}\"]')")
        page.evaluate("document.querySelector('.pinned .card-toggle')?.click()")
        if not offered:
            return "hover", "fail", f"passage {mark} covered by {lit} and missing from the choices"
    _mouse(page, "mouseMoved", 1, 1)
    dark = page.wait("!document.querySelector('.card.preview')")
    return ("hover", "pass" if dark else "fail", f"passage {mark}: preview {lit}, closed on exit: {dark}")


def _pin(page: Session, mark: int) -> tuple[str, str, str]:
    selector = f"#card-m{mark} .card-toggle"
    state = f"[document.getElementById('card-m{mark}').classList.contains('pinned'), " \
            f"document.querySelector({json.dumps(selector)}).getAttribute('aria-expanded')]"
    seen = []
    for _ in range(2):
        x, y = _center(page, selector)
        _mouse(page, "mousePressed", x, y)
        _mouse(page, "mouseReleased", x, y)
        seen.append(page.evaluate(state))
    link = f"#m{mark}"
    _center(page, link)
    for _ in range(2):
        page.evaluate(f"document.querySelector('{link}').click()")
        seen.append(page.evaluate(state))
        page.evaluate(f"document.querySelector('{selector}').click()")
    ok = seen == [[True, "true"], [False, "false"], [True, "true"], [True, "true"]] and not page.evaluate("location.hash")
    return ("pin", "pass" if ok else "fail",
            f"passage {mark}: Details pins the card and unpins it" if ok else f"passage {mark}: states {seen}")


def _keyboard(page: Session) -> tuple[str, str, str]:
    page.evaluate("document.activeElement && document.activeElement.blur(), window.scrollTo(0, 0)")
    bound = page.evaluate("document.querySelectorAll('a[href], button').length") + 1
    for _ in range(bound):
        for kind in ("keyDown", "keyUp"):
            page.call("Input.dispatchKeyEvent", type=kind, key="Tab", code="Tab", windowsVirtualKeyCode=9)
        mark = page.evaluate("document.activeElement && document.activeElement.classList.contains('region')"
                             " ? Number(document.activeElement.dataset.mark) : 0")
        if mark:
            break
    else:
        return "keyboard", "fail", "Tab never reached a region of a passage"
    lit = page.evaluate(f"document.getElementById('card-m{mark}').classList.contains('active')")
    for kind in ("keyDown", "keyUp"):
        page.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13,
                  **({"text": "\r"} if kind == "keyDown" else {}))
    pinned = page.wait(f"document.getElementById('card-m{mark}').classList.contains('pinned')")
    ok = lit and pinned
    return ("keyboard", "pass" if ok else "fail",
            f"Tab reaches passage {mark}, which lights its card, and Enter pins the card" if ok else
            f"passage {mark}: card lit {lit}, pinned after Enter {pinned}")


def _deep_links(page: Session, url: str, last: dict | None) -> tuple[str, str, str]:
    if last is None:
        return "deep_links", "not_run", "no passage has a region"
    mark, number = last["number"], last["page"]
    shown = _visible_pair(mark)
    passage = page.goto(f"{url}#m{mark}") and page.wait(shown)
    page.call("Page.navigate", url="about:blank")
    at_page = page.goto(f"{url}#p{number}") and page.wait(
        f"(() => {{ const b = document.querySelector('.page[data-page=\"{number}\"]'); if (!b) return false;"
        # The page is brought to the top, or into view when the document ends before it can be.
        f" const top = b.getBoundingClientRect().top, end = document.documentElement.scrollHeight - innerHeight;"
        f" return Math.abs(top) < 2 || (top > -2 && top < innerHeight && Math.abs(scrollY - end) < 2); }})()")
    ok = passage and at_page
    return ("deep_links", "pass" if ok else "fail",
            f"#m{mark} pins its card and shows its region; #p{number} shows page {number}" if ok else
            f"#m{mark} {'worked' if passage else 'failed'}; #p{number} {'worked' if at_page else 'failed'}")


def _visible_pair(mark: int) -> str:
    return f"""(() => {{
      const card = document.querySelector('#card-m{mark}.pinned');
      if (!card || location.hash !== '#m{mark}') return false;
      const r = document.getElementById('m{mark}').getBoundingClientRect();
      const c = card.getBoundingClientRect();
      return c.width > 0 && c.height > 0 && c.top >= 0 && c.bottom <= innerHeight + 1 &&
        r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < (c.left < r.right ? c.top : innerHeight);
    }})()"""


def _narrow(page: Session, url: str, marks: list[dict]) -> tuple[str, str, str]:
    page.call("Emulation.setDeviceMetricsOverride", width=400, height=800, deviceScaleFactor=1, mobile=False)
    try:
        if not page.goto(url) or not page.wait("document.documentElement.classList.contains('js')"):
            return "narrow", "fail", "the page did not load"
        wrong = page.evaluate(f"""(() => {{
          const marks = {json.dumps(marks)};
          return marks.filter((m) => {{
            const card = document.getElementById('card-m' + m.number);
            const list = card && card.parentElement;
            if (!m.page) return !card || card.getClientRects().length === 0;
            const box = list && list.previousElementSibling && list.previousElementSibling.previousElementSibling;
            return !(list && list.classList.contains('page-cards') && box && box.dataset.page === String(m.page));
          }}).map((m) => m.number);
        }})()""")
        first = next((m["number"] for m in marks if m["page"]), None)
        if first:
            page.evaluate(f"document.getElementById('m{first}').click()")
            if not page.wait(_visible_pair(first)):
                return "narrow", "fail", f"passage {first} and its card are not both visible"
    finally:
        page.call("Emulation.clearDeviceMetricsOverride")
    return ("narrow", "fail" if wrong else "pass",
            "cards not under the page of their passage at 400 pixels: " + ", ".join(map(str, wrong)) if wrong else
            "at 400 pixels each card sits under the page of its passage")


def _accessibility(page: Session, url: str) -> tuple[str, str, str]:
    if not page.goto(url) or not page.wait("document.documentElement.classList.contains('js')"):
        return "accessibility_basics", "fail", "the page did not load"
    found = page.evaluate("""(() => ({
      lang: document.documentElement.lang,
      regions: [...document.querySelectorAll('a.region')].filter((a) => !a.getAttribute('aria-label')).length,
      toggles: [...document.querySelectorAll('.card-toggle')].filter((b) => !b.hasAttribute('aria-expanded')
                 || !document.getElementById(b.getAttribute('aria-controls'))).length,
      canvases: [...document.querySelectorAll('canvas')].filter((c) => c.getAttribute('aria-hidden') !== 'true').length,
      marks: JSON.parse(document.getElementById('companion-data').textContent).marks.length,
      placed: JSON.parse(document.getElementById('companion-data').textContent).marks
                .filter((m) => m.regions.length).length,
      links: document.querySelectorAll('a.region').length,
      buttons: document.querySelectorAll('.card-toggle').length,
    }))()""")
    problems = [text for text, bad in (("no lang on the page", not found["lang"]),
                                       (f"{found['regions']} regions without aria-label", found["regions"]),
                                       (f"{found['toggles']} Details buttons without aria-expanded or a target",
                                        found["toggles"]),
                                       (f"{found['canvases']} drawings not hidden from screen readers",
                                        found["canvases"]),
                                       (f"{found['placed']} placed passages but no region",
                                        found["placed"] and not found["links"]),
                                       (f"{found['marks']} marked passages but no Details button",
                                        found["marks"] and not found["buttons"])) if bad]
    return ("accessibility_basics", "fail" if problems else "pass", "; ".join(problems) or
            "regions are labelled, Details buttons say what they open, drawings are hidden from screen readers")


def _visual_without_scripts(page: Session, base: str, site: Path) -> tuple[str, str, str]:
    pages = sorted(p.relative_to(site).as_posix() for p in (site / "visual").rglob("*.html"))
    scripted = []
    for relative in pages:
        if not page.goto(base + relative):
            scripted.append(f"{relative} did not load")
        elif page.evaluate("document.scripts.length"):
            scripted.append(relative)
    return ("visual_without_javascript", "fail" if scripted else "pass",
            "pages with a script: " + ", ".join(scripted) if scripted else f"{len(pages)} pages, none with a script")


def _requests(page: Session, base: str, site: Path) -> tuple[str, str, str]:
    for relative in ("index.html", "about.html", "lean/index.html"):
        page.goto(base + relative)
    decl = next(iter(sorted((site / "lean" / "decl").glob("*.html"))), None)
    if decl is not None:
        page.goto(base + decl.relative_to(site).as_posix())
    # The browser asks for /favicon.ico on its own; no page links it.
    failed = sorted({event["params"]["response"]["url"] for event in page.events
                     if event.get("method") == "Network.responseReceived"
                     and event["params"]["response"]["status"] >= 400
                     and not event["params"]["response"]["url"].endswith("/favicon.ico")}
                    | {f"{event['params'].get('errorText')}: request {event['params'].get('requestId')}"
                       for event in page.events if event.get("method") == "Network.loadingFailed"
                       and not event["params"].get("canceled")})
    return ("requests", "fail" if failed else "pass",
            "failed requests: " + "; ".join(failed) if failed else f"every request was answered under {SUBPATH}")
