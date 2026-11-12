"""Static pages for the non-portal scenes of the demo video (title, diagram, terminal replays,
code, results, matrix, close). Terminal replays show the real captured output of a run, paced to
the scene's narration."""

import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import PythonLexer

REPO = Path(sys.argv[1])
OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
DUR = {line.split()[0]: float(line.split()[1]) for line in (OUT.parent / "durations.txt").read_text().splitlines()}

CSS = """
:root { --ink:#0f172a; --muted:#475569; --teal:#0f766e; --bg:#f8fafc; --card:#ffffff; --line:#e2e8f0; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:18px/1.5 -apple-system, "Inter", "Segoe UI", sans-serif; }
.wrap { max-width: 1360px; margin: 0 auto; padding: 48px 64px; }
h1 { font: 600 54px/1.1 Georgia, "Times New Roman", serif; margin: 0 0 12px; }
h2 { font: 600 30px/1.2 Georgia, serif; margin: 0 0 18px; color: var(--teal); }
.kicker { letter-spacing: .18em; text-transform: uppercase; font-size: 14px; color: var(--teal); margin-bottom: 18px; }
.sub { font-size: 24px; color: var(--muted); margin: 0 0 28px; }
.note { margin-top: 34px; padding: 18px 22px; border-left: 4px solid var(--teal); background: #ecfdf5; color: #134e4a; font-size: 18px; border-radius: 6px; }
table { border-collapse: collapse; width: 100%; font-size: 15.5px; background: var(--card); }
th, td { text-align: left; vertical-align: top; padding: 7px 10px; border-bottom: 1px solid var(--line); }
th { background: #f1f5f9; font-weight: 600; }
code { font-family: "SF Mono", Menlo, monospace; font-size: .9em; }
.term { background: #0b1020; color: #d1fae5; font: 15px/1.45 "SF Mono", Menlo, monospace; border-radius: 10px; padding: 22px 26px; height: 820px; overflow: hidden; box-shadow: 0 10px 30px rgba(15,23,42,.25); }
.term .prompt { color: #5eead4; }
.term .line { white-space: pre-wrap; word-break: break-all; }
.term .pass { color: #86efac; } .term .fail { color: #fca5a5; }
.bar { display:flex; gap:8px; margin-bottom:14px; } .bar i { width:12px; height:12px; border-radius:50%; background:#334155; display:inline-block; }
.caption { color: var(--muted); font-size: 15px; margin: 10px 0 0; }
.highlight { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 18px 22px; font-size: 15px; }
.highlight pre { margin: 0; font: 15px/1.5 "SF Mono", Menlo, monospace; }
.hl { background: #fef9c3; display: block; }
img.diagram { width: 100%; border: 1px solid var(--line); border-radius: 10px; background: #fff; }
.zoom { animation: zoom var(--d, 50s) ease-in-out forwards; transform-origin: 50% 40%; }
@keyframes zoom { 0% { transform: scale(1); } 45% { transform: scale(1.35) translate(8%, 6%); } 100% { transform: scale(1.35) translate(-10%, -12%); } }
ul.big { font-size: 24px; line-height: 1.7; } ul.big li { margin-bottom: 6px; }
.counts { display:flex; gap:14px; margin: 18px 0 26px; } .counts div { background: var(--card); border:1px solid var(--line); border-radius: 10px; padding: 14px 18px; min-width: 150px; }
.counts b { display:block; font-size: 32px; color: var(--teal); } .counts span { color: var(--muted); font-size: 15px; }
"""
(OUT / "demo.css").write_text(CSS)


def page(name, body, extra_head="", script=""):
    (OUT / f"{name}.html").write_text(
        f'<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="demo.css">{extra_head}</head>'
        f"<body>{body}<script>{script}</script></body></html>",
        encoding="utf-8",
    )


def md(text):
    return subprocess.run(["pandoc", "-f", "gfm", "-t", "html"], input=text, capture_output=True, text=True).stdout


