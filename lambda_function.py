"""Baithak - the seating plan that listens (AWS Lambda, Python 3.12).

Seats up to ~500 wedding guests at tables while respecting the unspoken rules every
family has: grandparents away from the draught and near the heaters, wheelchairs on
step-free aisle tables with room, certain relatives at different tables, families
together. When a family RSVPs late, it re-seats with the FEWEST people moved.

Env vars: TABLE (DynamoDB, key "pid"), MODEL_ID (a Bedrock text model, only used to
understand free-text notes), optional BEDROCK_REGION.
CORS is handled by the Lambda Function URL settings, not by this code.
"""
import json
import math
import os
import random
import re
import secrets
import time

import boto3
from botocore.config import Config

REGION = os.environ.get("AWS_REGION", "ap-south-1")
TABLE = os.environ.get("TABLE", "Baithak")
MODEL_ID = os.environ.get("MODEL_ID", "")
BEDROCK_REGION = os.environ.get("BEDROCK_REGION", REGION)

table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
bedrock = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION,
                       config=Config(read_timeout=60, retries={"max_attempts": 2}))

# ---------------- the venue (edit these to model another hall) ----------------
ROWS, COLS, CAP = 4, 11, 10                    # 44 tables of 10 seats
NT = ROWS * COLS
WARM = frozenset(range(3, 8))                  # tables by the heaters (scarce on purpose)
DRAUGHT = frozenset(range((ROWS - 1) * COLS, NT))            # row by the entrance doors
ACCESS = frozenset(r * COLS + c for r in (1, 2) for c in (0, 1, COLS - 2, COLS - 1))  # step-free aisle
TAGS = ("elder", "wheelchair", "warm")
rnd = random.Random()


def resp(code, body):
    return {"statusCode": code, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body, ensure_ascii=False)}


# ---------------- input cleaning ----------------
def clean_guests(raw):
    out, seen = [], set()
    for g in list(raw)[:600]:
        name = re.sub(r"\s+", " ", str(g.get("name", ""))).strip()[:60]
        if not name:
            continue
        base, k = name, 2
        while name.lower() in seen:
            name, k = f"{base} ({k})", k + 1
        seen.add(name.lower())
        tags = sorted({t for t in (g.get("tags") or []) if t in TAGS})
        out.append({"name": name, "family": str(g.get("family") or "").strip()[:40], "tags": tags})
    return out


def clean_pairs(raw):
    return [[str(p[0]), str(p[1])] for p in (raw or []) if isinstance(p, (list, tuple)) and len(p) == 2][:200]


def match_name(q, names):
    q = str(q).strip().lower()
    for n in names:
        if n.lower() == q:
            return n
    hits = [n for n in names if q and (q in n.lower() or n.lower() in q)]
    return hits[0] if len(hits) == 1 else None


