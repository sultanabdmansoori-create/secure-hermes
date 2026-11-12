"""Record the demo walkthrough: Playwright drives the running portal (real Hermes, gateway, Core42
and Foundry) and the static scene pages, and logs when each scene starts, so the narration can be
aligned afterwards. Output: video/*.webm and timeline.json."""

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

DEMO = Path(sys.argv[1])
REPO = Path(sys.argv[2])
PAGES = DEMO / "pages"
FILES = REPO / "var" / "demo"
WORKSPACE = REPO / "var" / "workspace"
PORTAL = "http://127.0.0.1:8080"
W, H = 1920, 1080
DUR = {line.split()[0]: float(line.split()[1]) for line in (DEMO / "durations.txt").read_text().splitlines()}

CURSOR_JS = """
(() => { if (document.getElementById('fakecursor')) return;
  const c = document.createElement('div'); c.id = 'fakecursor';
  c.style.cssText = 'position:fixed;left:960px;top:540px;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;'
    + 'background:rgba(15,118,110,.35);border:2px solid #0f766e;z-index:99999;pointer-events:none;'
    + 'transition:left .55s ease, top .55s ease, transform .15s ease';
  document.body.appendChild(c); })();
"""


class Recorder:
    def __init__(self, page):
        self.page, self.t0, self.marks = page, time.monotonic(), []

    def now(self):
        return time.monotonic() - self.t0

    def wait_begin(self):
        self._w = self.now()

    def wait_end(self):
        self.marks.append({"wait": [round(self._w, 2), round(self.now(), 2)]})

    def scene(self, sid):
        self.marks.append({"scene": sid, "start": round(self.now(), 2)})
        print(f"[{self.now():6.1f}s] {sid}", flush=True)
        return self.now()

    async def hold(self, start, sid, extra=0.6):
        left = DUR[sid] + extra - (self.now() - start)
        if left > 0:
            await self.page.wait_for_timeout(left * 1000)

    async def cursor(self):
        await self.page.evaluate(CURSOR_JS)

    async def point(self, selector, nth=0):
        await self.cursor()
        loc = self.page.locator(selector).nth(nth)
        await loc.scroll_into_view_if_needed()
        box = await loc.bounding_box()
        if box:
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            await self.page.evaluate(
                f"(() => {{ const c = document.getElementById('fakecursor'); c.style.left='{x}px'; c.style.top='{y}px'; }})()"
            )
            await self.page.wait_for_timeout(700)
        return loc

    async def click(self, selector, nth=0):
        loc = await self.point(selector, nth)
        await self.page.evaluate(
            "(() => { const c = document.getElementById('fakecursor'); c.style.transform='scale(.7)'; setTimeout(() => c.style.transform='', 160); })()"
        )
        await loc.click()
        await self.page.wait_for_timeout(400)
        await self.park()

    async def park(self):
        await self.page.evaluate(
            "(() => { const c = document.getElementById('fakecursor'); if (c) { c.style.left='1840px'; c.style.top='1000px'; } })()"
        )

    async def portal(self):
        if not self.page.url.startswith(PORTAL):
            await self.page.goto(PORTAL)
            await self.page.wait_for_selector("#input")
            await self.page.wait_for_timeout(800)
        await self.cursor()

    async def new_chat(self):
        await self.portal()
        await self.click("#topNew")
        await self.page.wait_for_selector("#input")

    async def answers(self):
        return await self.page.locator(".a").count()

    async def send_and_wait(self, before, timeout=180, show=5.0):
        await self.click("#send")
        await self.page.wait_for_timeout(1500)
        await self.until_answered(before, timeout)
        await self.page.wait_for_timeout(600)
        await self.page.evaluate("document.getElementById('scroll').scrollTo({top: 1e6, behavior: 'smooth'})")
        await self.page.wait_for_timeout(show * 1000)

    async def until_answered(self, before, timeout=240):
        self.wait_begin()
        await self.page.wait_for_function(
            f"() => !busy && document.querySelectorAll('.a').length > {before}", timeout=timeout * 1000
        )
        self.wait_end()

    async def type(self, text):
        await self.click("#input")
        await self.page.locator("#input").press_sequentially(text, delay=22)

    async def attach(self, *names):
        await self.point("button:has-text('Files & sources')") if await self.page.locator(
            "button:has-text('Files & sources')"
        ).count() else None
        await self.page.set_input_files("#filePick", [str(FILES / n) for n in names])
        await self.page.wait_for_function(
            f"() => document.querySelectorAll('#pendingFiles .file').length >= {len(names)} && !document.querySelector('#pendingFiles .spin')",
            timeout=120_000,
        )
        await self.page.wait_for_timeout(800)

    async def slow_scroll(self, selector, seconds):
        """Scroll an element's container gently over `seconds`."""
        steps = max(1, int(seconds / 0.25))
        for _ in range(steps):
            await self.page.mouse.wheel(0, 90)
            await self.page.wait_for_timeout(250)


