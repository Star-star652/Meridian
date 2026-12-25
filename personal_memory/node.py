"""model-host user service and two SSH stdio interfaces. No TCP listener."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from miner import mine_once
from recall import Index
from store import Refused, Store

HOME = Path.home()/".local/share/meridian-memory"
LIMIT = 512 * 1024


def manage(store, op, body):
    if op=="missing":
        return {"missing":store.missing(body["ids"]), "status":store.status()}
    if op=="ingest":
        return {"accepted":store.ingest(body["rows"]), "status":store.status()}
    if op=="status":
        return {"status":store.status()}
    if op=="evidence":
        return {"evidence":store.evidence(body["id"])}
    if op=="settings":
        store.settings(body)
    elif op=="save":
        store.save(body)
    elif op=="forget":
        store.forget(body["id"],body["version"])
    elif op!="list":
        raise Refused("未知的记忆操作")
    return {"status":store.status(),"cards":store.cards()}


def serve(store, lookup, incoming, outgoing):
    index=Index(store)
    if lookup:
        index.refresh()
    outgoing.write(b'{"protocol":1}\n')
    outgoing.flush()
    while True:
        line=incoming.readline(LIMIT+1)
        if not line or len(line)>LIMIT or not line.endswith(b"\n"):
            return
        request_id=None
        try:
            req=json.loads(line)
            request_id=req["seq"]
            if type(request_id) is not int:
                return
            if lookup:
                # No API in this session can read candidates, evidence or the full list.
                data=index.lookup(req["text"],req["mode"])
            else:
                data=manage(store,req["op"],req.get("body",{}))
            reply={"seq":request_id,"result":data}
        except Refused as exc:
            reply={"seq":request_id,"error":str(exc)}
        except (ValueError,sqlite3.Error,KeyError,TypeError,AttributeError,OverflowError):
            reply={"seq":request_id,"error":"记忆服务暂时不可用，请刷新重试"}
        outgoing.write(json.dumps(reply,ensure_ascii=False,separators=(",",":")).encode()+b"\n")
        outgoing.flush()


def main(argv):
    os.umask(0o077)
    if len(argv)!=2 or argv[1] not in ("worker","lookup","manage"):
        return 2
    store=Store(HOME/"data",read_only=argv[1]=="lookup")
    try:
        if argv[1]=="worker":
            while True:
                try:
                    delay=mine_once(store)
                except Exception:
                    # No raw records, prompts or model replies in systemd logs.
                    print("Memory batch deferred",file=sys.stderr,flush=True)
                    delay=30
                time.sleep(max(1,delay))
        else:
            serve(store,argv[1]=="lookup",sys.stdin.buffer,sys.stdout.buffer)
    finally:
        store.close()


if __name__=="__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (OSError,sqlite3.Error):
        raise SystemExit(1) from None
