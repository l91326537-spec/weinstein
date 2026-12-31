# -*- coding: utf-8 -*-
"""
30주선 급등 돌파 연구: 30주선 아래에 있던 종목이 한 주에 크게 올라 30주선 위로 마감하면 (2026-11-30 주 FTNT +28%) 다음 주 시가에 사도 되는지.

실제 규칙은 바꾸지 않고 비교만 합니다.
  신호 = 지난주 종가 < 30주선, 이번 주 종가 > 30주선. 30주선이 10주 전보다 +2% 넘게 오르는 중
  매수 = 다음 주 시가 · 처음 손절 = 신호 주 30주선 -3% (주봉 종가 손절 + 비상 -3%, backtest.py와 같게)
  파는 법 두 가지: 추적 = 주봉 종가가 그 주 30주선 -3% 아래면 매도 / 4단계 = 손절선 그대로 두고 4단계까지 보유

  1. 주간 상승률 구간별: 4·13·26주 뒤 오른 비율·중간값·평균, S&P500보다 나은 비율, 규칙대로 판 R
  2. +15% 신호를 거래량·시장 단계·30주선 기울기로 나눠 보기
  3. 기간별 (5년 토막)
  4. 계좌 전체: 앱 규칙에 이 신호를 더하면 (흔들기 8번, 이웃 시안 포함)

실행: python burst_study.py        (2006년부터, 결과 docs/backtest/burst_result.md)
"""
import argparse, os, sys

import numpy as np
import pandas as pd

import screener as S
import backtest as B
from gap_study import EMERG, portfolio

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_MD = os.path.join(HERE, "docs", "backtest", "burst_result.md")
FW = (4, 13, 26)
GAIN = [("+5% 미만", -99, 5), ("+5~10%", 5, 10), ("+10~15%", 10, 15), ("+15~20%", 15, 20), ("+20% 이상", 20, 9999)]
ERAS = [("2006~2010", 2006, 2010), ("2011~2015", 2011, 2015), ("2016~2020", 2016, 2020), ("2021~", 2021, 2100)]


def fwd(f, i, spy_o, spy_c):
    """i주 신호 → i+1주 시가 매수, n주째 종가까지 수익률과 S&P500 대비"""
    o, c = f["open"].values, f["close"].values
    e, d = o[i + 1], {}
    for n in FW:
        k = i + n
        if k < len(f) and e > 0:
            r = c[k] / e - 1
            a, b = spy_o.asof(f.index[i + 1]), spy_c.asof(f.index[k])
            d[f"r{n}"], d[f"x{n}"] = r * 100, (r - (b / a - 1)) * 100
    return d


def events(frames, start, spy_o, spy_c, caps):
    out, base = [], []
    rng = np.random.default_rng(5)
    for t, f in frames.items():
        c, ma, sl, vr, dv = (f[k].values for k in ("close", "ma30", "slope", "vr", "dollar_vol"))
        for i in range(1, len(f) - 1):
            if f.index[i] < start or not (ma[i] > 0 and ma[i - 1] > 0) or np.isnan(sl[i]):
                continue
            if c[i] < S.CFG["min_price"] or not dv[i] >= S.CFG["min_dollar_vol"]:
                continue
            if not c[i] > ma[i]:
                continue
            if c[i - 1] >= ma[i - 1]:                        # 비교용: 오르는 30주선 위에 있는 아무 주 (3%만 뽑음)
                if sl[i] > 2 and rng.random() < 0.03:
                    base.append(dict(ticker=t, sig_date=f.index[i], cap=caps.get(t), **fwd(f, i, spy_o, spy_c)))
                continue
            e, s0 = f["open"].values[i + 1], ma[i] * 0.97
            ev = dict(ticker=t, sig_date=f.index[i], cap=caps.get(t), gain=(c[i] / c[i - 1] - 1) * 100, slope=sl[i], vr=vr[i],
                      ext=(c[i] / ma[i] - 1) * 100, mkt=f["mkt"].values[i], **fwd(f, i, spy_o, spy_c))
            s0 = min(s0, e * (1 - B.BT["min_stop_pct"] / 100))
            if e > s0 > 0:
                for key, mx in (("ma", 3), ("st4", None)):
                    ent, ex, e_, px, R, wk, why, st = B._hold_from(f, i + 1, e, s0, False, None, None, "close", False, EMERG, ma_exit=mx)
                    ev[key] = dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e_, exit=px, stop0=st, R=R,
                                   ret=(px / e_ - 1) * 100 - 2 * B.BT["cost_pct"], weeks=wk, why=why, score=80.0, signal="급등",
                                   stage_label=f["stage_label"].iloc[i], dup=False, kind="BURST")
            out.append(ev)
    return out, base


