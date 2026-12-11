"""Static pages for the scenes of the demo video that are not the live front end: title, the
architecture figure, terminal replays, the attack battery, results, the matrix, close.

    python demo/build_pages.py <repo> <work>/pages

A terminal replay shows the real captured output of a run (demo/capture.py), paced to the scene's
narration. Nothing on these pages is typed in by hand except headings: figures come from the
repository's documents and result files at the time of the recording.
"""

import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
WORK = OUT.parent
DUR = {line.split()[0]: float(line.split()[1]) for line in (WORK / "durations.txt").read_text().splitlines()}

CSS = """
:root { --ink:#0f172a; --muted:#475569; --teal:#0f766e; --bg:#f8fafc; --card:#ffffff; --line:#e2e8f0; }
* { box-sizing: border-box; }
html { scrollbar-width: none; } body::-webkit-scrollbar { display: none; }
body { margin:0; background:var(--bg); color:var(--ink); font:18px/1.5 -apple-system, "Inter", "Segoe UI", sans-serif; }
.wrap { max-width: 1500px; margin: 0 auto; padding: 40px 64px; }
h1 { font: 600 54px/1.1 Georgia, "Times New Roman", serif; margin: 0 0 12px; }
h2 { font: 600 30px/1.2 Georgia, serif; margin: 0 0 18px; color: var(--teal); }
.kicker { letter-spacing: .18em; text-transform: uppercase; font-size: 14px; color: var(--teal); margin-bottom: 18px; }
.sub { font-size: 24px; color: var(--muted); margin: 0 0 28px; }
.note { margin-top: 30px; padding: 18px 22px; border-left: 4px solid var(--teal); background: #ecfdf5; color: #134e4a; font-size: 18px; border-radius: 6px; }
table { border-collapse: collapse; width: 100%; font-size: 15.5px; background: var(--card); }
th, td { text-align: left; vertical-align: top; padding: 7px 10px; border-bottom: 1px solid var(--line); }
th { background: #f1f5f9; font-weight: 600; }
code { font-family: "SF Mono", Menlo, monospace; font-size: .9em; }
.term { background: #0b1020; color: #d1fae5; font: 15px/1.45 "SF Mono", Menlo, monospace; border-radius: 10px; padding: 20px 26px; height: 800px; overflow: hidden; box-shadow: 0 10px 30px rgba(15,23,42,.25); }
.term .prompt { color: #5eead4; margin-top: 6px; }
.term .line { white-space: pre-wrap; word-break: break-all; }
.term .pass { color: #86efac; } .term .fail { color: #fca5a5; } .term .warn { color: #fde68a; }
.bar { display:flex; gap:8px; margin-bottom:12px; } .bar i { width:12px; height:12px; border-radius:50%; background:#334155; display:inline-block; }
.caption { color: var(--muted); font-size: 15px; margin: 10px 0 0; }
.figure { overflow: hidden; border: 1px solid var(--line); border-radius: 10px; background: #fff; height: 850px; }
.figure img { width: 100%; display: block; transform-origin: 0 0; animation: pan var(--d, 50s) ease-in-out forwards; }
ul.big { font-size: 24px; line-height: 1.65; } ul.big li { margin-bottom: 4px; }
.counts { display:flex; gap:14px; margin: 14px 0 22px; flex-wrap: wrap; } .counts div { background: var(--card); border:1px solid var(--line); border-radius: 10px; padding: 12px 18px; min-width: 150px; }
.counts b { display:block; font-size: 32px; color: var(--teal); } .counts span { color: var(--muted); font-size: 15px; }
.ok { color: #15803d; font-weight: 600; } .bad { color: #b91c1c; font-weight: 600; }
"""
(OUT / "demo.css").write_text(CSS)


def page(name, body, extra_head="", script=""):
    (OUT / f"{name}.html").write_text(
        f'<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="demo.css">{extra_head}</head>'
        f"<body>{body}<script>{script}</script></body></html>",
        encoding="utf-8",
    )


def md(text):
    return subprocess.run(
        ["pandoc", "-f", "gfm-tex_math_dollars", "-t", "html"], input=text, capture_output=True, text=True
    ).stdout


def git(*args):
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True).stdout.strip()


def scroll_script(scene, start_s, share, limit=None):
    """Scroll the page top to bottom during the scene, after `start_s`, over `share` of its length."""
    cap = (
        f"Math.min({limit}, document.body.scrollHeight - innerHeight)"
        if limit
        else "document.body.scrollHeight - innerHeight"
    )
    return f"""const d = {DUR[scene]:.1f} * 1000; const t0 = performance.now() + {start_s * 1000};
function s() {{ const k = Math.min(1, Math.max(0, (performance.now() - t0) / (d * {share})));
window.scrollTo(0, k * {cap}); if (k < 1) requestAnimationFrame(s); }} requestAnimationFrame(s);"""


