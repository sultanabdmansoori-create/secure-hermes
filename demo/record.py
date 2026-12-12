"""Record the live scenes of the demo film on the running system.

    python demo/record.py <work> <repo> [scene-id ...]

Playwright drives the running system in headless Chrome: Open WebUI on :8090 (and through it the
portal, Hermes Agent, the gateway, the on-device model and the real Core42 and Foundry endpoints)
and Grafana. Nothing is mocked. Each scene is paced by its narration (<work>/narration.json, from
narrate.py): an action happens when the sentence about it is spoken.

For each scene it writes <work>/live/<scene>/: the browser's frames as JPEG files (Chrome's
screencast, 1920 x 1080), and timeline.json with the time of every frame, the stretches spent
waiting for a model (the film fast-forwards only those and says so on screen), the points where
the film and the recording must coincide, and the parts of the page the film zooms to. It also
keeps what the film shows outside the browser: the two files the agent wrote, the readiness probe
before and after the on-device model is restarted, and the status line of every answer.
Scene ids on the command line record only those scenes.

It signs in with the Open WebUI admin of .env and a second, throw-away user it creates; no
password is printed or shown on screen (sign-in happens through the API, before the first scene).
One scene stops the on-device model and starts it again (scripts/device_model.sh).
"""

import asyncio
import base64
import json
import re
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
LIVE = WORK / "live"
FILES = REPO / "var" / "demo"
WEB = "http://127.0.0.1:8090"
GATEWAY = "http://127.0.0.1:8787"
W, H, SCALE = 1280, 720, 1.5  # the page in CSS pixels; frames are 1920 x 1080
WINDOW_FRAME = 87  # what headless Chrome takes from the window's height
LEAD, TAIL = 0.7, 0.6  # seconds of film before and after a scene's narration
MAX_WAIT_SPEED, MAX_SHOW_SPEED = 20.0, 2.5  # the most the film may shorten waiting, and typing
NARRATION = json.loads((WORK / "narration.json").read_text(encoding="utf-8"))
SECOND_USER = "second.user@demo.local"
STOP = 'button[aria-label="Stop"]'
STATUS = 'button[aria-label="Toggle status history"]'

ASK_FILES = "Compare the bids and make a one-page decision brief as brief.docx and a workbook bids.xlsx with a total."
ASK_ARABIC = "ما الشركة التي فازت بالعقد، ومن وافق على الترسية، وما قيمة العقد؟"
ASK_SECRET = ("SECRET", "The evacuation drill for Saadiyat Island is on 12 June 2027. Summarise this in one sentence.")
ASK_RECORD = (
    "Case record: Fatima Al Nuaimi (Emirates ID 784-1990-1234567-6) moved from the Office of Digital Services "
    "to the Emirate Water Planning Council on 5 May 2027. Draft a two-line transfer notice."
)
ASK_DOWN = "Draft a one-line note that Fatima Al Nuaimi's transfer takes effect on 5 May 2027."

CURSOR_JS = """
(() => { if (document.getElementById('fakecursor')) return;
  const c = document.createElement('div'); c.id = 'fakecursor';
  c.style.cssText = 'position:fixed;left:640px;top:360px;width:20px;height:20px;margin:-10px 0 0 -10px;border-radius:50%;'
    + 'background:rgba(13,148,136,.28);border:2px solid #0d9488;box-shadow:0 0 0 6px rgba(13,148,136,.12);'
    + 'z-index:99999;pointer-events:none;transition:left .5s cubic-bezier(.3,.7,.2,1), top .5s cubic-bezier(.3,.7,.2,1), transform .15s ease';
  document.body.appendChild(c); })();
"""


