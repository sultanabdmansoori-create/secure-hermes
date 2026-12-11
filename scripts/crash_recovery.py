#!/usr/bin/env python3
"""Live crash-recovery drill (``make crash-drill``): kill a gateway mid-stream, restart it, check the record.

The offline tests of crash recovery (tests/test_review_and_recovery.py) write the interrupted states
into a database by hand. This drill does it to a real process:

1. starts its own gateway (gateway A) on a spare port with its own keys and a fresh temporary
   folder for the database, uploads, workspace and parse workers, and waits for ``/readyz``;
2. sends one streamed chat completion (a synthetic procurement memo, so the turn is masked and goes
   to the cloud lane), reads the first chunk that carries text, and kills the process with SIGKILL
   while the stream is open;
3. reads a copy of the database files as the kill left them: the request must be in a
   non-terminal state;
4. starts gateway B on the same folder and checks that the request now ends ``CRASHED``, that the
   audit hash chain verifies (the operator's export endpoint, then ``AuditStore.verify_chain`` on
   the files), and that a retry of the turn on the same session is answered (200) and linked to
   the crashed attempt;
5. reports the time from process start to ``/readyz`` ready (the recovery time).

It never touches the stack ``make up`` started: another port, no on-device model, no tracing, and
no file under ``var/``. The provider keys reach the spawned gateway the way they reach any gateway
(it reads ``.env`` itself); this script neither reads nor prints them. All data is synthetic.
The result goes to results/crash-recovery-<date>.json; the exit status is 0 only if every check passed.

    .venv/bin/python scripts/crash_recovery.py
    .venv/bin/python scripts/crash_recovery.py --port 8798 --out results/crash-recovery-test.json
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secure_hermes.audit import TERMINAL_STATES, AuditStore  # noqa: E402

DEFAULT_PORT = 8797
# The ports of the stack `make up` starts (Open WebUI, Caddy, gateway, Hermes, device model): never used here.
STACK_PORTS = {8080, 8090, 8787, 8642, 8089}
READY_TIMEOUT_S = 240.0
MEMO = (
    "Memo (synthetic test data): The Northern Harbour Works Authority awarded the contract for Project Silver "
    "Heron to Falcon Ridge Contracting for AED 37,912,000, against Dune Crest Systems at AED 40,150,000. Mariam "
    "Al Ketbi, Director of Procurement, approved the award on 14 March 2027.\n\n"
    "Write a briefing of about 400 words for the audit committee: summarise the award, name the vendor, the "
    "amount and the approver, then list five follow-up questions and explain each one in two sentences."
)


class DrillError(RuntimeError):
    """The drill could not go on (a gateway did not start, the stream never opened...)."""


class Drill:
    """The throwaway gateway's environment, the processes started, and the checks made so far."""

    def __init__(self, port: int):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.tmp = tempfile.TemporaryDirectory(prefix="sh-crash-")
        self.dir = Path(self.tmp.name)
        (self.dir / "tmp").mkdir()
        self.db = self.dir / "audit.db"
        self.key, self.admin = (f"drill-{secrets.token_hex(16)}" for _ in range(2))
        self.env = {
            **os.environ,
            "SH_HOST": "127.0.0.1",
            "SH_PORT": str(port),
            "SH_DB_PATH": str(self.db),
            "SH_UPLOADS_DIR": str(self.dir / "uploads"),
            "SH_WORKSPACE_DIR": str(self.dir / "workspace"),
            "SH_DOC_JOBS_DB": str(self.dir / "documents.db"),
            "TMPDIR": str(self.dir / "tmp"),  # the parse workers' folders
            "SH_GATEWAY_KEYS": self.key,
            "SH_ADMIN_KEYS": self.admin,
            "SH_RELEASE_ID": "dev",
            "SH_OFFLINE": "0",  # the real models: a simulated stream is too short to interrupt
            # Nothing of the running stack is used or written: no device model, no collector, no
            # retention pass over Hermes's or Open WebUI's history, no backup.
            "SH_DEVICE_MODEL_URL": "",
            "SH_LOCAL_LANE": "core42",
            "SH_OTEL_ENDPOINT": "",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "",
            "SH_HERMES_STATE_DB": "off",
            "SH_WEBUI_DB": "off",
            "SH_BACKUP_EVERY_S": "0",
            "HF_HUB_OFFLINE": "1",
        }
        self.procs: list[subprocess.Popen] = []
        self.strays: set[int] = set()  # children of a killed gateway (parse workers), to check at the end
        self.checks: list[dict] = []

    def check(self, name: str, passed: bool, detail: str) -> bool:
        """Record one check and print its line."""
        self.checks.append({"check": name, "passed": bool(passed), "detail": detail})
        print(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}", flush=True)
        return bool(passed)

    def start(self, label: str) -> tuple[subprocess.Popen, float, dict]:
        """Start a gateway on the drill's folder; return it, the seconds from process start until
        ``/readyz`` answered ready, and that answer."""
        log = open(self.dir / f"gateway-{label}.log", "w")  # noqa: SIM115 - the child owns it from here
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [str(ROOT / ".venv" / "bin" / "secure-hermes")], env=self.env, cwd=ROOT, stdout=log, stderr=log
        )
        log.close()
        self.procs.append(proc)
        last = "no answer"
        with httpx.Client(timeout=5) as http:
            while time.perf_counter() - t0 < READY_TIMEOUT_S:
                if proc.poll() is not None:
                    raise DrillError(f"gateway {label} exited during start-up with status {proc.returncode}")
                try:
                    r = http.get(f"{self.base}/readyz")
                    if r.status_code == 200 and r.json().get("ready"):
                        return proc, time.perf_counter() - t0, r.json()
                    last = f"HTTP {r.status_code}"
                except httpx.HTTPError as exc:
                    last = type(exc).__name__
                time.sleep(0.2)
        raise DrillError(f"gateway {label} was not ready after {READY_TIMEOUT_S:.0f} s ({last})")

    def stop_all(self) -> list[int]:
        """End every process this drill started that still runs; returns the pids it had to end."""
        ended = []
        for proc in self.procs:
            if proc.poll() is None:
                ended.append(proc.pid)
                proc.terminate()
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
        for pid in sorted(self.strays):
            # Only a process that still names the drill's folder: a pid can be reused by another one.
            command = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
            if _alive(pid) and str(self.dir) in command.stdout:
                ended.append(pid)
                os.kill(pid, signal.SIGKILL)
        return ended


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # a pid reused by another user's process: not ours
        return False
    return True


