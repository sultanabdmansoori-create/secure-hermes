"""Record the demo walkthrough of the final build.

    python demo/record.py <work> <repo> [scene-id ...]

Playwright drives the running system in headless Chrome: Open WebUI on :8090 (and through it the
portal, Hermes Agent, the gateway, the on-device model and the real Core42 and Foundry endpoints),
Grafana, and the static scene pages of build_pages.py. It logs when each scene starts and when it
waits for a model, so assemble.py can align the narration and shorten only the waiting.
Output: <work>/video/*.webm and <work>/timeline.json. Scene ids on the command line record only
those scenes (for rehearsal).

It signs in with the Open WebUI admin of .env and a second, throw-away user it creates; no
password is printed or shown on screen (sign-in happens through the API, before the first scene).
One scene stops the on-device model and starts it again (scripts/device_model.sh).
"""

import asyncio
import json
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.async_api import async_playwright

WORK = Path(sys.argv[1])
REPO = Path(sys.argv[2]).resolve()
ONLY = set(sys.argv[3:])
PAGES = WORK / "pages"
FILES = REPO / "var" / "demo"
WEB = "http://127.0.0.1:8090"
GATEWAY = "http://127.0.0.1:8787"
W, H = 1920, 980  # assemble.py adds a 100-pixel caption strip below: 1920 x 1080
DUR = {line.split()[0]: float(line.split()[1]) for line in (WORK / "durations.txt").read_text().splitlines()}
SECOND_USER = "second.user@demo.local"
STOP = 'button[aria-label="Stop"]'

ASK_FILES = "Compare the bids and make a one-page decision brief as brief.docx and a workbook bids.xlsx with a total."
ASK_ARABIC = "ما الشركة التي فازت بالعقد، ومن وافق على الترسية، وما قيمة العقد؟"
ASK_SECRET = ("SECRET", "The evacuation drill for Saadiyat Island is on 12 June 2027. Summarise this in one sentence.")
ASK_RECORD = (
    "Case record: Fatima Al Nuaimi (Emirates ID 784-1990-1234567-6) moved from the Office of Digital Services "
    "to the Emirate Water Planning Council on 5 May 2027. Draft a two-line transfer notice."
)

CURSOR_JS = """
(() => { if (document.getElementById('fakecursor')) return;
  const c = document.createElement('div'); c.id = 'fakecursor';
  c.style.cssText = 'position:fixed;left:960px;top:490px;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;'
    + 'background:rgba(15,118,110,.35);border:2px solid #0f766e;z-index:99999;pointer-events:none;'
    + 'transition:left .55s ease, top .55s ease, transform .15s ease';
  document.body.appendChild(c); })();
"""