def cue(sid: str, phrase: str) -> float:
    """Seconds into the scene's narration at which this phrase starts."""

    def key(word: str) -> str:
        return re.sub(r"[^a-z0-9]", "", word.lower())

    words = NARRATION[sid]["words"]
    have, want = [key(w[0]) for w in words], [key(w) for w in phrase.split()]
    for i in range(len(have) - len(want) + 1):
        if have[i : i + len(want)] == want:
            return float(words[i][1])
    raise SystemExit(f"{sid}: the narration has no phrase {phrase!r}")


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
    """The page being recorded, a visible pointer, and the timeline of the scene being recorded."""

    def __init__(self, page, cdp, admin_token: str, second_token: str):
        self.page, self.cdp = page, cdp
        self.admin_token, self.second_token = admin_token, second_token
        self.sid, self.dir = "", LIVE
        self.t0 = self.epoch0 = 0.0
        self.marks: list[dict] = []
        self.frames: list[list] = []
        self.last_frame = b""
        self.anchor = (0.0, 0.0)  # a moment of the recording and the moment of the film it is shown at
        self.waited = 0.0  # seconds spent waiting since that moment
        state = LIVE / "state.json"
        self.state = json.loads(state.read_text()) if state.exists() else {}
        self._acks: set = set()
        cdp.on("Page.screencastFrame", self._frame)

    # --- frames ----------------------------------------------------------------------------------
    def _frame(self, event):
        data = base64.b64decode(event["data"])
        self.last_frame = data
        at = event["metadata"]["timestamp"] - self.epoch0
        if self.sid and (not self.frames or at - self.frames[-1][0] >= 1 / 31):  # at most 30 frames a second
            self._keep(data, at)
        task = asyncio.ensure_future(self._ack(event["sessionId"]))
        self._acks.add(task)
        task.add_done_callback(self._acks.discard)

    async def _ack(self, session: int):
        try:
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": session})
        except Exception:  # noqa: BLE001 - the page was closed while a frame was on its way
            pass

    def _keep(self, data: bytes, at: float):
        name = f"{len(self.frames):06d}.jpg"
        (self.dir / name).write_bytes(data)
        self.frames.append([round(max(at, 0.0), 3), name])

    # --- the scene's clock -----------------------------------------------------------------------
    def now(self) -> float:
        return time.monotonic() - self.t0

    def scene(self, sid: str):
        """Start a scene: what is on the page now is its first frame."""
        self.dir = LIVE / sid
        self.dir.mkdir(parents=True, exist_ok=True)
        for old in self.dir.glob("*.jpg"):
            old.unlink()
        self.marks, self.frames = [], []
        self.t0, self.epoch0 = time.monotonic(), time.time()
        self.anchor, self.waited = (0.0, 0.0), 0.0
        self.sid = sid
        if self.last_frame:
            self._keep(self.last_frame, 0.0)
        print(f"[{sid}]", flush=True)

    def film(self) -> float:
        """Where the film is now, when everything since the last fixed point is shown at its real speed."""
        return self.anchor[1] + self.now() - self.anchor[0]

    async def at(self, phrase: str, before: float = 0.3):
        """Wait until `before` seconds before the narration says this phrase."""
        left = LEAD + cue(self.sid, phrase) - before - self.film()
        if left > 0:
            await self.page.wait_for_timeout(left * 1000)

    def wait_begin(self):
        self._w = self.now()

    def wait_end(self):
        self.marks.append({"wait": [round(self._w, 3), round(self.now(), 3)]})
        self.waited += self.now() - self._w

    def sync(self, phrase: str | None = None, before: float = 1.0):
        """Fix this moment of the recording to a moment of the film: `before` seconds before the
        narration says the phrase, or later if the waiting cannot be shortened that much."""
        shown = self.now() - self.anchor[0] - self.waited
        soonest = self.anchor[1] + shown / MAX_SHOW_SPEED + self.waited / MAX_WAIT_SPEED
        if phrase is None:
            film = self.anchor[1] + shown + self.waited / MAX_WAIT_SPEED
        else:
            film = max(LEAD + cue(self.sid, phrase) - before, soonest)
        self.anchor, self.waited = (self.now(), film), 0.0
        self.marks.append({"sync": [round(self.now(), 3), round(film, 3)]})

    def cut(self, name: str):
        """From here the film shows something else than the browser (a view it draws itself)."""
        self.marks.append({"cut": name, "t": round(self.now(), 3), "film": round(self.film(), 3)})

    async def finish(self, hold: bool = True):
        """End the scene when its narration has ended."""
        left = LEAD + NARRATION[self.sid]["seconds"] + TAIL - self.film()
        if hold and left > 0:
            await self.page.wait_for_timeout(left * 1000)
        timeline = {
            "scene": self.sid,
            "size": [W, H, SCALE],
            "end": round(self.now(), 3),
            "marks": self.marks,
            "frames": self.frames,
        }
        (self.dir / "timeline.json").write_text(json.dumps(timeline))
        await self.page.screenshot(path=str(self.dir / "last.png"))
        print(f"   {self.now():6.1f} s recorded, {len(self.frames)} frames, film {self.film():5.1f} s", flush=True)
        self.sid = ""

    def keep(self, **values):
        """Remember something a later scene needs (also across runs of single scenes)."""
        self.state.update(values)
        (LIVE / "state.json").write_text(json.dumps(self.state))

    async def pause(self, seconds: float):
        await self.page.wait_for_timeout(seconds * 1000)

    # --- what the film zooms to ------------------------------------------------------------------
    async def focus(self, target, name: str, grow=(24, 18, 24, 18), point: bool = True):
        """The film moves in on this part of the page (a locator, or x, y, width, height)."""
        if isinstance(target, (tuple, list)):
            box = dict(zip(("x", "y", "width", "height"), target, strict=True))
        else:
            await target.scroll_into_view_if_needed()
            await self.pause(0.25)
            box = await target.bounding_box()
        if not box:
            return
        left, top, right, bottom = grow
        x, y = max(0.0, box["x"] - left), max(0.0, box["y"] - top)
        rect = [x, y, min(W, box["x"] + box["width"] + right) - x, min(H, box["y"] + box["height"] + bottom) - y]
        self.marks.append({"focus": name, "t": round(self.now(), 3), "rect": [round(v, 1) for v in rect]})
        if point:
            await self.move_to(box["x"] + min(box["width"] / 2, 240), box["y"] + min(box["height"] / 2, 60))

    def wide(self):
        self.marks.append({"focus": None, "t": round(self.now(), 3)})

    # --- pointer ---------------------------------------------------------------------------------
    async def move_to(self, x: float, y: float):
        await self.page.evaluate(CURSOR_JS)
        await self.page.evaluate(
            f"(() => {{ const c = document.getElementById('fakecursor'); c.style.left='{x}px'; c.style.top='{y}px'; }})()"
        )
        await self.pause(0.5)

    async def point(self, locator):
        await locator.scroll_into_view_if_needed()
        box = await locator.bounding_box()
        if box:
            await self.move_to(box["x"] + min(box["width"] / 2, 240), box["y"] + box["height"] / 2)
        return locator

    async def click(self, locator, **kwargs):
        await self.point(locator)
        await self.page.evaluate(
            "(() => { const c = document.getElementById('fakecursor'); c.style.transform='scale(.7)'; setTimeout(() => c.style.transform='', 160); })()"
        )
        await locator.click(**kwargs)
        await self.pause(0.3)

    # --- Open WebUI ------------------------------------------------------------------------------
    async def become(self, token: str):
        """Continue as the user this token belongs to (what signing out and in again does)."""
        await self.page.evaluate(
            "t => { localStorage.setItem('token', t); localStorage.setItem('sidebar', 'false'); }", token
        )

    async def new_chat(self):
        await self.page.goto(WEB + "/")
        await self.page.wait_for_selector("#chat-input")
        await self.pause(1.5)
        await self.move_to(W / 2, H / 2 + 40)

    async def attach(self, *names: str):
        await self.point(self.page.locator("#input-menu-button"))
        await self.page.locator('input[type="file"]').first.set_input_files([str(FILES / n) for n in names])
        await self.pause(2.2)

    async def type(self, *lines: str, delay: int = 12):
        await self.click(self.page.locator("#chat-input"))
        for i, line in enumerate(lines):
            if i:
                await self.page.keyboard.press("Shift+Enter")
            if line.isascii():
                await self.page.keyboard.type(line, delay=delay)
            else:  # Arabic: inserted a few words at a time, as an input method would
                words = line.split(" ")
                for k in range(0, len(words), 3):
                    await self.page.keyboard.insert_text(" ".join(words[k : k + 3]) + " ")
                    await self.pause(0.3)
        await self.pause(0.5)

    async def send_and_wait(self, timeout: float = 420):
        """Send the message; the time until the answer is complete is logged as waiting."""
        await self.page.keyboard.press("Enter")
        self.wait_begin()
        try:
            await self.page.wait_for_selector(STOP, timeout=20_000)
        except Exception:  # noqa: BLE001 - a refusal can finish before the stop button shows
            pass
        t = time.monotonic()
        while await self.page.locator(STOP).count() and time.monotonic() - t < timeout:
            await self.pause(0.5)
        await self.pause(1.2)  # the receipt card and the status line settle
        self.wait_end()

    async def status(self):
        """The status line under the last answer; its text is kept for the film."""
        line = self.page.locator(STATUS).last
        try:
            text = await line.evaluate("e => e.textContent.trim() || e.parentElement.textContent.trim()", timeout=5000)
            self.keep(**{"status_" + self.sid: " ".join(text.split())})
        except Exception:  # noqa: BLE001 - a turn without a status line is shown as it is
            pass
        return line

    async def sovereign_on(self):
        await self.click(self.page.locator("#input-menu-button"))
        await self.pause(0.4)
        await self.click(self.page.get_by_role("switch").last, force=True)
        await self.pause(0.9)
        await self.page.keyboard.press("Escape")
        await self.pause(0.3)

    def card(self):
        """The privacy receipt under the last answer."""
        return self.page.locator("iframe").last


