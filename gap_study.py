# -*- coding: utf-8 -*-
"""
갭 상승 돌파 연구: 금요일 종가가 돌파선 위로 마감한 뒤 월요일 시가가 얼마나 떠서 시작했는지로 나눠 봅니다.

사용자 방식: 금요일 주봉 종가가 돌파선 위 → 월요일 시가 매수, 추격 상한 돌파선 +2~3%.
이 스크립트는 실제 규칙·파라미터를 바꾸지 않고, 같은 돌파(backtest.collect_variant의 'close' 방식이 고른 것)를
여러 방법으로 다시 계산해 비교만 합니다.

  돌파선 L = 그 주 저항선(res), 매수 스톱 가격 = L × 1.005
  손절 = 앱과 같게 L × 1.005 × 0.95 (돌파 매수·되돌림 지정가 공통), 금요일 종가 손절 + 비상 -3%, 4단계까지 보유
  (매수가와 손절 거리가 3%보다 가까우면 매수가 -3%로, backtest.py와 같게)

  1. 갭 크기별 성적: 월요일 시가 ÷ 돌파선 (-·0~2·2~3·3~5·5~10·10%+), 월요일 시가 ÷ 금요일 종가, 금요일 종가 ÷ 돌파선
     → 건수·승률·평균 R·평균 수익. 참고로 '매수가 -5% 손절'(지금 backtest close 방식)로 잰 R도
  2. 기다리기: 돌파선 +3% 지정가를 3주·13주 걸어 두면 몇 %가 체결되고, 체결된 것의 평균 R,
     놓친 것은 월요일에 샀다면 몇 R이었는지
  3. 계좌 전체: 상한 없이 월요일 시가 / 상한 X% 넘으면 건너뜀 / 상한 X% 넘으면 돌파선 +X% 지정가 13주
     → 연평균·최대낙폭, 흔들기 8번(시작 주·점수 ±3)에서 '항상 월요일 시가'보다 나은 횟수

실행: python gap_study.py                 (2006년부터, 80점 이상, 결과 docs/backtest/gap_result.md)
"""
import argparse, os, sys, time

import numpy as np
import pandas as pd

import screener as S
import backtest as B

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_MD = os.path.join(HERE, "docs", "backtest", "gap_result.md")
EMERG = 3            # 앱 규칙: 금요일 종가 손절 + 손절가 -3% 비상 장중 매도
SPLIT = pd.Timestamp("2016-01-01")

GAP_LINE = [("돌파선 아래에서 시작", -99, 0), ("0~2%", 0, 2), ("2~3%", 2, 3), ("3~5%", 3, 5), ("5~10%", 5, 10), ("10% 이상", 10, 999)]
GAP_FRI = [("2% 이상 갭하락", -99, -2), ("0~2% 갭하락", -2, 0), ("0~2% 갭상승", 0, 2), ("2~5% 갭상승", 2, 5), ("5% 이상 갭상승", 5, 999)]
EXT_FRI = [("0~2%", -99, 2), ("2~5%", 2, 5), ("5~10%", 5, 10), ("10% 이상", 10, 999)]


def _trade(f, k0, e, s0, partial):
    """k0주에 e로 매수 (partial = 그 주 중간 체결). 앱 손절 방식. (청산 정보 tuple) 또는 None"""
    s0 = min(s0, e * (1 - B.BT["min_stop_pct"] / 100))
    if not (e > s0 > 0):
        return None
    return B._hold_from(f, k0, e, s0, partial, None, None, "close", False, EMERG)


def _row(t, f, i_sig, tr, score, kind, extra=None):
    ent, ex, e, px, R, wk, why, s0 = tr
    d = dict(ticker=t, sig_date=f.index[i_sig], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0, R=R,
             ret=(px / e - 1) * 100 - 2 * B.BT["cost_pct"], weeks=wk, why=why, score=score, signal="돌파",
             stage_label=f["stage_label"].iloc[i_sig], dup=False, kind=kind)
    d.update(extra or {})
    return d


def _limit(f, j, lim, n):
    """j주(월요일)부터 n주 동안 lim 이하 지정가. (체결 주, 체결가, 중간 체결?) 또는 None"""
    o, lo = f["open"].values, f["low"].values
    for k in range(j, min(j + n, len(f))):
        if lo[k] <= lim:
            return k, min(o[k], lim), o[k] > lim
    return None


