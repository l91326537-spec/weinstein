# -*- coding: utf-8 -*-
"""
실적이 확 좋아지는 소형주 연구 (규칙·점수는 바꾸지 않음, 읽기만)

질문 1. 지금 '소형주 제외'는 지금 기준 크기(지금 러셀2000 소속)로 고릅니다.
        옛날에 작았다가 지금 커진 회사는 '대형'으로, 지금 작은 회사만 '소형'으로 보니 미래를 아는 셈일 수 있음
        → 신호 주의 '그 주 거래대금 순위'(지난 10주 평균 거래대금, 전체 종목 중 %)로 그때 소형을 다시 정해
          소형 빼기가 여전히 도움이 되는지 (2000년부터, 2000~2005는 규칙을 만들 때 안 쓴 기간)
        그때 소형 기준선 = 마지막 1년 동안 '지금 소형' 종목 비율과 같은 순위 % (지금은 두 기준이 같아지도록 맞춤)
질문 2. 그때 소형 중 실적이 확 좋아진 종목만 열어 주면 나아지는지
        실적 = SEC XBRL companyfacts의 분기 매출·희석 EPS. 신호 주 금요일 '전에' 공시(10-Q·10-K 접수일)된 값만 씀
        (같은 분기를 나중에 고친 값은 그 정정 공시 접수일부터 씀 → 미래 데이터 없음)
        4분기는 연간 − 9개월 누적 (둘 다 공시된 날부터)
        실적 강함 = 최근 분기 EPS 전년 같은 분기 대비 +25% 이상(적자→흑자 포함) 그리고 매출 +20% 이상
        가속 = 실적 강함 + EPS나 매출 증가율이 바로 전 분기보다 높음
        XBRL은 소형 회사 2011년부터라 이 부분은 2012년부터만 봄 (2000~2005는 확인 불가)

계좌: 80점+ · 최대 6종목 · 남는 돈 QQQ(4단계 현금) · 금요일 종가 손절 + 비상 -3% (oos_study 기준 계좌와 같음)
흔들기 8번: 시작 주 0~52주 늦춤 + 점수 ±3 + 같은 주 순서 무작위. 채택 기준 8번 중 6번+
실행: python small_earn_study.py      (SEC_UA 환경변수 필요: 'User-Agent' 이름 + 연락 이메일)
결과: research/small_earn_날짜.md
"""
import argparse, datetime as dt, os, sys, time

import numpy as np
import pandas as pd

import screener as S
import backtest as B
import oos_study as O

HERE = os.path.dirname(os.path.abspath(__file__))
FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A", "10-KT", "10-QT", "10-KT/A"}
REV_TAGS = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax",
            "SalesRevenueNet", "SalesRevenueGoodsNet", "RevenuesNetOfInterestExpense"]
EPS_TAGS = ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic"]
# 실적 조건 (이름, EPS 증가 % 이상, 매출 증가 % 이상, 가속 필요) · None = 그 항목은 안 봄
EARN = [("실적 강함 (EPS +25% · 매출 +20%)", 25, 20, False),
        ("실적 강함 + 가속", 25, 20, True),
        ("이웃: 느슨 (EPS +15% · 매출 +10%)", 15, 10, False),
        ("이웃: 엄격 (EPS +40% · 매출 +25%)", 40, 25, False),
        ("이웃: 매출만 +25%", None, 25, False),
        ("이웃: EPS만 +25%", 25, None, False)]