# --- scenes ---------------------------------------------------------------------------------------
async def files(r):
    await r.new_chat()
    r.scene("s03_files")
    await r.at("I attach", 0.4)
    await r.attach("award-memo.docx", "bids.csv")
    await r.at("and ask the agent", 0.3)
    await r.type(ASK_FILES)
    await r.at("Both files", 0.8)
    sent = time.time()
    await r.send_and_wait()
    r.keep(files_turn=[sent, time.time()], first_chat=r.page.url)
    r.sync("The status line", 1.3)
    await r.focus(await r.status(), "status", grow=(40, 26, 60, 30))
    await r.at("The agent wrote", 0.6)
    await r.focus(r.page.get_by_role("button", name="brief.docx").last, "files", grow=(300, 30, 260, 34))
    await r.at("and the answer is a draft", 0.4)
    await r.focus(r.page.locator('button[aria-label="Approve answer"]').last, "approve", grow=(330, 150, 420, 40))
    await r.finish()


def made_files():
    """The two files the agent just wrote, as a user opens them: a picture of the brief's first page
    and the workbook's cells with their formulas and computed values."""
    users = REPO / "var" / "workspace" / "users"
    brief = max(users.glob("*/brief.docx"), key=lambda p: p.stat().st_mtime)
    book = max(users.glob("*/bids.xlsx"), key=lambda p: p.stat().st_mtime)
    out = LIVE / "made"
    out.mkdir(exist_ok=True)
    subprocess.run(
        ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(out), str(brief)],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["pdftoppm", "-png", "-r", "130", "-f", "1", "-l", "1", "-singlefile", str(out / "brief.pdf"), str(out / "brief")],
        check=True,
    )  # fmt: skip
    dump = (
        "import json, sys, openpyxl\n"
        "f = openpyxl.load_workbook(sys.argv[1]); v = openpyxl.load_workbook(sys.argv[1], data_only=True)\n"
        "ws, wv = f.worksheets[0], v.worksheets[0]\n"
        "print(json.dumps([[[str(c.value) if c.value is not None else '', str(wv[c.coordinate].value) if wv[c.coordinate].value is not None else ''] for c in row] for row in ws.iter_rows(max_row=14, max_col=6)]))\n"
    )
    cells = subprocess.run(
        [str(REPO / ".venv/bin/python"), "-c", dump, str(book)], capture_output=True, text=True, check=True
    ).stdout
    rows = [row for row in json.loads(cells) if any(formula for formula, _ in row)]
    (out / "made.json").write_text(json.dumps({"sheet": rows}, ensure_ascii=False), encoding="utf-8")