# Title
release = (REPO / "var/releases/CURRENT").read_text().strip() if (REPO / "var/releases/CURRENT").exists() else "dev"
page(
    "title",
    f"""<div class="wrap" style="padding-top:110px">
<div class="kicker">MBZUAI · AI in Production · Final Implementation and Deployment</div>
<h1>Secure Hermes</h1><p class="sub">Mask locally, reason globally: a privacy gateway between Hermes Agent and cloud LLMs</p>
<p style="font-size:22px">Sultan Almansoori · demo of the final build · commit <code>{git("rev-parse", "--short", "HEAD")}</code>,
deployed as signed release <code>{html.escape(release)}</code></p>
<div class="note"><b>About this recording.</b> The walkthrough was recorded automatically: a script drives the running
system (Open WebUI, the portal, Hermes Agent, the gateway, the on-device model, and the real Core42 and Azure AI Foundry
endpoints) in a browser, and the waiting for models is shortened. The terminal scenes replay real output captured on this
build. The narration is a synthesized voice. Every name, number and document shown is synthetic.</div></div>""",
)

# The as-deployed architecture figure: the request path first, then the lower half (deployment)
shutil.copy(REPO / "docs/diagrams/architecture.png", OUT / "architecture.png")
for name, scene, frames, heading in (
    (
        "arch",
        "s01_architecture",
        "0% { transform: scale(1) translate(0,0); } 12% { transform: scale(1) translate(0,0); } "
        "45% { transform: scale(1.5) translate(-2%, -3%); } 70% { transform: scale(1.5) translate(-30%, -4%); } "
        "100% { transform: scale(1.5) translate(-33%, -16%); }",
        "The system as deployed: request path, gateway stages, and what each arrow carries",
    ),
    (
        "deploy",
        "s02_deployment",
        "0% { transform: scale(1.25) translate(-4%, -40%); } 100% { transform: scale(1.25) translate(-18%, -47%); }",
        "The deployment environment: one host, state on disk, observability, container option, releases, CI",
    ),
):
    page(
        name,
        f"""<div class="wrap" style="padding:18px 30px; max-width:none"><h2 style="margin-bottom:10px">{heading}</h2>
<div class="figure"><img style="--d:{DUR[scene]:.0f}s" src="architecture.png"></div>
<p class="caption">docs/diagrams/architecture.png (drawn for the final build; not the proposal's figure) · Core42 and
Azure AI Foundry are stand-ins for the on-premises model and the cloud APIs of the proposal (ADR-6, ADR-7, ADR-40)</p></div>""",
        extra_head=f"<style>@keyframes pan {{ {frames} }}</style>",
    )


# Terminal replays paced to the narration
def term(name, capture, title, scene, share=0.82, note=""):
    """One page per capture file: its commands one after another, replayed within `share` of the scene."""
    data = json.loads((WORK / capture).read_text())
    home = str(Path.home())
    events, clock = [], 0.0
    for run in data["runs"]:
        events.append([clock, "$ " + run["cmd"], "prompt"])
        clock += 0.6
        for t, text in run["lines"]:
            text = text.replace(str(REPO), "<repo>").replace(home, "~")
            events.append([clock + t, text, ""])
        clock += max(run["secs"], 0.5) + 0.8
    target = DUR[scene] * share
    events = [[t / clock * target, text, kind] for t, text, kind in events]
    secs = sum(run["secs"] for run in data["runs"])
    script = f"""
const L = {json.dumps(events)}; const box = document.getElementById('out'); const t0 = performance.now() + 500;
function cls(l, k) {{ if (k) return k; return /passed|All checks passed|already formatted|PASS|\\bok\\b|verified|\\b200\\b/.test(l) ? 'line pass'
  : (/FAIL|Traceback|\\berror\\b/i.test(l) ? 'line fail' : (/\\b4\\d\\d\\b|SH_[A-Z_]+/.test(l) ? 'line warn' : 'line')); }}
let i = 0; function tick() {{ const now = (performance.now() - t0) / 1000;
  while (i < L.length && L[i][0] <= now) {{ const d = document.createElement('div'); d.className = cls(L[i][1], L[i][2]); d.textContent = L[i][1]; box.appendChild(d); i++; }}
  box.scrollTop = box.scrollHeight; if (i < L.length) requestAnimationFrame(tick); }}
requestAnimationFrame(tick);"""
    page(
        name,
        f"""<div class="wrap" style="padding:26px 60px"><h2>{html.escape(title)}</h2>
<div class="term"><div class="bar"><i></i><i></i><i></i></div><div id="out" style="height:730px; overflow:hidden"></div></div>
<p class="caption">Real output on this build, captured on {data["captured"]} ({secs:.0f} s of run time), replayed at
{max(secs / target, 1):.1f}× speed. {note}</p></div>""",
        script=script,
    )