# ---------------- the solver ----------------
class Ctx:
    """Cost model. Hard rules cost 500-1000 each, soft wishes cost a few points."""

    def __init__(self, guests, apart, together, prev=None, move=25):
        self.n = len(guests)
        self.names = [g["name"] for g in guests]
        idx = {n: i for i, n in enumerate(self.names)}
        tg = [set(g["tags"]) for g in guests]
        self.W = [2 if "wheelchair" in t else 1 for t in tg]      # a wheelchair needs 2 seats of room
        self.ELD = ["elder" in t for t in tg]
        self.WHEEL = ["wheelchair" in t for t in tg]
        self.WANTW = ["warm" in t for t in tg]
        self.TOG = [set() for _ in range(self.n)]
        self.APART = [set() for _ in range(self.n)]
        fams = {}
        for i, g in enumerate(guests):
            if g["family"]:
                fams.setdefault(g["family"].lower(), []).append(i)
        for m in fams.values():
            for a in m:
                self.TOG[a].update(b for b in m if b != a)
        for a, b in together:
            if a in idx and b in idx and a != b:
                self.TOG[idx[a]].add(idx[b]); self.TOG[idx[b]].add(idx[a])
        for a, b in apart:
            if a in idx and b in idx and a != b:
                self.APART[idx[a]].add(idx[b]); self.APART[idx[b]].add(idx[a])
        self.prev, self.move = prev or {}, move

    def tcost(self, t, mem):
        c, w = 0, 0
        for g in mem:
            w += self.W[g]
        if w > CAP:
            c += 1000 * (w - CAP)
        warm, drau, acc = t in WARM, t in DRAUGHT, t in ACCESS
        for g in mem:
            if self.ELD[g]:
                if drau:
                    c += 500
                if not warm:
                    c += 10
            if self.WHEEL[g] and not acc:
                c += 500
            if self.WANTW[g] and not warm:
                c += 3
            for p in self.TOG[g]:
                if p not in mem:
                    c += 2
            for p in self.APART[g]:
                if p in mem:
                    c += 800
            pv = self.prev.get(g)
            if pv is not None and pv != t:
                c += self.move                # moving someone who already knows their seat is costly
        return c

    def _greedy(self, tab, asg, load, todo):
        costs = [self.tcost(t, tab[t]) for t in range(NT)]
        for g in todo:
            best = None
            for t in range(NT):
                if load[t] + self.W[g] > CAP:
                    continue
                tab[t].add(g)
                c = self.tcost(t, tab[t])
                tab[t].discard(g)
                d = c - costs[t] + rnd.random() * 0.01
                if best is None or d < best[0]:
                    best = (d, t, c)
            if best is None:
                t = min(range(NT), key=lambda x: load[x])
                tab[t].add(g)
                c = self.tcost(t, tab[t])
            else:
                _, t, c = best
                tab[t].add(g)
            asg[g] = t
            load[t] += self.W[g]
            costs[t] = c

    def _anneal(self, tab, asg, seconds, T0=8.0):
        costs = [self.tcost(t, tab[t]) for t in range(NT)]
        total = sum(costs)
        best_total, best = total, asg[:]
        start, T, it = time.time(), T0, 0
        n = self.n
        while n > 1:
            if it % 200 == 0:
                el = time.time() - start
                if el > seconds or total == 0:
                    break
                T = T0 * (1 - el / seconds) + 0.05
            it += 1
            g = rnd.randrange(n)
            t1, t2 = asg[g], rnd.randrange(NT)
            if t1 == t2:
                continue
            swap = tab[t2] and rnd.random() < 0.6
            if swap:
                h = rnd.choice(tuple(tab[t2]))
                tab[t1].discard(g); tab[t1].add(h); tab[t2].discard(h); tab[t2].add(g)
            else:
                tab[t1].discard(g); tab[t2].add(g)
            n1, n2 = self.tcost(t1, tab[t1]), self.tcost(t2, tab[t2])
            d = n1 + n2 - costs[t1] - costs[t2]
            if d <= 0 or rnd.random() < math.exp(-d / T):
                asg[g] = t2
                if swap:
                    asg[h] = t1
                costs[t1], costs[t2] = n1, n2
                total += d
                if total < best_total:
                    best_total, best = total, asg[:]
            else:
                if swap:
                    tab[t2].discard(g); tab[t2].add(h); tab[t1].discard(h); tab[t1].add(g)
                else:
                    tab[t2].discard(g); tab[t1].add(g)
        return best

    def run(self, seconds, init=None):
        tab = [set() for _ in range(NT)]
        asg, load = [-1] * self.n, [0] * NT
        for g, t in (init or {}).items():
            tab[t].add(g); asg[g] = t; load[t] += self.W[g]
        fam_size = [len(self.TOG[g]) for g in range(self.n)]
        todo = sorted((g for g in range(self.n) if asg[g] < 0),
                      key=lambda g: (not self.WHEEL[g], not self.ELD[g], -fam_size[g], g))
        self._greedy(tab, asg, load, todo)
        return self._anneal(tab, asg, seconds)

    def audit(self, asg):
        tab = [set() for _ in range(NT)]
        for g, t in enumerate(asg):
            tab[t].add(g)
        problems = []
        for t in range(NT):
            mem = tab[t]
            if sum(self.W[g] for g in mem) > CAP:
                problems.append(f"Table {t + 1} is over capacity")
            for g in mem:
                if self.ELD[g] and t in DRAUGHT:
                    problems.append(f"{self.names[g]} is in the draught zone")
                if self.WHEEL[g] and t not in ACCESS:
                    problems.append(f"{self.names[g]} is not on a step-free table")
                for p in self.APART[g]:
                    if p in mem and g < p:
                        problems.append(f"{self.names[g]} and {self.names[p]} share Table {t + 1}")
        fam = [g for g in range(self.n) if self.TOG[g]]
        fam_ok = sum(1 for g in fam if self.TOG[g] <= tab[asg[g]])
        eld = [g for g in range(self.n) if self.ELD[g]]
        warm_ok = sum(1 for g in eld if asg[g] in WARM)
        return problems, (100 * fam_ok / len(fam) if fam else 100.0), (100 * warm_ok / len(eld) if eld else 100.0)

    def baseline(self):
        """What 'just fill the tables in alphabetical order' would do."""
        order = sorted(range(self.n), key=lambda g: self.names[g].lower())
        asg, load, t = [0] * self.n, [0] * NT, 0
        for g in order:
            while t < NT - 1 and load[t] + self.W[g] > CAP:
                t += 1
            asg[g] = t
            load[t] += self.W[g]
        return asg


