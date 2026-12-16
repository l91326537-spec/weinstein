# -*- coding: utf-8 -*-
"""
앱 데이터 만들기 (GitHub Actions가 매일 자동 실행)
- screener.compute()로 시장·업종·종목을 계산하고
- docs/data/summary.json  : 시장, 업종, 후보, 전체 종목 목록
- docs/data/t/<티커>.json : 종목별 최근 3년 주봉(+30주선, RS)과 점수
"""
import datetime as dt, json, math, os, re, sys

import numpy as np
import pandas as pd

import screener as S

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "docs", "data")
TDIR = os.path.join(DATA, "t")
EXTRA = ["SPY", "QQQ", "VOO", "KRW=X", "^VIX", "HYG", "IEF"]
BASKETS = os.path.join(HERE, "docs", "baskets.json")


def load_baskets():
    try:
        with open(BASKETS, encoding="utf-8") as fh:
            return json.load(fh).get("baskets") or []
    except Exception as e:
        print("바구니 파일을 읽지 못함:", e)
        return []


def r2(x, d=2):
    if x is None:
        return None
    try:
        if isinstance(x, (float, np.floating)) and (math.isnan(x) or math.isinf(x)):
            return None
        return round(float(x), d)
    except Exception:
        return None


def safe(t):
    return re.sub(r"[^A-Za-z0-9._-]", "_", t)


def week_complete(now=None):
    """미국 금요일 장 마감 이후~주말이면 이번 주봉 확정"""
    now = now or dt.datetime.now(dt.timezone.utc)
    wd, h = now.weekday(), now.hour
    return wd in (5, 6) or (wd == 4 and h >= 21)


def series_payload(df, bench, weeks=156):
    f = S.indicators(df)
    rs = S.mansfield_series(f["close"], bench) if bench is not None else pd.Series(np.nan, index=f.index)
    f = f.iloc[-weeks:]
    rs = rs.reindex(f.index)
    vol = df["Volume"].reindex(f.index)
    out = []
    for (d, r), v, m in zip(f.iterrows(), vol, rs):
        out.append([d.strftime("%Y-%m-%d"), r2(r["open"]), r2(r["high"]), r2(r["low"]), r2(r["close"]),
                    int(v) if pd.notna(v) else 0, r2(r["ma30"]), r2(m, 1)])
    return out