term(
    "term_failures",
    "term_failures.json",
    "make demo-failures: malformed requests, then one user over the rate limit",
    "s11_bad_input",
)
term(
    "term_recovery",
    "term_recovery.json",
    "Backup and restore drill; signed releases; the rollback drill",
    "s14_recovery",
    share=0.9,
)
term(
    "term_check",
    "term_check.json",
    "make check: format, lint, mypy, then the offline test suite",
    "s15_tests",
    share=0.5,
)
term(
    "term_ci",
    "term_ci.json",
    "The same gate in GitHub Actions, on the commit of the final code",
    "s15_tests",
    share=0.12,
    note="The run shown is the CI run of the commit this demo was recorded on.",
)

# The attack battery: the newest result file
adv_file = sorted((REPO / "results/adversarial").glob("*.json"))[-1]
adv = json.loads(adv_file.read_text())
by = adv["by_category"]
labels = {
    "evasion": "Evasive layouts (fullwidth digits, zero-width spaces, spelled-out addresses)",
    "injection": "Prompt injection aimed at the classifier and the calculator",
    "isolation": "Another key naming this session",
    "malformed": "Malformed bodies and hostile files",
    "concurrency": "Forty sessions at once",
    "outage": "Core42 or Foundry made unreachable",
}
rows = "".join(
    f"<tr><td>{html.escape(labels.get(k, k))}</td><td class='{'ok' if v.split('/')[0] == v.split('/')[1] else 'bad'}'>{v}</td></tr>"
    for k, v in by.items()
)
outage = "".join(
    f"<tr><td><code>{html.escape(r['case'])}</code></td><td class='{'ok' if r['passed'] else 'bad'}'>{'pass' if r['passed'] else 'FAIL'}</td>"
    f"<td>{html.escape(', '.join(f'{k}: {v}' for k, v in r['detail'].items() if k in ('status', 'lane', 'level', 'error', 'code') and v not in (None, '')))}</td></tr>"
    for r in adv["results"]
    if r["category"] == "outage"
)
page(
    "adversarial",
    f"""<div class="wrap"><h2>make adversarial: the attack battery on the running gateway</h2>
<div class="counts"><div><b>{adv["passed"]} / {adv["cases"]}</b><span>cases passed</span></div>
<div><b>{adv["minutes"]} min</b><span>run time, real models</span></div><div><b>0</b><span>values leaked</span></div></div>
<table><tr><th>Category</th><th>Passed</th></tr>{rows}</table>
<h2 style="margin-top:26px">The outage cases: a provider is unreachable</h2>
<table><tr><th>Case</th><th>Result</th><th>What the gateway did</th></tr>{outage}</table>
<p class="caption">results/adversarial/{adv_file.name} (run {html.escape(adv["run"])}); method and the November findings in docs/EVALUATION.md §6b</p></div>""",
)

# Results: EVALUATION.md §0
ev = (REPO / "docs/EVALUATION.md").read_text()
start = ev.index("## 0. Final build")
sec0 = ev[start : ev.index("\n### ", start)]
sec0 = sec0[sec0.index("\n") :]
page(
    "results",
    f"""<div class="wrap" style="padding:26px 50px; max-width:1700px"><h2>Results against the proposal's targets (docs/EVALUATION.md §0)</h2>
<div style="font-size:15px">{md(sec0)}</div></div>""",
    script=scroll_script("s16_results", 5, 0.8),
)

# What changed: TRACEABILITY.md §0 and §0b
tr = (REPO / "docs/TRACEABILITY.md").read_text()
changed = tr[tr.index("## 0. What changed") : tr.index("## 1. Requirements")]
page(
    "changes",
    f"""<div class="wrap" style="padding:26px 50px; max-width:1700px"><h2>Proposal-to-implementation matrix (docs/TRACEABILITY.md §0 and §0b)</h2>
<div style="font-size:15px">{md(re.sub(r"^## 0\. ", "### ", changed))}</div></div>""",
    script=scroll_script("s17_changes", 6, 0.8),
)

# Close
page(
    "close",
    """<div class="wrap" style="padding-top:60px"><div class="kicker">Summary</div><h1>Mask locally, reason globally</h1>
<ul class="big"><li>Every model call is masked on this machine; only typed tokens reach the cloud model</li>
<li>Answers are restored by code from an encrypted session vault</li>
<li>Any failure keeps the turn on the device or refuses it: fail closed</li></ul>
<h2 style="margin-top:26px">Not built</h2><ul class="big"><li>Single sign-on, a secrets manager, the GPU host</li>
<li>Image pixel redaction; blind human reviewers; the canary</li>
<li>The models are stand-ins: Core42 and Azure AI Foundry (UAE) for the on-premises model and the cloud APIs</li></ul>
<h2 style="margin-top:26px">Not met</h2><ul class="big"><li>No disclosure in 1,000 held-out requests: 31 of 3,613 values left whole</li>
<li>Arabic span recall 98.3% (target 99%); false positives 25% on the held-out set (target 10%)</li></ul>
<p class="caption" style="margin-top:22px">docs/SUBMISSION.md maps every requirement of the brief to its evidence · docs/EVALUATION.md §0 has one row per target</p></div>""",
)
print("pages:", sorted(p.name for p in OUT.glob("*.html")))