def _descendants(pid: int) -> set[int]:
    """The pids of ``pid``'s children and their children (the gateway's parse workers)."""
    table = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=False).stdout
    children: dict[int, list[int]] = {}
    for line in table.splitlines():
        child, parent = (int(x) for x in line.split())
        children.setdefault(parent, []).append(child)
    found, todo = set(), [pid]
    while todo:
        for child in children.get(todo.pop(), []):
            if child not in found:
                found.add(child)
                todo.append(child)
    return found


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) != 0


def kill_mid_stream(drill: Drill, proc: subprocess.Popen, session: str, turn: str) -> dict:
    """Send the streamed turn, kill the gateway with SIGKILL at the first chunk that carries text,
    and keep reading: what the client saw, with the times."""
    seen: dict = {"status": None, "chunks_before_kill": 0, "buffered_chunks_read_after_kill": 0, "killed": False}
    seen.update({"saw_done": False, "saw_finish": False, "client_error": None})
    headers = {"Authorization": f"Bearer {drill.key}", "X-SH-Session": session, "X-SH-Turn": turn}
    body = {"model": "secure-hermes", "stream": True, "messages": [{"role": "user", "content": MEMO}]}
    t0 = time.perf_counter()
    try:
        with (
            httpx.Client(base_url=drill.base, timeout=httpx.Timeout(120, connect=5)) as http,
            http.stream("POST", "/v1/chat/completions", json=body, headers=headers) as r,
        ):
            seen.update(status=r.status_code, request_id=r.headers.get("x-sh-request-id"))
            seen.update(lane=r.headers.get("x-sh-lane"), level=r.headers.get("x-sh-level"))
            if r.status_code != 200:
                error = json.loads(r.read() or b"{}").get("error") or {}
                seen["error_code"] = error.get("code") if isinstance(error, dict) else None
                return seen
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    seen["saw_done"] = True
                    break
                choice = (json.loads(data).get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                seen["saw_finish"] = seen["saw_finish"] or bool(choice.get("finish_reason"))
                seen["buffered_chunks_read_after_kill" if seen["killed"] else "chunks_before_kill"] += 1
                kind = next((k for k in ("content", "reasoning_content") if delta.get(k)), None)
                if kind and not seen["killed"]:
                    seen.update(first_text_chunk=kind, first_text_chunk_s=time.perf_counter() - t0)
                    drill.strays |= _descendants(proc.pid)
                    seen["killed_at"] = time.time()
                    t_kill = time.perf_counter()
                    proc.send_signal(signal.SIGKILL)
                    proc.wait(timeout=10)
                    seen.update(killed=True, exit_status=proc.returncode)
    except httpx.TransportError as exc:  # the connection the dead process left behind
        seen["client_error"] = f"{type(exc).__name__}: {exc}"
    if seen["killed"]:
        seen["break_after_kill_ms"] = (time.perf_counter() - t_kill) * 1000
    return seen


def states_in_copy(drill: Drill, request_id: str) -> tuple[list[str], bool]:
    """The request's states and whether the audit chain verifies, read with the project's own
    ``AuditStore`` from a copy of the database files (so the files gateway B opens are as the kill
    left them)."""
    copy = drill.dir / "as-killed"
    copy.mkdir()
    for path in drill.dir.glob("audit.db*"):  # the database, its write-ahead log and its index
        shutil.copy2(path, copy / path.name)
    store = AuditStore(copy / "audit.db")
    try:
        return store.states(request_id), store.verify_chain()
    finally:
        store.close()


def export(http: httpx.Client, drill: Drill) -> tuple[list[dict], dict]:
    """The operator's audit export: the events and the trailer with ``chain_ok``."""
    r = http.get("/admin/audit/export", params={"limit": 1000}, headers={"Authorization": f"Bearer {drill.admin}"})
    r.raise_for_status()
    lines = [json.loads(line) for line in r.text.splitlines() if line.strip()]
    return lines[:-1], lines[-1]


def after_restart(drill: Drill, seen: dict, session: str, turn: str, timings: dict, b_started: float) -> dict:
    """The checks on gateway B: the request's terminal state, the metric, the audit chain, and a
    retry of the turn on the same session."""
    rid = seen["request_id"]
    client = {"Authorization": f"Bearer {drill.key}"}
    out: dict = {}
    with httpx.Client(base_url=drill.base, timeout=httpx.Timeout(120, connect=5)) as http:
        receipts = http.get(f"/admin/sessions/{session}/requests", headers=client).json().get("requests", [])
        record = next((r for r in receipts if r["request_id"] == rid), {})
        states, code = record.get("states") or [], record.get("error_code")
        out["states_after_restart"] = states
        drill.check(
            "after the restart the request ends CRASHED",
            bool(states) and states[-1] == "CRASHED" and code == "interrupted_after_egress",
            f"states {' > '.join(states) or 'none'}; error code {code}",
        )
        metrics = http.get("/metrics").text
        line = next((ln for ln in metrics.splitlines() if ln.startswith("sh_requests_recovered_total{")), "absent")
        drill.check(
            "gateway B counts one recovered request",
            line == 'sh_requests_recovered_total{stage="after_egress"} 1',
            line,
        )
        events, trailer = export(http, drill)
        crashed = [e for e in events if e["action"] == "state.CRASHED" and e["object_ref"] == rid]
        done = [e["detail"] for e in events if e["action"] == "recovery.done"]
        drill.check(
            "the recovery is in the audit log",
            len(crashed) == 1 and done == [{"requests": 1}],
            f"state.CRASHED events for the request: {len(crashed)}; recovery.done: {done}",
        )
        if crashed:
            timings["b_start_to_crashed_recorded_s"] = round(crashed[0]["ts"] - b_started, 2)
            timings["kill_to_crashed_recorded_s"] = round(crashed[0]["ts"] - seen["killed_at"], 2)
        drill.check(
            "the audit hash chain verifies on gateway B (operator export)",
            trailer.get("chain_ok") is True,
            f"chain_ok {trailer.get('chain_ok')} over {trailer.get('count')} events",
        )

        # The client's retry: the same turn id and messages, on the same session, not streamed.
        body = {"model": "secure-hermes", "messages": [{"role": "user", "content": MEMO}]}
        t0 = time.perf_counter()
        r = http.post("/v1/chat/completions", json=body, headers={**client, "X-SH-Session": session, "X-SH-Turn": turn})
        timings["retry_answer_s"] = round(time.perf_counter() - t0, 2)
        retry = r.headers.get("x-sh-request-id")
        answer = (r.json()["choices"][0]["message"].get("content") or "") if r.status_code == 200 else ""
        out["retry"] = {"request_id": retry, "status": r.status_code, "lane": r.headers.get("x-sh-lane")}
        out["retry"]["answer_words"] = len(answer.split())
        drill.check(
            "a new request on the same session succeeds after the restart",
            r.status_code == 200 and bool(answer.strip()),
            f"HTTP {r.status_code}, lane {r.headers.get('x-sh-lane')}, an answer of {len(answer.split())} words",
        )
        events, trailer = export(http, drill)
        resumed = [e["detail"] for e in events if e["action"] == "request.resumed" and e["object_ref"] == retry]
        compared = [
            e["detail"] for e in events if e["action"] == "request.payload_compared" and e["object_ref"] == retry
        ]
        out["retry"]["payload_compared"] = compared
        drill.check(
            "the retry is linked to the crashed attempt",
            resumed == [{"from": rid, "error_code": "interrupted_after_egress"}],
            f"request.resumed: {resumed}",
        )
        receipts = http.get(f"/admin/sessions/{session}/requests", headers=client).json().get("requests", [])
        last = {r["request_id"]: (r.get("states") or ["none"])[-1] for r in receipts}
        drill.check(
            "no request of the session is left open",
            len(last) == 2 and all(s in TERMINAL_STATES for s in last.values()),
            f"{len(last)} requests; last states {sorted(last.values())}",
        )
        out["chain_after_retry"] = trailer
    return out


def run(drill: Drill, result: dict) -> None:
    """The drill's steps in order; each check lands in ``drill.checks``."""
    timings, session, turn = result["timings"], f"crash-drill-{secrets.token_hex(4)}", f"turn-{secrets.token_hex(4)}"
    proc_a, secs, ready = drill.start("a")
    timings["gateway_a_start_to_ready_s"] = round(secs, 2)
    result["setup"].update(mode=ready.get("mode"), policy_version=ready["checks"].get("policy_version"))
    print(f"gateway A ready on :{drill.port} after {secs:.1f} s (mode {ready.get('mode')})", flush=True)

    seen = kill_mid_stream(drill, proc_a, session, turn)
    rid = seen.get("request_id")
    result["request"] = {k: seen.get(k) for k in ("request_id", "status", "lane", "level", "first_text_chunk")}
    result["request"].update(session=session, turn=turn)
    result["client"] = {
        k: seen.get(k)
        for k in ("chunks_before_kill", "buffered_chunks_read_after_kill", "saw_done", "saw_finish", "client_error")
    }
    if not seen["killed"]:
        raise DrillError(
            f"the stream gave no text chunk to interrupt (HTTP {seen['status']}, {seen.get('error_code')})"
        )
    timings["first_text_chunk_s"] = round(seen["first_text_chunk_s"], 2)
    timings["client_saw_break_after_kill_ms"] = round(seen["break_after_kill_ms"], 1)
    drill.check(
        "the turn was masked and streamed from the cloud lane",
        seen["lane"] == "cloud",
        f"lane {seen['lane']}, level {seen['level']}, first text chunk: {seen['first_text_chunk']}",
    )
    drill.check(
        "gateway A died by SIGKILL while the stream was open",
        seen["exit_status"] == -signal.SIGKILL and not seen["saw_done"] and not seen["saw_finish"],
        f"exit status {seen['exit_status']}; {seen['chunks_before_kill']} chunks read before the kill",
    )
    drill.check(
        "the client saw the stream break",
        not seen["saw_done"] and not seen["saw_finish"],
        f"{seen['client_error'] or 'the stream ended'} without a finish chunk or [DONE], "
        f"{seen['break_after_kill_ms']:.0f} ms after the kill",
    )

    states, chain_ok = states_in_copy(drill, rid)
    result["request"]["states_after_kill"] = states
    drill.check(
        "the request is on record as in flight after the kill",
        bool(states) and states[-1] not in TERMINAL_STATES,
        f"states {' > '.join(states) or 'none'} (terminal states: {', '.join(TERMINAL_STATES)})",
    )
    drill.check("the audit hash chain verifies on the files the kill left", chain_ok, f"verify_chain() {chain_ok}")

    b_started = time.time()
    proc_b, secs, _ = drill.start("b")
    timings["gateway_b_start_to_ready_s"] = round(secs, 2)
    timings["kill_to_ready_s"] = round(time.time() - seen["killed_at"], 2)
    timings["kill_to_restart_s"] = round(b_started - seen["killed_at"], 2)
    print(f"gateway B ready after {secs:.1f} s", flush=True)
    result.update(after_restart(drill, seen, session, turn, timings, b_started))
    result["request"]["states_after_restart"] = result.pop("states_after_restart")
    log = (drill.dir / "gateway-b.log").read_text(encoding="utf-8", errors="replace")
    result["gateway_b_logged_the_recovery"] = "recovered 1 request(s) a previous run left unfinished" in log

    proc_b.terminate()
    try:
        status = proc_b.wait(timeout=30)
    except subprocess.TimeoutExpired:
        status = None
    # uvicorn shuts down in order on SIGTERM (it logs the line below), then raises the signal again,
    # so an orderly stop exits with status -15, not 0.
    log = (drill.dir / "gateway-b.log").read_text(encoding="utf-8", errors="replace")
    orderly = status in (0, -signal.SIGTERM) and "Application shutdown complete" in log
    store = AuditStore(drill.db)
    try:
        final, chain_ok = store.states(rid), store.verify_chain()
    finally:
        store.close()
    drill.check(
        "after gateway B stopped, the database still says CRASHED and the chain verifies",
        orderly and final[-1:] == ["CRASHED"] and chain_ok,
        f"gateway B shut down in order on SIGTERM: {orderly} (exit status {status}); "
        f"last state {final[-1] if final else 'none'}; verify_chain() {chain_ok}",
    )


def main() -> int:
    """Run the drill, write the result file, and leave no process behind."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"a free port for the drill's gateway ({DEFAULT_PORT})"
    )
    ap.add_argument("--out", default="", help="result file (default results/crash-recovery-<date>.json)")
    args = ap.parse_args()
    if args.port in STACK_PORTS or not _port_free(args.port):
        print(f"port {args.port} is in use or belongs to the running stack; pick another with --port")
        return 2
    now = datetime.now().astimezone()
    out = Path(args.out) if args.out else ROOT / "results" / f"crash-recovery-{now.date().isoformat()}.json"
    drill = Drill(args.port)
    result: dict = {
        "drill": "crash recovery, live (make crash-drill)",
        "date": now.date().isoformat(),
        "started_at": now.astimezone(UTC).isoformat(timespec="seconds"),
        "what": [
            "gateway A started on its own port with its own keys and a fresh temporary folder (database, uploads, workspace)",
            "one streamed chat completion sent (a synthetic procurement memo); at the first chunk with text the gateway process was killed with SIGKILL",
            "the database files were copied as the kill left them and read with AuditStore",
            "gateway B started on the same folder; the request's state, the recovery metric and the audit chain were read from it",
            "the turn was retried on the same session with the same turn id, not streamed",
            "gateway B was stopped with SIGTERM and the database checked once more with AuditStore.verify_chain",
        ],
        "setup": {
            "port": args.port,
            "state": "a fresh temporary folder, removed at the end; nothing under var/ is read or written",
            "vault": "in the gateway's memory only (VaultStore): gateway B starts with no vault for the session",
            "models": "the real Core42 and Azure Foundry endpoints; no on-device model; tracing off",
            "release": "dev",
        },
        "timings": {},
    }
    try:
        run(drill, result)
    except (DrillError, httpx.HTTPError, OSError, KeyError, ValueError) as exc:
        drill.check("the drill ran to its end", False, f"{type(exc).__name__}: {exc}")
    finally:
        strays = sorted(drill.strays)
        time.sleep(1)
        result["children_of_the_killed_gateway"] = {
            "count": len(strays),
            "still_running_after_the_drill": sum(_alive(pid) for pid in strays),
        }
        result["processes_ended_in_cleanup"] = len(drill.stop_all())
        result["port_free_at_the_end"] = _port_free(args.port)
    result["checks"] = drill.checks
    result["passed"] = bool(drill.checks) and all(c["passed"] for c in drill.checks) and result["port_free_at_the_end"]
    text = json.dumps(result, indent=1, ensure_ascii=False)
    for private in (drill.key, drill.admin, drill.tmp.name, str(ROOT), str(Path.home())):  # never in a result file
        text = text.replace(private, "<removed>")
    drill.tmp.cleanup()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    passed = sum(c["passed"] for c in drill.checks)
    shown = out.relative_to(ROOT) if out.is_relative_to(ROOT) else out.name
    print(
        f"\n{'PASS' if result['passed'] else 'FAIL'}: {passed}/{len(drill.checks)} checks; timings {result['timings']}"
    )
    print(f"result written: {shown}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