def events(frames, sig):
    """close 방식 돌파 거래 → 돌파 한 건마다 갭 정보와 여러 매수 방법의 결과"""
    bk = sig[sig["kind"].isin(["B12", "B2"])] if len(sig) and "kind" in sig else sig.iloc[0:0]
    out = []
    for r in bk.itertuples(index=False):
        f = frames[r.ticker]
        j = f.index.get_loc(r.sig_date)                 # 금요일 종가로 돌파 확인한 주
        if j + 1 >= len(f):
            continue
        L = f["res"].values[j]
        if not (L > 0):
            continue
        trig = L * 1.005
        stop = trig * (1 - S.CFG["breakout_stop_pct"] / 100)
        o1, c0 = f["open"].values[j + 1], f["close"].values[j]
        ev = dict(ticker=r.ticker, sig_date=r.sig_date, score=float(r.score), kind=r.kind, line=L,
                  g_line=(o1 / L - 1) * 100, g_fri=(o1 / c0 - 1) * 100, x_fri=(c0 / L - 1) * 100, R_old=r.R)
        tr = _trade(f, j + 1, o1, stop, False)
        if tr is None:                                   # 월요일 시가가 손절선 아래 → 사지 않음
            continue
        ev["mon"] = _row(r.ticker, f, j, tr, ev["score"], r.kind, dict(gap_pct=ev["g_line"]))
        ev["R"], ev["ret"], ev["weeks"] = tr[4], ev["mon"]["ret"], tr[5]
        for cap in (2, 3, 5):                            # 돌파선 +cap% 지정가 (13주) · 3% 는 앱 isRt와 같은 가격
            lim = L * (1 + cap / 100)
            for n in ((3, 13) if cap == 3 else (13,)):
                fl = _limit(f, j + 1, lim, n)
                key = f"w{cap}_{n}"
                ev[key] = None
                if fl:
                    k, e, part = fl
                    tr2 = _trade(f, k, e, stop, part)
                    if tr2 is not None:
                        ev[key] = _row(r.ticker, f, j, tr2, ev["score"], r.kind, dict(gap_pct=(e / L - 1) * 100))
        out.append(ev)
    return out


def bucket_table(evs, col, bks):
    rows = []
    for lab, lo, hi in bks:
        x = [e for e in evs if lo <= e[col] < hi]
        R = np.array([e["R"] for e in x])
        a = np.array([e["R"] for e in x if e["sig_date"] < SPLIT])
        b = np.array([e["R"] for e in x if e["sig_date"] >= SPLIT])
        ro = np.array([e["R_old"] for e in x])
        rows.append(dict(lab=lab, n=len(x), win=(R > 0).mean() * 100 if len(R) else np.nan, avgR=R.mean() if len(R) else np.nan,
                         medR=np.median(R) if len(R) else np.nan, ret=np.mean([e["ret"] for e in x]) if x else np.nan,
                         big=(R >= 3).mean() * 100 if len(R) else np.nan, a=a.mean() if len(a) else np.nan,
                         b=b.mean() if len(b) else np.nan, old=ro.mean() if len(ro) else np.nan))
    return rows


def wait_table(evs, key, bks, col="g_line"):
    """bks 구간마다: 지정가 체결 비율, 체결된 것 평균 R, 한 건당 기대 R(못 사면 0), 놓친 것을 월요일에 샀다면 평균 R"""
    rows = []
    for lab, lo, hi in bks:
        x = [e for e in evs if lo <= e[col] < hi]
        got = [e for e in x if e.get(key)]
        miss = [e for e in x if not e.get(key)]
        rg = np.array([e[key]["R"] for e in got])
        rows.append(dict(lab=lab, n=len(x), fill=len(got) / len(x) * 100 if x else np.nan,
                         fR=rg.mean() if len(rg) else np.nan, per=rg.sum() / len(x) if x else np.nan,
                         mon=np.mean([e["R"] for e in x]) if x else np.nan,
                         missR=np.mean([e["R"] for e in miss]) if miss else np.nan, nmiss=len(miss),
                         miss3=np.mean([e["R"] >= 3 for e in miss]) * 100 if miss else np.nan))
    return rows


def variants(evs, others):
    """계좌 전체 비교용 신호 묶음: (이름, 신호 DataFrame). others = 돌파 아닌 신호(풀백 등, 그대로)"""
    def mk(pick):
        rows = [r for r in (pick(e) for e in evs) if r is not None]
        return pd.concat([others, pd.DataFrame(rows)], ignore_index=True) if rows else others
    V = [("월요일 시가 항상 (상한 없음)", mk(lambda e: e["mon"]))]
    for cap in (3, 5, 10):
        V.append((f"상한 +{cap}% 넘게 뜨면 건너뜀", mk(lambda e, c=cap: e["mon"] if e["g_line"] <= c else None)))
    for cap in (2, 3, 5):
        V.append((f"상한 +{cap}% 넘게 뜨면 돌파선 +{cap}% 지정가 13주",
                  mk(lambda e, c=cap: e["mon"] if e["g_line"] <= c else e.get(f"w{c}_13"))))
    return V