# Title
page(
    "title",
    """<div class="wrap" style="padding-top:150px">
<div class="kicker">MBZUAI · AI in Production · Implementation deliverable</div>
<h1>Secure Hermes</h1><p class="sub">Mask locally, reason globally: a privacy gateway between Hermes Agent and cloud LLMs</p>
<p style="font-size:22px">Sultan Almansoori · 12 November 2026 · demo of the final build (commit a4de9e1)</p>
<div class="note"><b>About this video.</b> The narration is a synthesized voice (ElevenLabs, a stock voice). The walkthrough
was recorded automatically (Playwright driving the running portal against the real Core42 and Azure Foundry endpoints);
waiting time is shortened. Every name, number and document shown is synthetic.</div></div>""",
)

# Architecture diagram, with a slow zoom over the scene
shutil.copy(REPO / "docs/diagrams/components.png", OUT / "components.png")
page(
    "arch",
    f"""<div class="wrap" style="padding:24px 40px; overflow:hidden; height:100vh">
<h2>The system as built: components, interfaces, trust boundary</h2>
<div style="overflow:hidden; border-radius:10px"><img class="diagram zoom" style="--d:{DUR["s01_architecture"]:.0f}s" src="components.png"></div>
<p class="caption">docs/diagrams/components.png · Core42 and Azure AI Foundry are stand-ins (ADR-6, ADR-7)</p></div>""",
)


# Terminal replays paced to the narration
def term(name, capture, title, scene, highlight=()):
    data = json.loads((OUT.parent / capture).read_text())
    home = str(Path.home())
    lines = [[t, text.replace(str(REPO.resolve()), "<repo>").replace(home, "~")] for t, text in data["lines"]]
    total = max(lines[-1][0], 1.0) if lines else 1.0
    target = DUR[scene] * 0.82  # finish a little before the narration ends
    js_lines = json.dumps([[t / total * target, text] for t, text in lines])
    script = f"""
const L = {js_lines}; const box = document.getElementById('out'); const t0 = performance.now() + 600;
function cls(l) {{ return /passed|All checks passed|already formatted|64\\/64|PASS|\\d+\\/\\d+ passed/.test(l) ? 'line pass' : (/FAIL|error/i.test(l) ? 'line fail' : 'line'); }}
let i = 0; function tick() {{ const now = (performance.now() - t0) / 1000;
  while (i < L.length && L[i][0] <= now) {{ const d = document.createElement('div'); d.className = cls(L[i][1]); d.textContent = L[i][1]; box.appendChild(d); i++; }}
  box.scrollTop = box.scrollHeight; if (i < L.length) requestAnimationFrame(tick); }}
requestAnimationFrame(tick);"""
    page(
        name,
        f"""<div class="wrap" style="padding:30px 60px"><h2>{html.escape(title)}</h2>
<div class="term" id="term"><div class="bar"><i></i><i></i><i></i></div><div class="prompt">$ {html.escape(data["cmd"])}</div><div id="out" style="height:740px; overflow:hidden"></div></div>
<p class="caption">Real output of <code>{html.escape(data["cmd"])}</code> on this build, captured on 12 November 2026 ({data["secs"]:.0f} s, exit {data["exit"]}), replayed at {data["secs"] / target:.1f}× speed</p></div>""",
        script=script,
    )


term("term_check", "term_check.json", "make check: lint, then the offline test suite", "s12_check")
term("term_adv", "term_adv.json", "make adversarial: 64 attacks on the running gateway", "s13_adversarial")

