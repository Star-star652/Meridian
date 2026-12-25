"""Delivery defaults to replay. Remote access requires --live and a separate ledger."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import statistics
import time
from datetime import datetime, timezone

import httpx
from dotenv import dotenv_values
from evaluate import ROOT, arms, tasks, ds, evaluate, summarize

HERE = Path(__file__).resolve().parent
LIMIT = 60
SPEC = [HERE/"cases.py", HERE/"evaluate.py", ROOT/"ambient_calendar_course/ambient_calendar/deepseek.py",
        ROOT/"ambient_calendar_course/ambient_calendar/service.py", ROOT/"macos/memory_link.py",
        ROOT/"personal_memory/recall.py", ROOT/"personal_memory/store.py"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint():
    return {str(p.relative_to(ROOT)):digest(p.read_bytes()) for p in SPEC}


def request_hash(payload):
    # Same encoding, system prompt, model and field order as the calendar client.
    return digest((ds.MODEL+"\n"+ds.PROMPT+"\n"+json.dumps(payload, ensure_ascii=False)).encode())


def schedule():
    requests, index = {}, {}
    for number, case in enumerate(tasks(), 1):
        variants = list(arms(case).items())
        if number % 2 == 0:
            variants.reverse()
        seen = {}
        for arm, payload in variants:
            ref = seen.setdefault(request_hash(payload), case["id"]+"-"+arm)
            index[(case["id"], arm)] = ref
            requests.setdefault(ref, payload)
    assert len(requests) <= LIMIT
    return requests, index


def save(path, obj):
    tmp = path.with_suffix(".writing")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def timeline():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Meter:
    """One physical POST per reserved slot. Never retain transport headers or body."""
    def __init__(self, client):
        self.client = client
        self.sent = False
        self.info = {}

    def post(self, url, **kwargs):
        if self.sent or url != "https://api.deepseek.com/chat/completions":
            raise ValueError("Only one call to the fixed chat endpoint is allowed")
        self.sent = True
        response = self.client.post(url, **kwargs)
        self.info["http"] = response.status_code
        if response.status_code == 200:
            try:
                parsed = response.json()
                self.info["model"] = parsed.get("model", ds.MODEL)
                usage = parsed.get("usage", {})
                self.info["tokens"] = {k:v for k,v in usage.items() if k in
                    ("prompt_tokens","completion_tokens","total_tokens") and type(v) is int}
            except (ValueError, AttributeError):
                pass
        return response


def collect(ledger, requests):
    assert ds.MODEL=="deepseek-flash" and ds.ENDPOINT=="https://api.deepseek.com/chat/completions"
    path = ROOT/"secrets/deepseek.env"
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise SystemExit("Use the project's existing, owner-only DeepSeek key file")
    key = dotenv_values(path, interpolate=False).get("DEEPSEEK_API_KEY")
    if not key or not key.isascii() or any(c.isspace() for c in key):
        raise SystemExit("The configured API key is unavailable")
    socket.getaddrinfo("api.deepseek.com",443,type=socket.SOCK_STREAM)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = json.loads(ledger.read_text()) if ledger.exists() else dict(
            created=timeline(), model=ds.MODEL, cap=LIMIT, hashes=fingerprint(),
            requests={r:request_hash(p) for r,p in requests.items()}, responses={})
        if record["requests"] != {r:request_hash(p) for r,p in requests.items()} or record["hashes"]!=fingerprint():
            raise SystemExit("Ledger and fixed test specification mismatch")
        replies = record["responses"]
        if len(replies) > LIMIT or not set(replies) <= set(requests):
            raise SystemExit("Invalid ledger")
        with httpx.Client(trust_env=False,timeout=18,follow_redirects=False,
                          transport=httpx.HTTPTransport(retries=0,trust_env=False)) as client:
            failures = 0
            for ref, payload in requests.items():
                if ref in replies:
                    continue
                if len(replies)>=LIMIT:
                    raise SystemExit("Request ceiling reached")
                entry = dict(at=timeline(), plan={"error":"Unfinished call, do not retry"})
                replies[ref] = entry
                save(ledger,record)  # Count even an interrupted or failed POST.
                meter = Meter(client)
                start = time.monotonic()
                plan = ds.completion(meter,key,payload)
                elapsed = round((time.monotonic()-start)*1000)
                entry.update(meter.info, plan=plan, elapsed_ms=elapsed)
                save(ledger,record)
                failed = "error" in plan
                print(len(replies),ref,meter.info.get("http","network"),elapsed,
                      "error" if failed else "ok",flush=True)
                failures = failures+1 if failed else 0
                if meter.info.get("http") in (400,401,402,403,404,429) or failures>=2:
                    raise SystemExit("Stopped on provider or transport error. All attempts count.")
    return record


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",type=Path,metavar="NEW_OR_RESUMABLE_LEDGER")
    parser.add_argument("--replay",type=Path,default=HERE/"responses.json")
    parser.add_argument("--out",type=Path,help="Write scored cases to a separate file")
    parser.add_argument("--check",action="store_true",help="Validate fixtures without reading model replies")
    args=parser.parse_args()
    requests, index=schedule()
    print(f"{len(list(tasks()))} scenarios, {len(index)} evaluations, {len(requests)} unique requests",flush=True)
    if args.check:
        return
    if args.live:
        if args.live.resolve() == (HERE/"responses.json").resolve():
            raise SystemExit("Keep the supplied responses unchanged. Use a new ledger.")
        record=collect(args.live,requests)
    else:
        record=json.loads(args.replay.read_text())
    if record["hashes"] != fingerprint():
        print("Warning: source hashes differ from the recorded trial.")
    def stored(case,arm,payload):
        ref=index[(case["id"],arm)]
        if record["requests"].get(ref)!=request_hash(payload):
            raise ValueError("Unexpected request on replay: "+ref)
        return ref,record["responses"][ref]["plan"]
    results=evaluate(stored)
    summarize(results)
    valid=[x["elapsed_ms"] for x in record["responses"].values() if "error" not in x["plan"]]
    if valid:
        print(f"Valid replies {len(valid)}. Median {statistics.median(valid)} ms. "
              f"Nearest-rank p95 {sorted(valid)[(95*len(valid)-1)//100]} ms.")
    if args.out:
        if args.out.resolve() in {args.replay.resolve(), (args.live or args.replay).resolve()}:
            raise SystemExit("The output would overwrite responses")
        save(args.out, results)
    elif not args.live and args.replay==HERE/"responses.json":
        if results!=json.loads((HERE/"results.json").read_text()):
            raise SystemExit("Scored outcomes differ from the original run")
        print("Every saved verdict reproduced. No network calls.")


if __name__=="__main__":
    main()