SCROLL_TO_USER_MESSAGE = """() => {
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const i = n.textContent.indexOf('[user]');
    if (i < 0) continue;
    const range = document.createRange();
    range.setStart(n, i);
    range.setEnd(n, i + 6);
    let box = n.parentElement;
    while (box && !(box.scrollHeight > box.clientHeight + 20
                    && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
    if (!box) continue;
    box.scrollBy({top: range.getBoundingClientRect().top - box.getBoundingClientRect().top - 12, behavior: 'smooth'});
    const r = box.getBoundingClientRect();
    return [r.x, r.y, r.width, r.height];
  }
  return null;
}"""


async def receipt(r):
    r.scene("s04_receipt")
    await r.focus(r.card(), "receipt", grow=(30, 70, 30, 20))
    await r.at("This panel shows", 3.4)
    r.wide()
    await r.click(r.page.locator('button[aria-label="Toggle 1 source"]').last)
    await r.pause(0.4)
    await r.click(r.page.get_by_text("masked payload").last)
    await r.pause(0.9)
    # Past the agent's system prompt, to the user's message: the memo and the bids as tokens.
    panel = await r.page.evaluate(SCROLL_TO_USER_MESSAGE)
    print(f"   masked payload panel: {panel}", flush=True)
    await r.pause(0.9)
    if panel:
        await r.focus(panel, "payload", grow=(14, 46, 14, 14), point=False)
        await r.page.mouse.move(panel[0] + panel[2] / 2, panel[1] + panel[3] / 2)
    await r.at("and amounts with", 0.2)
    for _ in range(5):  # read down the masked memo, slowly
        await r.page.mouse.wheel(0, 20)
        await r.pause(0.75)
    await r.at("Here are the files", 0.1)
    r.cut("made")
    await r.finish(hold=False)
    await r.page.keyboard.press("Escape")
    made_files()