def portfolio(V, frames, cal, ms0, q, n=8, budget=300):
    rng = np.random.default_rng(71)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = []
    for nm, sg in V:
        e_, t_ = B.run_portfolio(sg, frames, cal, ms0, max_pos=6, fill=q, caps={})
        row = B.curve_row(nm, "", e_["equity"])
        bt = t_[t_["signal"] == "돌파"] if len(t_) else t_
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > budget:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = B.run_portfolio(sg2, frames, cal2, ms0, max_pos=6, fill=q, caps={}, order="rk")
            c_ = B.stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res.append(dict(name=nm, row=row, nt=len(t_), bt=B.stats_trades(bt), cg=cg, md=md))
        print(f"  [갭 계좌] {nm}: 연평균 {B.f_(row['c'].get('cagr'))}% · 최대낙폭 {B.f_(row['c'].get('mdd'))}% · 거래 {len(t_)} · "
              f"흔들기 중앙값 {B.f_(np.nanmedian(cg) if cg else np.nan)}%")
    base, bmd = res[0]["cg"], res[0]["md"]
    for r in res[1:]:
        m = min(len(r["cg"]), len(base))
        r["win"] = f"{sum(1 for a, b in zip(r['cg'], base) if a > b)}/{m}"
        r["wmd"] = f"{sum(1 for a, b in zip(r['md'], bmd) if a > b)}/{m}"
    return res


def main(argv=None, fetch=None, universe=None):
    ap = argparse.ArgumentParser(description="갭 상승 돌파 연구")
    ap.add_argument("--start", default="2006-01-01")
    ap.add_argument("--min-score", type=int, default=80)
    ap.add_argument("--shake", type=int, default=8)
    ap.add_argument("--out", default=OUT_MD)
    args = ap.parse_args(argv)
    start = pd.Timestamp(args.start)
    uni = universe or S.load_universe()
    uni = {k: v for k, v in uni.items() if v.get("bench") == "us"}
    if not S.ADR_BUY:      # backtest.py와 같게
        uni = {k: v for k, v in uni.items() if v.get("src") not in ("adr", "adr_mid") or v.get("mine")}
    years = (pd.Timestamp.today() - start).days / 365.25 + 3
    need = list(uni) + list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF) + list(S.MARKET) + ["SPY", "QQQ"]
    print(f"{len(need)}개 종목 주봉 받기")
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
    weak = {t for t, v in uni.items() if v.get("sector") in S.WEAK_SECTORS}
    base_kw = dict(small=dict(out=True), score_col="score2TPt", b12=10, block_rebreak=13)     # backtest.py와 같게 (소형주 제외)
    sig = B.collect_variant(frames, start, "base", "close", caps=caps, stop_mode="close", emerg=EMERG, **base_kw)
    if S.CFG.get("weak_sector_pen") and len(sig):
        sig = sig.assign(score=np.clip(sig["score"].values - np.where(sig["ticker"].isin(weak), S.CFG["weak_sector_pen"], 0), 0, 100))
    evs = events(frames, sig)
    hi = [e for e in evs if e["score"] >= args.min_score]
    print(f"금요일 종가 확인 돌파 {len(evs)}건 · {args.min_score}점+ {len(hi)}건")
    T = dict(line=bucket_table(hi, "g_line", GAP_LINE), fri=bucket_table(hi, "g_fri", GAP_FRI), ext=bucket_table(hi, "x_fri", EXT_FRI),
             line70=bucket_table([e for e in evs if e["score"] >= args.min_score - 10], "g_line", GAP_LINE),
             w3_3=wait_table(hi, "w3_3", GAP_LINE), w3_13=wait_table(hi, "w3_13", GAP_LINE))
    for r in T["line"]:
        print(f"  [갭] 돌파선 대비 {r['lab']}: {r['n']}건 · 승률 {B.f_(r['win'])}% · 평균 {B.f_(r['avgR'], 2)}R · 수익 {B.f_(r['ret'])}%")
    q = dict(o=dfs["QQQ"]["Open"], c=dfs["QQQ"]["Close"], mkt=market, frac=1.0, half3=False, filt=True, band=25) if "QQQ" in dfs else None
    others = sig[~sig["kind"].isin(["B12", "B2"])] if len(sig) else sig
    ref = ("참고: 지금 backtest close 방식 (매수가 -5% 손절)", sig)
    P = portfolio(variants(evs, others) + [ref], frames, cal, args.min_score, q, n=args.shake)
    md = report(args, T, P, len(evs), len(hi), cal)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        open(args.out, "w", encoding="utf-8").write(md)
        print("결과 저장:", args.out)
    print(md)
    return dict(T=T, P=P, n=len(evs))