# ---------------- SEC 실적 ----------------
def sec_get_all(tickers, minutes=45):
    """ticker -> companyfacts json (필요한 부분만 줄여서). SEC_UA 없으면 빈 dict"""
    import requests
    ua = " ".join((os.environ.get("SEC_UA") or "").split())
    if not ua:
        print("  [SEC] SEC_UA가 없어 실적을 받지 않음")
        return {}
    H = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}

    def get(url):
        for k in range(3):
            try:
                r = requests.get(url, headers=H, timeout=60)
                time.sleep(0.12)
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                return r.json()
            except Exception:
                time.sleep(2 + 3 * k)
        return None
    tk = get("https://www.sec.gov/files/company_tickers.json")
    if not tk:
        print("  [SEC] 종목 목록 실패")
        return {}
    t2cik = {}
    for v in tk.values():
        t = str(v["ticker"]).upper().replace(".", "-")
        t2cik.setdefault(t, int(v["cik_str"]))
    out, miss, t0 = {}, 0, time.time()
    todo = [t for t in tickers if t in t2cik]
    print(f"  [SEC] {len(tickers)}종목 중 SEC 번호 있는 {len(todo)}종목 실적 받는 중...")
    for n, t in enumerate(todo):
        if (time.time() - t0) / 60 > minutes:
            print(f"  [SEC] 시간 한도로 {n}종목에서 멈춤")
            break
        js = get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{t2cik[t]:010d}.json")
        if not js:
            miss += 1
            continue
        g = js.get("facts", {}).get("us-gaap", {})
        out[t] = {"facts": {"us-gaap": {c: g[c] for c in REV_TAGS + EPS_TAGS if c in g}}}
        if (n + 1) % 200 == 0:
            print(f"    {n + 1}/{len(todo)} ({(time.time() - t0) / 60:.0f}분)")
    print(f"  [SEC] 받은 종목 {len(out)} · 실패 {miss} · {(time.time() - t0) / 60:.0f}분")
    return out


def _records(js, tags, unit):
    """(시작, 끝) -> [(접수일, 태그 순서, 값)]"""
    g = (js or {}).get("facts", {}).get("us-gaap", {})
    out = {}
    for pri, c in enumerate(tags):
        for r in g.get(c, {}).get("units", {}).get(unit, []):
            if r.get("form") not in FORMS or "start" not in r:
                continue
            try:
                key = (pd.Timestamp(r["start"]), pd.Timestamp(r["end"]))
                out.setdefault(key, []).append((pd.Timestamp(r["filed"]), pri, float(r["val"])))
            except Exception:
                continue
    return out


def _pick(lst, t, kind):
    """t 전에(엄격히) 접수된 것 중 가장 늦은 접수일의 값. 같은 날 여러 태그면 매출은 큰 값(전체 매출), EPS는 희석 EPS 우선"""
    ok = [x for x in lst if x[0] < t]
    if not ok:
        return None
    f = max(x[0] for x in ok)
    same = [x for x in ok if x[0] == f]
    return max(x[2] for x in same) if kind == "rev" else min(same, key=lambda x: x[1])[2]


def quarter_series(js, kind):
    """분기 끝 -> [(쓸 수 있게 된 날(그날 다음부터 사용), 값)] (날짜순). 4분기 = 연간 − 9개월 누적"""
    rec = _records(js, REV_TAGS if kind == "rev" else EPS_TAGS, "USD" if kind == "rev" else "USD/shares")
    q = {}
    ann, y9 = {}, {}
    for (s, e), lst in rec.items():
        d = (e - s).days
        if 80 <= d <= 100:
            for f in sorted({x[0] for x in lst}):
                q.setdefault(e, []).append((f, _pick(lst, f + pd.Timedelta(days=1), kind)))
        elif 350 <= d <= 380:
            ann[(s, e)] = lst
        elif 260 <= d <= 285:
            y9[(s, e)] = lst
    for (s, e), la in ann.items():
        cand = [(k, l) for k, l in y9.items() if abs((k[0] - s).days) <= 7 and 80 <= (e - k[1]).days <= 100]
        if not cand:
            continue
        l9 = cand[0][1]
        for f in sorted({x[0] for x in la} | {x[0] for x in l9}):
            a, b = _pick(la, f + pd.Timedelta(days=1), kind), _pick(l9, f + pd.Timedelta(days=1), kind)
            if a is not None and b is not None:
                q.setdefault(e, []).append((f, a - b))
    return {e: sorted(v, key=lambda x: x[0]) for e, v in q.items()}


def _asof(q, d):
    """d(신호 주 금요일) 전에 접수된 값만: 분기 끝 -> 값"""
    out = {}
    for e, lst in q.items():
        if e >= d:
            continue
        v = None
        for f, val in lst:
            if f < d:
                v = val
            else:
                break
        if v is not None:
            out[e] = v
    return out


def _growth(snap, e, eps):
    """분기 e의 전년 같은 분기 대비 증가율 %. 적자→흑자는 +무한, 비교 불가면 nan"""
    if e not in snap:
        return np.nan
    pr = [p for p in snap if abs((e - p).days - 364) <= 21]
    if not pr:
        return np.nan
    p = min(pr, key=lambda x: abs((e - x).days - 364))
    cur, prv = snap[e], snap[p]
    if prv > 0:
        return (cur / prv - 1) * 100
    if eps and cur > 0:
        return np.inf
    return np.nan if prv == 0 else (-np.inf if cur < prv else np.nan)


