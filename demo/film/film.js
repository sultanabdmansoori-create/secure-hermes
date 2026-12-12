// The demo film's engine. window.seek(frame) puts the whole page at that frame: it shows the
// frame's scene, sets every (paused) CSS animation to the scene's time, and runs the scene's own
// per-frame code (the recorded browser, terminals, counters, captions). Nothing runs on a clock,
// so render.py can take one picture per frame and the result does not depend on the machine.
(() => {
  const F = window.FILM;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
  const inOut = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const out = (t) => 1 - Math.pow(1 - t, 3);
  const key = (w) => w.toLowerCase().replace(/[^a-z0-9]/g, "");
  const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const el = (tag, cls, html) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  };
  const group = (n) => String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  window.FILM_ERRORS = [];
  let pending = [];

  // When the narration of a scene reaches a phrase: "phrase", "phrase+0.5", "12.3", "end-2", "CUT+0.2".
  function cue(scene, spec) {
    spec = String(spec).trim();
    if (/^-?\d+(\.\d+)?$/.test(spec)) return parseFloat(spec);
    let off = 0;
    const m = spec.match(/^(.*?)\s*([+-]\d+(?:\.\d+)?)$/);
    if (m) [spec, off] = [m[1], parseFloat(m[2])];
    if (spec === "end") return scene.dur + off;
    if (spec === "CUT") return (scene.live && scene.live.cut != null ? scene.live.cut : 0) + off;
    const want = spec.split(/\s+/).map(key).filter(Boolean);
    const have = scene.words.map((w) => key(w[0]));
    for (let i = 0; i + want.length <= have.length; i++)
      if (want.every((w, k) => have[i + k] === w)) return F.lead + scene.words[i][1] + off;
    window.FILM_ERRORS.push(`${scene.id}: the narration has no phrase "${spec}"`);
    return 0;
  }

  // --- the recorded browser ---------------------------------------------------------------------
  const LIVE = {
    s03_files: {
      kicker: "Workflow 1", title: "Files in, <em>files out</em>", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["I attach", "", "Two files attached", "<code>award-memo.docx</code> with a Purview label, and <code>bids.csv</code>"],
        ["and ask the agent", "", "A brief and a workbook asked for", "<code>brief.docx</code> and <code>bids.xlsx</code> with a total"],
        ["Both files", "green", "Read on this machine", "parsed in a sandbox, values masked before any model call"],
        ["The status line", "STATUS"],
        ["The agent wrote", "", "The agent wrote two files", "from tool calls that held tokens only"],
        ["and the answer is a draft", "amber", "A draft", "until a person approves it"],
      ],
    },
    s04_receipt: {
      kicker: "Workflow 1", title: "What the <em>cloud model</em> saw", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["0.4", "", "The privacy receipt", "what was masked, by type: amounts, dates, organisations, people, a code name, an ID, an IBAN"],
        ["This panel shows", "green", "Exactly what left this machine", "typed tokens such as <span class='tok'>[ORG_2]</span> and <span class='tok'>[PERSON_2]</span>"],
        ["and amounts with", "", "Amounts carry a rank tag", "the model can compare the bids without seeing them"],
      ],
    },
    s05_arabic: {
      kicker: "Workflow 2", title: "<em>Arabic</em>, right to left", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["The memo is written", "", "An Arabic memo and question", "names, organisations and amounts, Arabic-Indic digits"],
        ["They are detected", "green", "The same pipeline", "detected, masked, restored"],
        ["and the answer comes", "STATUS"],
        ["and the answer comes+0.6", "", "The answer is in Arabic", "with the real names, restored on this machine"],
      ],
    },
    s06_secret: {
      kicker: "Workflow 3", title: "<em>Secret</em> stays off the cloud lane", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["0.5", "", "A request labelled SECRET", ""],
        ["Secret content never", "green", "Never the cloud lane", "the level decides the lane, by signed policy"],
        ["The receipt says so", "STATUS"],
        ["In this build", "rose", "A stand-in answered, from the unmasked request", "Azure AI Foundry in UAE North, in place of the on-premises model"],
        ["That is a deviation", "amber", "A deviation from the proposal", "and the reason this build uses synthetic data only"],
        ["One setting", "", "One setting moves this lane onto the device", "slower; the evaluation reports by how much"],
      ],
    },
    s07_sovereign: {
      kicker: "Workflow 4", title: "<em>Sovereign</em>: on this device only", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["With the Sovereign", "green", "Sovereign switch on", "the turn stays on this machine"],
        ["The level comes", "", "Level from rules, dictionaries and a local name detector", ""],
        ["and Qwen", "", "Qwen on llama.cpp writes the answer", "the model on this machine"],
        ["No provider", "green", "No provider is called", "not even to classify"],
        ["The receipt shows", "STATUS"],
      ],
    },
    s08_review: {
      kicker: "Review and isolation", title: "Drafts, approvals, and <em>separate users</em>", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["Answers are drafts", "", "A draft until a person approves it", ""],
        ["and the verdict", "green", "The verdict is audited", "a hash-chained log of ids and hashes, never text"],
        ["Now I sign in", "", "A second user signs in", ""],
        ["This user sees", "green", "None of the first user's chats", ""],
        ["and opening the", "green", "The first user's chat link does not open", ""],
        ["Sessions, vaults", "", "Scoped to each user", "sessions, vaults, files and receipts"],
      ],
    },
    s09_hostile_file: {
      kicker: "Failure 1", title: "A <em>hostile file</em>", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["First, a hostile", "", "An executable is attached", "<code>tool.exe</code>"],
        ["An executable is refused", "rose", "Refused before it is opened", "by type, in the gateway's document service"],
        ["The user gets", "green", "A clear message", "and the turn carries on without the file"],
      ],
    },
    s10_device_down: {
      kicker: "Failure 2", title: "A dependency is down: <em>fail closed</em>", url: "<b>127.0.0.1:8090</b> · Open WebUI",
      steps: [
        ["I stop the", "rose", "The on-device model is stopped", "<code>scripts/device_model.sh stop</code>"],
        ["and ask a", "", "A Sovereign question", "only this machine may answer it"],
        ["The answer is", "STATUS"],
        ["no local model", "rose", "An explicit refusal", "<code>SH_LOCAL_ONLY_UNAVAILABLE</code>"],
        ["There is no silent", "green", "No silent fallback to a provider", "that is fail closed"],
      ],
    },
    s13_operations: {
      kicker: "Operations", title: "Metrics, alerts, <em>traces</em>", url: "<b>127.0.0.1</b> · Grafana",
      steps: [
        ["Grafana shows", "", "Grafana on Prometheus", "request rate, error ratio, latency percentiles, lanes, guard hits"],
        ["with 18 alert", "", "18 alert rules", ""],
        ["The availability panel", "rose", "Availability is red, and that is honest", "it counts this week's restarts and drills on a development laptop"],
        ["Each turn also", "green", "One trace for each turn", "a span for each gateway stage"],
        ["Spans carry", "", "Spans carry levels and counts", "never request text"],
      ],
    },
  };
  const VIEW_W = 1348, VIEW_H = 758, PAGE_W = 1280, PAGE_H = 720;

  function statusChips(text) {
    return text.replace(/^[^\w]+/, "").split(" · ").filter((p) => p && !/^draft/.test(p))
      .map((p, i) => `<span class="chip a-pop" style="--i:${i}">${esc(p)}</span>`).join("");
  }

  function buildLive(scene) {
    const conf = LIVE[scene.id], L = scene.live, host = scene.el;
    const cut = L && L.cut != null;
    const win = el("div", "browser out2",
      `<div class="bar"><i></i><i></i><i></i><div class="url">${conf.url}</div><div class="rec">recorded on the running system</div></div>
       <div class="view"><img class="shot" alt=""><div class="ring"></div>
       <div class="ff"><svg viewBox="0 0 24 24"><path d="M3 5v14l9-7zM12 5v14l9-7z"/></svg><div><span></span><small></small></div></div></div>`);
    const rail = el("div", "rail" + (cut ? " out" : " a-fade"));
    if (cut) {
      win.style.setProperty("--out", L.cut - 0.15 + "s");
      rail.style.setProperty("--in", "a-fade");
      rail.dataset.out = L.cut - 0.15;
    }
    rail.dataset.at = "0";
    let html = `<div class="kicker a-wipe" data-at="0.1">${conf.kicker}</div><div class="title a-up" data-at="0.2">${conf.title}</div><div class="steps">`;
    for (const [at, kind, head, text] of conf.steps) {
      if (kind === "STATUS") {
        if (scene.status) html += `<div class="step a-up" data-at="${at}"><span style="margin:0 0 7px;font:700 12.5px var(--mono);letter-spacing:.12em;text-transform:uppercase">The status line of this turn</span><div class="statusline" data-at="${at}+0.25">${statusChips(scene.status)}</div></div>`;
      } else html += `<div class="step ${kind} a-up" data-at="${at}"><b>${head}</b>${text ? `<span>${text}</span>` : ""}</div>`;
    }
    rail.innerHTML = html + "</div>";
    host.prepend(win, rail);
    if (!L) return null;
    const img = $(".shot", win), ring = $(".ring", win), ff = $(".ff", win);
    const base = VIEW_W / PAGE_W;
    let shown = -1;
    return (t) => {
      const frames = L.frames;
      let lo = 0, hi = frames.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (frames[mid][0] <= t) lo = mid;
        else hi = mid - 1;
      }
      if (lo !== shown) {
        shown = lo;
        img.src = L.dir + frames[lo][1];
        pending.push(img.decode().catch(() => window.FILM_ERRORS.push("frame " + img.src)));
      }
      const K = L.camera;
      let i = 0;
      while (i + 1 < K.length && K[i + 1][0] <= t) i++;
      const to = K[i][1], from = i ? K[i - 1][1] : K[0][1];
      const p = inOut(clamp((t - K[i][0]) / 1.1));
      const cx = from[0] + (to[0] - from[0]) * p, cy = from[1] + (to[1] - from[1]) * p, zoom = from[2] + (to[2] - from[2]) * p;
      const scale = base * zoom;
      const tx = clamp(VIEW_W / 2 - cx * scale, VIEW_W - PAGE_W * scale, 0);
      const ty = clamp(VIEW_H / 2 - cy * scale, VIEW_H - PAGE_H * scale, 0);
      img.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
      const rect = K[i][2];
      if (rect) {
        const leaving = i + 1 < K.length ? clamp((K[i + 1][0] - t) / 0.3) : 1;
        ring.style.opacity = clamp((t - K[i][0] - 0.8) / 0.4) * leaving * 0.9;
        ring.style.transform = `translate(${tx + rect[0] * scale}px, ${ty + rect[1] * scale}px)`;
        ring.style.width = rect[2] * scale + "px";
        ring.style.height = rect[3] * scale + "px";
      } else ring.style.opacity = 0;
      const fast = L.fast.find((f) => t >= f[0] && t < f[1]);
      ff.style.opacity = fast ? clamp((t - fast[0]) / 0.2) * clamp((fast[1] - t) / 0.2) : 0;
      if (fast) {
        $("span", ff).textContent = `${fast[2] >= 10 ? Math.round(fast[2]) : fast[2].toFixed(1)}× speed`;
        $("small", ff).textContent = `${fast[3]} · ${Math.round(fast[4])} s in real time`;
      }
    };
  }

  // --- terminals: captured lines appear at given moments ------------------------------------------
  function colour(line) {
    return esc(line)
      .replace(/\b(PASS|passed|ok|valid|match(?:es)?|success|ready)\b/g, '<span class="ok">$1</span>')
      .replace(/^(✓.*)$/, '<span class="ok">$1</span>')
      .replace(/\b(FAIL(?:ED)?|failed|error)\b/g, '<span class="no">$1</span>')
      .replace(/("device_model": false)/, '<span class="no">$1</span>')
      .replace(/("device_model": true)/, '<span class="ok">$1</span>')
      .replace(/\b(4\d\d SH_[A-Z_]+|429 SH_[A-Z_]+|Retry-After[^,]*)/g, '<span class="hl">$1</span>');
  }
  // entries: [time, text, isCommand]
  function buildTerm(host, title, entries, chars) {
    host.innerHTML = `<div class="bar"><i></i><i></i><i></i><span>${esc(title)}</span></div><div class="body"><div class="lines"></div></div>`;
    const body = $(".body", host), lines = $(".lines", host);
    body.style.height = parseFloat(host.style.height) - 40 + "px";
    const rows = entries.map(([at, text, command]) => {
      const clipped = text.length > chars ? text.slice(0, chars - 1) + "…" : text;
      const row = el("div", "l" + (command ? " p" : ""), command ? esc(clipped) : colour(clipped) || "&nbsp;");
      lines.append(row);
      return { at, row, command, text: clipped };
    });
    return (t) => {
      rows.forEach((r) => {
        r.row.classList.toggle("on", r.at <= t);
        if (r.command) {
          const part = clamp((t - r.at) / 0.5);
          r.row.innerHTML = esc(r.text.slice(0, Math.ceil(r.text.length * part))) + (part > 0 && part < 1 ? '<span class="cursor"></span>' : "");
        }
      });
      lines.style.transform = `translateY(${Math.min(0, body.clientHeight - lines.scrollHeight)}px)`;
    };
  }
  const spread = (lines, from, to) => lines.map((line, i) => [from + ((to - from) * i) / Math.max(1, lines.length - 1), line]);
  const runs = (name) => (F.term[name] && F.term[name][0] ? F.term[name][0].runs : []);
  const captured = (name) => (F.term[name] && F.term[name][0] ? F.term[name][0].captured : "");

  // --- what each scene needs beyond its markup ------------------------------------------------------
  const SETUP = {
    s00_title(scene) {
      $("[data-fill=build]", scene.el).textContent = `release ${F.release} · built from commit ${F.builtFrom}`;
    },
    s02_deployment(scene) {
      const list = (runs("recovery").find((r) => /release\.py list/.test(r.cmd)) || { lines: [] }).lines;
      const ids = list.map((l) => l.trim().split(/\s+/)).map((p) => (p[0] === "*" ? [p[1], true] : [p[0], false])).reverse();
      $("[data-fill=releases]", scene.el).innerHTML = ids
        .map(([id, current], i) => `<span class="rel a-pop${current ? " cur" : ""}" data-at="Releases are signed" style="--i:${i + 1}">${id}${current ? " · running" : ""}</span>`).join("");
      $("[data-fill=deploycmd]", scene.el).textContent = `make deploy RELEASE=${ids.length ? ids[0][0] : "<id>"}`;
    },
    s04_receipt(scene) {
      const sheet = F.made.sheet;
      if (!sheet.length) return;
      const head = sheet[0].map((c) => `<th>${esc(c[0])}</th>`).join("");
      const body = sheet.slice(1).map((row) => "<tr>" + row.map(([f, v]) =>
        f.startsWith("=") ? `<td class="f a-lit" data-at="In the workbook"><code>${esc(f)}</code><b class="num">${esc(group(v))}</b></td>` : `<td>${esc(/^\d{5,}$/.test(f) ? group(f) : f)}</td>`).join("") + "</tr>").join("");
      $("[data-fill=sheet]", scene.el).innerHTML = `<table><tr>${head}</tr>${body}</table>`;
    },
    s10_device_down(scene) {
      const keep = (text) => text.split("\n").filter((l) => /HTTP|"ready"|device_model|local_model|kill_switch|stopped|starting|ready:/.test(l)).map((l) => l.trim());
      const P = F.probe, a = cue(scene, "CUT"), b = cue(scene, "and when the model");
      const first = [], second = [];
      if (P.length >= 4) {
        first.push([a + 0.3, P[0][0].slice(2), true], ...spread(keep(P[0][1]), a + 0.9, a + 0.9), [a + 1.3, P[1][0].slice(2), true], ...spread(keep(P[1][1]), a + 1.9, a + 2.6));
        second.push([b, P[2][0].slice(2), true], ...spread(keep(P[2][1]), b + 0.6, b + 1.0), [b + 1.4, P[3][0].slice(2), true], ...spread(keep(P[3][1]), b + 2.0, b + 2.7));
      }
      return [buildTerm($("[data-term=probe1]", scene.el), "while the on-device model is stopped", first, 62),
              buildTerm($("[data-term=probe2]", scene.el), "after it is started again", second, 62)];
    },
    s11_bad_input(scene) {
      const run = runs("failures")[0] || { cmd: "make demo-failures", lines: [] };
      const lines = run.lines.slice(1);
      const split = lines.findIndex((l) => /^Admission/.test(l));
      const calls = lines.findIndex((l) => /x 200/.test(l));
      const second = lines.findIndex((l) => /second user/.test(l));
      const at = (p) => cue(scene, p);
      const entries = [[0.7, run.cmd, true], ...spread(lines.slice(0, split - 1), at("Five malformed"), at("never a 500")), [at("Then one user") - 0.4, ""],
        [at("Then one user"), lines[split]], ...spread(lines.slice(calls, second), at("The calls over") - 0.2, at("The calls over") + 0.8),
        ...spread(lines.slice(second), at("while a second"), at("while a second") + 0.7)];
      const retry = lines.map((l) => l.match(/Retry-After[^:]*: (\d+ s)/)).find(Boolean);
      $("[data-fill=retry]", scene.el).textContent = retry ? `Retry-After: ${retry[1]}` : "Retry-After";
      return buildTerm($("[data-term=failures]", scene.el), `make demo-failures · real output, captured ${captured("failures")}`, entries, 88);
    },
    s12_adversarial(scene) {
      const A = F.adversarial;
      const fams = [["evasion", "Evasive layouts", "fullwidth digits, zero-width spaces, spelled-out addresses", "evasive layouts"],
        ["injection", "Prompt injection", "aimed at the classifier and the calculator", "prompt injection"],
        ["isolation", "Another key naming a session", "", "another key"],
        ["malformed", "Malformed bodies and hostile files", "", "malformed bodies"],
        ["concurrency", "Forty sessions at once", "", "forty sessions"],
        ["outage", "A provider made unreachable", "Core42 or Foundry", "and a provider"]];
      let rows = "", dots = "", total = 0;
      for (const [id, name, note, phrase] of fams) {
        const [ok, n] = (A.by[id] || "0/0").split("/").map(Number);
        const at = cue(scene, phrase);
        rows += `<div class="fam a-up" data-at="${at - 0.2}"><div><b>${name}</b>${note ? `<small>${note}</small>` : ""}</div><div class="n num">${ok}/${n}</div>
          <div class="meter"><i data-w="${(100 * ok) / n}" data-at="${at}" data-dur="1.1"></i></div></div>`;
        for (let k = 0; k < n; k++) dots += `<i style="--at:${(at + 0.1 + (1.0 * k) / n).toFixed(2)}s"></i>`;
        total += n;
      }
      $("[data-fill=families]", scene.el).innerHTML = rows;
      $("[data-fill=dots]", scene.el).innerHTML = dots;
      $("[data-fill=advcases]", scene.el).textContent = `${total} cases`;
      $("[data-fill=advcount]", scene.el).dataset.count = A.passed;
      $("[data-fill=advof]", scene.el).textContent = ` / ${total} passed`;
      $("[data-fill=advrun]", scene.el).textContent = `results/adversarial/${A.run}.json · real models${A.minutes ? ` · ${A.minutes} min` : ""}`;
    },
    s14_recovery(scene) {
      const R = runs("recovery");
      const all = R.flatMap((r) => r.lines);
      const find = (re) => (all.map((l) => l.match(re)).find(Boolean) || [])[1] || "";
      $("[data-fill=backup]", scene.el).textContent = `AES-256-GCM · ${group(find(/(\d+) bytes encrypted/))} bytes`;
      $("[data-fill=restore]", scene.el).textContent = `SHA-256 matches · integrity check ${find(/integrity_check\s+(\w+)/)} · row counts match`;
      $("[data-fill=events]", scene.el).dataset.count = find(/valid over (\d+) events/);
      $("[data-fill=drill]", scene.el).textContent = `drill ${find(/^result\s+(\w+)/)}`;
      const list = (R.find((r) => /release\.py list/.test(r.cmd)) || { lines: [] }).lines.map((l) => l.trim().split(/\s+/));
      $("[data-fill=rellist]", scene.el).innerHTML = list.map((p, i) => {
        const current = p[0] === "*", id = current ? p[1] : p[0], rest = current ? p.slice(2) : p.slice(1);
        return `<div class="rel a-up${current ? " cur" : ""}" data-at="Releases are signed" style="--i:${i};display:flex;justify-content:space-between;font-size:15px;padding:12px 14px;white-space:nowrap"><b>${id}${current ? " · running" : ""}</b><span class="dimtext">${esc(rest[0].slice(0, 16).replace("T", " "))} · ${esc(rest[2] || "")}</span></div>`;
      }).join("");
      const crash = (R.find((r) => /crash-recovery/.test(r.cmd)) || { lines: [] }).lines;
      const a = cue(scene, "a gateway killed"), b = scene.dur - 2.2;
      $("[data-fill=crash]", scene.el).innerHTML = crash.map((l, i) =>
        `<div class="a-up" data-at="${(a + ((b - a) * i) / Math.max(1, crash.length - 1)).toFixed(2)}" style="display:flex;gap:11px;--dur:.4s"><span class="${/^PASS/.test(l) ? "tick" : "bad"}" style="width:20px;height:20px;margin-top:2px;flex:none"></span><span>${esc(l.replace(/^(PASS|FAIL)\s+/, ""))}</span></div>`).join("");
      $("[data-fill=crashn]", scene.el).dataset.count = crash.filter((l) => /^PASS/.test(l)).length;
      $("[data-fill=crashof]", scene.el).textContent = ` / ${crash.length}`;
    },
    s15_tests(scene) {
      const run = runs("check")[0] || { cmd: "make check", lines: [] };
      const lines = run.lines.filter((l) => !/annotation-unchecked|^\s*$/.test(l));
      const passed = (lines.map((l) => l.match(/(\d+) passed/)).find(Boolean) || [0, 0])[1];
      $("[data-fill=passed]", scene.el).dataset.count = passed;
      const entries = [[0.8, run.cmd, true], ...spread(lines, 1.5, cue(scene, "The same gate") - 0.6)];
      const ci = runs("ci");
      const view = ci.find((r) => /run view/.test(r.cmd)) || { cmd: "", lines: [] };
      const jobs = view.lines.map((l) => l.match(/^✓ (\w+) in (\S+)/)).filter(Boolean);
      $("[data-fill=cijobs]", scene.el).innerHTML = jobs.map((m, i) =>
        `<span class="job a-pop" data-at="The same gate" style="--i:${i + 1}"><span class="tick"></span>${m[1]} <span class="dimtext" style="font-weight:500">${m[2]}</span></span>`).join("");
      $("[data-fill=cirun]", scene.el).textContent = `run ${(view.cmd.match(/\d{6,}/) || [""])[0]} · success · captured ${captured("ci")}`;
      return buildTerm($("[data-term=check]", scene.el), `make check · real output (${Math.round(run.secs)} s), shown faster`, entries, 82);
    },
  };

  // --- set-up ---------------------------------------------------------------------------------------
  const stage = $("#stage");
  const bgAnimations = () => $("#bg").getAnimations({ subtree: true });
  F.scenes.forEach((scene, index) => {
    const node = document.getElementById(scene.id);
    scene.el = node;
    scene.index = index;
    scene.ticks = [];
    node.style.setProperty("--end", scene.dur + "s");
    if (LIVE[scene.id]) {
      const tick = buildLive(scene);
      if (tick) scene.ticks.push(tick);
    }
    const more = SETUP[scene.id] && SETUP[scene.id](scene);
    if (more) scene.ticks.push(...[].concat(more));
    for (const e of $$("[data-at]", node)) e.style.setProperty("--at", cue(scene, e.dataset.at).toFixed(3) + "s");
    for (const e of $$("[data-out]", node)) e.style.setProperty("--out", cue(scene, e.dataset.out).toFixed(3) + "s");
    for (const e of $$("[data-det]", node)) e.style.setProperty("--det", cue(scene, e.dataset.det).toFixed(3) + "s");
    const counters = $$("[data-count]", node).map((e) => ({
      e, to: parseFloat(e.dataset.count || "0"), from: parseFloat(e.dataset.from || "0"), dp: parseInt(e.dataset.dp || "0", 10),
      at: cue(scene, e.dataset.at || "0"), dur: e.dataset.until ? null : parseFloat(e.dataset.dur || "1.2"),
      until: e.dataset.until ? cue(scene, e.dataset.until) : 0,
    }));
    const bars = $$("[data-w]", node).map((e) => ({ e, to: parseFloat(e.dataset.w), at: cue(scene, e.dataset.at || "0"), dur: parseFloat(e.dataset.dur || "1.2") }));
    if (counters.length || bars.length)
      scene.ticks.push((t) => {
        for (const c of counters) {
          const p = out(clamp((t - c.at) / (c.dur || Math.max(0.3, c.until - c.at))));
          const v = c.from + (c.to - c.from) * (c.dur ? p : clamp((t - c.at) / Math.max(0.3, c.until - c.at)));
          c.e.textContent = c.dp ? v.toFixed(c.dp) : group(Math.round(v));
        }
        for (const b of bars) b.e.style.width = b.to * out(clamp((t - b.at) / b.dur)) + "%";
      });
  });
  $("#build").textContent = `release ${F.release}`;
  const progress = $("#progress"), fill = $("#progress i");
  for (const scene of F.scenes.slice(1)) {
    const mark = el("u");
    mark.style.left = (100 * scene.start) / F.total + "%";
    progress.append(mark);
  }

  // --- captions -------------------------------------------------------------------------------------
  const caption = $("#caption p");
  let captionKey = "";
  function captions(scene, t) {
    const said = t - F.lead, words = scene.words;
    let line = null;
    for (const l of scene.lines) if (words[l[0]][1] - 0.15 <= said) line = l;
    if (!line || said > words[words.length - 1][2] + 0.7) {
      caption.style.opacity = 0;
      return;
    }
    const id = scene.id + line[0];
    if (id !== captionKey) {
      captionKey = id;
      caption.innerHTML = words.slice(line[0], line[1]).map((w) => `<span>${esc(w[0])}</span>`).join(" ");
    }
    caption.style.opacity = 1;
    [...caption.children].forEach((span, i) => {
      const w = words[line[0] + i];
      span.className = said >= w[2] ? "said" : said >= w[1] - 0.04 ? "now" : "";
    });
  }

  // --- one frame ------------------------------------------------------------------------------------
  let current = null;
  window.seek = async (frame) => {
    const t = frame / F.fps;
    let scene = F.scenes[F.scenes.length - 1];
    for (const s of F.scenes)
      if (t < s.start + s.dur - 1e-6) {
        scene = s;
        break;
      }
    if (scene !== current) {
      if (current) current.el.classList.remove("on");
      scene.el.classList.add("on");
      current = scene;
    }
    const local = t - scene.start;
    for (const a of bgAnimations()) a.currentTime = t * 1000;
    for (const a of scene.el.getAnimations({ subtree: true })) a.currentTime = local * 1000;
    pending = [];
    for (const tick of scene.ticks) tick(local);
    $("#chapter b").textContent = `${String(scene.index + 1).padStart(2, "0")} / ${F.scenes.length}`;
    $("#chapter span").textContent = scene.title;
    fill.style.width = (100 * t) / F.total + "%";
    captions(scene, local);
    await Promise.all(pending);
    return window.FILM_ERRORS.length;
  };
  window.filmReady = document.fonts.ready.then(() => Promise.all($$("img[src]", stage).map((i) => i.decode().catch(() => {}))));
  // Opened by hand: play it. ?t=seconds starts there; render.py calls seek itself.
  if (!/render/.test(location.search)) {
    const from = parseFloat(new URLSearchParams(location.search).get("t") || "0"), began = performance.now();
    const loop = () => {
      window.seek(Math.min(Math.round((from + (performance.now() - began) / 1000) * F.fps), Math.round(F.total * F.fps) - 1));
      requestAnimationFrame(loop);
    };
    window.filmReady.then(loop);
  }
})();