def env_file() -> dict:
    """The settings of .env (the Open WebUI admin account is read from it and never printed)."""
    values = {}
    for line in (REPO / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def api(base: str, path: str, body=None, token: str | None = None):
    """One JSON call; returns (status, parsed body or None)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method="POST" if body is not None else "GET")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, TimeoutError):
        return 0, None


def sign_in_both() -> tuple[str, str]:
    """Tokens of the admin and of a second user (created, or given a new random password)."""
    env = env_file()
    status, admin = api(
        WEB, "/api/v1/auths/signin", {"email": env["SH_WEBUI_ADMIN_EMAIL"], "password": env["SH_WEBUI_ADMIN_PASSWORD"]}
    )
    if status != 200:
        raise SystemExit(f"Open WebUI admin sign-in failed (HTTP {status})")
    password = secrets.token_urlsafe(18)
    form = {"name": "Second User", "email": SECOND_USER, "password": password, "role": "user"}
    status, _ = api(WEB, "/api/v1/auths/add", form, admin["token"])
    if status != 200:  # the user exists from an earlier run: give it this run's password
        _, listing = api(WEB, "/api/v1/users/", token=admin["token"])
        users = listing.get("users", []) if isinstance(listing, dict) else listing
        user = next(u for u in users if u["email"] == SECOND_USER)
        form["profile_image_url"] = user.get("profile_image_url") or "/user.png"
        status, _ = api(WEB, f"/api/v1/users/{user['id']}/update", form, admin["token"])
    status, second = api(WEB, "/api/v1/auths/signin", {"email": SECOND_USER, "password": password})
    if status != 200:
        raise SystemExit(f"second user sign-in failed (HTTP {status})")
    return admin["token"], second["token"]


def readyz() -> str:
    """The gateway's readiness answer, pretty-printed (it holds no secret)."""
    status, body = api(GATEWAY, "/readyz")
    if body is None:
        try:
            with urllib.request.urlopen(GATEWAY + "/readyz", timeout=10) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            status, body = e.code, json.loads(e.read() or b"null")
    return f"HTTP {status}\n" + json.dumps(body, indent=1)


class Recorder:
    """The page being recorded, a visible pointer, and the timeline of scenes and waits."""

    def __init__(self, page, admin_token: str, second_token: str):
        self.page, self.t0, self.marks = page, time.monotonic(), []
        self.admin_token, self.second_token = admin_token, second_token
        self.first_chat = ""
        self.files_turn = (0.0, 0.0)  # wall-clock start and end of the files turn, to find its trace

    def now(self):
        return time.monotonic() - self.t0

    def scene(self, sid):
        self.marks.append({"scene": sid, "start": round(self.now(), 2)})
        print(f"[{self.now():6.1f}s] {sid}", flush=True)
        return self.now()

    def wait_begin(self):
        self._w = self.now()

    def wait_end(self):
        self.marks.append({"wait": [round(self._w, 2), round(self.now(), 2)]})

    async def hold(self, start, sid, extra=0.6):
        left = DUR[sid] + extra - (self.now() - start)
        if left > 0:
            await self.page.wait_for_timeout(left * 1000)

    async def pause(self, seconds):
        await self.page.wait_for_timeout(seconds * 1000)

    # --- pointer ---------------------------------------------------------------------------------
    async def move_to(self, x, y):
        await self.page.evaluate(CURSOR_JS)
        await self.page.evaluate(
            f"(() => {{ const c = document.getElementById('fakecursor'); c.style.left='{x}px'; c.style.top='{y}px'; }})()"
        )
        await self.pause(0.7)

    async def point(self, locator):
        await locator.scroll_into_view_if_needed()
        box = await locator.bounding_box()
        if box:
            await self.move_to(box["x"] + min(box["width"] / 2, 260), box["y"] + box["height"] / 2)
        return locator

    async def click(self, locator, **kwargs):
        await self.point(locator)
        await self.page.evaluate(
            "(() => { const c = document.getElementById('fakecursor'); c.style.transform='scale(.7)'; setTimeout(() => c.style.transform='', 160); })()"
        )
        await locator.click(**kwargs)
        await self.pause(0.4)

    async def park(self):
        await self.move_to(W - 90, H - 60)

    # --- Open WebUI ------------------------------------------------------------------------------
    async def become(self, token):
        """Continue as the user this token belongs to (what signing out and in again does)."""
        await self.page.evaluate(
            "t => { localStorage.setItem('token', t); localStorage.setItem('sidebar', 'false'); }", token
        )

    async def new_chat(self):
        await self.page.goto(WEB + "/")
        await self.page.wait_for_selector("#chat-input")
        await self.pause(1.5)

    async def attach(self, *names):
        await self.point(self.page.locator("#input-menu-button"))
        await self.page.locator('input[type="file"]').first.set_input_files([str(FILES / n) for n in names])
        await self.pause(3.5)

    async def type(self, *lines):
        await self.click(self.page.locator("#chat-input"))
        for i, line in enumerate(lines):
            if i:
                await self.page.keyboard.press("Shift+Enter")
            if line.isascii():
                await self.page.keyboard.type(line, delay=14)
            else:  # Arabic: inserted a few words at a time, as an input method would
                words = line.split(" ")
                for k in range(0, len(words), 3):
                    await self.page.keyboard.insert_text(" ".join(words[k : k + 3]) + " ")
                    await self.pause(0.35)
        await self.pause(0.8)

    async def send_and_wait(self, timeout=420):
        """Send the message; the time until the answer is complete is logged as waiting."""
        await self.page.keyboard.press("Enter")
        self.wait_begin()
        try:
            await self.page.wait_for_selector(STOP, timeout=20_000)
        except Exception:  # noqa: BLE001 - a refusal can finish before the stop button shows
            pass
        t = time.monotonic()
        while await self.page.locator(STOP).count() and time.monotonic() - t < timeout:
            await self.pause(1.0)
        self.wait_end()
        await self.pause(2.0)

    async def sovereign_on(self):
        await self.click(self.page.locator("#input-menu-button"))
        await self.pause(0.6)
        await self.click(self.page.get_by_role("switch").last, force=True)
        await self.pause(1.2)
        await self.page.keyboard.press("Escape")
        await self.pause(0.5)

    def receipt(self):
        return self.page.frame_locator("iframe").last

    async def scroll_chat(self, pixels, seconds):
        steps = max(1, int(seconds / 0.25))
        for _ in range(steps):
            await self.page.evaluate(f"document.getElementById('messages-container').scrollBy(0, {pixels / steps})")
            await self.pause(0.25)


# --- scenes ---------------------------------------------------------------------------------------
async def static(r, sid, name, extra=1.0):
    s = r.scene(sid)
    await r.page.goto((PAGES / f"{name}.html").as_uri())
    await r.hold(s, sid, extra)


async def files(r):
    s = r.scene("s03_files")
    await r.new_chat()
    await r.attach("award-memo.docx", "bids.csv")
    await r.type(ASK_FILES)
    sent = time.time()
    await r.send_and_wait()
    r.files_turn = (sent, time.time())
    r.first_chat = r.page.url
    await r.point(r.page.locator('button[aria-label="Toggle status history"]').last)
    await r.pause(4)
    await r.point(r.page.get_by_role("button", name="brief.docx").last)
    await r.pause(3)
    await r.point(r.page.locator('button[aria-label="Approve answer"]').last)
    await r.hold(s, "s03_files")


def made_files_page():
    """A page showing the two files the agent just wrote, as a user opens them (rendered locally)."""
    users = REPO / "var" / "workspace" / "users"
    brief = max(users.glob("*/brief.docx"), key=lambda p: p.stat().st_mtime)
    book = max(users.glob("*/bids.xlsx"), key=lambda p: p.stat().st_mtime)
    subprocess.run(
        ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(PAGES), str(brief)],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        [
            "pdftoppm",
            "-png",
            "-r",
            "80",
            "-f",
            "1",
            "-l",
            "1",
            "-singlefile",
            str(PAGES / "brief.pdf"),
            str(PAGES / "brief"),
        ],
        check=True,
    )
    dump = (
        "import json, sys, openpyxl\n"
        "f = openpyxl.load_workbook(sys.argv[1]); v = openpyxl.load_workbook(sys.argv[1], data_only=True)\n"
        "ws, wv = f.worksheets[0], v.worksheets[0]\n"
        "print(json.dumps([[[str(c.value) if c.value is not None else '', str(wv[c.coordinate].value) if wv[c.coordinate].value is not None else ''] for c in row] for row in ws.iter_rows(max_row=14, max_col=6)]))\n"
    )
    rows = json.loads(
        subprocess.run(
            [str(REPO / ".venv/bin/python"), "-c", dump, str(book)], capture_output=True, text=True, check=True
        ).stdout
    )

    def cell(formula, value):
        if formula.startswith("="):
            return f"<td><code style='color:#0f766e'>{formula}</code><br><b>{value}</b></td>"
        return f"<td>{formula}</td>"

    table = "".join("<tr>" + "".join(cell(f, v) for f, v in row) + "</tr>" for row in rows if any(f for f, _ in row))
    (PAGES / "made.html").write_text(
        '<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="demo.css"></head><body>'
        '<div class="wrap" style="padding:22px 40px; max-width:none; display:flex; gap:30px">'
        '<div style="flex:0 0 600px"><h2>brief.docx, as downloaded</h2>'
        '<img src="brief.png" style="width:600px; border:1px solid #e2e8f0; box-shadow:0 6px 20px rgba(15,23,42,.15)"></div>'
        f'<div style="flex:1"><h2>bids.xlsx: formulas (green) and their computed values</h2><table style="font-size:15px">{table}</table>'
        '<p class="caption">Both files were written by Hermes Agent from the cloud model\'s tool calls, which held tokens only; '
        "the gateway restored the real values in the tool arguments on this machine (ADR-20, ADR-35). Rendered here with LibreOffice and openpyxl.</p></div>"
        "</div></body></html>",
        encoding="utf-8",
    )