def earn_features(series, ticker, d):
    """신호 주 d에 알 수 있던 최근 분기 실적. 없으면 has=False"""
    z = dict(has=False, eps_g=np.nan, rev_g=np.nan, eps_g1=np.nan, rev_g1=np.nan, age=np.nan)
    s = series.get(ticker)
    if not s:
        return z
    se, sr = _asof(s["eps"], d), _asof(s["rev"], d)
    ends = sorted(set(se) | set(sr))
    if not ends or (d - ends[-1]).days > 200:
        return z
    L = ends[-1]
    prev = [e for e in ends if (L - e).days >= 45]
    L1 = prev[-1] if prev and (L - prev[-1]).days <= 120 else None
    z.update(has=True, age=(d - L).days, eps_g=_growth(se, L, True), rev_g=_growth(sr, L, False))
    if L1 is not None:
        z.update(eps_g1=_growth(se, L1, True), rev_g1=_growth(sr, L1, False))
    return z


def spot(series, t, d):
    """확인용: d에 알던 최근 분기와 전년 같은 분기의 매출·EPS"""
    s = series.get(t)
    if not s:
        return None
    se, sr = _asof(s["eps"], d), _asof(s["rev"], d)
    ends = sorted(set(se) | set(sr))
    if not ends:
        return None
    L = ends[-1]
    pr = [p for p in ends if abs((L - p).days - 364) <= 21]
    p = pr[-1] if pr else None
    return dict(q=L.date(), rev=sr.get(L), rev_p=sr.get(p), eps=se.get(L), eps_p=se.get(p))


def earn_pass(z, eps_min, rev_min, accel):
    if not z["has"]:
        return False
    ok = True
    if eps_min is not None:
        ok &= bool(z["eps_g"] >= eps_min)          # nan → False, +무한(적자→흑자) → True
    if rev_min is not None:
        ok &= bool(z["rev_g"] >= rev_min)
    if ok and accel:
        ok = bool((z["eps_g"] > z["eps_g1"]) or (z["rev_g"] > z["rev_g1"]))
    return ok


