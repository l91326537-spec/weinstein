# -*- coding: utf-8 -*-
"""
실제 성적 기록 (포워드 테스트)
매주 금요일 앱이 낸 신호를 그대로 저장하고, 그 뒤 실제로 어떻게 됐는지(1·4·12·26주 수익, SPY 대비, 규칙대로 샀다면 R)를 채웁니다.
같은 과거 데이터로 다시 시험하는 백테스트와 달리, 규칙을 만든 뒤의 '처음 보는' 데이터라 과최적화를 가장 확실하게 걸러냅니다.
전략·점수·매수 규칙은 바꾸지 않습니다 (앱이 낸 값을 그대로 기록만 함).

기록 (지우거나 고치지 않고 쌓기만 함)
  records/weeks/<주>.json : 그 주 금요일 앱 데이터 요약 (시장·지수 매도 신호·후보 전체·전 종목 단계)
  records/signals.csv     : 신호 한 줄씩 (후보 / 4단계 진입 / 지수 매도 신호)
결과 (매주 다시 계산)
  records/outcomes.csv    : 신호별 이후 수익·SPY 대비·R
  records/SUMMARY.md      : 요약 표 (GitHub에서 바로 보임)
  docs/forward.json       : 앱 '내 성적 비교' 화면용 요약

실행:  python forward.py            (기록 + 결과 갱신, GitHub Actions가 매주 토요일 자동 실행)
       python forward.py record     (기록만)
       python forward.py update     (결과만)
       python forward.py summary    (지금까지 요약을 화면에 출력, 인터넷 필요 없음)

규칙대로 샀다면 R (사용자 규칙 그대로)
  대상: 돌파·풀백 신호 + 80점 이상 + 이격 15% 미만 + 소형주 아님 (앱 홈 '지금 볼 후보'와 같은 기준)
  매수: 앱 매수 계획 그대로. 돌파 = 지정가(돌파선 되돌림 상태면 돌파선 +3%, 아니면 추격 한도 +2~3%)로 13주 안 체결,
        풀백 = 신호 다음 주 월요일 시가. 손절 = 앱의 돌파 손절가 / 풀백 손절가
  매도: 금요일 종가가 손절가 아래 또는 4단계 진입 → 다음 주 월요일 시가 (점수 하락으로는 안 팖)
  같은 종목이 4주 안에 다시 신호를 내면 같은 셋업으로 보고 R 통계에서 뺌 (백테스트와 같음)
"""
import csv, datetime as dt, json, math, os, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REC = os.path.join(HERE, "records")
SITE = os.environ.get("FORWARD_SITE", "https://l91326537-spec.github.io/weinstein/")
BENCH = "SPY"
HORIZONS = (1, 4, 12, 26)
MAX_HOLD = 104                     # 2년 넘게 들고 있으면 그 시점 값으로 확정
BUY_SIGNALS = ("돌파", "풀백")
SIG_COLS = ["week", "fri", "type", "ticker", "name", "sector", "cap", "score", "stage", "label", "signal", "kind",
            "close", "ext", "stop", "bk_status", "bk_buy", "bk_max", "bk_stop", "pb_now", "pb_stop", "buy_ok", "mine", "recorded_at"]
OUT_COLS = ["week", "fri", "type", "ticker", "score", "signal", "buy_ok", "dup", "p0"] + \
           [f"r{h}" for h in HORIZONS] + [f"x{h}" for h in HORIZONS] + \
           ["entry_date", "entry", "stop", "exit_date", "exit", "R", "why", "held", "done", "checked"]


def paths(root):
    return dict(weeks=os.path.join(root, "records", "weeks"), sig=os.path.join(root, "records", "signals.csv"),
                out=os.path.join(root, "records", "outcomes.csv"), md=os.path.join(root, "records", "SUMMARY.md"),
                app=os.path.join(root, "docs", "forward.json"))


def num(x, d=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, d)


def us(t):
    return bool(t) and not t.startswith("^") and "=" not in t and not t.endswith((".KS", ".KQ"))


def friday(week):
    d = dt.date.fromisoformat(week)
    return (d + dt.timedelta(days=4 - d.weekday())).isoformat() if d.weekday() < 4 else d.isoformat()


def read_csv(p):
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def write_csv(p, cols, rows, append=False):
    new = not os.path.exists(p) or not append
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a" if append else "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})