async def receipt(r):
    s = r.scene("s04_receipt")
    frame = r.receipt()
    await r.point(r.page.locator("iframe").last)
    await r.pause(5)
    await r.click(r.page.locator('button[aria-label="Toggle 1 source"]').last)
    await r.pause(1.0)
    await r.click(r.page.get_by_text("masked payload").last)
    await r.pause(2.0)
    # Past the agent's system prompt, to the user's message: the memo and the bids as tokens.
    where = await r.page.evaluate(
        """() => {
          for (const mark of ['[user]']) {
            const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            for (let n = walk.nextNode(); n; n = walk.nextNode()) {
              const i = n.textContent.indexOf(mark);
              if (i < 0) continue;
              const range = document.createRange();
              range.setStart(n, i);
              range.setEnd(n, i + mark.length);
              let box = n.parentElement;
              while (box && !(box.scrollHeight > box.clientHeight + 20
                              && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
              if (!box) continue;
              const top = range.getBoundingClientRect().top - box.getBoundingClientRect().top - 12;
              box.scrollBy({top, behavior: 'smooth'});
              return mark;
            }
          }
          return 'not found';
        }"""
    )
    print(f"           masked payload scrolled to {where}", flush=True)
    await r.pause(2.5)
    await r.page.mouse.move(W / 2, H / 2)
    for _ in range(6):  # read down the masked memo, slowly
        await r.page.mouse.wheel(0, 22)
        await r.pause(0.9)
    await r.page.screenshot(path=str(WORK / "mid_s04_receipt.png"))
    await r.page.keyboard.press("Escape")
    await r.pause(0.5)
    await frame.locator("summary").first.click()
    r.wait_begin()
    made_files_page()
    r.wait_end()
    await r.page.goto((PAGES / "made.html").as_uri())
    await r.hold(s, "s04_receipt", extra=1.0)


