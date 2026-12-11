"""Draw the final architecture diagram of the deployed system as a hand-laid SVG.

    python docs/diagrams/architecture.py            # writes docs/diagrams/architecture.svg
    make diagrams                                   # this, then PNG with rsvg-convert

Mermaid lays the detailed diagrams of docs/ARCHITECTURE.md out automatically, which is fine on
GitHub but unreadable on one printed page. This figure is the one-page view: components and
their ports, the interfaces between them (I1 to I7 of the architecture document), what each arrow
carries (plaintext, masked text or content-free telemetry), and the deployment environment
(host processes, state on disk, the two Compose stacks, the managed endpoints and the CI gate).
Coordinates are in SVG pixels on a 1400 x 950 canvas; edit the calls in ``draw`` to change it.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

W, H = 1400, 950
FONT = "Helvetica, Arial, sans-serif"
INK = "#0f172a"
PLAIN = "#334155"  # plaintext that stays on the host
MASKED = "#15803d"  # masked text leaving the host
OUT = "#b91c1c"  # plaintext leaving the host
META = "#64748b"  # content-free telemetry and control


class Svg:
    """Collects SVG elements; boxes and arrows are the only shapes the figure needs."""

    def __init__(self) -> None:
        """Start with the arrowhead markers, one per line colour."""
        self.parts: list[str] = []
        heads = "".join(
            f'<marker id="a{c[1:]}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
            f'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>'
            for c in (PLAIN, MASKED, OUT, META)
        )
        self.parts.append(f"<defs>{heads}</defs>")
        self.parts.append(f'<rect width="{W}" height="{H}" fill="#ffffff"/>')

    def text(
        self,
        x: float,
        y: float,
        s: str,
        size: float = 11.5,
        weight: str = "400",
        fill: str = INK,
        anchor: str = "start",
    ) -> None:
        """One line of text."""
        self.parts.append(
            f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}">{escape(s)}</text>'
        )

    def panel(self, x: float, y: float, w: float, h: float, title: str, fill: str, stroke: str, dash: str = "") -> None:
        """A titled region that holds other boxes."""
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" stroke="{stroke}" '
            f'stroke-width="1.4"{d}/>'
        )
        self.text(x + 10, y + 17, title, 12, "700")

    def box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        lines: list[str],
        fill: str = "#ffffff",
        stroke: str = "#475569",
        centre: bool = True,
    ) -> None:
        """A component: a bold title and a few short lines."""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="{fill}" stroke="{stroke}" '
            f'stroke-width="1.1"/>'
        )
        tx, anchor = (x + w / 2, "middle") if centre else (x + 8, "start")
        self.text(tx, y + 15, title, 11.5, "700", anchor=anchor)
        for i, line in enumerate(lines):
            self.text(tx, y + 29 + i * 13.5, line, 10.5, anchor=anchor)

    def arrow(
        self,
        pts: list[tuple[float, float]],
        colour: str = PLAIN,
        dash: str = "",
        label: str = "",
        at: tuple[float, float] | None = None,
        both: bool = False,
        anchor: str = "middle",
    ) -> None:
        """A polyline with an arrowhead, and an optional label at ``at``."""
        d = f' stroke-dasharray="{dash}"' if dash else ""
        start = f' marker-start="url(#a{colour[1:]})"' if both else ""
        path = " ".join(f"{x},{y}" for x, y in pts)
        self.parts.append(
            f'<polyline points="{path}" fill="none" stroke="{colour}" stroke-width="1.6"{d} '
            f'marker-end="url(#a{colour[1:]})"{start}/>'
        )
        if label and at:
            for i, line in enumerate(label.split("\n")):
                self.text(at[0], at[1] + i * 12, line, 10, "600", colour, anchor)

    def render(self) -> str:
        """The finished document."""
        body = "\n".join(self.parts)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">\n{body}\n</svg>\n'
        )


def draw() -> str:
    """Lay the figure out: one long list of drawing calls, no logic."""
    s = Svg()
    s.text(12, 24, "Secure Hermes: final architecture of the deployed system (build of 11 December 2026)", 16, "700")
    s.text(
        12,
        41,
        "Components and ports, interfaces I1 to I7, what each arrow carries, and the deployment environment",
        11.5,
        fill=META,
    )

    # Users
    s.box(8, 150, 96, 62, "Users", ["browser on", "the host"], "#f1f5f9")

    # Host and trust boundary
    s.panel(
        118,
        52,
        932,
        886,
        "Deployment host and trust boundary: one MacBook Pro (Apple M4 Max, 36 GB, macOS) · "
        "every listener on 127.0.0.1 · started by make up",
        "#f8fafc",
        "#0f172a",
        "7 4",
    )

    # Front ends
    s.box(
        132,
        92,
        152,
        96,
        "Open WebUI 0.13.5  :8090",
        ["accounts · roles · chats", "Secure Hermes pipe", "Sovereign toggle · review", "no provider key"],
    )
    s.box(
        132,
        222,
        152,
        84,
        "sh-portal  :8080",
        ["classic page + service API", "session per user and chat", "no provider key"],
    )
    # Agent
    s.box(
        312,
        92,
        166,
        96,
        "Hermes Agent v0.14.0  :8642",
        ["agent loop · file tools", "terminal, web, code: off", "pinned commit, isolated home", "no provider key"],
    )
    s.box(312, 222, 166, 40, "MCP secure_docs", ["read_document (path-checked)"])
    s.box(312, 270, 166, 40, "MCP secure_files", ["make_file: docx pdf xlsx pptx html"])
    s.box(312, 318, 166, 40, "var/workspace", ["agent-written files, real values"], "#f1f5f9")

    # Gateway
    s.panel(504, 74, 392, 408, "Secure Hermes gateway  :8787  ·  one FastAPI process (ADR-8)", "#eef2ff", "#4338ca")
    stages = [
        ("1  sessions.py · admission.py", "key → session · 32 in flight · 120 calls/min/user"),
        ("2  attachments/ (sh-docs)", "file → text in a sandboxed worker · labels · OCR"),
        ("3  sanitizer/", "rules · dictionaries · GLiNER · level + residual spans"),
        ("4  policy.py", "level → lane and tools · signed policy.json"),
        ("5  masking.py · vault.py", "typed tokens · AES-256-GCM per session, in memory"),
        ("6  guard.py", "vault match + rescan · kill switch"),
        ("7  egress.py", "masked payload built from scratch · retries · fallback"),
        ("8  restore.py", "tokens → real values, streaming-safe"),
    ]
    for i, (title, detail) in enumerate(stages):
        s.box(516, 100 + i * 46, 262, 40, title, [detail], centre=False)
    for i in range(len(stages) - 1):
        s.arrow([(530, 140 + i * 46), (530, 146 + i * 46)], PLAIN)
    s.box(790, 100, 96, 76, "audit.py", ["SQLite", "content-free", "hash chain"], "#f1f5f9")
    s.box(790, 186, 96, 76, "retention.py", ["vault, uploads 24 h", "audit 30 days"], "#f1f5f9")
    s.box(790, 272, 96, 100, "operations", ["/healthz", "/readyz", "/metrics", "tracing.py"], "#f1f5f9")

    # On-device model
    s.box(
        904,
        414,
        140,
        70,
        "llama-server  :8089",
        ["Qwen3.5-9B Q4, on device", "Sovereign + fail-closed turns;", "local-answer fallback"],
        "#ecfdf5",
        "#15803d",
    )

    # External endpoints
    s.panel(1070, 52, 322, 346, "Managed model endpoints, UAE · HTTPS", "#fff7ed", "#c2410c")
    s.box(
        1082,
        80,
        298,
        104,
        "Core42 (UAE sovereign cloud)",
        [
            "local-lane stand-in (ADR-6)",
            "gpt-4o: level, residual spans, log-probs,",
            "text of images and scans",
            "receives PLAINTEXT of the new content",
        ],
    )
    s.box(
        1082,
        200,
        298,
        186,
        "Azure AI Foundry, UAE North",
        [
            "",
            "gpt-6.1-sol · Responses API",
            "cloud lane: MASKED text only (ADR-7)",
            "",
            "gpt-5.6-sol · Chat Completions",
            "masked fallback for the cloud lane",
            "",
            "gpt-5.6-sol",
            "local answers of Secret turns only:",
            "PLAINTEXT (ADR-40, ADR-41)",
        ],
    )

    # Request path
    s.arrow([(104, 168), (132, 150)], PLAIN)
    s.arrow([(104, 196), (118, 240), (132, 252)], PLAIN)
    s.text(60, 232, "I1 HTTP", 10, "600", PLAIN, "middle")
    s.text(60, 244, "+ SSE", 10, "600", PLAIN, "middle")
    s.arrow([(208, 188), (208, 222)], PLAIN, label="service API", at=(214, 209), anchor="start")
    s.arrow([(284, 240), (298, 240), (298, 150), (312, 150)], PLAIN, label="I3", at=(288, 200), anchor="end")
    s.arrow([(478, 126), (516, 126)], PLAIN, label="I4", at=(497, 120))
    s.arrow(
        [(284, 290), (294, 290), (294, 372), (492, 372), (492, 166), (516, 166)],
        PLAIN,
        "3 2",
        label="I2 uploads",
        at=(398, 384),
    )
    s.arrow([(395, 188), (395, 222)], PLAIN, both=True)
    s.arrow([(395, 310), (395, 318)], PLAIN)

    # Model calls
    s.arrow(
        [(778, 212), (784, 212), (784, 181), (1058, 181), (1058, 132), (1082, 132)],
        OUT,
        label="I6 plaintext:\nlevel, spans, images",
        at=(978, 154),
    )
    s.arrow([(778, 383), (1050, 383), (1050, 262), (1082, 262)], MASKED, label="I7 masked text", at=(970, 377))
    s.arrow([(896, 392), (1064, 392), (1064, 360), (1082, 360)], OUT, label="Secret answers, plaintext", at=(972, 405))
    s.arrow([(778, 446), (904, 446)], PLAIN, label="loopback", at=(841, 440))

    # State on disk
    s.panel(132, 512, 300, 188, "State on disk (never committed)", "#f1f5f9", "#475569")
    for i, line in enumerate(
        [
            "var/dev.db: content-free audit, 30 days",
            "var/uploads: 24 h · var/workspace: 30 days",
            "var/backups: encrypted, daily, newest 14",
            "var/releases: signed manifests",
            "var/keys: release and backup keys, 0600",
            "models/: Qwen GGUF; GLiNER, Whisper: HF cache",
            ".env: provider keys, read by the gateway only",
        ]
    ):
        s.text(144, 552 + i * 20.5, line, 10.8)

    # Release and recovery
    s.panel(132, 714, 300, 212, "Release, rollback and recovery", "#f1f5f9", "#475569")
    for i, line in enumerate(
        [
            "make release: signed manifest of code,",
            "   locks, config and model files",
            "make deploy RELEASE=id: verify, then",
            "   roll back or forward",
            "make backup · make restore-drill",
            "crash recovery of in-flight turns at start",
            "config/policy.json: two signatures (ADR-37)",
            "kill switch: kept across restarts, admin reset",
        ]
    ):
        s.text(144, 754 + i * 20.5, line, 10.8)

    # Observability
    obs = "Observability: docker-compose.observability.yml (make obs-up) · images pinned by digest"
    s.panel(446, 512, 594, 188, obs, "#f1f5f9", "#475569")
    s.box(460, 544, 128, 58, "OTel Collector :4318", ["attribute allowlist,", "drops any text"])
    s.box(460, 632, 128, 40, "Tempo · Loki", ["traces · logs"])
    s.box(624, 544, 128, 58, "Prometheus :9090", ["18 alert rules (§K)", "blackbox probes"])
    s.box(624, 632, 128, 40, "Alertmanager :9093", ["routes alerts"])
    s.box(812, 556, 150, 58, "Grafana :3000", ["SLO dashboard", "traces · logs · metrics"])
    s.arrow([(524, 602), (524, 632)], META)
    s.arrow([(688, 602), (688, 632)], META)
    s.arrow([(752, 573), (812, 580)], META)
    s.arrow([(524, 672), (524, 686), (790, 686), (790, 600), (812, 600)], META)
    s.arrow([(524, 482), (524, 544)], META, "4 3", label="OTLP traces, logs", at=(531, 502), anchor="start")
    s.arrow([(688, 544), (688, 482)], META, "4 3", label="scrapes /metrics", at=(695, 502), anchor="start")
    s.text(812, 640, "one alert per reliability row of", 10.5, fill=META)
    s.text(812, 654, "the architecture document (§K);", 10.5, fill=META)
    s.text(812, 668, "no request value is stored", 10.5, fill=META)

    # Container option
    ctr = "Container option: Dockerfile + docker-compose.yml (make docker) · run live, 28 / 28 checks"
    s.panel(446, 714, 594, 212, ctr, "#f1f5f9", "#475569")
    s.box(
        460,
        744,
        250,
        104,
        "sh-gateway container",
        [
            "base image pinned by digest · hashed lock",
            "GLiNER + Whisper baked in, offline",
            "non-root · read-only root · no capabilities",
            "network app: internal, no route out",
            "restart: unless-stopped",
        ],
    )
    s.box(
        770,
        744,
        256,
        104,
        "egress-proxy container",
        [
            "same image, other entry point",
            "CONNECT allowlist: Core42, Foundry",
            "and the device model only",
            "publishes 127.0.0.1:8787",
            "the gateway's only way out (ADR-39)",
        ],
    )
    s.arrow([(710, 796), (770, 796)], PLAIN, label="proxy", at=(740, 790))
    s.text(
        460,
        872,
        "Hermes, the portal and Open WebUI stay host processes in both options. Per-user runtime",
        10.5,
        fill=META,
    )
    s.text(
        460,
        886,
        "containers, Keycloak SSO, OpenBao and the GPU host of the architecture document are not",
        10.5,
        fill=META,
    )
    s.text(460, 900, "built (docs/TRACEABILITY.md).", 10.5, fill=META)
    s.arrow([(1026, 796), (1056, 796), (1056, 610), (1110, 610), (1110, 398)], META, "5 3")
    s.text(1120, 500, "container option: the same three", 10, "600", META)
    s.text(1120, 512, "model routes, TLS, through the", 10, "600", META)
    s.text(1120, 524, "proxy's allowlist only", 10, "600", META)

    # CI
    s.panel(1070, 640, 322, 122, "GitHub Actions gate, every push", "#f1f5f9", "#475569")
    for i, line in enumerate(
        [
            "ruff · actionlint · mypy",
            "offline tests with coverage (property, contract)",
            "Semgrep · gitleaks · CVE scan of both locks",
            "CycloneDX SBOM · actions pinned by commit",
        ]
    ):
        s.text(1082, 682 + i * 19, line, 10.8)

    # Legend
    s.panel(1070, 776, 322, 150, "What an arrow carries", "#ffffff", "#94a3b8")
    for i, (colour, dash, label) in enumerate(
        [
            (PLAIN, "", "plaintext, inside the host"),
            (OUT, "", "plaintext to a managed UAE endpoint"),
            (MASKED, "", "masked text: typed tokens, no values"),
            (META, "4 3", "content-free telemetry and control"),
        ]
    ):
        y = 812 + i * 24
        s.arrow([(1084, y), (1134, y)], colour, dash)
        s.text(1144, y + 4, label, 10.8)
    s.text(1084, 914, "I1 to I7: interfaces of §C (I5 is an in-process call)", 10, fill=META)
    return s.render()


if __name__ == "__main__":
    out = Path(__file__).with_name("architecture.svg")
    out.write_text(draw(), encoding="utf-8")
    print(f"wrote {out}")