def make_plan(ctx, guests, apart, together, asg):
    problems, fam_pct, warm_pct = ctx.audit(asg)
    b_problems, b_fam, b_warm = ctx.audit(ctx.baseline())
    why = {}
    for g in range(ctx.n):
        t, notes = asg[g], []
        if ctx.ELD[g]:
            notes.append(("Warm heater zone" if t in WARM else "Heater tables were full, so a quiet mid-room table")
                         + ("" if t in DRAUGHT else ", away from the entrance draught"))
        if ctx.WHEEL[g]:
            notes.append("Step-free aisle table with an extra seat of room" if t in ACCESS else "No step-free table available")
        for p in ctx.APART[g]:
            notes.append(f"Kept apart from {ctx.names[p]} (Table {asg[p] + 1})")
        if notes:
            why[ctx.names[g]] = notes
    return {
        "venue": {"rows": ROWS, "cols": COLS, "cap": CAP, "warm": sorted(WARM),
                  "draught": sorted(DRAUGHT), "access": sorted(ACCESS)},
        "guests": guests, "apart": apart, "together": together,
        "assign": {ctx.names[i]: asg[i] for i in range(ctx.n)},
        "stats": {"guests": ctx.n, "hard": len(problems), "problems": problems[:10],
                  "family_pct": round(fam_pct), "elder_warm_pct": round(warm_pct),
                  "baseline_hard": len(b_problems), "baseline_family_pct": round(b_fam),
                  "baseline_elder_warm_pct": round(b_warm),
                  "tables_used": len(set(asg))},
        "why": why,
    }


# ---------------- Bedrock: understand free-text notes ----------------
PARSE_SYS = """You convert a wedding organiser's free-text notes (English, Hindi or Hinglish) into seating rules.
You get the guest names and the notes. Return ONLY JSON:
{"apart":[["Name A","Name B"]],"together":[["Name A","Name B"]],"tags":[{"name":"Name","tag":"elder|wheelchair|warm"}],"ignored":["note you could not turn into a rule"]}
- apart = must not share a table. together = should sit together.
- tag elder = grandparents / old / feels the cold badly; wheelchair = uses a wheelchair or needs extra room; warm = prefers a warm spot.
- Use names exactly as in the guest list. If a note mentions someone not in the list, put the note in 'ignored'. Never invent people or rules."""


def ask(text):
    r = bedrock.converse(modelId=MODEL_ID, system=[{"text": PARSE_SYS}],
                         messages=[{"role": "user", "content": [{"text": text}]}],
                         inferenceConfig={"maxTokens": 1500, "temperature": 0.1})
    return r["output"]["message"]["content"][0]["text"]