async def arabic(r):
    s = r.scene("s05_arabic")
    await r.new_chat()
    await r.attach("memo-ar.docx")
    await r.type(ASK_ARABIC)
    await r.send_and_wait()
    await r.point(r.page.locator('button[aria-label="Toggle status history"]').last)
    await r.hold(s, "s05_arabic", extra=2.0)


async def secret(r):
    s = r.scene("s06_secret")
    await r.new_chat()
    await r.type(*ASK_SECRET)
    await r.send_and_wait()
    await r.point(r.page.locator('button[aria-label="Toggle status history"]').last)
    await r.pause(5)
    await r.point(r.page.locator("iframe").last)
    await r.hold(s, "s06_secret")


async def sovereign(r):
    s = r.scene("s07_sovereign")
    await r.new_chat()
    await r.sovereign_on()
    await r.type(ASK_RECORD)
    await r.send_and_wait()
    await r.point(r.page.locator('button[aria-label="Toggle status history"]').last)
    await r.pause(4)
    await r.point(r.page.locator("iframe").last)
    await r.hold(s, "s07_sovereign")


async def review(r):
    s = r.scene("s08_review")
    await r.page.goto(r.first_chat or WEB + "/")
    await r.pause(4)
    await r.click(r.page.locator('button[aria-label="Approve answer"]').last)
    await r.pause(4)
    await r.point(r.page.locator('button[aria-label="Toggle status history"]').last)
    await r.pause(3)
    await r.click(r.page.locator("#sidebar-open-button"))  # the first user's chats
    await r.pause(4)
    await r.become(r.second_token)
    await r.page.goto(WEB + "/")
    await r.page.wait_for_selector("#chat-input")
    await r.pause(1.5)
    await r.click(r.page.locator("#sidebar-open-button"))  # the second user: no chats
    await r.point(r.page.get_by_text("Second User").last)
    await r.pause(4)
    if r.first_chat:
        await r.page.goto(r.first_chat)  # the first user's chat, by its address
        await r.pause(5)
    await r.hold(s, "s08_review")
    await r.become(r.admin_token)