def buy_plan(r):
    """돌파 매수가·추격 한도·손절, 풀백 매수 구간·손절"""
    bs, chase = S.CFG["breakout_stop_pct"], S.CFG["breakout_chase_pct"]
    c, res, bl, ma = r["close"], r.get("res"), r.get("brk_level"), r.get("ma30")
    plan = {}
    alive = bool(r.get("brk_week") and bl and c >= bl * (1 - bs / 100))   # 최근 3주 안 돌파가 아직 살아 있음 (돌파선 -5% 위)
    if alive:
        # 이미 돌파한 종목: 새 고점으로 돌파 매수가를 다시 잡지 않고, 돌파선 +3%까지 되돌림을 지정가로 삼 (와인스테인 '되돌림 매수')
        # 백테스트: 돌파 뒤 13주 안 돌파선 +3%까지 내려온 비율 93%, 체결된 것 평균 2.44R (돌파 매수 2.44R과 같음), 손절은 돌파 매수와 같은 가격
        lim, st = bl * 1.03, bl * 1.005 * (1 - bs / 100)
        plan.update(bkStatus="돌파선 되돌림 · 매수 구간" if c <= lim else "돌파함 · 되돌림 기다림",
                    bkBuy=r2(lim), bkMax=r2(lim), bkStop=r2(st))
    elif res and c <= res:
        b = res * 1.005
        plan.update(bkStatus="돌파 대기", bkBuy=r2(b), bkMax=r2(res * (1 + chase / 100)), bkStop=r2(b * (1 - bs / 100)))
    elif bl:
        b = bl * 1.005
        ok = c <= bl * (1 + chase / 100)
        plan.update(bkStatus="돌파함 · 매수 가능" if ok else "추격 한도 넘음", bkBuy=r2(b), bkMax=r2(bl * (1 + chase / 100)),
                    bkStop=r2((c if ok else b) * (1 - bs / 100)))
    # 잔고점 돌파: 30주선 우상향·30주선 위, 전고점(26주 고점)보다 5%+ 낮은 최근 8주 고점 바로 아래
    h8 = r.get("hi8")
    if h8 and res and ma and r["stage"] == 2 and (r.get("slope") or 0) > S.CFG["flat_pct"] and c > ma and h8 < res * 0.95 and h8 * 0.93 <= c < h8 and (r.get("ext") or 0) <= 15:
        mb = h8 * 1.005
        plan.update(mhBuy=r2(mb), mhStop=r2(min(r.get("low3") * 0.99, mb * 0.97)) if r.get("low3") else r2(mb * 0.95), mhMajor=r2(res))
    small = r.get("cap") == "소형" and r.get("atr10")
    if small:      # 소형주: 손절을 'ATR×2'까지 넓힘 (백테스트상 -5%는 흔들림에 자주 털림). 수량은 앱이 손절폭에 맞춰 줄임
        a2 = 2 * r["atr10"]
        if plan.get("bkBuy"):
            base = plan["bkStop"] / (1 - bs / 100)
            plan["bkStop"] = r2(min(plan["bkStop"], base - a2))
        plan.update(small=True, atr=r2(r["atr10"]))
    if r["stage"] in (1, 2) and ma:
        lo, hi = ma, ma * 1.05
        if bl and ma * 1.05 < bl * 0.97 < ma * 1.25:
            plan["rtZone"] = [r2(bl * 0.97), r2(bl * 1.03)]          # 돌파 지점 되돌림 구간
        in_pb = r.get("signal") == "풀백"
        pstop = S.entry_stop(r, "풀백") if in_pb else min(ma * 0.98, ma * 1.05 * (1 - S.CFG["min_stop_pct"] / 100))
        if small:
            pstop = min(pstop, (c if in_pb else hi) - 2 * r["atr10"])
        plan.update(pbZone=[r2(lo), r2(hi)], pbStop=r2(pstop), pbNow=in_pb)
    return plan


def stock_payload(r):
    pz = None
    if r["stage"] == 2 and r.get("ma30"):
        pz = [r2(r["ma30"]), r2(max(r["ma30"] * 1.05, r.get("brk_level") or 0))]
    d = dict(score=r["score"], stage=r["stage"], label=r["stage_label"], signal=r["signal"],
             close=r2(r["close"]), ma30=r2(r["ma30"]), ext=r2(r["ext"], 1), slope=r2(r["slope"], 1),
             res=r2(r["res"]), buyStop=r2(r["buy_stop"]), pullback=pz, stop=r2(r["stop"]),
             stopPct=r2(r["stop_pct"], 1), rs=r2(r["rs"], 1), vr=r2(r["vr"], 1), brkVr=r2(r.get("brk_vr"), 1),
             volGrade=r["volGrade"], rsGrade=r["rsGrade"], breakdown=r["breakdown"], caps=r["caps"],
             sectorStage=r.get("sector_stage"), kind=r.get("kind") or "",
             bkLine=r2(r.get("brk_level") if (r.get("brk_week") and r.get("brk_level") and r["close"] >= r["brk_level"] * (1 - S.CFG["breakout_stop_pct"] / 100))
                       else r["res"] if r.get("res") and r["close"] <= r["res"] else r.get("brk_level")),
             mvN=int(r.get("mv_n") or 0), mvOk=bool(r.get("minervini")), sqz=bool(r.get("squeeze")), tags=r.get("tags") or [])
    d.update(buy_plan(r))
    return d