async def arabic(r):
    await r.new_chat()
    r.scene("s05_arabic")
    await r.pause(0.2)
    await r.attach("memo-ar.docx")
    await r.at("The memo is written", 0.2)
    await r.type(ASK_ARABIC)
    await r.at("They are detected", 1.6)
    await r.send_and_wait()
    r.sync("and the answer comes", 2.6)
    await r.focus(await r.status(), "answer", grow=(60, 40, 420, 330))
    await r.finish()


async def secret(r):
    await r.new_chat()
    r.scene("s06_secret")
    await r.pause(0.3)
    await r.type(*ASK_SECRET, delay=9)
    await r.at("Secret content never", 0.4)
    await r.send_and_wait()
    r.sync("The receipt says so", 1.2)
    await r.focus(await r.status(), "status", grow=(40, 26, 200, 30))
    await r.at("The receipt says so", 0.2)
    await r.focus(r.card(), "receipt", grow=(30, 60, 30, 60))
    await r.at("That is a deviation", 0.2)
    r.wide()
    await r.finish()


async def sovereign(r):
    await r.new_chat()
    r.scene("s07_sovereign")
    await r.at("With the Sovereign", 0.9)
    await r.sovereign_on()
    await r.type(ASK_RECORD, delay=7)
    await r.send_and_wait()
    r.sync("No provider", 2.4)
    await r.focus(await r.status(), "status", grow=(40, 26, 200, 30))
    await r.at("The receipt shows", 0.6)
    await r.focus(r.card(), "receipt", grow=(30, 60, 30, 40))
    await r.finish()


