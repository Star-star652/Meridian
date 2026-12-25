"""Offline timing analysis. No API key, network, real calendar, or model process."""
import argparse
import json
import math
import platform
import random
import statistics
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from evaluate import LocalRecall, calendar, ds, memory_link, reminders, rows, score, tasks
from run import HERE, fingerprint, request_hash
from ambient_calendar import service as calendar_module

# Save the production clock and ID generators before making deterministic fixtures.
now, uuid = calendar_module.utc_now, calendar_module.uuid4
ARMS = {"R": ("recent", "ranked"), "M": ("off", "on")}
DURATIONS = (1000, 1500, 2000, 2500, 3000, 3500)
SOURCE = json.loads((HERE / "responses.json").read_text())
SCORES = {r["id"]: r["arms"] for r in json.loads((HERE / "results.json").read_text())
          if r["id"][0] in ARMS}


def stats(sample):
    ordered = sorted(sample)
    n = len(ordered)
    return {"n": n, "median_ms": round(statistics.median(ordered), 5),
            "p95_ms": round(ordered[math.ceil(.95*n)-1], 5)}


def live_summary():
    responses = SOURCE["responses"]
    assert len(responses) == 60 and len(SCORES) == 40
    assert all(v.get("http") == 200 and "error" not in v["plan"] for v in responses.values())
    output = {"all_requests": stats(v["elapsed_ms"] for v in responses.values())}
    for group in ("R", "M", "RM"):
        selected = [k for k in SCORES if k[0] in group]
        arms = {}
        for idx, label in enumerate(("control", "meridian")):
            entries = [SCORES[k][ARMS[k[0]][idx]] for k in selected]
            elapsed = [responses[r["response"]]["elapsed_ms"] for r in entries]
            arms[label] = {**stats(elapsed), "passed": sum(r["passed"] for r in entries),
                "passed_within_ms": {str(d): sum(t <= d and r["passed"] for t,r in zip(elapsed, entries))
                                     for d in DURATIONS}}
        arms["shared_replies"] = sum(len({v["response"] for v in SCORES[k].values()}) == 1 for k in selected)
        output[group] = arms
    return output


def timed(case, arm, channel):
    """Time prepare through commit. Fixture, reply copy and scoring stay outside the clock."""
    saved = SCORES[case["id"]][arm]
    ref = saved["response"]
    raw = deepcopy(SOURCE["responses"][ref]["plan"])
    observed = []
    def recorded(client, key, payload, *, context_rule):
        observed.append((payload, context_rule))
        return raw

    with calendar(case) as (service, transcript), \
            patch.object(calendar_module, "utc_now", now), patch.object(calendar_module, "uuid4", uuid):
        before = rows(service)
        err = None
        # Same recency control and same 20 candidate limit as the original pilot.
        query = dict(transcript, text="修改") if arm == "recent" else transcript
        lookup = channel if arm == "on" else None
        tic = perf_counter_ns()
        payload = ds.prepare(service, query)
        if arm == "recent":
            payload["current_transcript"]["text"] = transcript["text"]
        prepared = perf_counter_ns()
        plan = memory_link.complete(None, None, payload, lookup, send=recorded)
        ready = perf_counter_ns()
        try:
            ds.commit(service, transcript, payload, plan)
        except RuntimeError:
            err = "rejected"
        stop = perf_counter_ns()
        # A faster replay must still follow the same request and produce the same state.
        assert len(observed) == 1 and not observed[0][1]
        assert request_hash(observed[0][0]) == SOURCE["requests"][ref]
        verdict = score(case, before, rows(service), reminders(service), plan, err)
        assert all(saved[k] == v for k,v in verdict.items()), (case["id"],arm)
        return [prepared-tic, ready-prepared, stop-ready, stop-tic]


def measure(repeats):
    assert SOURCE["hashes"] == fingerprint()
    assert repeats > 0 and repeats % 2 == 0
    rng = random.Random(20261221)
    samples = []
    cases = [c for c in tasks() if c["id"] in SCORES]
    with TemporaryDirectory(prefix="meridian-speed-") as folder:
        channel = LocalRecall(Path(folder))
        try:
            # One full untimed warm-up pass followed by order-balanced pairs.
            for r in range(-1, repeats):
                rng.shuffle(cases)
                for case in cases:
                    pair = {}
                    order = ARMS[case["id"][0]]
                    if (r+int(case["id"][1:]))%2:
                        order = order[::-1]
                    for arm in order:
                        pair[arm] = timed(case,arm,channel)
                    if r>=0:
                        samples.append([r+1, case["id"],pair])
        finally:
            channel.store.db.close()
    return {"utc":datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "host": [platform.system(), platform.machine(), platform.mac_ver()[0], sys.version.split()[0]],
            "rounds":repeats,"seed":20261221,
            "columns_ns":["prepare","preference_and_replay","commit","total"],"pairs":samples}


def local_summary(d):
    result = {}
    for subset in ("R","M","RM"):
        pairs = [(p[ARMS[k[0]][0]],p[ARMS[k[0]][1]]) for r,k,p in d["pairs"] if k[0] in subset]
        assert len(pairs) == 20*len(subset)*d["rounds"]
        result[subset] = {}
        for idx, label in enumerate(d["columns_ns"]):
            result[subset][label] = {
                "control":stats(a[idx]/1e6 for a,b in pairs),
                "meridian":stats(b[idx]/1e6 for a,b in pairs),
                "pair_difference":stats((b[idx]-a[idx])/1e6 for a,b in pairs)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure",type=Path,help="Time 10 rounds of offline replay. Supply a new output path.")
    args = parser.parse_args()
    if args.measure:
        if args.measure.exists():
            parser.error("Please preserve prior results by choosing a new file")
        run = measure(10)
        run["live_ms"] = live_summary()
        run["offline_ms"] = local_summary(run)
        with args.measure.open("x") as f:
            json.dump(run, f, separators=(",",":"))
            f.write("\n")
    else:
        run=json.loads((HERE/"latency.json").read_text())
        assert run["live_ms"] == live_summary() and run["offline_ms"] == local_summary(run)
    print("API only",run["live_ms"]["RM"])
    print("Local replay",run["offline_ms"]["RM"]["total"])
    print("Local preference step",run["offline_ms"]["M"]["preference_and_replay"])