def index_exit(df):
    """지수 30주선 반등 실패 매도 신호 (백테스트: QQQ 연 14.2→14.6%, 최대낙폭 -46→-30%, 연 1.1번 매매).
       30주선이 평평·하락(10주 +0.8% 이하) 중 지난주 종가가 30주선 아래, 이번 주 고가가 30주선 99%+까지 왔다가 음봉으로 30주선 아래 마감.
       신호(또는 4단계) 뒤 주봉 종가가 30주선 위로 돌아올 때까지 '매도 상태'"""
    f = S.indicators(df)
    stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
    c, o, h, ma, sl = f["close"], f["open"], f["high"], f["ma30"], f["slope"]
    below = c < ma
    fail = (sl <= S.CFG["flat_pct"]) & below.shift(1, fill_value=False) & (h >= ma * 0.99) & below & (c < o)
    out, since = False, None
    for d in f.index:
        if stg[d] == 4 or fail[d]:
            if not out:
                since = d
            out = True
        elif not below[d]:
            out, since = False, None
    lf = fail[fail].index
    return dict(out=bool(out), now=bool(fail.iloc[-1]), since=str(since.date()) if since is not None else None,
                last=str(lf[-1].date()) if len(lf) else None, ma30=r2(ma.iloc[-1]), close=r2(c.iloc[-1]), slope=r2(sl.iloc[-1], 1))


def fear_gauge(dfs):
    """공포 지표: VIX(주봉 종가) + 하이일드 회사채 스프레드(FRED). 참고용 (매매 규칙에는 안 씀)"""
    out = {}
    if "^VIX" in dfs:
        v = dfs["^VIX"]["Close"].dropna()
        if len(v):
            x = float(v.iloc[-1])
            out.update(vix=r2(x, 1), vixHi52=r2(float(v.iloc[-52:].max()), 1),
                       vixLvl="낮음" if x < 15 else "보통" if x < 25 else "높음" if x < 35 else "극단")
    if "HYG" in dfs and "IEF" in dfs:              # 신용 시장: 하이일드 채권 ETF ÷ 국채 ETF (떨어지면 신용 스프레드가 벌어지는 것)
        r = (dfs["HYG"]["Close"] / dfs["IEF"]["Close"].reindex(dfs["HYG"].index, method="ffill")).dropna()
        if len(r) > 30:
            avg = float(r.iloc[-26:].mean())
            out.update(cr=r2(float(r.iloc[-1]), 3), crChg13=r2((float(r.iloc[-1]) / float(r.iloc[-14]) - 1) * 100, 1),
                       crWarn=bool(r.iloc[-1] < avg * 0.97))
    return out or None


def market_breadth(dfs, uni, sectors, weeks=52):
    """와인스타인식 시장 폭 (참고용): 30주선 위 종목 비율, 52주 신고가-신저가, 업종 ETF 단계 분포"""
    C, M, NH, NL = {}, {}, {}, {}
    for t, info in uni.items():
        df = dfs.get(t)
        if info.get("bench") != "us" or df is None or len(df) < 60:
            continue
        c, h, l = df["Close"], df["High"], df["Low"]
        C[t], M[t] = c, c.rolling(30).mean()
        NH[t] = (h >= h.rolling(52, min_periods=40).max()).astype(float)
        NL[t] = (l <= l.rolling(52, min_periods=40).min()).astype(float)
    if len(C) < 50:
        return None
    C, M, NH, NL = (pd.concat(x, axis=1).iloc[-(weeks + 10):] for x in (C, M, NH, NL))
    ok = C.notna() & M.notna()
    n = ok.sum(axis=1).replace(0, np.nan)
    pa = ((C > M) & ok).sum(axis=1) / n * 100
    nhnl = ((NH.where(ok) .sum(axis=1)) - (NL.where(ok).sum(axis=1))) / n * 100
    pa10, nh4 = pa.rolling(10, min_periods=4).mean(), nhnl.rolling(4, min_periods=1).mean()
    st = [v.get("stage") for k, v in sectors.items()]
    now, p10, n4 = float(pa.iloc[-1]), float(pa10.iloc[-1]), float(nh4.iloc[-1])
    warn = []
    if now < 40 and now < p10:
        warn.append(f"30주선 위 종목이 {now:.0f}%로 40% 아래이고 줄어드는 중")
    if n4 < -3:
        warn.append(f"52주 신저가 종목이 신고가보다 많음 (4주 평균 {n4:+.1f}%)")
    if st and st.count(4) > st.count(2):
        warn.append(f"4단계 업종({st.count(4)}개)이 2단계 업종({st.count(2)}개)보다 많음")
    return dict(pa=r2(now, 1), pa10=r2(p10, 1), nhnl4=r2(n4, 1), sec2=st.count(2), sec4=st.count(4), secN=len(st),
                hist=[r2(x, 1) for x in pa.iloc[-weeks:].tolist()], warn=warn, n=int(n.iloc[-1]))