def summ(x):
    r = dict(n=len(x), weeks=len({e["sig_date"] for e in x}))
    for n in FW:
        a = np.array([e[f"r{n}"] for e in x if f"r{n}" in e])
        b = np.array([e[f"x{n}"] for e in x if f"x{n}" in e])
        r[n] = dict(win=(a > 0).mean() * 100, med=np.median(a), avg=a.mean(), beat=(b > 0).mean() * 100, xmed=np.median(b)) if len(a) else {}
    for key in ("ma", "st4"):
        R = np.array([e[key]["R"] for e in x if key in e])
        q = np.array([e[key]["ret"] for e in x if key in e])
        r[key] = dict(win=(R > 0).mean() * 100, R=R.mean(), med=np.median(q), ret=q.mean(),
                      top=R[np.argsort(R)[:-max(1, len(R) // 20)]].mean() if len(R) > 20 else np.nan) if len(R) else {}
    # 같은 주에 몰린 신호를 한 덩어리로 다시 뽑아 13주 승률의 오차 범위
    g = {}
    for e in x:
        if "r13" in e:
            g.setdefault(e["sig_date"], []).append(e["r13"] > 0)
    if len(g) >= 10:
        k, w = np.array([len(v) for v in g.values()]), np.array([sum(v) for v in g.values()])
        ix = np.random.default_rng(3).integers(0, len(k), (2000, len(k)))
        s = w[ix].sum(1) / k[ix].sum(1) * 100
        r["ci"] = (np.percentile(s, 5), np.percentile(s, 95))
    return r


def main(argv=None, fetch=None, universe=None):
    ap = argparse.ArgumentParser(description="30주선 급등 돌파 연구")
    ap.add_argument("--start", default="2006-01-01")
    ap.add_argument("--min-score", type=int, default=80)
    ap.add_argument("--shake", type=int, default=8)
    ap.add_argument("--out", default=OUT_MD)
    args = ap.parse_args(argv)
    start = pd.Timestamp(args.start)
    uni = {k: v for k, v in (universe or S.load_universe()).items() if v.get("bench") == "us"}
    if not S.ADR_BUY:      # backtest.py와 같게
        uni = {k: v for k, v in uni.items() if v.get("src") not in ("adr", "adr_mid") or v.get("mine")}
    years = (pd.Timestamp.today() - start).days / 365.25 + 3
    need = list(uni) + list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF) + list(S.MARKET) + ["SPY", "QQQ"]
    dfs = (fetch or (lambda n: S.fetch_weekly(n, years=years)))(need)
    if "^GSPC" not in dfs:
        sys.exit("S&P500 지수 데이터를 받지 못했습니다.")
    frames, market = B.build_frames(dfs, uni)
    cal = dfs["^GSPC"].index[dfs["^GSPC"].index >= start]
    B.EXIT.clear(); B.EXIT.update(B.EXITS["E 4단계까지 보유"])
    B.STOP.clear(); B.STOP.update(mode="entry", pct=S.CFG["breakout_stop_pct"])
    for f in frames.values():
        f["score"], f["signal"] = f["score2"], f["signal2"]
    caps = {t: v.get("cap") for t, v in uni.items()}
    bench = dfs["SPY"] if "SPY" in dfs else dfs["^GSPC"]     # 종목과 같이 배당 반영
    evs_all, base_all = events(frames, start, bench["Open"].dropna(), bench["Close"].dropna(), caps)
    evs, base = [e for e in evs_all if e["cap"] != "소형"], [e for e in base_all if e["cap"] != "소형"]
    up = [e for e in evs if e["slope"] > 2]
    big = [e for e in up if e["gain"] >= 15]
    print(f"30주선 상향 돌파 {len(evs)}건 · 30주선 오르는 중 {len(up)}건 · +15% 이상 {len(big)}건")

    T1 = [(lab, summ([e for e in up if lo <= e["gain"] < hi])) for lab, lo, hi in GAIN]
    T1 += [("비교: 오르는 30주선 위 아무 주", summ(base))]
    T2 = [("+15% 이상 전체", summ(big)),
          ("거래량 1.3배 이상", summ([e for e in big if e["vr"] >= 1.3])), ("거래량 1.3배 미만", summ([e for e in big if e["vr"] < 1.3])),
          ("거래량 2배 이상", summ([e for e in big if e["vr"] >= 2])),
          ("시장 1·2단계", summ([e for e in big if e["mkt"] in (1, 2)])), ("시장 3단계", summ([e for e in big if e["mkt"] == 3])),
          ("시장 4단계", summ([e for e in big if e["mkt"] == 4])),
          ("30주선 10주 +10% 이상 (FTNT형)", summ([e for e in big if e["slope"] >= 10])),
          ("30주선 평평·하락 중 +15%", summ([e for e in evs if e["gain"] >= 15 and e["slope"] <= 2])),
          ("소형주까지 넣으면", summ([e for e in evs_all if e["gain"] >= 15 and e["slope"] > 2]))]
    T3 = [(lab, summ([e for e in big if a <= e["sig_date"].year <= b])) for lab, a, b in ERAS]

    weak = {t for t, v in uni.items() if v.get("sector") in S.WEAK_SECTORS}
    sig = B.collect_variant(frames, start, "base", "close", caps=caps, stop_mode="close", emerg=EMERG,
                            small=dict(out=True), score_col="score2TPt", b12=10, block_rebreak=13)
    if S.CFG.get("weak_sector_pen") and len(sig):
        sig = sig.assign(score=np.clip(sig["score"].values - np.where(sig["ticker"].isin(weak), S.CFG["weak_sector_pen"], 0), 0, 100))
    q = dict(o=dfs["QQQ"]["Open"], c=dfs["QQQ"]["Close"], mkt=market, frac=1.0, half3=False, filt=True, band=25) if "QQQ" in dfs else None

    def add(key, g, lo=2, score=84.0, vr=0):                 # 시장 4단계에는 앱처럼 새로 사지 않음. 84 = 노이즈 -3에도 기준을 넘게
        rows = [dict(e[key], score=score) for e in evs if key in e and e["gain"] >= g and e["slope"] > lo and e["vr"] >= vr and e["mkt"] != 4]
        return pd.concat([sig, pd.DataFrame(rows)], ignore_index=True) if rows else sig
    V = [("지금 앱 규칙", sig),
         ("+15% 급등 추가 · 30주선 추적", add("ma", 15)), ("+15% 급등 추가 · 4단계까지", add("st4", 15)),
         ("이웃: +10% · 추적", add("ma", 10)), ("이웃: +20% · 추적", add("ma", 20)),
         ("이웃: +15%·거래량 1.3배 · 추적", add("ma", 15, vr=1.3)), ("이웃: +15%·30주선 +10% · 추적", add("ma", 15, lo=10)),
         ("+15% 급등 먼저 사기 (점수 100) · 추적", add("ma", 15, score=100.0))]
    P = portfolio(V, frames, cal, args.min_score, q, n=args.shake)
    md = report(args, T1, T2, T3, P, cal, len(evs), len(up), len(big))
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        open(args.out, "w", encoding="utf-8").write(md)
    print(md)
    return dict(P=P, n=len(up), big=len(big))


def report(args, T1, T2, T3, P, cal, n_all, n_up, n_big):
    f = B.f_

    def pc(x, d=1):
        v = f(np.nan if x is None else x, d)
        return v if v == "–" else v + "%"
    L = [f"# 30주선 급등 돌파 연구 ({pd.Timestamp.today().date()})", "",
         f"기간 {cal[0].date()} ~ {cal[-1].date()} · 소형주·ADR 제외. 30주선 상향 돌파 {n_all}건, 30주선이 오르는 중 {n_up}건, 그중 한 주 +15% 이상 {n_big}건.",
         "매수 = 다음 주 시가. 처음 손절 = 신호 주 30주선 -3%. 추적 = 주봉 종가가 30주선 -3% 아래면 매도. 4단계 = 손절선 고정, 4단계까지 보유.",
         "지금 살아 있는 종목 위주라 실제보다 좋게 나올 수 있음.", ""]

    def tbl(title, rows):
        L.extend([f"## {title}", "",
                  "| 구분 | 건수 (주) | 4주 승률 | 13주 승률 (90% 범위) | 13주 중간값 | 13주 평균 | 13주 S&P500 이김 | 26주 승률 | 26주 중간값 | 26주 평균 | 26주 S&P500 이김 | 추적: 승률·중간값·평균·R | 추적 R (상위 5% 빼면) | 4단계: 승률·R |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"])
        for lab, r in rows:
            a, b, c, m, s = r[4], r[13], r[26], r["ma"], r["st4"]
            ci = f" ({r['ci'][0]:.0f}~{r['ci'][1]:.0f})" if "ci" in r else ""
            L.append(f"| {lab} | {r['n']} ({r['weeks']}) | {pc(a.get('win'), 0)} | {pc(b.get('win'), 0)}{ci} | {pc(b.get('med'))} | {pc(b.get('avg'))} | "
                     f"{pc(b.get('beat'), 0)} | {pc(c.get('win'), 0)} | {pc(c.get('med'))} | {pc(c.get('avg'))} | {pc(c.get('beat'), 0)} | "
                     f"{pc(m.get('win'), 0)} · {pc(m.get('med'))} · {pc(m.get('ret'))} · {f(m.get('R', np.nan), 2)}R | {f(m.get('top', np.nan), 2)} | "
                     f"{pc(s.get('win'), 0)} · {f(s.get('R', np.nan), 2)}R |")
        L.append("")
    tbl("1. 한 주 상승률별 (30주선 오르는 중)", T1)
    tbl("2. +15% 이상을 나눠 보기", T2)
    tbl("3. +15% 이상, 기간별", T3)
    L.extend(["## 4. 계좌 전체 (6종목, QQQ 채움, 4단계 현금)", "",
              f"급등 신호는 시장 4단계가 아닐 때만 추가. 흔들기 = 시작 주 0~52주 늦추기 + 점수 ±3 노이즈, {args.shake}번. '나은 횟수'는 첫 줄과 비교 (6/8 이상이어야 채택).", "",
              "| 방법 | 연평균 | 최대낙폭 | ~2015 | 2016~ | 거래 | 흔들기 중앙값 | 연평균 나은 횟수 | 낙폭 나은 횟수 |", "|---|---|---|---|---|---|---|---|---|"])
    for r in P:
        c, a, b = r["row"]["c"], r["row"]["a"], r["row"]["b"]
        L.append(f"| {r['name']} | {pc(c.get('cagr'))} | {pc(c.get('mdd'))} | {pc(a.get('cagr'))} | {pc(b.get('cagr'))} | {r['nt']} | "
                 f"{pc(np.nanmedian(r['cg']) if r['cg'] else np.nan)} | {r.get('win', '–')} | {r.get('wmd', '–')} |")
    L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    main()