def parse(b):
    if not MODEL_ID:
        return resp(400, {"error": "MODEL_ID is not set on the Lambda."})
    guests = clean_guests(b.get("guests", []))
    names = [g["name"] for g in guests]
    notes = str(b.get("notes", ""))[:3000]
    text = ask("Guest list:\n" + "\n".join(names) + "\n\nOrganiser notes:\n" + notes)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return resp(500, {"error": "Could not understand the notes. Try again."})
    out = json.loads(m.group(0))
    res = {"apart": [], "together": [], "tags": [], "ignored": [str(x)[:140] for x in out.get("ignored", [])][:10]}
    for key in ("apart", "together"):
        for pair in out.get(key, []):
            if isinstance(pair, list) and len(pair) == 2:
                a, c = match_name(pair[0], names), match_name(pair[1], names)
                if a and c and a != c:
                    res[key].append([a, c])
                else:
                    res["ignored"].append(f"{pair[0]} / {pair[1]}: name not in guest list")
    for t in out.get("tags", []):
        nm = match_name(t.get("name", ""), names)
        if nm and t.get("tag") in TAGS:
            res["tags"].append({"name": nm, "tag": t["tag"]})
        else:
            res["ignored"].append(f"{t.get('name')}: {t.get('tag')} (not matched)")
    return resp(200, res)


# ---------------- actions ----------------
def solve(b):
    guests = clean_guests(b.get("guests", []))
    if len(guests) < 2:
        return resp(400, {"error": "Add at least 2 guests."})
    apart, together = clean_pairs(b.get("apart")), clean_pairs(b.get("together"))
    ctx = Ctx(guests, apart, together)
    if sum(ctx.W) > NT * CAP:
        return resp(400, {"error": f"Too many guests: the hall seats {NT * CAP}."})
    return resp(200, make_plan(ctx, guests, apart, together, ctx.run(6)))


def resolve(b):
    """Late RSVP: add people, keep everyone else where they are unless a rule forces a move."""
    old = b.get("plan") or {}
    guests = clean_guests(list(old.get("guests", [])) + list(b.get("add", [])))
    apart, together = clean_pairs(old.get("apart")), clean_pairs(old.get("together"))
    idx = {g["name"]: i for i, g in enumerate(guests)}
    prev = {idx[n]: int(t) for n, t in (old.get("assign") or {}).items()
            if n in idx and 0 <= int(t) < NT}
    ctx = Ctx(guests, apart, together, prev=prev, move=25)
    if sum(ctx.W) > NT * CAP:
        return resp(400, {"error": "The hall is full."})
    asg = ctx.run(4, init=dict(prev))
    plan = make_plan(ctx, guests, apart, together, asg)
    plan["moved"] = [{"name": ctx.names[g], "from": prev[g], "to": asg[g]} for g in prev if asg[g] != prev[g]]
    plan["added"] = [ctx.names[g] for g in range(ctx.n) if g not in prev]
    return resp(200, plan)


def save(b):
    plan = json.dumps(b.get("plan") or {}, ensure_ascii=False)
    if len(plan) > 330000:
        return resp(400, {"error": "Plan too large to save."})
    pid = secrets.token_hex(4)
    table.put_item(Item={"pid": pid, "plan": plan, "created": int(time.time())})
    return resp(200, {"id": pid})


def get(b):
    pid = str(b.get("id", ""))
    if not re.fullmatch(r"[0-9a-f]{8}", pid):
        return resp(400, {"error": "Bad id"})
    item = table.get_item(Key={"pid": pid}).get("Item")
    if not item:
        return resp(404, {"error": "Plan not found"})
    return resp(200, json.loads(item["plan"]))


ACTIONS = {"parse": parse, "solve": solve, "resolve": resolve, "save": save, "get": get}


def lambda_handler(event, context):
    try:
        b = json.loads(event.get("body") or "{}")
        fn = ACTIONS.get(b.get("action"))
        return fn(b) if fn else resp(400, {"error": "Unknown action"})
    except Exception as e:
        print("ERROR", repr(e))
        return resp(500, {"error": "Something went wrong: " + str(e)[:200]})