def fx_payload(df):
    """원·달러 환율(KRW=X) 주봉 → 앱 '환율' 화면용. 차트 칸 모양은 종목 파일과 같음 (거래량 0, RS 없음)
    야후 환율 주봉은 고가·저가에 가끔 튀는 값이 있어 시가·종가에서 ±4% 밖은 잘라 냄 (종가는 그대로)"""
    f = df.dropna(subset=["Close"]).copy()
    f = f[f["Close"] > 0]
    if len(f) < 2:
        return None
    o = f["Open"].where(f["Open"] > 0, f["Close"])
    body_hi, body_lo = np.maximum(o, f["Close"]), np.minimum(o, f["Close"])
    hi = np.minimum(f["High"].fillna(body_hi), body_hi * 1.04).clip(lower=body_hi)
    lo = np.maximum(f["Low"].fillna(body_lo), body_lo * 0.96).clip(upper=body_lo)
    c = f["Close"]
    ma = c.rolling(30).mean()
    w = [[d.strftime("%Y-%m-%d"), r2(oo), r2(h_), r2(l_), r2(cc), 0, r2(m), None]
         for d, oo, h_, l_, cc, m in zip(f.index, o, hi, lo, c, ma)][-156:]
    last = float(c.iloc[-1])
    chg = lambda n: r2((last / float(c.iloc[-1 - n]) - 1) * 100, 1) if len(c) > n else None
    c52 = c.iloc[-52:]
    return dict(t="KRW=X", name="원·달러 환율", plain=True, w=w, close=r2(last), date=w[-1][0],
                w1=chg(1), w4=chg(4), w13=chg(13), w52=chg(52),
                hi52=r2(c52.max()), hi52d=c52.idxmax().strftime("%Y-%m-%d"),
                lo52=r2(c52.min()), lo52d=c52.idxmin().strftime("%Y-%m-%d"),
                ma30=r2(ma.iloc[-1]), ext=r2((last / ma.iloc[-1] - 1) * 100, 1) if pd.notna(ma.iloc[-1]) else None)