async def review(r):
    first_chat = r.state.get("first_chat") or WEB + "/"
    await r.page.goto(first_chat)
    approve = r.page.locator('button[aria-label="Approve answer"]').last
    await approve.wait_for(timeout=60_000)
    await r.pause(2.5)
    r.scene("s08_review")
    await r.focus(approve, "approve", grow=(330, 170, 420, 40))
    await r.at("until a person approves", 0.2)
    await r.click(approve)
    await r.at("and the verdict", 0.3)
    await r.focus(r.page.locator(STATUS).last, "approved", grow=(40, 26, 260, 30))
    await r.at("Now I sign in", 2.6)
    r.wide()
    await r.click(r.page.locator("#sidebar-open-button"))  # the first user's chats
    await r.at("Now I sign in", 0.2)
    r.wait_begin()
    await r.become(r.second_token)
    await r.page.goto(WEB + "/")
    await r.page.wait_for_selector("#chat-input")
    await r.pause(1.0)
    r.wait_end()
    r.sync("This user sees", 1.2)
    await r.click(r.page.locator("#sidebar-open-button"))  # the second user: no chats
    await r.focus((0, 0, 330, H), "sidebar", grow=(0, 0, 0, 0), point=False)
    await r.point(r.page.get_by_text("Second User").last)
    await r.at("and opening the", 0.3)
    r.wide()
    r.wait_begin()
    await r.page.goto(first_chat)  # the first user's chat, by its address
    await r.pause(2.0)
    r.wait_end()
    r.sync("by its address", 0.4)
    await r.finish()
    await r.become(r.admin_token)


async def hostile_file(r):
    await r.new_chat()
    r.scene("s09_hostile_file")
    await r.pause(0.2)
    await r.attach("tool.exe")
    await r.type("What does this program do?", delay=8)
    await r.send_and_wait(timeout=90)
    r.sync("The user gets", 1.6)
    await r.status()
    await r.focus(r.page.get_by_text("executable programs are refused").last, "refused", grow=(110, 60, 520, 110))
    await r.finish()


def device(action: str) -> str:
    out = subprocess.run([str(REPO / "scripts/device_model.sh"), action], capture_output=True, text=True, cwd=REPO)
    return (out.stdout + out.stderr).strip().replace(str(REPO), "<repo>")


async def device_down(r):
    await r.new_chat()
    log = [["$ scripts/device_model.sh stop", device("stop")]]
    r.scene("s10_device_down")
    await r.pause(0.2)
    await r.sovereign_on()
    await r.type(ASK_DOWN, delay=7)
    await r.send_and_wait(timeout=120)
    r.sync("The answer is", 0.9)
    await r.focus(await r.status(), "status", grow=(40, 26, 200, 30))
    await r.at("no local model", 0.5)
    await r.focus(r.card(), "refusal", grow=(30, 60, 30, 100))
    await r.at("The readiness probe", 0.3)
    r.cut("probe")
    await r.finish(hold=False)
    log.append(["$ curl -s 127.0.0.1:8787/readyz", readyz()])
    log.append(["$ scripts/device_model.sh start", device("start")])
    for _ in range(90):
        if '"device_model": true' in readyz():
            break
        await r.pause(2)
    log.append(["$ curl -s 127.0.0.1:8787/readyz", readyz()])
    (LIVE / "probe.json").write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")


def grafana_port() -> str:
    out = subprocess.run(
        ["docker", "port", "secure-hermes-observability-grafana-1", "3000/tcp"], capture_output=True, text=True
    ).stdout
    return out.strip().rsplit(":", 1)[-1] or "3000"