# ---------------- 1. 기록 ----------------
def fetch_summary(site=SITE):
    req = urllib.request.Request(site.rstrip("/") + "/data/summary.json", headers={"User-Agent": "forward-record"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def buy_ok(c):
    ext = c.get("ext")
    return bool(c.get("signal") in BUY_SIGNALS and (c.get("score") or 0) >= 80 and ext is not None and ext < 15
                and c.get("cap") != "소형" and us(c.get("t")))


def snapshot(sm):
    """summary.json에서 기록할 것만 (가볍게)"""
    keep = ("t", "n", "s", "cap", "mine", "score", "stage", "label", "signal", "kind", "close", "ma30", "ext", "slope", "stop",
            "stopPct", "rs", "vr", "brkVr", "sectorStage", "bkLine", "bkStatus", "bkBuy", "bkMax", "bkStop", "pbZone", "pbStop", "pbNow", "small")
    return dict(week=sm["lastBar"], fri=friday(sm["lastBar"]), updated=sm.get("updated"), market=sm.get("market"), worst=sm.get("worst"),
                exitSig=sm.get("exitSig"), fear=sm.get("fear"), counts=sm.get("counts"),
                breadth={k: (sm.get("breadth") or {}).get(k) for k in ("pa", "pa10", "nhnl4", "sec2", "sec4", "secN", "warn")},
                candidates=[{k: c.get(k) for k in keep if c.get(k) is not None} for c in sm.get("candidates") or []],
                index=[[x["t"], x.get("sc"), x.get("st"), x.get("sg") or "", x.get("c"), x.get("cap") or "", x.get("k")] for x in sm.get("index") or []])


def last_snapshot(P, before):
    ws = sorted(f[:-5] for f in os.listdir(P["weeks"]) if f.endswith(".json") and f[:-5] < before) if os.path.isdir(P["weeks"]) else []
    if not ws:
        return None
    with open(os.path.join(P["weeks"], ws[-1] + ".json"), encoding="utf-8") as fh:
        return json.load(fh)


def signal_rows(snap, prev):
    wk, fri, at = snap["week"], snap["fri"], snap.get("updated")
    rows = []
    for c in snap["candidates"]:
        rows.append(dict(week=wk, fri=fri, type="후보", ticker=c["t"], name=c.get("n"), sector=c.get("s"), cap=c.get("cap"),
                         score=c.get("score"), stage=c.get("stage"), label=c.get("label"), signal=c.get("signal") or "", kind=c.get("kind") or "",
                         close=c.get("close"), ext=c.get("ext"), stop=c.get("stop"), bk_status=c.get("bkStatus"), bk_buy=c.get("bkBuy"),
                         bk_max=c.get("bkMax"), bk_stop=c.get("bkStop"), pb_now=int(bool(c.get("pbNow"))), pb_stop=c.get("pbStop"),
                         buy_ok=int(buy_ok(c)), mine=int(bool(c.get("mine"))), recorded_at=at))
    if prev:          # 4단계 진입 (매도 신호): 지난 기록 주에 2·3단계였던 미국 종목이 이번 주 4단계
        before = {x[0]: x[2] for x in prev.get("index") or []}
        cand = {c["t"]: c for c in snap["candidates"]}
        for t, sc, st, sg, cl, cap, k in snap["index"]:
            if k == "stock" and st == 4 and before.get(t) in (2, 3) and us(t):
                c = cand.get(t) or {}
                rows.append(dict(week=wk, fri=fri, type="4단계 진입", ticker=t, cap=cap, score=sc, stage=4, label=c.get("label") or "4단계",
                                 close=cl, mine=int(bool(c.get("mine"))), recorded_at=at))
    pex = (prev or {}).get("exitSig") or {}
    for t, e in (snap.get("exitSig") or {}).items():          # 지수(QQQ·SPY) 매도 신호: 반등 실패 또는 매도 상태로 바뀜
        if e and (e.get("now") or (e.get("out") and not (pex.get(t) or {}).get("out", False) and prev)):
            rows.append(dict(week=wk, fri=fri, type="지수 매도 신호", ticker=t, close=e.get("close"),
                             label="반등 실패" if e.get("now") else "4단계·매도 상태", recorded_at=at))
    return rows


def record(sm, root=HERE, now=None):
    """이번 주 금요일 앱 데이터를 기록. 주봉이 아직 확정 전이거나 이미 기록한 주면 아무것도 안 함"""
    P = paths(root)
    now = now or dt.datetime.now(dt.timezone.utc)
    wk = sm.get("lastBar")
    if not wk or not sm.get("weekComplete"):
        print(f"주봉이 아직 확정되지 않아 기록하지 않음 (lastBar {wk}, weekComplete {sm.get('weekComplete')})")
        return None
    fri = friday(wk)
    if (now.date() - dt.date.fromisoformat(fri)).days > 6:
        print(f"앱 데이터가 오래됨 ({fri} 주) · 기록하지 않음")
        return None
    os.makedirs(P["weeks"], exist_ok=True)
    fn = os.path.join(P["weeks"], wk + ".json")
    if os.path.exists(fn):
        print(f"{fri} 주는 이미 기록함")
        return None
    snap = snapshot(sm)
    prev = last_snapshot(P, wk)
    rows = signal_rows(snap, prev)
    with open(fn, "w", encoding="utf-8") as fh:
        json.dump(snap, fh, ensure_ascii=False, separators=(",", ":"))
    write_csv(P["sig"], SIG_COLS, rows, append=True)
    n = {k: sum(1 for r in rows if r["type"] == k) for k in ("후보", "4단계 진입", "지수 매도 신호")}
    print(f"{fri} 주 기록: 후보 {n['후보']}개 (규칙상 매수 대상 {sum(1 for r in rows if r.get('buy_ok'))}개) · "
          f"4단계 진입 {n['4단계 진입']}개 · 지수 매도 신호 {n['지수 매도 신호']}개")
    return rows


# ---------------- 2. 결과 채우기 ----------------
def fetch_prices(tickers, start):
    """야후 주봉 (수정주가). {티커: DataFrame(Open,High,Low,Close)}"""
    import pandas as pd
    import yfinance as yf
    out = {}
    tickers = list(dict.fromkeys(tickers))
    for i in range(0, len(tickers), 50):
        part = tickers[i:i + 50]
        for _ in range(3):
            try:
                data = yf.download(part, start=start, interval="1wk", group_by="ticker", auto_adjust=True,
                                   threads=True, progress=False, timeout=30)
                break
            except Exception as e:
                print("  재시도:", e)
        else:
            continue
        for t in part:
            try:
                df = data[t] if isinstance(data.columns, pd.MultiIndex) else data
                df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
                if len(df):
                    out[t] = df
            except Exception:
                pass
    return out


def complete_bars(df, now):
    """이번 주처럼 아직 금요일 마감 전인 주봉은 뺌 (주봉 날짜 = 그 주 월요일)"""
    today = now.date()
    keep = [i for i, d in enumerate(df.index) if (today - d.date()).days >= 5 or (today - d.date()).days == 4 and now.hour >= 21]
    return df.iloc[keep] if len(keep) < len(df) else df


def week_pos(df, week):
    d = dt.date.fromisoformat(week)
    for i, x in enumerate(df.index):
        if abs((x.date() - d).days) <= 3:
            return i
    return None


def stages(df):
    import screener as S
    f = S.indicators(df)
    return [(S.classify(r) or (None,))[0] for _, r in f.iterrows()]


def trade(df, i, stg, stop, limit=None, wait=13):
    """i주 신호 → 매수: limit이 없으면 다음 주 월요일 시가, 있으면 다음 주부터 wait주 안에 limit 이하로 내려온 주에 지정가(시가가 더 낮으면 시가).
       매도: 금요일 종가 < 손절가 또는 4단계 → 다음 주 월요일 시가"""
    o, lo, c = df["Open"].values, df["Low"].values, df["Close"].values
    if i + 1 >= len(df):
        return None
    k = None
    for j in range(i + 1, min(len(df), i + 1 + (wait if limit else 1))):
        if limit is None or lo[j] <= limit:
            k = j
            break
    if k is None:
        if i + wait < len(df):
            return dict(why=f"{wait}주 안에 지정가 체결 안 됨", done=1)
        return dict(why="지정가 체결 대기", done=0)
    e = float(o[k]) if limit is None else min(float(o[k]), limit)
    if not (e > stop > 0):
        return dict(entry_date=str(df.index[k].date()), entry=num(e), stop=num(stop), why="매수가가 손절가 아래 (매수 안 함)", done=1)
    risk = e - stop
    for j in range(k, len(df)):
        why = "손절(종가)" if c[j] < stop else "4단계 진입" if stg[j] == 4 else None
        if why or j - k >= MAX_HOLD:
            if j + 1 >= len(df):          # 다음 주 시가가 아직 없음 → 지금 종가로 잠정
                break
            px = float(o[j + 1])
            return dict(entry_date=str(df.index[k].date()), entry=num(e), stop=num(stop), exit_date=str(df.index[j + 1].date()),
                        exit=num(px), R=num((px - e) / risk), why=why or "2년 보유 (확정)", held=j + 1 - k, done=1)
    px = float(c[-1])
    return dict(entry_date=str(df.index[k].date()), entry=num(e), stop=num(stop), exit=num(px), R=num((px - e) / risk),
                why="보유 중", held=len(df) - 1 - k, done=0)


def plan_of(s, scale):
    """앱의 매수 계획 그대로: 돌파 = 지정가(돌파선 되돌림이면 돌파선 +3%, 아니면 추격 한도) · 손절 = 돌파 손절가,
       풀백 = 다음 주 시가 · 풀백 손절가. 기록 뒤 배당·분할로 가격이 수정되면 같은 비율(scale)로 맞춤"""
    f = lambda k: (num(s.get(k), 6) or 0) * scale or None
    st = s.get("bk_status") or ""
    if s.get("signal") == "돌파" and f("bk_stop"):
        lim = f("bk_buy") if st.startswith(("돌파선 되돌림", "돌파함 · 되돌림")) else f("bk_max")
        return dict(stop=f("bk_stop"), limit=lim)
    if s.get("signal") == "풀백" and f("pb_stop"):
        return dict(stop=f("pb_stop"))
    return dict(stop=f("stop")) if f("stop") else None


def outcome(s, px, bench, now):
    t, wk = s["ticker"], s["week"]
    o = dict(week=wk, fri=s["fri"], type=s["type"], ticker=t, score=s.get("score"), signal=s.get("signal"),
             buy_ok=s.get("buy_ok") or 0, dup=s.get("dup", 0), checked=now.date().isoformat(), done=0)
    df = px.get(t)
    i = week_pos(df, wk) if df is not None else None
    if i is None:
        o["why"] = "가격 없음"
        return o
    c = df["Close"].values
    p0 = float(c[i])
    o["p0"] = num(p0)
    bi = week_pos(bench, wk) if bench is not None else None
    for h in HORIZONS:
        if i + h < len(df):
            r = (float(c[i + h]) / p0 - 1) * 100
            o[f"r{h}"] = num(r)
            if bi is not None and bi + h < len(bench):
                b = (float(bench["Close"].values[bi + h]) / float(bench["Close"].values[bi]) - 1) * 100
                o[f"x{h}"] = num(r - b)
    ret_done = f"r{HORIZONS[-1]}" in o
    if str(o["buy_ok"]) == "1":
        rc = num(s.get("close"), 6)
        pl = plan_of(s, p0 / rc) if rc else None
        if pl:
            tr = trade(df, i, stages(df), **pl)
            if tr:
                o.update(tr)
            o["done"] = int(ret_done and bool(tr and tr.get("done")))
        else:
            o["why"] = "손절가 기록 없음"
            o["done"] = int(ret_done)
    else:
        o["done"] = int(ret_done)
    return o


def mark_dups(sig):
    """같은 종목이 4주 안에 다시 매수 신호 → 같은 셋업 (R 통계에서 뺌)"""
    last = {}
    for s in sorted(sig, key=lambda r: r["week"]):
        s["dup"] = 0
        if s["type"] == "후보" and str(s.get("buy_ok")) == "1":
            d = dt.date.fromisoformat(s["week"])
            p = last.get(s["ticker"])
            if p is not None and (d - p).days <= 28:
                s["dup"] = 1
            last[s["ticker"]] = d
    return sig


def update(root=HERE, fetch=None, now=None):
    P = paths(root)
    now = now or dt.datetime.now(dt.timezone.utc)
    sig = mark_dups([s for s in read_csv(P["sig"]) if us(s["ticker"]) or s["type"] == "지수 매도 신호"])
    old = {(o["week"], o["type"], o["ticker"]): o for o in read_csv(P["out"])}
    todo = [s for s in sig if str((old.get((s["week"], s["type"], s["ticker"])) or {}).get("done")) != "1"]
    px = {}
    if todo:
        first = min(s["week"] for s in todo)
        start = (dt.date.fromisoformat(first) - dt.timedelta(days=3 * 365)).isoformat()   # 30주선·단계 계산에 앞 데이터가 필요
        px = (fetch or fetch_prices)(sorted({s["ticker"] for s in todo} | {BENCH}), start)
        px = {t: complete_bars(df, now) for t, df in px.items()}
        print(f"가격 받음: {len(px)}/{len({s['ticker'] for s in todo}) + 1}개")
    out = []
    for s in sig:
        k = (s["week"], s["type"], s["ticker"])
        if k in old and str(old[k].get("done")) == "1":
            o = dict(old[k], dup=s["dup"])
        else:
            o = outcome(s, px, px.get(BENCH), now)
            if o.get("why") == "가격 없음" and k in old:        # 이번에 못 받았으면 지난번 값 유지
                o = dict(old[k], dup=s["dup"])
        out.append(o)
    write_csv(P["out"], OUT_COLS, out)
    S = summarize(out)
    with open(P["md"], "w", encoding="utf-8") as fh:
        fh.write(summary_md(S))
    with open(P["app"], "w", encoding="utf-8") as fh:
        json.dump(S, fh, ensure_ascii=False, separators=(",", ":"))
    print(f"결과 갱신: 신호 {len(out)}줄 · 끝난 것 {sum(1 for o in out if str(o.get('done')) == '1')}줄")
    return out


# ---------------- 3. 요약 ----------------
def _f(o, k):
    return num(o.get(k), 4)


def agg(rows, label):
    d = dict(label=label, n=len(rows))
    for h in HORIZONS:
        r = [x for x in (_f(o, f"r{h}") for o in rows) if x is not None]
        x = [x for x in (_f(o, f"x{h}") for o in rows) if x is not None]
        d[f"n{h}"] = len(r)
        d[f"r{h}"] = num(sum(r) / len(r), 1) if r else None
        d[f"x{h}"] = num(sum(x) / len(x), 1) if x else None
        d[f"b{h}"] = num(sum(1 for v in x if v > 0) / len(x) * 100, 0) if x else None     # SPY보다 나은 비율
    return d


def r_stats(rows):
    b = [o for o in rows if str(o.get("buy_ok")) == "1" and str(o.get("dup")) != "1"]
    t = [o for o in b if _f(o, "R") is not None]
    cl = [o for o in t if o.get("why") not in ("보유 중",)]
    op = [o for o in t if o.get("why") == "보유 중"]
    R = [_f(o, "R") for o in cl]
    return dict(sig=len(b), unfilled=sum(1 for o in b if "체결 안 됨" in (o.get("why") or "")), n=len(t), closed=len(cl), open=len(op), win=num(sum(1 for r in R if r > 0) / len(R) * 100, 0) if R else None,
                avgR=num(sum(R) / len(R), 2) if R else None,
                openR=num(sum(_f(o, "R") for o in op) / len(op), 2) if op else None,
                allR=num(sum(_f(o, "R") for o in t) / len(t), 2) if t else None)


def summarize(out):
    weeks = sorted({o["week"] for o in out})
    c = [o for o in out if o["type"] == "후보"]
    sc = lambda o: _f(o, "score") or 0
    groups = [agg([o for o in c if str(o.get("buy_ok")) == "1" and str(o.get("dup")) != "1"], "규칙상 매수 대상 (반복 신호 제외)"),
              agg([o for o in c if sc(o) >= 80], "80점 이상 전체"),
              agg([o for o in c if 65 <= sc(o) < 80], "65~79점"),
              agg([o for o in c if sc(o) < 65], "65점 미만 (신호만)")]
    by_sig = [agg([o for o in c if (o.get("signal") or "") == s], s or "신호 없음") for s in ("돌파", "풀백", "베이스 대기", "")]
    sells = [agg([o for o in out if o["type"] == "4단계 진입"], "4단계 진입 (그 뒤 수익이 마이너스면 판 게 맞음)"),
             agg([o for o in out if o["type"] == "지수 매도 신호"], "지수 매도 신호 (QQQ·SPY)")]
    recent = [dict(fri=o["fri"], t=o["ticker"], sc=int(_f(o, "score") or 0), sg=o.get("signal") or "", R=_f(o, "R"), why=o.get("why") or "",
                   r4=_f(o, "r4"), x4=_f(o, "x4"))
              for o in sorted(c, key=lambda o: o["week"], reverse=True) if str(o.get("buy_ok")) == "1"][:30]
    return dict(updated=dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), weeks=len(weeks),
                first=(min(o["fri"] for o in out) if out else None), last=(max(o["fri"] for o in out) if out else None),
                groups=[g for g in groups if g["n"]], bySignal=[g for g in by_sig if g["n"]], sells=[g for g in sells if g["n"]],
                trades=r_stats(c), recent=recent)


def _p(x, sign=True):
    return "–" if x is None else (f"{x:+.1f}%" if sign else f"{x:.0f}%")


def _r(x):
    return "–" if x is None else f"{x:+.2f}R"


def summary_md(S):
    L = ["# 실제 성적 기록 (금요일 신호 → 그 뒤 결과)", "",
         f"매주 토요일 자동 갱신 · 기록 {S['weeks']}주" + (f" ({S['first']} ~ {S['last']})" if S["first"] else "") + f" · 갱신 {S['updated'][:10]}", "",
         "백테스트(2006~2026, 같은 과거 데이터)가 아니라 규칙을 정한 뒤의 실제 금요일 신호입니다. 표본이 20건 안쪽이면 우연이 커요.", ""]
    t = S["trades"]
    L += ["## 규칙대로 샀다면 (돌파·풀백 + 80점 이상 + 이격 15% 미만 + 소형주 제외)", "",
          "| 신호 | 체결 | 체결 안 됨 | 끝난 거래 | 승률 | 평균 R | 보유 중 | 보유 중 평균 R |", "|---|---|---|---|---|---|---|---|",
          f"| {t['sig']}건 | {t['n']}건 | {t['unfilled']}건 | {t['closed']}건 | {_p(t['win'], False)} | {_r(t['avgR'])} | {t['open']}건 | {_r(t['openR'])} |", "",
          "매수는 앱 매수 계획 그대로 (돌파 = 지정가로 13주 안 체결, 풀백 = 다음 주 월요일 시가). 금요일 종가가 손절가 아래거나 4단계면 다음 월요일 시가 매도. 같은 종목 4주 안 반복 신호는 뺌.", ""]

    def table(title, gs):
        out = [f"## {title}", "", "| 묶음 | 신호 | " + " | ".join(f"{h}주 뒤 (SPY 대비)" for h in HORIZONS) + " |",
               "|---|---|" + "---|" * len(HORIZONS)]
        for g in gs:
            cells = [f"{_p(g[f'r{h}'])} ({_p(g[f'x{h}'])}, {g[f'n{h}']}건)" if g[f"n{h}"] else "–" for h in HORIZONS]
            out.append(f"| {g['label']} | {g['n']} | " + " | ".join(cells) + " |")
        return out + [""]
    L += table("점수별 (금요일 종가 기준 수익)", S["groups"]) + table("신호별", S["bySignal"]) + table("매도 신호", S["sells"])
    if S["recent"]:
        L += ["## 최근 매수 대상", "", "| 금요일 | 종목 | 점수 | 신호 | R | 상태 |", "|---|---|---|---|---|---|"]
        L += [f"| {r['fri']} | {r['t']} | {r['sc'] or ''} | {r['sg']} | {_r(r['R'])} | {r['why']} |" for r in S["recent"]]
        L.append("")
    return "\n".join(L)


def print_summary(root=HERE):
    out = read_csv(paths(root)["out"])
    if not out:
        print("아직 기록이 없어요. 첫 기록은 금요일 장 마감 뒤 토요일에 생깁니다.")
        return
    print(summary_md(summarize(out)))


def main(argv=None):
    a = (argv if argv is not None else sys.argv[1:]) or ["all"]
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    failed = False
    if a[0] in ("all", "record"):
        try:
            record(fetch_summary())
        except Exception as e:
            print("기록 실패:", e)
            failed = True
    if a[0] in ("all", "update"):
        if read_csv(paths(HERE)["sig"]):
            update()
        else:
            print("아직 기록된 신호가 없어 결과 갱신은 건너뜀")
    if a[0] == "summary":
        print_summary()
    if failed:                # GitHub Actions에 빨간 표시가 뜨게 (결과 갱신은 이미 끝남, 일요일 백업이 다시 시도)
        sys.exit(1)


if __name__ == "__main__":
    main()