def basket_frame(dfs, tickers):
    """같은 비중 바구니 지수 (매주 같은 비중으로 다시 맞춤).
       종목마다 지난주 종가 대비 이번 주 시·고·저·종 비율을 평균 → 지수 주봉. 거래량 = 종목 거래대금 합($)"""
    R, V = {}, {}
    for t in tickers:
        df = dfs.get(t)
        if df is None or len(df) < 40:
            continue
        pc = df["Close"].shift(1)
        R[t] = pd.DataFrame({k: df[k] / pc for k in ("Open", "High", "Low", "Close")})
        V[t] = df["Close"] * df["Volume"]
    if not R:
        return None, []
    idx = sorted(set().union(*[r.index for r in R.values()]))
    mean = {k: pd.concat([r[k].reindex(idx) for r in R.values()], axis=1).clip(0.3, 3).mean(axis=1, skipna=True) for k in ("Open", "High", "Low", "Close")}
    c = mean["Close"].fillna(1.0)
    c.iloc[0] = 1.0
    close = 100 * c.cumprod()
    prev = close.shift(1).fillna(100)
    out = pd.DataFrame({"Open": prev * mean["Open"].fillna(1), "High": prev * mean["High"].fillna(1),
                        "Low": prev * mean["Low"].fillna(1), "Close": close,
                        "Volume": pd.concat([v.reindex(idx) for v in V.values()], axis=1).sum(axis=1)}, index=pd.DatetimeIndex(idx))
    out["High"] = out[["High", "Open", "Close"]].max(axis=1)
    out["Low"] = out[["Low", "Open", "Close"]].min(axis=1)
    return out.iloc[1:], list(R)


def ret(c, n):
    c = c.dropna()
    return (float(c.iloc[-1]) / float(c.iloc[-1 - n]) - 1) * 100 if len(c) > n else None


def build_baskets(dfs, byt, bench, written):
    """docs/baskets.json의 바구니마다 같은 비중 지수의 단계·30주선·이격·상대강도 + 바구니 안 종목 순위.
       지수 주봉은 data/t/B<번호>.json (종목 파일과 같은 모양)"""
    out = []
    b_us = bench.get("us") if bench else None
    for i, b in enumerate(load_baskets()):
        df, got = basket_frame(dfs, b.get("tickers") or [])
        if df is None or len(df) < 60:
            continue
        st = S.stage_of(df)
        if not st:
            continue
        f = f"B{i + 1}"
        rs, rs4 = S.mansfield(df["Close"], b_us) if b_us is not None else (None, None)
        with open(os.path.join(TDIR, f + ".json"), "w", encoding="utf-8") as fh:
            json.dump(dict(t=f, name=b["name"], basket=True, stage=st["stage"], label=st["stage_label"], close=r2(st["close"]),
                           ma30=r2(st["ma30"]), ext=r2(st["ext"], 1), slope=r2(st["slope"], 1), w=series_payload(df, b_us)),
                      fh, ensure_ascii=False, separators=(",", ":"))
        written.add(f)
        bc = df["Close"]
        b13, b26 = ret(bc, 13), ret(bc, 26)
        mem = []
        for t in got:
            c = dfs[t]["Close"]
            r = byt.get(t)
            if r is None:
                s2 = S.stage_of(dfs[t])
                r = dict(score=None, stage=s2["stage"] if s2 else None, ext=s2["ext"] if s2 else None, signal="", cap=None, name=t)
            m13, m26 = ret(c, 13), ret(c, 26)
            mem.append([t, r.get("score"), r.get("stage"), r2(r.get("ext"), 1), r2(m13, 1),
                        r2(m13 - b13, 1) if m13 is not None and b13 is not None else None,
                        r2(m26 - b26, 1) if m26 is not None and b26 is not None else None,
                        r.get("signal") or "", r.get("cap") or "", str(r.get("name") or t)[:28]])
        mem.sort(key=lambda m: -(m[5] if m[5] is not None else -999))
        out.append(dict(i=i + 1, f=f, name=b["name"], tickers=b.get("tickers"), miss=[t for t in b.get("tickers") or [] if t not in got],
                        stage=st["stage"], label=st["stage_label"], ext=r2(st["ext"], 1), slope=r2(st["slope"], 1),
                        rs=r2(rs, 1), rs4=r2(rs4, 1), r4=r2(ret(bc, 4), 1), r13=r2(b13, 1), r26=r2(b26, 1),
                        wa=int(st.get("weeks_above") or 0), mem=mem))
    return out


def mcint(x):
    return int(x) if x is not None and not pd.isna(x) else None