# ---------------- 본체 ----------------
def main(argv=None, fetch=None, universe=None, facts=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2000-01-01")
    ap.add_argument("--insample-from", default="2006-01-01")
    ap.add_argument("--earn-from", default="2012-01-01", help="실적 비교 시작 (소형 회사 XBRL 2011년부터)")
    ap.add_argument("--periods", default="2000-01-01,2006-01-01,2011-01-01,2016-01-01,2021-01-01")
    ap.add_argument("--min-score", type=int, default=80)
    ap.add_argument("--shakes", type=int, default=8)
    ap.add_argument("--sec-minutes", type=float, default=45)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    t_all = time.time()
    start, ins, ef = pd.Timestamp(args.start), pd.Timestamp(args.insample_from), pd.Timestamp(args.earn_from)
    ms = args.min_score
    uni = universe or S.load_universe()
    uni = {k: v for k, v in uni.items() if v.get("bench") == "us" and (S.ADR_BUY or v.get("src") not in ("adr", "adr_mid") or v.get("mine"))}
    need = list(uni) + list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF) + list(S.MARKET) + ["SPY", "QQQ"]
    yrs = (pd.Timestamp.today() - start).days / 365.25 + 3
    print(f"{len(need)}개 종목 주봉 받는 중...")
    dfs = (fetch or (lambda n: S.fetch_weekly(n, years=yrs)))(need)
    if "^GSPC" not in dfs:
        sys.exit("S&P500 지수 데이터를 받지 못했습니다.")
    frames, market = B.build_frames(dfs, uni)
    cal = dfs["^GSPC"].index[dfs["^GSPC"].index >= start]
    end = cal[-1]
    periods = O.parse_periods(args.periods, cal[0], end, ins)
    capmap = {t: v.get("cap") for t, v in uni.items()}
    weak = {t for t, v in uni.items() if v.get("sector") in S.WEAK_SECTORS}
    B.EXIT.clear(); B.EXIT.update(B.EXITS["E 4단계까지 보유"])
    B.STOP.clear(); B.STOP.update(mode="entry", pct=S.CFG["breakout_stop_pct"])
    for f in frames.values():
        f["score"], f["signal"] = f["score2"], f["signal2"]
    allsig = B.collect_variant(frames, start, "base", "stop", caps=capmap, small={}, score_col="score2TPt",
                               b12=10, block_rebreak=13, stop_mode="close", emerg=3)       # 소형주까지 모두 (oos_study 기준과 같은 설정)
    if allsig.empty:
        sys.exit("신호가 없습니다.")
    if S.CFG.get("weak_sector_pen"):
        allsig["score"] = np.clip(allsig["score"] - np.where(allsig["ticker"].isin(weak), S.CFG["weak_sector_pen"], 0), 0, 100)
    allsig = allsig.reset_index(drop=True)
    now_small = (allsig["ticker"].map(capmap) == "소형").values
    qf = dict(o=dfs["QQQ"]["Open"], c=dfs["QQQ"]["Close"], mkt=market, frac=1.0, half3=False, filt=True, band=25) if "QQQ" in dfs else None

    def RP(sg, cal_=cal, order=None):
        return B.run_portfolio(sg, frames, cal_, ms, max_pos=6, fill=qf, max_small=None, caps=capmap, order=order)

    # ----- 그때 크기: 그 주 거래대금 순위 % -----
    stocks = [t for t in frames if t in uni]
    dvp = pd.concat({t: frames[t]["dollar_vol"] for t in stocks}, axis=1).reindex(cal)
    dvp = dvp.where(dvp > 0).rank(axis=1, pct=True) * 100
    last = dvp.index[-52:]
    sm_cols = [t for t in stocks if capmap.get(t) == "소형"]
    has = dvp.loc[last].notna()
    share = float(has[sm_cols].values.sum() / max(1, has.values.sum()) * 100) if sm_cols else 30.0
    cut = share
    lastv = dvp.loc[last]
    agree = float(((lastv[sm_cols] <= cut) & has[sm_cols]).values.sum() / max(1, has[sm_cols].values.sum()) * 100) if sm_cols else np.nan
    oth_cols = [t for t in stocks if capmap.get(t) != "소형"]
    agree_big = float(((lastv[oth_cols] > cut) & has[oth_cols]).values.sum() / max(1, has[oth_cols].values.sum()) * 100) if oth_cols else np.nan
    pct_at = np.full(len(allsig), np.nan)
    for t, g in allsig.groupby("ticker"):
        if t in dvp:
            pct_at[g.index] = dvp[t].reindex(g["sig_date"]).values
    print(f"그때 소형 기준: 그 주 거래대금 순위 하위 {cut:.0f}% (마지막 1년 '지금 소형' 비율) · 마지막 1년 일치 소형 {B.f_(agree, 0)}% · 대·중형 {B.f_(agree_big, 0)}%")

    def pit_small(c):
        return np.nan_to_num(pct_at, nan=0.0) <= c          # 거래대금 없음(아주 드묾)은 소형으로

    hi = allsig["score"].values >= ms
    sd = pd.to_datetime(allsig["sig_date"]).values

    def inp(a, b):
        return (sd >= np.datetime64(a)) & (sd < np.datetime64(b))

    # ----- 질문 1: 계좌 (2000년부터) -----
    V1 = [("지금 규칙 (지금 소형 제외)", ~now_small),
          ("소형 빼지 않음", np.ones(len(allsig), bool)),
          (f"그때 소형 제외 (거래대금 하위 {cut:.0f}%)", ~pit_small(cut)),
          (f"이웃: 그때 소형 제외 (하위 {cut * 0.75:.0f}%)", ~pit_small(cut * 0.75)),
          (f"이웃: 그때 소형 제외 (하위 {cut * 1.25:.0f}%)", ~pit_small(cut * 1.25))]
    rng = np.random.default_rng(2026)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(args.shakes)]

    def run_set(V, cal0):
        cur, sh = {}, {}
        for nm, m in V:
            sg = allsig[m]
            e_, t_ = RP(sg, cal_=cal0)
            cur[nm] = (e_["equity"], t_)
            sh[nm] = []
            for k, seed in plan:
                cal2 = cal0[min(k, len(cal0) - 20):]
                r2 = np.random.default_rng(seed)
                s3 = sg[sg["entry_date"] >= cal2[0]]
                s3 = s3.assign(score=np.clip(s3["score"] + r2.uniform(-3, 3, len(s3)), 0, 100), rk=r2.random(len(s3)))
                sh[nm].append(RP(s3, cal_=cal2, order="rk")[0]["equity"])
            c = O.cstat(e_["equity"])
            print(f"  {nm}: 연평균 {B.f_(c['cagr'])}% · 최대낙폭 {B.f_(c['mdd'])}% · 거래 {len(t_)}건 · 흔들기 {len(sh[nm])}번")
        return cur, sh
    print("질문 1: 소형 빼기 (지금 기준 vs 그때 기준) 계좌 + 흔들기...")
    cur1, sh1 = run_set(V1, cal)

    # ----- 질문 2: 실적 -----
    cal_e = cal[cal >= ef]
    zs = [dict(has=False)] * len(allsig)
    cov = {}
    if len(cal_e) > 30:
        want = sorted(set(allsig.loc[(allsig["score"] >= ms - 10) & (allsig["sig_date"] >= ef - pd.Timedelta(days=400)), "ticker"]) | {t for t in ("NVDA", "AAPL", "MSFT", "CELH", "SMCI") if t in frames})
        F = facts if facts is not None else sec_get_all(want, args.sec_minutes)
        series = {}
        for t in want:
            if t in F:
                series[t] = dict(eps=quarter_series(F[t], "eps"), rev=quarter_series(F[t], "rev"))
        zs = [earn_features(series, t, pd.Timestamp(d)) if d >= ef else dict(has=False)
              for t, d in zip(allsig["ticker"], allsig["sig_date"])]
        cov = dict(n_tk=len(want), got=len(series), spot=[])
        for t, d in (("NVDA", "2023-12-01"), ("AAPL", "2023-12-01"), ("MSFT", "2024-05-31"), ("CELH", "2023-06-02"), ("SMCI", "2023-09-01")):
            if t in series:
                cov["spot"].append((t, d, spot(series, t, pd.Timestamp(d))))
    has_e = np.array([z.get("has", False) for z in zs])
    E = {nm: np.array([earn_pass(z, a, b, c) if z.get("has") else False for z in zs]) for nm, a, b, c in EARN}
    ein = inp(ef, end + pd.Timedelta(days=1))

    small_p = pit_small(cut)
    V2 = [(f"그때 소형 제외 (기준)", ~small_p),
          ("소형 빼지 않음", np.ones(len(allsig), bool)),
          ("지금 규칙 (지금 소형 제외)", ~now_small)]
    for nm, *_ in EARN:
        V2.append((f"그때 소형 중 {nm}만 허용", ~small_p | E[nm]))
    V2.append(("지금 소형 중 실적 강함만 허용", ~now_small | E[EARN[0][0]]))
    cur2, sh2 = ({}, {})
    if len(cal_e) > 30 and has_e.any():
        print(f"질문 2: 실적 좋은 소형 허용 ({cal_e[0].date()}부터) 계좌 + 흔들기...")
        cur2, sh2 = run_set(V2, cal_e)

    # ---------- 보고서 ----------
    L = []
    P = lambda s="": L.append(s)
    pct = lambda x, d=1: "–" if x is None or pd.isna(x) or np.isinf(x) else f"{x:.{d}f}"

    def srow(m):
        s = B.stats_trades(allsig[m])
        return f"{s.get('n', 0)} · {pct(s.get('win'), 0)}% · {pct(s.get('avgR'), 2)}"

    def wins(sh, a_nm, b_nm, a=None, b=None):
        xs, ys = sh.get(a_nm, []), sh.get(b_nm, [])
        if not xs or not ys:
            return ""
        w = 0
        for x, y in zip(xs, ys):
            x_, y_ = (O.sl(x, a, b), O.sl(y, a, b)) if a is not None else (x, y)
            w += O.cstat(x_)["cagr"] > O.cstat(y_)["cagr"]
        return f"{w}/{min(len(xs), len(ys))}"

    P(f"# 실적 좋아지는 소형주 연구 ({dt.date.today().isoformat()})")
    P()
    P(f"- 데이터: {cal[0].date()} ~ {end.date()} · 종목 {len(stocks)}개 (지금 소형 {len(sm_cols)}개) · 신호 {len(allsig)}개 ({ms}점+ {int(hi.sum())}개)")
    P(f"- 그때 소형 = 신호 주에 '지난 10주 평균 거래대금' 순위가 전체 종목 중 하위 {cut:.0f}%. 이 %는 마지막 1년 동안 '지금 소형'(러셀2000) 종목 비율. "
      f"마지막 1년에 두 기준이 같은 비율: 지금 소형 {pct(agree, 0)}% · 대·중형 {pct(agree_big, 0)}%")
    P(f"- 계좌: {ms}점+ · 최대 6종목 · 한 번 위험 {B.BT['risk_pct']}% · 남는 돈 QQQ(4단계 현금) · 금요일 종가 손절 + 비상 -3% · 4단계까지 보유")
    P("- 생존 편향: 종목 목록이 지금 지수 종목. 상장 폐지된 옛 소형주는 빠져 있어 소형주 성적은 실제보다 좋게 나올 수 있음 (러셀2000 과거 구성 기록은 무료로 없음)")
    P()
    P(f"## 1. 신호 하나씩 ({ms}점+, 수 · 승률 · 평균 R)")
    P()
    P("| 기간 | 지금 소형 | 지금 대·중형 (지금 규칙이 사는 신호) | 그때 소형 | 그때 대·중형 | 지금 대·중형인데 그때 소형 (나중에 커진 회사) |")
    P("|---|---|---|---|---|---|")
    for pn, a, b, tag in periods + [("전체", cal[0], end + pd.Timedelta(days=1), "")]:
        m = hi & inp(a, b)
        P(f"| {pn}{' (안 씀)' if tag == '안 쓴 기간' else ''} | {srow(m & now_small)} | {srow(m & ~now_small)} | {srow(m & small_p)} | {srow(m & ~small_p)} | {srow(m & ~now_small & small_p)} |")
    P()
    P("## 2. 질문 1 계좌: 소형 빼기를 그때 기준으로 바꾸면")
    P()
    P("칸마다 '연평균 / 최대낙폭', 괄호는 흔들기에서 '소형 빼지 않음'보다 연평균이 높은 횟수 (= 그 소형 빼기가 도움이 된 횟수).")
    P()
    segs = periods + [("만든 기간 전체", ins, end + pd.Timedelta(days=1), "만든 기간"), ("전체", cal[0], end + pd.Timedelta(days=1), "")]
    P("| 시안 | " + " | ".join(f"{p[0]}{' (안 씀)' if p[3] == '안 쓴 기간' else ''}" for p in segs) + " | 거래 수 · 평균 R |")
    P("|" + "---|" * (len(segs) + 2))
    ref = "소형 빼지 않음"
    for nm, _ in V1:
        e_, t_ = cur1[nm]
        cells = []
        for _, a, b, _ in segs:
            c = O.cstat(O.sl(e_, a, b))
            w = "" if nm == ref else f" ({wins(sh1, nm, ref, a, b)})"
            cells.append(f"{pct(c['cagr'])}% / {pct(c['mdd'])}%{w}")
        st = B.stats_trades(t_)
        P(f"| {nm} | " + " | ".join(cells) + f" | {st.get('n', 0)} · {pct(st.get('avgR'), 2)} |")
    P()
    P(f"## 3. 질문 2: 실적 ({ef.date()}부터 신호, 신호 주 금요일 전에 공시된 분기 실적)")
    P()
    if cov:
        P(f"- SEC 실적: 찾은 종목 {cov['n_tk']}개 중 받은 종목 {cov['got']}개")
    for lab, m in (("그때 소형", small_p), ("지금 소형", now_small), ("그때 대·중형", ~small_p)):
        mm = hi & ein & m
        P(f"- {ms}점+ {lab} 신호 {int(mm.sum())}개 중 실적 데이터 있음 {int((mm & has_e).sum())}개 ({pct((mm & has_e).sum() / max(1, mm.sum()) * 100, 0)}%)")
    P()
    zz = [z for z, m in zip(zs, hi & ein & has_e) if m]
    if zz:
        eg, rg = np.array([z["eps_g"] for z in zz], float), np.array([z["rev_g"] for z in zz], float)
        P(f"- 실적 있는 {ms}점+ 신호 중 EPS 증가율을 잴 수 있음 {pct(np.mean(~np.isnan(eg)) * 100, 0)}% (적자→흑자 {pct(np.mean(np.isposinf(eg)) * 100, 0)}%) · "
          f"매출 증가율을 잴 수 있음 {pct(np.mean(~np.isnan(rg)) * 100, 0)}% · 매출 증가율 중앙값 {pct(np.nanmedian(rg[np.isfinite(rg)]) if np.isfinite(rg).any() else np.nan, 0)}%")
    for t, d, v in (cov.get("spot") or []):
        if v:
            f9 = lambda x: np.nan if x is None else x / 1e9
            P(f"- 확인 {t} ({d}에 알던 값): {v['q']} 분기 매출 {pct(f9(v['rev']), 2)}십억$ (전년 {pct(f9(v['rev_p']), 2)}) · EPS {pct(v['eps'], 2)} (전년 {pct(v['eps_p'], 2)})")
    P()
    P(f"신호 하나씩 ({ms}점+, 수 · 승률 · 평균 R). '조건 아님'은 실적 데이터는 있는데 조건을 못 채운 신호.")
    P()
    P("| 실적 조건 | 그때 소형: 조건 맞음 | 그때 소형: 조건 아님 | 그때 소형: 데이터 없음 | 그때 대·중형: 조건 맞음 | 그때 대·중형: 조건 아님 |")
    P("|---|---|---|---|---|---|")
    for nm, *_ in EARN:
        e = E[nm]
        P(f"| {nm} | {srow(hi & ein & small_p & e)} | {srow(hi & ein & small_p & has_e & ~e)} | {srow(hi & ein & small_p & ~has_e)} | "
          f"{srow(hi & ein & ~small_p & e)} | {srow(hi & ein & ~small_p & has_e & ~e)} |")
    P()
    mid = pd.Timestamp(int(ef.year + max(1, round((end.year - ef.year) / 2))), 1, 1)
    halves = [(f"{ef.year}~{mid.year - 1}", ef, mid), (f"{mid.year}~", mid, end + pd.Timedelta(days=1))]
    P("기간 나눠 (실적 강함 기준, 그때 소형)")
    P()
    P("| 기간 | 조건 맞음 | 조건 아님 | 그때 대·중형 전체 |")
    P("|---|---|---|---|")
    e0 = E[EARN[0][0]]
    for pn, a, b in halves:
        m = hi & inp(a, b)
        P(f"| {pn} | {srow(m & small_p & e0)} | {srow(m & small_p & has_e & ~e0)} | {srow(m & ~small_p)} |")
    P()
    if cur2:
        P("## 4. 질문 2 계좌: 그때 소형 중 실적 좋은 것만 열어 주면")
        P()
        P(f"{cal_e[0].date()}부터. 칸마다 '연평균 / 최대낙폭', 괄호는 흔들기에서 '그때 소형 제외 (기준)'보다 연평균이 높은 횟수. 채택 기준 8번 중 6번+.")
        P()
        segs2 = halves + [("전체", cal_e[0], end + pd.Timedelta(days=1))]
        P("| 시안 | " + " | ".join(p[0] for p in segs2) + " | 거래 수 · 평균 R | 그중 그때 소형 거래 |")
        P("|" + "---|" * (len(segs2) + 3))
        ref2 = V2[0][0]
        for nm, _ in V2:
            e_, t_ = cur2[nm]
            cells = []
            for _, a, b in segs2:
                c = O.cstat(O.sl(e_, a, b))
                w = "" if nm == ref2 else f" ({wins(sh2, nm, ref2, a, b)})"
                cells.append(f"{pct(c['cagr'])}% / {pct(c['mdd'])}%{w}")
            st = B.stats_trades(t_)
            if len(t_):
                key = set(zip(allsig.loc[small_p, "ticker"], pd.to_datetime(allsig.loc[small_p, "entry_date"])))
                ts = t_[[(a, pd.Timestamp(b)) in key for a, b in zip(t_["ticker"], t_["entry_date"])]]
                ss = B.stats_trades(ts)
            else:
                ss = dict(n=0)
            P(f"| {nm} | " + " | ".join(cells) + f" | {st.get('n', 0)} · {pct(st.get('avgR'), 2)} | {ss.get('n', 0)} · {pct(ss.get('avgR'), 2)} |")
        P()
    P(f"_실행 {(time.time() - t_all) / 60:.0f}분 · 흔들기 {len(plan)}번_")
    text = "\n".join(L)
    path = args.out or os.path.join(HERE, "research", f"small_earn_{dt.date.today().isoformat()}.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w", encoding="utf-8").write(text)
    print("\n" + text)
    print(f"\n완료 · 보고서 {path}")
    return dict(path=path, n=len(allsig), cut=cut, cov=cov, has=int(has_e.sum()), v1=len(cur1), v2=len(cur2))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    main()