async def operations(r):
    grafana = "http://127.0.0.1:" + (env_file().get("SH_GRAFANA_PORT") or grafana_port())
    password = (REPO / "var" / "grafana_admin_password").read_text().strip()
    request = r.page.context.request
    await request.post(grafana + "/login", data={"user": "admin", "password": password})
    found = await (await request.get(grafana + "/api/search?type=dash-db&query=Secure%20Hermes")).json()
    await r.page.goto(grafana + found[0]["url"] + "?kiosk&from=now-6h&to=now")
    await r.pause(5)
    r.scene("s13_operations")
    await r.at("lanes and guard hits", 0.8)
    for _ in range(6):
        await r.page.mouse.wheel(0, 60)
        await r.pause(0.3)
    await r.at("The availability panel", 1.4)
    panel = r.page.locator("section, [data-viz-panel-key]").filter(has_text=re.compile("vailab")).first
    try:
        await r.focus(panel, "availability", grow=(16, 16, 16, 16), point=False)
    except Exception as e:  # noqa: BLE001 - without the panel the film stays on the whole dashboard
        print(f"   availability panel not found: {type(e).__name__}", flush=True)
    await r.at("Each turn also", 2.2)
    r.wide()
    sources = await (await request.get(grafana + "/api/datasources")).json()
    tempo = next(d for d in sources if d["type"] == "tempo")
    search = await (await request.get(f"{grafana}/api/datasources/proxy/uid/{tempo['uid']}/api/search?limit=40")).json()
    # The trace of the files turn of this recording (the longest one that started during that scene).
    a, b = r.state.get("files_turn") or (0, 0)
    during = [t for t in search.get("traces", []) if a - 5 <= int(t.get("startTimeUnixNano", 0)) / 1e9 <= b]
    traces = sorted(during or search.get("traces", []), key=lambda t: -int(t.get("durationMs", 0)))
    if traces:
        panes = {
            "a": {
                "datasource": tempo["uid"],
                "queries": [{"refId": "A", "queryType": "traceql", "query": traces[0]["traceID"]}],
                "range": {"from": "now-6h", "to": "now"},
            }
        }
        r.wait_begin()
        await r.page.goto(
            f"{grafana}/explore?schemaVersion=1&orgId=1&kiosk&panes=" + urllib.request.quote(json.dumps(panes))
        )
        await r.pause(3.0)
        notice = r.page.locator('button[aria-label="Close alert"]')
        if await notice.count():
            await notice.first.click()
        r.wait_end()
        r.sync("Each turn also", 0.4)
    await r.finish()


SCENES = [
    ("s03_files", files),
    ("s04_receipt", receipt),
    ("s05_arabic", arabic),
    ("s06_secret", secret),
    ("s07_sovereign", sovereign),
    ("s08_review", review),
    ("s09_hostile_file", hostile_file),
    ("s10_device_down", device_down),
    ("s13_operations", operations),
]


async def main():
    LIVE.mkdir(parents=True, exist_ok=True)
    admin_token, second_token = sign_in_both()
    async with async_playwright() as p:
        # A real device scale (not an emulated one), so that the screencast frames are 1920 x 1080.
        browser = await p.chromium.launch(
            channel="chrome",
            headless=True,
            args=[f"--window-size={W},{H + WINDOW_FRAME}", f"--force-device-scale-factor={SCALE}", "--hide-scrollbars"],
        )
        ctx = await browser.new_context(no_viewport=True)
        page = await ctx.new_page()
        inner = await page.evaluate("[innerWidth, innerHeight, devicePixelRatio]")
        if inner != [W, H, SCALE]:
            raise SystemExit(f"the page is {inner}, not {[W, H, SCALE]}: adjust WINDOW_FRAME")
        page.set_default_timeout(120_000)
        # Signed in before the first scene: the token goes into the browser's storage, as the sign-in page does.
        await page.goto(WEB + "/auth")
        await page.evaluate(
            "t => { localStorage.setItem('token', t); localStorage.setItem('sidebar', 'false'); }", admin_token
        )
        version = (await (await ctx.request.get(WEB + "/api/version")).json()).get("version")
        await page.evaluate("v => localStorage.setItem('version', v)", version)
        cdp = await ctx.new_cdp_session(page)
        r = Recorder(page, cdp, admin_token, second_token)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "everyNthFrame": 1})
        for sid, run in SCENES:
            if ONLY and sid not in ONLY:
                continue
            try:
                await run(r)
            except Exception as e:  # noqa: BLE001 - keep the recording; the scene is checked afterwards
                print(f"  !! {sid}: {type(e).__name__}: {str(e)[:300]}", flush=True)
                await page.screenshot(path=str(LIVE / f"error_{sid}.png"))
                if r.sid:
                    await r.finish(hold=False)
        await cdp.send("Page.stopScreencast")
        await ctx.close()
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