def report(args, T, P, n_all, n_hi, cal):
    f = B.f_

    def pc(x, d=1):
        v = f(x, d)
        return v if v == "–" else v + "%"
    L = [f"# 갭 상승 돌파 연구 ({pd.Timestamp.today().date()})", "",
         f"기간 {cal[0].date()} ~ {cal[-1].date()} · 금요일 종가가 돌파선 위로 마감한 돌파 {n_all}건 중 {args.min_score}점+ {n_hi}건 (소형주 제외, backtest.py와 같은 범위)",
         "손절 = 돌파선×1.005×0.95 (앱과 같음), 금요일 종가 손절 + 비상 -3%, 4단계까지 보유. R = 수익 ÷ (매수가 - 손절).", ""]

    def tbl(title, rows, note=""):
        L.extend([f"## {title}", ""] + ([note, ""] if note else []) +
                 ["| 구간 | 건수 | 승률 | 평균 R | R 중앙값 | 평균 수익 | 3R+ | ~2015 R | 2016~ R | 매수가 -5% 손절로 잰 R |",
                  "|---|---|---|---|---|---|---|---|---|---|"])
        for r in rows:
            L.append(f"| {r['lab']} | {r['n']} | {pc(r['win'], 0)} | {f(r['avgR'], 2)} | {f(r['medR'], 2)} | {pc(r['ret'])} | {pc(r['big'], 0)} | "
                     f"{f(r['a'], 2)} | {f(r['b'], 2)} | {f(r['old'], 2)} |")
        L.append("")
    tbl(f"1. 월요일 시가 ÷ 돌파선 ({args.min_score}점+)", T["line"])
    tbl(f"2. 월요일 시가 ÷ 금요일 종가 ({args.min_score}점+)", T["fri"])
    tbl(f"3. 금요일 종가 ÷ 돌파선 ({args.min_score}점+)", T["ext"])
    tbl(f"4. 월요일 시가 ÷ 돌파선 ({args.min_score - 10}점+, 표본 늘려 확인)", T["line70"])
    for no, key, n in ((5, "w3_3", 3), (6, "w3_13", 13)):
        L.extend([f"## {no}. 돌파선 +3% 지정가로 {n}주 기다리면 ({args.min_score}점+)", "",
                  "| 월요일 시가 ÷ 돌파선 | 건수 | 체결 | 체결된 것 평균 R | 한 건당 R (못 사면 0) | 월요일 시가 매수 R | 놓친 것을 월요일에 샀다면 R | 놓친 것 중 3R+ |",
                  "|---|---|---|---|---|---|---|---|"])
        for r in T[key]:
            L.append(f"| {r['lab']} | {r['n']} | {pc(r['fill'], 0)} | {f(r['fR'], 2)} | {f(r['per'], 2)} | {f(r['mon'], 2)} | "
                     f"{f(r['missR'], 2)} ({r['nmiss']}건) | {pc(r['miss3'], 0)} |")
        L.append("")
    L.extend(["## 7. 계좌 전체 (6종목, QQQ 채움, 4단계 현금, 풀백 신호는 그대로)", "",
              f"흔들기 = 시작 주를 0~52주 늦추고 점수에 ±3 노이즈, {args.shake}번. '나은 횟수'는 첫 줄(항상 월요일 시가)과 비교.", "",
              "| 방법 | 연평균 | 최대낙폭 | ~2015 | 2016~ | 거래 | 돌파 거래 승률 · 평균 R | 흔들기 중앙값 | 연평균 나은 횟수 | 낙폭 나은 횟수 |",
              "|---|---|---|---|---|---|---|---|---|---|"])
    for r in P:
        c, a, b = r["row"]["c"], r["row"]["a"], r["row"]["b"]
        L.append(f"| {r['name']} | {pc(c.get('cagr'))} | {pc(c.get('mdd'))} | {pc(a.get('cagr'))} | {pc(b.get('cagr'))} | {r['nt']} | "
                 f"{pc(r['bt'].get('win'), 0)} · {f(r['bt'].get('avgR'), 2)}R | {pc(np.nanmedian(r['cg']) if r['cg'] else np.nan)} | "
                 f"{r.get('win', '–')} | {r.get('wmd', '–')} |")
    L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    main()