async def main():
    (DEMO / "video").mkdir(exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        ctx = await browser.new_context(
            viewport={"width": W, "height": H},
            record_video_dir=str(DEMO / "video"),
            record_video_size={"width": W, "height": H},
        )
        page = await ctx.new_page()
        r = Recorder(page)
        page.set_default_timeout(180_000)

        # s00 title, s01 architecture
        for sid, name in (("s00_title", "title"), ("s01_architecture", "arch")):
            s = r.scene(sid)
            await page.goto((PAGES / f"{name}.html").as_uri())
            await r.hold(s, sid)

        # s02 portal home: status tip
        s = r.scene("s02_portal")
        await r.portal()
        await page.wait_for_function("() => document.getElementById('statusText').textContent.length > 2")
        await page.wait_for_timeout(2500)
        await r.point(".status")
        await page.locator(".status").hover()
        await r.hold(s, "s02_portal")

        # s03 award memo in Agent mode
        s = r.scene("s03_award")
        await r.click("button.card[data-ex='0']")
        await page.wait_for_timeout(1500)
        n = await r.answers()
        await r.send_and_wait(n)
        await r.hold(s, "s03_award")

        # s04 the trace: what the cloud model saw
        s = r.scene("s04_trace")
        await r.click("details.trace > summary", nth=(await page.locator("details.trace").count()) - 1)
        await page.wait_for_timeout(1200)
        await r.point("details.trace .steps", nth=(await page.locator("details.trace").count()) - 1)
        await r.slow_scroll("#scroll", max(4.0, DUR["s04_trace"] - 6))
        await r.hold(s, "s04_trace")

        # s05 files in: labelled Word memo + CSV, agent writes a brief; thinking panel
        s = r.scene("s05_files")
        await r.new_chat()
        await r.attach("award-memo.docx", "bids.csv")
        await r.type("Compare the bids in these files and save a one-page decision brief as brief.md.")
        n = await r.answers()
        await r.click("#send")
        try:
            await page.wait_for_selector("details.think", timeout=30_000)
            await r.point("details.think > summary", nth=(await page.locator("details.think").count()) - 1)
            await r.park()
        except Exception:  # noqa: BLE001 - no reasoning shown for this turn
            pass
        await page.wait_for_timeout(8000)  # the thinking panel fills with reasoning and tool steps
        await r.hold(s, "s05_files", extra=0)

        # s06 the brief: wait for the answer, the file link, the Library, then the file itself
        s = r.scene("s06_brief")
        await r.until_answered(n)
        await page.wait_for_timeout(800)
        await page.evaluate("document.getElementById('scroll').scrollTo({top: 1e6, behavior: 'smooth'})")
        await page.wait_for_timeout(5000)
        await r.click("#navLib")
        await page.wait_for_timeout(3500)
        brief = sorted(WORKSPACE.glob("**/brief*.md"), key=lambda q: q.stat().st_mtime)
        if brief:
            body = subprocess.run(
                ["pandoc", "-f", "gfm", "-t", "html"], input=brief[-1].read_text(), capture_output=True, text=True
            ).stdout
            (PAGES / "brief.html").write_text(
                '<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="demo.css"></head><body>'
                f'<div class="wrap" style="padding:40px 70px"><div class="kicker">var/workspace/{brief[-1].name} · written by Hermes with its file tool</div>'
                f'<div style="background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:26px 34px;font-size:17px">{body}</div></div></body></html>',
                encoding="utf-8",
            )
            await page.goto((PAGES / "brief.html").as_uri())
            await page.wait_for_timeout(9000)
        await r.hold(s, "s06_brief")

        # s07 scanned PDF
        s = r.scene("s07_scan")
        await r.new_chat()
        await r.attach("scanned-award.pdf")
        await r.type("Who approved the award, and for what amount?")
        await r.send_and_wait(await r.answers())
        await r.hold(s, "s07_scan")

        # s08 Arabic
        s = r.scene("s08_arabic")
        await r.new_chat()
        await r.click("button.card[data-ex='1']")
        await page.wait_for_timeout(800)
        await r.send_and_wait(await r.answers())
        await r.hold(s, "s08_arabic")

        # s09 Secret briefing
        s = r.scene("s09_secret")
        await r.new_chat()
        await r.click("button.card[data-ex='3']")
        await page.wait_for_timeout(800)
        await r.send_and_wait(await r.answers())
        await r.hold(s, "s09_secret")

        # s10 Sovereign + personal record
        s = r.scene("s10_sovereign")
        await r.new_chat()
        await r.click("#sovBtn")
        await r.click("button.card[data-ex='2']")
        await page.wait_for_timeout(600)
        await r.send_and_wait(await r.answers())
        await r.hold(s, "s10_sovereign")
        await page.locator("#sovBtn").click()

        # s11 an executable is refused
        s = r.scene("s11_exe")
        await r.new_chat()
        await page.set_input_files("#filePick", [str(FILES / "tool.exe")])
        await page.wait_for_function(
            "() => !document.querySelector('#pendingFiles .spin') && document.querySelectorAll('#pendingFiles .file').length >= 1",
            timeout=60_000,
        )
        await r.point("#pendingFiles .file")
        await r.hold(s, "s11_exe")

        # s12-s17 evidence pages
        for sid, name in (
            ("s12_check", "term_check"),
            ("s13_adversarial", "term_adv"),
            ("s14_code", "code"),
            ("s15_results", "results"),
            ("s16_traceability", "matrix"),
            ("s17_close", "close"),
        ):
            s = r.scene(sid)
            await page.goto((PAGES / f"{name}.html").as_uri())
            await r.hold(s, sid, extra=1.0)

        r.scene("end")
        video = await page.video.path()
        await ctx.close()
        await browser.close()
    (DEMO / "timeline.json").write_text(json.dumps({"video": str(video), "marks": r.marks}, indent=1))
    print("video:", video)


asyncio.run(main())