async def hostile_file(r):
    s = r.scene("s09_hostile_file")
    await r.new_chat()
    await r.attach("tool.exe")
    await r.type("Summarise the attached file in two lines.")
    await r.send_and_wait(timeout=90)
    await r.hold(s, "s09_hostile_file", extra=3.0)


def device(action: str) -> str:
    out = subprocess.run([str(REPO / "scripts/device_model.sh"), action], capture_output=True, text=True, cwd=REPO)
    return (out.stdout + out.stderr).strip().replace(str(REPO), "<repo>")


async def device_down(r):
    s = r.scene("s10_device_down")
    await r.new_chat()
    r.wait_begin()
    log = ["$ scripts/device_model.sh stop", device("stop")]
    r.wait_end()
    await r.sovereign_on()
    await r.type("Draft a one-line note that Fatima Al Nuaimi's transfer takes effect on 5 May 2027.")
    await r.send_and_wait(timeout=120)
    await r.pause(3)
    log += ["$ curl -s 127.0.0.1:8787/readyz", readyz()]

    def page() -> None:
        lines = "".join(
            f"<div class='{'prompt' if text.startswith('$ ') else 'line'}'>{line}</div>"
            for text in log
            for line in text.replace("&", "&amp;").replace("<", "&lt;").split("\n")[-14:]
        )
        lines = lines.replace('"device_model": false', '<span class="fail">"device_model": false</span>').replace(
            '"device_model": true', '<span class="pass">"device_model": true</span>'
        )
        (PAGES / "readyz.html").write_text(
            '<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="demo.css"></head><body>'
            '<div class="wrap" style="padding:26px 60px"><h2>The readiness probe while the on-device model is down, and after it is started again</h2>'
            f'<div class="term" style="font-size:14px"><div class="bar"><i></i><i></i><i></i></div>{lines}</div>'
            '<p class="caption">Output of these commands during this recording.</p></div></body></html>',
            encoding="utf-8",
        )

    page()
    await r.page.goto((PAGES / "readyz.html").as_uri())
    await r.pause(3.5)
    r.wait_begin()
    log += ["$ scripts/device_model.sh start", device("start")]
    for _ in range(60):
        if '"device_model": true' in readyz():
            break
        await r.pause(2)
    r.wait_end()
    log += ["$ curl -s 127.0.0.1:8787/readyz", readyz()]
    page()
    await r.page.reload()
    await r.pause(5)
    await r.hold(s, "s10_device_down", extra=1.0)


async def operations(r):
    s = r.scene("s13_operations")
    grafana = "http://127.0.0.1:" + (env_file().get("SH_GRAFANA_PORT") or grafana_port())
    password = (REPO / "var" / "grafana_admin_password").read_text().strip()
    await r.page.context.request.post(grafana + "/login", data={"user": "admin", "password": password})
    found = await (await r.page.context.request.get(grafana + "/api/search?type=dash-db&query=Secure%20Hermes")).json()
    await r.page.goto(grafana + found[0]["url"] + "?kiosk&from=now-1h&to=now")
    await r.pause(DUR["s13_operations"] * 0.3)
    await r.page.mouse.wheel(0, 700)
    await r.pause(DUR["s13_operations"] * 0.22)
    sources = await (await r.page.context.request.get(grafana + "/api/datasources")).json()
    tempo = next(d for d in sources if d["type"] == "tempo")
    search = await (
        await r.page.context.request.get(f"{grafana}/api/datasources/proxy/uid/{tempo['uid']}/api/search?limit=20")
    ).json()
    # The trace of the files turn of this recording (the longest one that started during that scene).
    a, b = r.files_turn
    during = [t for t in search.get("traces", []) if a - 5 <= int(t.get("startTimeUnixNano", 0)) / 1e9 <= b]
    traces = sorted(during or search.get("traces", []), key=lambda t: -int(t.get("durationMs", 0)))
    if traces:
        panes = {
            "a": {
                "datasource": tempo["uid"],
                "queries": [{"refId": "A", "queryType": "traceql", "query": traces[0]["traceID"]}],
                "range": {"from": "now-3h", "to": "now"},
            }
        }
        await r.page.goto(
            f"{grafana}/explore?schemaVersion=1&orgId=1&kiosk&panes=" + urllib.request.quote(json.dumps(panes))
        )
        await r.pause(2.5)
        notice = r.page.locator('button[aria-label="Close alert"]')
        if await notice.count():
            await notice.first.click()
    await r.hold(s, "s13_operations", extra=1.5)