# Code: the cross-runtime session test
src = (REPO / "tests/test_sessions.py").read_text().splitlines()
start = next(
    i for i, text in enumerate(src) if "def test_another_runtime_cannot_read_or_restore_a_session_by_naming_it" in text
)
end = next(i for i in range(start + 1, len(src)) if src[i].startswith("async def ") or src[i].startswith("def "))
snippet = "\n".join(src[start:end]).rstrip()
fmt = HtmlFormatter(linenos=False, cssclass="highlight", hl_lines=[7, 8, 9, 10, 11, 12, 13])
page(
    "code",
    f"""<div class="wrap" style="padding-top:60px"><h2>tests/test_sessions.py: another runtime cannot read or restore this session</h2>
{highlight(snippet, PythonLexer(), fmt)}
<p class="caption">ADR-26: the session id is scoped by the fingerprint of the key that sent it. The highlighted lines use a second runtime key (OTHER_KEY).</p></div>""",
    extra_head=f"<style>{fmt.get_style_defs('.highlight')}</style>",
)

# Results: EVALUATION.md §0
ev = (REPO / "docs/EVALUATION.md").read_text()
sec0 = ev[ev.index("## 0. Final build results") : ev.index("## 1. Automated tests")]
sec0 = re.sub(r"^## 0\. Final build results\n", "", sec0)
page(
    "results",
    f"""<div class="wrap" style="padding:30px 50px"><h2>Final-build results (docs/EVALUATION.md §0), measured on the real models</h2>
<div id="doc">{md(sec0)}</div></div>""",
    script=f"""const d = {DUR["s15_results"]:.1f} * 1000; const t0 = performance.now() + 4000;
function s() {{ const k = Math.min(1, Math.max(0, (performance.now() - t0) / (d * 0.75)));
window.scrollTo(0, k * (document.body.scrollHeight - innerHeight)); if (k < 1) requestAnimationFrame(s); }} requestAnimationFrame(s);""",
)

# Matrix summary
tr = (REPO / "docs/TRACEABILITY.md").read_text()
summary = tr[tr.index("**Summary.**") : tr.index("## 1. Requirements")]
req = tr[tr.index("## 1. Requirements") : tr.index("## 2. Architecture decisions")]
req = re.sub(r"^## 1\. Requirements \(§A\)\n", "", req)
page(
    "matrix",
    f"""<div class="wrap" style="padding:30px 50px"><h2>Proposal-to-implementation matrix (docs/TRACEABILITY.md)</h2>
<div class="counts"><div><b>97</b><span>rows traced</span></div><div><b>29</b><span>Completed</span></div><div><b>25</b><span>Modified</span></div>
<div><b>22</b><span>Partial</span></div><div><b>4</b><span>Simulated</span></div><div><b>17</b><span>Not implemented</span></div></div>
<div style="font-size:16px">{md(summary)}</div><div style="font-size:13px">{md(req)}</div></div>""",
    script=f"""const d = {DUR["s16_traceability"]:.1f} * 1000; const t0 = performance.now() + 9000;
function s() {{ const k = Math.min(1, Math.max(0, (performance.now() - t0) / (d * 0.55)));
window.scrollTo(0, k * Math.min(700, document.body.scrollHeight - innerHeight)); if (k < 1) requestAnimationFrame(s); }} requestAnimationFrame(s);""",
)

# Close
page(
    "close",
    """<div class="wrap" style="padding-top:110px"><div class="kicker">Summary</div><h1>Mask locally, reason globally</h1>
<ul class="big"><li>Every model call is masked locally; only tokens reach the cloud model</li>
<li>Answers are restored by code from an encrypted session vault</li><li>Any failure keeps the turn local or blocks it: fail closed</li></ul>
<h2 style="margin-top:34px">Next steps</h2><ul class="big"><li>An on-premises local model (vLLM), so no content leaves at all</li>
<li>Image redaction; a network-level egress pin</li><li>Without provider keys: <code>make up-offline</code> (simulated models, labelled as such)</li></ul>
<p class="caption" style="margin-top:30px">github.com/sultanabdmansoori-create/secure-hermes · docs/SUBMISSION.md maps every artifact</p></div>""",
)
print("pages:", sorted(p.name for p in OUT.glob("*.html")))