def main(fetch=None, universe=None):
    bt = sorted({t for b in load_baskets() for t in b.get("tickers") or []})
    R = S.compute(fetch=fetch or S.fetch_weekly, universe=universe, extra=EXTRA + bt)
    dfs, rows, uni, bench = R["dfs"], R["rows"], R["uni"], R["bench"]
    got = sum(1 for t in uni if t in dfs)
    if "^GSPC" not in dfs or got < len(uni) * 0.5:
        sys.exit(f"데이터를 충분히 받지 못했습니다 ({got}/{len(uni)}). 이전 앱 화면을 그대로 둡니다.")
    os.makedirs(TDIR, exist_ok=True)
    byt = {r["ticker"]: r for r in rows}
    # 종목별 파일
    names = {**{v: S.SECTOR_KO[k] + " 섹터" for k, v in S.SECTOR_ETF.items()}, **S.INDUSTRY_ETF,
             "SPY": "S&P500 ETF", "QQQ": "나스닥100 ETF", "^GSPC": "S&P500", "^IXIC": "나스닥"}
    index = []
    written = set()
    for t, df in dfs.items():
        info = uni.get(t, {})
        b = bench.get(info.get("bench", "us")) if bench else None
        if (t.startswith("^") and t not in S.MARKET) or "=" in t:
            continue
        if t in uni and t not in byt and not info.get("mine") and t not in bt:
            continue          # 거래대금·가격 기준에서 걸러진 종목은 앱 데이터에서 뺌
        mc = info.get("mcap")
        mc = int(mc) if mc is not None and not pd.isna(mc) else None
        payload = dict(t=t, name=str(info.get("name") or names.get(t, t)), cap=info.get("cap"), mc=mc,
                       sector=S.sector_label(info),
                       w=series_payload(df, b))
        if t in byt:
            payload.update(stock_payload(byt[t]))
        else:
            st = S.stage_of(df)
            if st:
                payload.update(stage=st["stage"], label=st["stage_label"], close=r2(st["close"]),
                               ma30=r2(st["ma30"]), ext=r2(st["ext"], 1))
        with open(os.path.join(TDIR, safe(t) + ".json"), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
        written.add(safe(t))
        c = df["Close"]
        index.append(dict(t=t, f=safe(t), n=payload["name"], s=payload.get("sector"), cap=info.get("cap"), mc=mc,
                          sc=payload.get("score"), st=payload.get("stage"), sg=payload.get("signal") or "",
                          c=r2(c.iloc[-1]), w1=r2((c.iloc[-1] / c.iloc[-2] - 1) * 100, 1) if len(c) > 1 else None,
                          k="etf" if t in names else "stock"))
    # 요약
    mk = {t: (dict(name=S.MARKET[t], stage=v["stage"], label=v["stage_label"], ext=r2(v["ext"], 1),
                   slope=r2(v["slope"], 1), close=r2(v["close"])) if v else None) for t, v in R["mk"].items()}
    secs = []
    for t, v in R["sectors"].items():
        members = [r for r in rows if r.get("sector_etf") == t or t in (r.get("theme_etfs") or [])]
        secs.append(dict(etf=t, f=safe(t), name=v["name"], stage=v["stage"], label=v["stage_label"],
                         ext=r2(v["ext"], 1), slope=r2(v["slope"], 1), rs=r2(v["rs"], 1),
                         kind="sector" if t in S.SECTOR_ETF.values() else "industry",
                         top=[dict(t=m["ticker"], sc=m["score"]) for m in members[:3]],
                         mem=[[m["ticker"], m["score"], m["stage"], m.get("kind") or m.get("signal") or "", m.get("cap") or "",
                               r2(m.get("ext"), 0), str(m.get("name") or "")[:28], mcint(m.get("mcap"))] for m in members[:150]]))
    order = {2: 0, 1: 1, 3: 2, 4: 3}
    secs.sort(key=lambda s: (order.get(s["stage"], 4), -(s["rs"] if s["rs"] is not None else -99)))
    cands = []
    for r in rows:
        if not r["signal"] and r["score"] < 65:
            continue
        d = stock_payload(r)
        d.update(t=r["ticker"], f=safe(r["ticker"]), n=str(r["name"]), s=r.get("sector_ko"), cap=r.get("cap"), mc=mcint(r.get("mcap")), mine=r.get("mine"))
        cands.append(d)
    breadth = market_breadth(dfs, uni, R["sectors"])
    try:
        baskets = build_baskets(dfs, byt, bench, written)
    except Exception as e:                 # 바구니 계산이 실패해도 앱 데이터는 그대로 만듦
        print("바구니 계산 실패:", e)
        baskets = []
    fx = r2(dfs["KRW=X"]["Close"].iloc[-1], 1) if "KRW=X" in dfs else None
    fxd = None
    try:                                   # 환율 화면(앱 #fx)용 파일 — 실패해도 앱 데이터는 그대로
        fxd = fx_payload(dfs["KRW=X"]) if "KRW=X" in dfs else None
        if fxd:
            with open(os.path.join(DATA, "fx.json"), "w", encoding="utf-8") as fh:
                json.dump(fxd, fh, ensure_ascii=False, separators=(",", ":"))
    except Exception as e:
        print("환율 파일 만들기 실패:", e)
        fxd = None
    summary = dict(fx=fx, fxW1=fxd and fxd.get("w1"), fxDate=fxd and fxd.get("date"), updated=dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), day=R["day"],
                   weekComplete=week_complete(), lastBar=str(dfs["^GSPC"].index[-1].date()) if "^GSPC" in dfs else None,
                   market=mk, worst=R["worst"], breadth=breadth, sectors=secs, candidates=cands, baskets=baskets,
                   exitSig={t: index_exit(dfs[t]) for t in ("QQQ", "SPY") if t in dfs},
                   fear=fear_gauge(dfs),
                   index=sorted(index, key=lambda x: x["t"]),
                   counts=dict(total=len(rows), universe=len(uni), **{c: sum(1 for r in rows if r.get("cap") == c) for c in ("대형", "중형", "소형")}))
    # 오래된 종목 파일 정리 (바구니 파일까지 쓴 뒤)
    for fn in os.listdir(TDIR):
        if fn.endswith(".json") and fn[:-5] not in written:
            os.remove(os.path.join(TDIR, fn))
    # 참고 정보 (회사 소개·실적 발표일·SEC 증자·내부자) — 실패해도 앱 데이터는 그대로
    try:
        import extras
        try:
            with open(os.path.join(HERE, "docs", "desc.json"), encoding="utf-8") as fh:
                ko = [k for k in json.load(fh) if not k.startswith("_")]
        except Exception:
            ko = []
        mine = [t for t, v in uni.items() if v.get("mine")]
        focus = list(dict.fromkeys(bt + mine + [c["t"] for c in sorted(cands, key=lambda c: -c["score"]) if c["score"] >= 60] + ko))   # 시간 한도가 있어 중요한 종목부터
        focus = [t for t in focus if t in dfs and "=" not in t and not t.startswith("^") and not t.endswith((".KS", ".KQ"))]
        allt = [x["t"] for x in index if x.get("k") == "stock" and not x["t"].endswith((".KS", ".KQ"))]
        ex = extras.build(allt, focus, mcap={x["t"]: x.get("mc") for x in index})
        with open(os.path.join(DATA, "extra.json"), "w", encoding="utf-8") as fh:
            json.dump(ex, fh, ensure_ascii=False, separators=(",", ":"))
        summary["extraUpdated"] = ex.get("updated")
    except Exception as e:
        print("참고 정보 만들기 실패:", e)
    with open(os.path.join(DATA, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, separators=(",", ":"))
    print(f"앱 데이터 완료: 종목 파일 {len(written)}개 · 후보 {len(cands)}개")


if __name__ == "__main__":
    main()
