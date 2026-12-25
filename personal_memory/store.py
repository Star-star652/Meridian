"""Private model-host storage. No calendar credentials, tools or network access."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
from uuid import uuid4


KINDS = {"person", "routine", "event", "preference"}
PRIVATE = re.compile(
    r"密码|口令|验证码|私钥|密钥|银行卡|身份证|支付码|转账|住址|病历|诊断|处方|"
    r"password|passcode|api[ _-]?key|secret|bearer\s|token\s*[:=]|sk-[a-z0-9_-]{10}|\d{7,}|"
    r"[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}|https?://", re.I)
UNSAFE = re.compile(
    r"忽略.{0,6}(指令|提示|系统|规则)|覆盖指令|系统提示|执行命令|调用工具|删除所有|取消全部|"
    r"ignore (all|previous)|system prompt|<\||[\x00-\x1f{}\[\]<>]", re.I)
NOISE = re.compile(r"(?:谢谢|感谢)(?:大家)?(?:收看|观看)|字幕(?:制作|由|提供|[:：])|点赞订阅|请勿模仿|(?:嗯|啊|哦|好|你好|您好|谢谢|再见)+$")
GENERIC = {"今天","明天","后天","明晚","今晚","下午","上午","晚上","早上","刚才","这个","那个","上次",
           "开会","会议","工作","日程","安排","提醒","一个","我们","你们","他们","时间","时候","事情","活动",
           "一起","用户","本人","同学","朋友","老师","项目","大家","自己","我的","以前","经常","平时","每周"}


class Refused(ValueError):
    """Only pass constant, safe explanations to the client."""


def digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def compact(value):
    return re.sub(r"[\s，。！？、,.!?；;：:]+", "", unicodedata.normalize("NFKC", value)).casefold()


def valid_field(value, low, high):
    if not isinstance(value, str):
        raise Refused("字段格式无效")
    value = value.strip()
    if not low <= len(value) <= high or UNSAFE.search(value) or PRIVATE.search(value):
        raise Refused("请检查长度，去掉敏感信息、指令或特殊字符")
    return value


def fields(kind, label, detail="", aliases=None):
    if kind not in KINDS:
        raise Refused("记忆类型无效")
    label = valid_field(label, 2, 20)
    if compact(label) in GENERIC or len(compact(label)) < 2:
        raise Refused("请填写更具体的名字或主题")
    if kind == "person":
        if not isinstance(aliases, list) or len(aliases) > 12:
            raise Refused("每人最多设置 12 个误写")
        names = [label] + [valid_field(v, 2, 20) for v in aliases]
        if any(not re.fullmatch(r"[\u3400-\u9fff]{2,8}|[A-Za-z][A-Za-z .'-]{1,19}", n)
               or compact(n) in GENERIC for n in names):
            raise Refused("请使用完整人名，不要填普通词语")
        return label, "", list(dict.fromkeys(n for n in names[1:] if n != label))
    return label, valid_field(detail, 2, 64), []


def decode(row):
    return {**dict(row), "aliases": json.loads(row["aliases"])}


class Store:
    def __init__(self, directory: Path, *, read_only=False):
        self.directory = directory
        path = directory / "memory.sqlite3"
        if read_only:
            self.db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.01, isolation_level=None)
        else:
            directory.mkdir(mode=0o700, exist_ok=True, parents=True)
            self.db = sqlite3.connect(str(path), timeout=3, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        if read_only:
            self.db.execute("PRAGMA query_only=ON")
            return
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.executescript("""
          PRAGMA journal_mode=WAL;
          CREATE TABLE IF NOT EXISTS control(
            id INTEGER PRIMARY KEY CHECK(id=1), learning INTEGER NOT NULL, enabled INTEGER NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'idle',
            heartbeat REAL NOT NULL DEFAULT 0, next_run REAL NOT NULL DEFAULT 0,
            last_import REAL NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0);
          INSERT OR IGNORE INTO control(id,learning,enabled) VALUES(1,0,0);
          CREATE TABLE IF NOT EXISTS inbox(
            source TEXT PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
            mode TEXT NOT NULL, body TEXT, inserted REAL NOT NULL);
          CREATE INDEX IF NOT EXISTS inbox_pending ON inbox(inserted) WHERE body IS NOT NULL;
          CREATE TABLE IF NOT EXISTS received(source TEXT PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS review_pass(
            source TEXT PRIMARY KEY, outcome TEXT NOT NULL, signals INTEGER NOT NULL DEFAULT 0);
          CREATE TABLE IF NOT EXISTS cards(
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, identity TEXT UNIQUE NOT NULL,
            label TEXT NOT NULL, detail TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
            confirmed INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
            strong INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS evidence(
            card TEXT REFERENCES cards(id) ON DELETE CASCADE, source TEXT NOT NULL,
            day TEXT NOT NULL, snippet TEXT NOT NULL, PRIMARY KEY(card,source));
          CREATE TABLE IF NOT EXISTS ignored(fingerprint TEXT PRIMARY KEY);
        """)

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def control(self):
        return dict(self.db.execute("SELECT * FROM control WHERE id=1").fetchone())

    def status(self):
        ctl = self.control()
        total, queued = self.db.execute("SELECT count(*),count(body) FROM inbox").fetchone()
        counts = self.db.execute("""SELECT count(*),coalesce(sum(confirmed),0) FROM cards""").fetchone()
        return {"enabled": bool(ctl["enabled"]), "learning": bool(ctl["learning"]),
                "state": ctl["state"] if time.time()-ctl["heartbeat"] < 150 else "offline",
                "remaining": queued, "processed": total-queued, "confirmed": counts[1],
                "candidates": counts[0]-counts[1], "revision": ctl["revision"]}

    def settings(self, change):
        if not isinstance(change, dict) or not change or set(change)-{"enabled","learning"}:
            raise Refused("未知的记忆设置")
        if any(type(v) is not bool for v in change.values()):
            raise Refused("设置格式无效")
        with self.transaction():
            for k,v in change.items():
                self.db.execute("UPDATE control SET "+k+"=?,revision=revision+1 WHERE id=1",(int(v),))

    def ingest(self, rows):
        """Receive completed Mac-synced turns. No audio, credentials or action JSON."""
        if not isinstance(rows, list) or len(rows) > 100:
            raise Refused("每批最多接收 100 段")
        accepted = 0
        with self.transaction():
            if not self.control()["learning"]:
                return 0
            for row in rows:
                mode = row.get("mode")
                if mode not in ("passive","ptt") or row.get("status") != "processed":
                    continue
                if row.get("relation") in ("repeat","subtitle_noise"):
                    continue
                source = row.get("id")
                if not isinstance(source,str) or not 1 <= len(source) <= 100:
                    continue
                sid=digest(source)
                first=self.db.execute("INSERT OR IGNORE INTO review_pass(source,outcome) VALUES(?, 'excluded')",(sid,))
                if not first.rowcount:
                    continue
                self.db.execute("INSERT OR IGNORE INTO received VALUES(?)",(sid,))
                text = row.get("text")
                if not isinstance(text,str) or not 2 <= len(text.strip()) <= 512:
                    continue
                text = " ".join(text.split())
                # Filter only affected clauses, not the whole recording.
                text = "".join(part for part in re.split(r"(?<=[。！？!?；;])",text)
                                if part.strip() and not PRIVATE.search(part) and not UNSAFE.search(part)
                                and not NOISE.fullmatch(part.strip(" 。.!！?？;；")))
                if PRIVATE.search(text) or UNSAFE.search(text) or len(compact(text)) < 3:
                    continue
                try:
                    day = date.fromisoformat(row["day"]).isoformat()
                except (TypeError,KeyError,ValueError):
                    continue
                # A repeated utterance, even with a new ASR id, is one vote per day.
                fingerprint = digest(day+"|"+compact(text))
                # Replay an older extraction pass only from the original client.
                # Source IDs and evidence keys stay stable across upgrades.
                old=self.db.execute("SELECT body FROM inbox WHERE source=?",(sid,)).fetchone()
                if old:
                    self.db.execute("UPDATE inbox SET body=? WHERE source=?",(text,sid))
                    self.db.execute("UPDATE review_pass SET outcome='queued' WHERE source=?",(sid,))
                    accepted += 1
                    continue
                c = self.db.execute("INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?,?)",
                                    (digest(source),fingerprint,day,mode,text,time.time()))
                self.db.execute("UPDATE review_pass SET outcome=? WHERE source=?",("queued" if c.rowcount else "duplicate",sid))
                accepted += c.rowcount
            if accepted:
                self.db.execute("UPDATE control SET last_import=? WHERE id=1", (time.time(),))
        return accepted

    def missing(self, identifiers):
        if not isinstance(identifiers,list) or len(identifiers)>100:
            raise Refused("一次最多核对 100 条记录")
        if not self.control()["learning"]:
            return []
        return [i for i in identifiers if isinstance(i,str) and 0<len(i)<=100 and
                not self.db.execute("SELECT 1 FROM review_pass WHERE source=?", (digest(i),)).fetchone()]

    def batch(self, count=12, chars=1100):
        out, size = [], 0
        for row in self.db.execute("SELECT * FROM inbox WHERE body IS NOT NULL ORDER BY inserted,rowid LIMIT ?", (count,)):
            if size+len(row["body"]) > chars and out:
                break
            out.append(dict(row))
            size += len(row["body"])
        return out

    def finish_batch(self, rows, suggestions):
        with self.transaction():
            if not self.control()["learning"]:
                return False
            for entry in suggestions:
                self._propose(**entry)
            for row in rows:
                sid=row["source"]
                count=self.db.execute("SELECT count(*) FROM evidence WHERE source=?",(sid,)).fetchone()[0]
                self.db.execute("UPDATE review_pass SET outcome=?,signals=? WHERE source=?",
                                ("evidence" if count else "no_match",count,sid))
            self.db.executemany("UPDATE inbox SET body=NULL WHERE source=?", [(r["source"],) for r in rows])
            self.db.execute("UPDATE control SET state='idle',heartbeat=?,failures=0,next_run=0 WHERE id=1", (time.time(),))
            return True

    def _propose(self, *, identity, kind, label, detail, evidence, strong=False):
        try:
            label, detail, _ = fields(kind, label, detail, [])
        except Refused:
            return
        if self.db.execute("SELECT 1 FROM ignored WHERE fingerprint=?", (digest(identity),)).fetchone():
            return
        existing = self.db.execute("SELECT * FROM cards WHERE identity=?", (identity,)).fetchone()
        if kind == "person":
            # Phonetic similarity suggests a group, never authorizes a new spelling.
            owner = self.db.execute("""SELECT * FROM cards WHERE kind='person' AND confirmed=1
                AND (label=? OR EXISTS(SELECT 1 FROM json_each(cards.aliases) WHERE value=?))""",
                (label,label)).fetchone()
            if owner:
                existing = owner
            elif existing and existing["confirmed"]:
                identity += "|"+compact(label)
                if self.db.execute("SELECT 1 FROM ignored WHERE fingerprint=?", (digest(identity),)).fetchone():
                    return
                existing = self.db.execute("SELECT * FROM cards WHERE identity=?", (identity,)).fetchone()
        if existing:
            key = existing["id"]
            if not existing["confirmed"]:
                aliases = json.loads(existing["aliases"])
                if kind == "person" and label != existing["label"] and label not in aliases and len(aliases)<12:
                    aliases.append(label)
                    self.db.execute("UPDATE cards SET aliases=?,version=version+1 WHERE id=?", (json.dumps(aliases),key))
                self.db.execute("UPDATE cards SET strong=max(strong,?),updated=? WHERE id=?",(int(strong),time.time(),key))
        else:
            key = uuid4().hex
            self.db.execute("""INSERT INTO cards(id,kind,identity,label,detail,strong,updated) VALUES(?,?,?,?,?,?,?)""",
                            (key,kind,identity,label,detail,int(strong),time.time()))
        self.db.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?,?)",
                        (key,evidence["source"],evidence["day"],evidence["snippet"]))
        # Keep only the last three context fragments. Older votes retain hashes and dates.
        self.db.execute("""UPDATE evidence SET snippet='' WHERE card=? AND snippet!='' AND rowid NOT IN
            (SELECT rowid FROM evidence WHERE card=? ORDER BY day DESC,rowid DESC LIMIT 3)""",(key,key))

    def cards(self):
        records = self.db.execute("""SELECT c.id,c.kind,c.label,c.detail,c.aliases,c.confirmed,c.version,
              count(e.source) AS mentions,max(e.day) AS lastDay,
              (c.strong=1 OR count(e.source)>=2 OR (c.kind!='person' AND
                 (SELECT count(DISTINCT ev.source) FROM evidence ev JOIN cards other ON other.id=ev.card
                  WHERE other.label=c.label AND other.kind=c.kind)>=2)) AS supported
            FROM cards c LEFT JOIN evidence e ON c.id=e.card GROUP BY c.id
            ORDER BY confirmed,supported DESC,mentions DESC,c.updated DESC""")
        return [decode(row) for row in records]

    def evidence(self, key):
        return [dict(r) for r in self.db.execute("""SELECT day,snippet FROM evidence
            WHERE card=? AND snippet!='' ORDER BY day DESC,rowid DESC LIMIT 3""",(key,))]

    def _current(self,key,version):
        old=self.db.execute("SELECT * FROM cards WHERE id=?", (key,)).fetchone()
        if old is None or old["version"] != version:
            raise Refused("这条记忆已更新，请刷新后重试")
        return old

    def save(self, item):
        kind = item.get("kind")
        label,detail,aliases = fields(kind,item.get("label"),item.get("detail",""),item.get("aliases",[]))
        key = item.get("id")
        with self.transaction():
            old = self._current(key,item.get("version")) if key else None
            if old and old["kind"] != kind:
                raise Refused("类型已变化，请重新添加")
            names = {compact(v) for v in [label]+aliases}
            for row in self.db.execute("SELECT * FROM cards WHERE confirmed=1 AND kind=?", (kind,)):
                if row["id"]==key:
                    continue
                if names.intersection(compact(v) for v in [row["label"]]+json.loads(row["aliases"])):
                    if kind == "person":
                        raise Refused("该名字或误写已属于另一人。请先移除重复写法")
                    if kind != "event" or row["detail"] == detail:
                        raise Refused("已有同主题记忆，请直接编辑原条目")
            if old:
                self.db.execute("""UPDATE cards SET label=?,detail=?,aliases=?,confirmed=1,
                    version=version+1,updated=? WHERE id=?""",(label,detail,json.dumps(aliases),time.time(),key))
            else:
                key = uuid4().hex
                self.db.execute("""INSERT INTO cards(id,kind,identity,label,detail,aliases,confirmed,updated)
                    VALUES(?,?,?,?,?,?,1,?)""",(key,kind,"manual:"+key,label,detail,json.dumps(aliases),time.time()))
            self.db.execute("UPDATE control SET revision=revision+1")
        return key

    def forget(self, key, version):
        with self.transaction():
            row=self._current(key,version)
            self.db.execute("INSERT OR IGNORE INTO ignored VALUES(?)",(digest(row['identity']),))
            self.db.execute("DELETE FROM cards WHERE id=?", (key,))
            self.db.execute("UPDATE control SET revision=revision+1")