def grafana_port() -> str:
    out = subprocess.run(
        ["docker", "port", "secure-hermes-observability-grafana-1", "3000/tcp"], capture_output=True, text=True
    ).stdout
    return out.strip().rsplit(":", 1)[-1] or "3000"


async def tests(r):
    s = r.scene("s15_tests")
    await r.page.goto((PAGES / "term_check.html").as_uri())
    await r.pause(DUR["s15_tests"] * 0.62)
    await r.page.goto((PAGES / "term_ci.html").as_uri())
    await r.hold(s, "s15_tests", extra=1.0)


SCENES = [
    ("s00_title", lambda r: static(r, "s00_title", "title")),
    ("s01_architecture", lambda r: static(r, "s01_architecture", "arch")),
    ("s02_deployment", lambda r: static(r, "s02_deployment", "deploy")),
    ("s03_files", files),
    ("s04_receipt", receipt),
    ("s05_arabic", arabic),
    ("s06_secret", secret),
    ("s07_sovereign", sovereign),
    ("s08_review", review),
    ("s09_hostile_file", hostile_file),
    ("s10_device_down", device_down),
    ("s11_bad_input", lambda r: static(r, "s11_bad_input", "term_failures")),
    ("s12_adversarial", lambda r: static(r, "s12_adversarial", "adversarial")),
    ("s13_operations", operations),
    ("s14_recovery", lambda r: static(r, "s14_recovery", "term_recovery")),
    ("s15_tests", tests),
    ("s16_results", lambda r: static(r, "s16_results", "results")),
    ("s17_changes", lambda r: static(r, "s17_changes", "changes")),
    ("s18_close", lambda r: static(r, "s18_close", "close")),
]


async def main():
    (WORK / "video").mkdir(exist_ok=True)
    admin_token, second_token = sign_in_both()
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        ctx = await browser.new_context(
            viewport={"width": W, "height": H},
            record_video_dir=str(WORK / "video"),
            record_video_size={"width": W, "height": H},
        )
        page = await ctx.new_page()
        page.set_default_timeout(120_000)
        r = Recorder(page, admin_token, second_token)
        # Signed in before the first scene: the token goes into the browser's storage, as the sign-in page does.
        await page.goto(WEB + "/auth")
        await page.evaluate(
            "t => { localStorage.setItem('token', t); localStorage.setItem('version', '0.13.5'); localStorage.setItem('sidebar', 'false'); }",
            admin_token,
        )
        version = (await (await ctx.request.get(WEB + "/api/version")).json()).get("version")
        await page.evaluate("v => localStorage.setItem('version', v)", version)
        for sid, run in SCENES:
            if ONLY and sid not in ONLY:
                continue
            try:
                await run(r)
            except Exception as e:  # noqa: BLE001 - keep the recording; the scene is checked afterwards
                print(f"  !! {sid}: {type(e).__name__}: {str(e)[:300]}", flush=True)
                await page.screenshot(path=str(WORK / f"error_{sid}.png"))
            await page.screenshot(path=str(WORK / f"last_{sid}.png"))  # the scene's last frame, for checking
        r.scene("end")
        video = await page.video.path()
        await ctx.close()
        await browser.close()
    (WORK / "timeline.json").write_text(json.dumps({"video": str(video), "marks": r.marks}, indent=1))
    print("video:", video)


if __name__ == "__main__":
    asyncio.run(main())
