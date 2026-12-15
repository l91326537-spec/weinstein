# -*- coding: utf-8 -*-
"""
규칙을 '만들 때 안 쓴 기간'으로 다시 검증 (과최적화 점검)

지금까지 모든 규칙은 2006-01 ~ 2026년 데이터로 정했습니다 (backtest.py --start 기본값이 처음부터 2006-01-01).
그래서 이 파일은
  1. 2000~2005년 (규칙을 만들 때 한 번도 안 본 기간, 닷컴 붕괴 포함)
  2. 규칙을 만든 2006~2026년을 5년씩 4토막
으로 나눠, 채택된 규칙을 하나씩 '끈' 계좌와 지금 계좌를 비교합니다. 규칙이 진짜라면 안 본 기간에서도, 토막 대부분에서도 도움이 돼야 합니다.
  3. 걸어가며 고르기(walk-forward): 그때까지의 데이터만 보고 매수 점수 기준·손절 방식을 골랐다면 다음 5년 성적이 어땠는지

규칙·점수는 바꾸지 않습니다 (읽기만). 결과는 reports/oos_날짜.md 와 화면 출력.
실행: python oos_study.py                       (2000년부터, 약 40~80분, 인터넷 필요)
      python oos_study.py --shakes 0            (흔들기 없이 빠르게)
"""
import argparse, datetime as dt, os, sys, time

import numpy as np
import pandas as pd

import screener as S
import backtest as B

# 끌 수 있는 규칙: (키, 이름, 종류) · 종류 score = 신호 점수만 다시 계산 / sig = 신호를 다시 모음 / port = 계좌 규칙
RULES = [
    ("sector", "소재·에너지 -10", "score"),
    ("pbheavy", "풀백 거래량 늘어남 -8", "score"),
    ("mkt3", "시장 3단계 -10", "score"),
    ("ext", "이격 20%+ -10 · 30%+ -15", "score"),
    ("late", "2단계 후반 -8", "score"),
    ("base", "기저 길이 가감점 (+4/-8)", "score"),
    ("supply", "바로 위 매물 감점", "score"),
    ("trend", "풀백 30주선 추세 감점", "score"),
    ("pattern", "패턴 가감점 (역헤드앤숄더·천장)", "score"),
    ("b12", "1→2단계 돌파 +10", "score"),
    ("rebreak", "손절 뒤 13주 재돌파 금지", "sig"),
    ("small", "소형주 제외", "sig"),
    ("exit", "금요일 종가 손절 + 비상 -3% (대신 장중 자동 손절)", "sig"),
    ("idx4", "시장 4단계면 지수(QQQ) 현금화", "port"),
]
CHECKS = [("entry_close", "돌파 매수를 금요일 종가 확인 → 월요일 시가로 (사용자 방식)")]
THRESHOLDS = (70, 75, 80, 85)


def parse_periods(text, start, end, insample_from):
    cuts = [pd.Timestamp(x) for x in text.split(",") if x.strip()]
    cuts = [c for c in cuts if c < end]
    if not cuts or cuts[0] > start:
        cuts = [start] + cuts
    cuts[0] = max(cuts[0], start)
    out = []
    for a, b in zip(cuts, cuts[1:] + [end + pd.Timedelta(days=1)]):
        tag = "안 쓴 기간" if b <= insample_from else "만든 기간"
        out.append((f"{a.year}~{(b - pd.Timedelta(days=1)).year}", a, b, tag))
    return out


def sl(eq, a, b):
    return eq[(eq.index >= a) & (eq.index < b)]


def cstat(eq):
    c = B.stats_curve(eq) if len(eq) >= 10 else {}
    return dict(cagr=c.get("cagr", np.nan), mdd=c.get("mdd", np.nan), mar=c.get("mar", np.nan))


def feats(sig, frames):
    """신호마다 신호 주(sig_date)의 점수 재료를 붙임"""
    cols = ["score2", "q_late", "q_base", "q_trend", "q_pat", "q_sup", "q_pin", "mkt", "ext", "pbv", "signal2"]
    out = pd.DataFrame(index=sig.index, columns=cols, dtype=object)
    for t, g in sig.groupby("ticker"):
        f = frames[t].reindex(g["sig_date"])
        for c in cols:
            out.loc[g.index, c] = f[c].values if c in f else np.nan
    for c in cols[:-1]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out["q_pin"] = out["q_pin"].fillna(0).astype(bool)
    return out


def rebuild(sig, ft, weak, off=(), pen=None):
    """collect_variant + 업종 감점과 같은 계산으로 신호 점수를 다시 만듦. off에 든 규칙은 뺌
       pen: 감점 크기 바꾸기 dict(sector=소재·에너지 감점, mkt3=시장 3단계 감점) · 없으면 지금 크기"""
    pen = pen or {}
    s2 = ft["score2"].values.astype(float)
    if "pbheavy" in off and S.CFG["pb_heavy_pen"]:
        s2 = s2 + np.where((ft["signal2"].values == "풀백") & (np.nan_to_num(ft["pbv"].values.astype(float)) >= S.CFG["pb_heavy_vr"]), S.CFG["pb_heavy_pen"], 0)
    if "mkt3" in off or "mkt3" in pen:
        s2 = s2 + np.where(ft["mkt"].values == 3, 10 - (0 if "mkt3" in off else pen["mkt3"]), 0)
    if "ext" in off:
        e = np.nan_to_num(ft["ext"].values.astype(float))
        s2 = s2 + np.where(e > 30, 15, np.where(e > 20, 10, 0))
    cur = np.zeros(len(sig))
    for k, c in (("late", "q_late"), ("base", "q_base"), ("trend", "q_trend"), ("pattern", "q_pat"), ("supply", "q_sup")):
        if k not in off:
            cur = cur + np.nan_to_num(ft[c].values.astype(float))
    v = np.clip(s2 + cur, 0, 100)
    v = np.where(ft["q_pin"].values, np.minimum(v, 20), v)
    if "b12" not in off:
        v = np.minimum(100, v + np.where(sig["kind"].values == "B12", 10, 0))
    sp = pen.get("sector", S.CFG.get("weak_sector_pen") or 0)
    if sp and "sector" not in off:
        v = np.clip(v - np.where(sig["ticker"].isin(weak).values, sp, 0), 0, 100)
    return v


def main(argv=None, fetch=None, universe=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2000-01-01")
    ap.add_argument("--insample-from", default="2006-01-01", help="규칙을 만들 때 쓴 기간의 시작")
    ap.add_argument("--periods", default="2000-01-01,2006-01-01,2011-01-01,2016-01-01,2021-01-01")
    ap.add_argument("--min-score", type=int, default=80)
    ap.add_argument("--shakes", type=int, default=8)
    ap.add_argument("--shake-minutes", type=float, default=60)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    t_all = time.time()
    start, ins = pd.Timestamp(args.start), pd.Timestamp(args.insample_from)
    uni = universe or S.load_universe(args.quick)
    uni = {k: v for k, v in uni.items() if v.get("bench") == "us"}
    if not S.ADR_BUY:
        uni = {k: v for k, v in uni.items() if v.get("src") not in ("adr", "adr_mid") or v.get("mine")}
    years = (pd.Timestamp.today() - start).days / 365.25 + 3
    need = list(uni) + list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF) + list(S.MARKET) + ["SPY", "QQQ"]
    print(f"{len(need)}개 종목의 약 {years:.0f}년치 주봉을 받습니다")
    dfs = (fetch or (lambda n: S.fetch_weekly(n, years=years)))(need)
    if "^GSPC" not in dfs:
        sys.exit("S&P500 지수 데이터를 받지 못했습니다.")
    frames, market = B.build_frames(dfs, uni)
    cal = dfs["^GSPC"].index[dfs["^GSPC"].index >= start]
    end = cal[-1]
    periods = parse_periods(args.periods, cal[0], end, ins)
    first = {t: f["close"].first_valid_index() for t, f in frames.items()}
    n0 = sum(1 for d in first.values() if d is not None and d <= cal[0])
    print(f"종목 {len(frames)}개 중 시작({cal[0].date()})에 이미 데이터가 있던 종목 {n0}개")
    capmap = {t: v.get("cap") for t, v in uni.items()}
    weak = {t for t, v in uni.items() if v.get("sector") in S.WEAK_SECTORS}
    ms = args.min_score
    B.EXIT.clear(); B.EXIT.update(B.EXITS["E 4단계까지 보유"])
    B.STOP.clear(); B.STOP.update(mode="entry", pct=S.CFG["breakout_stop_pct"])
    for f in frames.values():
        f["score"], f["signal"] = f["score2"], f["signal2"]
    OUT = dict(out=True)
    base_kw = dict(small=OUT, score_col="score2TPt", b12=10, block_rebreak=13, stop_mode="close", emerg=3)   # backtest.py IMPROVE_BASE와 같음

    def secpen(sg):
        if S.CFG.get("weak_sector_pen") and len(sg):
            sg = sg.assign(score=np.clip(sg["score"].values - np.where(sg["ticker"].isin(weak), S.CFG["weak_sector_pen"], 0), 0, 100))
        return sg

    def CV(entry="stop", **kw):
        return secpen(B.collect_variant(frames, start, "base", entry, caps=capmap, **dict(base_kw, **kw)))

    qf = dict(o=dfs["QQQ"]["Open"], c=dfs["QQQ"]["Close"], mkt=market, frac=1.0, half3=False, filt=True, band=25) if "QQQ" in dfs else None

    def RP(sg, ms_=ms, fill=qf, cal_=cal, order=None):
        return B.run_portfolio(sg, frames, cal_, ms_, max_pos=6, fill=fill, max_small=None, caps=capmap, order=order)

    print("신호 모으는 중 (기준 + 규칙별)...")
    base = CV()
    if base.empty:
        sys.exit("신호가 없습니다.")
    ft = feats(base, frames)
    chk = rebuild(base, ft, weak)
    match = float(np.mean(np.abs(chk - base["score"].values) < 0.51) * 100)
    print(f"  점수 다시 만들기 일치율 {match:.1f}% (100%에 가까워야 규칙 끄기 계산이 정확)")
    variants = {"기준 (지금 규칙)": dict(sig=base, fill=qf)}
    for k, nm, kind in RULES:
        if kind == "score":
            sg = base.assign(score=rebuild(base, ft, weak, off=(k,)))
        elif k == "rebreak":
            sg = CV(block_rebreak=0)
        elif k == "small":
            sg = CV(small={})
        elif k == "exit":
            sg = CV(stop_mode="intra", emerg=None)
        else:
            sg = base
        fill = dict(qf, filt=False) if (k == "idx4" and qf) else qf
        variants[f"끔: {nm}"] = dict(sig=sg, fill=fill, key=k)
    variants["확인: " + CHECKS[0][1]] = dict(sig=CV(entry="close"), fill=qf, key="entry_close")

    print("계좌 시뮬레이션 (변형마다 한 번, 기간별로 잘라 봄)...")
    curves, trades = {}, {}
    for nm, v in variants.items():
        e_, t_ = RP(v["sig"], fill=v["fill"])
        curves[nm], trades[nm] = e_["equity"], t_
        c = cstat(e_["equity"])
        print(f"  {nm}: 전체 연평균 {B.f_(c['cagr'])}% · 최대낙폭 {B.f_(c['mdd'])}% · 거래 {len(t_)}건")
    bench = {}
    for b in ("SPY", "QQQ"):
        if b in dfs:
            bench[b] = dfs[b]["Close"].reindex(cal, method="ffill")
    if qf:
        bench["QQQ · 4단계 현금"] = RP(base.iloc[0:0])[0]["equity"]
    rets = pd.concat([f["close"].reindex(cal, method="ffill").pct_change() for f in frames.values()], axis=1)
    rets = rets.replace([np.inf, -np.inf], np.nan).where(rets.abs() < 1.0)
    bench["같은 종목 동일가중 (생존 편향 포함)"] = (1 + rets.mean(axis=1, skipna=True).fillna(0)).cumprod() * 100

    # 흔들기: 시작 주 0~52주 늦춤 + 점수 ±3 + 같은 주 순서 무작위, 모든 변형에 같은 계획
    shakes = {nm: [] for nm in variants}
    rng = np.random.default_rng(2026)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(args.shakes)]
    if args.shakes > 0:
        t0 = time.time()
        print(f"흔들기 {args.shakes}번 × {len(variants)}개 변형...")
        for j, (k, seed) in enumerate(plan):
            if (time.time() - t0) / 60 > args.shake_minutes:
                print(f"  시간 한도로 흔들기 {j}번에서 멈춤")
                break
            cal2 = cal[min(k, len(cal) - 20):]
            for nm, v in variants.items():
                r2 = np.random.default_rng(seed)
                sg = v["sig"][v["sig"]["entry_date"] >= cal2[0]]
                sg = sg.assign(score=np.clip(sg["score"] + r2.uniform(-3, 3, len(sg)), 0, 100), rk=r2.random(len(sg)))
                shakes[nm].append(RP(sg, fill=v["fill"], cal_=cal2, order="rk")[0]["equity"])
            print(f"  흔들기 {j + 1}번 끝 ({(time.time() - t0) / 60:.0f}분)")

    # 걸어가며 고르기: 점수 기준 × 손절 방식
    print("걸어가며 고르기 (점수 기준 × 손절 방식)...")
    sig_intra = variants["끔: " + RULES[12][1]]["sig"]
    combos = {}
    for th in THRESHOLDS:
        for lab, sg in (("금요일 종가+비상 -3%", base), ("장중 자동", sig_intra)):
            combos[(th, lab)] = RP(sg, ms_=th)[0]["equity"]
    wf = []
    picked_r, fixed_r = [], []
    for pi in range(1, len(periods)):
        a, b = periods[pi][1], periods[pi][2]
        tr_a = periods[0][1]
        best = max(combos, key=lambda c: (lambda s: s["mar"] if pd.notna(s["mar"]) else -99)(cstat(sl(combos[c], tr_a, a))))
        tst, fx = sl(combos[best], a, b), sl(combos[(ms, "금요일 종가+비상 -3%")], a, b)
        wf.append((periods[pi][0], best, cstat(tst), cstat(fx)))
        picked_r.append(tst.pct_change().dropna()); fixed_r.append(fx.pct_change().dropna())

    # 감점 크기 시안: 소재·에너지 -10 · 시장 3단계 -10 을 빼거나 -5로 (2026-12 기간 검증에서 '손해 쪽'으로 나온 두 규칙)
    pen_rows = []
    PG = [("지금 (소재·에너지 -10 · 시장 3단계 -10)", {}), ("소재·에너지 -5", dict(sector=5)), ("소재·에너지 없음", dict(sector=0)),
          ("시장 3단계 -5", dict(mkt3=5)), ("시장 3단계 없음", dict(mkt3=0)), ("둘 다 -5", dict(sector=5, mkt3=5)), ("둘 다 없음", dict(sector=0, mkt3=0))]
    print("감점 크기 시안 (소재·에너지 · 시장 3단계)...")
    t0 = time.time()
    for nm, pn in PG:
        sg = base.assign(score=rebuild(base, ft, weak, pen=pn))
        e1 = RP(sg)[0]["equity"]
        sh = []
        for k, seed in plan:
            if (time.time() - t0) / 60 > args.shake_minutes:
                break
            cal2 = cal[min(k, len(cal) - 20):]
            r2 = np.random.default_rng(seed)
            s3 = sg[sg["entry_date"] >= cal2[0]]
            s3 = s3.assign(score=np.clip(s3["score"] + r2.uniform(-3, 3, len(s3)), 0, 100), rk=r2.random(len(s3)))
            sh.append(RP(s3, cal_=cal2, order="rk")[0]["equity"])
        pen_rows.append((nm, pn, e1, sh, int((sg["score"] >= ms).sum())))
        c = cstat(e1)
        print(f"  {nm}: 전체 연평균 {B.f_(c['cagr'])}% · 최대낙폭 {B.f_(c['mdd'])}% · 흔들기 {len(sh)}번")

    # ---------- 보고서 ----------
    L = []
    P = lambda s="": L.append(s)
    def pct(x, d=1):
        return "–" if x is None or pd.isna(x) else f"{x:.{d}f}"
    P(f"# 규칙 기간별 다시 검증 ({dt.date.today().isoformat()})")
    P()
    P(f"- 데이터: {cal[0].date()} ~ {end.date()} · 종목 {len(frames)}개 (시작 때 이미 상장돼 데이터가 있던 종목 {n0}개)")
    P(f"- 규칙을 만들 때 쓴 기간: {ins.date()}부터. 그 전은 '안 쓴 기간'")
    P(f"- 계좌: 기준 {ms}점+ · 최대 6종목 · 한 번 위험 {B.BT['risk_pct']}% · 남는 돈 QQQ(4단계면 현금) · 손절 금요일 종가 + 비상 -3% · 4단계까지 보유")
    P(f"- 점수 다시 만들기 일치율 {match:.1f}%")
    P("- 생존 편향: 종목 목록이 지금 지수 종목이라 옛날일수록 성적이 부풀려짐. '동일가중' 줄이 그 부풀림이 섞인 기준선")
    P()
    P("## 1. 기간별 성적 (기준 계좌 vs 지수)")
    P()
    hdr = "| 기간 | 구분 | 전략 연평균 | 전략 최대낙폭 | " + " | ".join(f"{b} 연평균 / 낙폭" for b in bench) + " | 거래 수 | 평균 R |"
    P(hdr)
    P("|" + "---|" * (hdr.count("|") - 1))
    bt = trades["기준 (지금 규칙)"]
    for nm, a, b, tag in periods + [("전체 만든 기간", ins, end + pd.Timedelta(days=1), "만든 기간"), ("전체", cal[0], end + pd.Timedelta(days=1), "")]:
        c = cstat(sl(curves["기준 (지금 규칙)"], a, b))
        row = f"| {nm} | {tag} | {pct(c['cagr'])}% | {pct(c['mdd'])}% | "
        for bn, bs in bench.items():
            cb = cstat(sl(bs, a, b))
            row += f"{pct(cb['cagr'])}% / {pct(cb['mdd'])}% | "
        tt = bt[(bt["entry_date"] >= a) & (bt["entry_date"] < b)] if len(bt) else bt
        st = B.stats_trades(tt)
        row += f"{st.get('n', 0)} | {pct(st.get('avgR'), 2)} |"
        P(row)
    P()
    P("## 2. 규칙을 하나씩 끄면 (연평균 차이 = 기준 − 끈 계좌, +면 그 규칙이 도움)")
    P()
    P("기간마다 '한 번 실행' 차이와, 흔들기에서 규칙이 이긴 횟수(기준 연평균이 더 높은 횟수. 지수 현금화만 최대낙폭이 더 얕은 횟수).")
    P()
    hdr = "| 규칙 | " + " | ".join(f"{p[0]}{' (안 씀)' if p[3] == '안 쓴 기간' else ''}" for p in periods) + " | 만든 기간 중 도움 | 판정 |"
    P(hdr)
    P("|" + "---|" * (hdr.count("|") - 1))
    verdicts = []
    for nm, v in variants.items():
        if nm.startswith("기준"):
            continue
        cells, ins_win, ins_n, oos_ok = [], 0, 0, None
        for pn, a, b, tag in periods:
            d1 = cstat(sl(curves["기준 (지금 규칙)"], a, b))["cagr"] - cstat(sl(curves[nm], a, b))["cagr"]
            dm = cstat(sl(curves["기준 (지금 규칙)"], a, b))["mdd"] - cstat(sl(curves[nm], a, b))["mdd"]
            mt = "mdd" if v.get("key") == "idx4" else "cagr"      # 지수 현금화는 낙폭을 줄이려는 규칙이라 낙폭으로 판정
            ws = [cstat(sl(x, a, b))[mt] > cstat(sl(y, a, b))[mt] for x, y in zip(shakes["기준 (지금 규칙)"], shakes[nm])]
            sh = f" · 흔들기 {sum(ws)}/{len(ws)}" if ws else ""
            cells.append(f"{'+' if d1 >= 0 else ''}{pct(d1)}%p (낙폭 {'+' if dm >= 0 else ''}{pct(dm)}%p){sh}")
            dd_ = dm if mt == "mdd" else d1
            good = (dd_ > 0) if not ws else (sum(ws) * 2 > len(ws) or (sum(ws) * 2 == len(ws) and dd_ > 0))
            if tag == "안 쓴 기간":
                oos_ok = good if pd.notna(dd_) else None
            else:
                ins_n += 1
                ins_win += bool(good)
        if nm.startswith("확인"):
            ver = "참고 (규칙이 아니라 사는 방식 비교: −면 사용자 방식이 더 나음)"
        elif oos_ok is None:
            ver = "안 쓴 기간 없음"
        elif oos_ok and ins_win * 4 >= ins_n * 3:
            ver = "견고 (안 쓴 기간에도 도움)"
        elif oos_ok:
            ver = "안 쓴 기간엔 도움 · 만든 기간 토막은 엇갈림"
        elif ins_win * 4 >= ins_n * 3:
            ver = "의심 (만든 기간에만 도움 → 과최적화 가능)"
        else:
            ver = "효과 불분명 (어디서도 꾸준하지 않음)"
        verdicts.append((nm, ver))
        P(f"| {nm[3:] if nm.startswith('끔') else nm} | " + " | ".join(cells) + f" | {ins_win}/{ins_n} | {ver} |")
    P()
    P("## 3. 규칙이 실제로 바꾼 신호의 성과 (신호 하나씩, 평균 R)")
    P()
    P(f"규칙이 점수를 깎아 {ms}점 아래로 떨어뜨린 신호(=규칙 덕에 안 산 신호)와 올려서 {ms}점을 넘긴 신호(=규칙 덕에 산 신호), 손대지 않은 {ms}점+ 신호 비교.")
    P("규칙이 맞다면: 깎인 신호 평균 R < 그대로 < 올려진 신호.")
    P()
    hdr = "| 규칙 | 기간 | 깎여서 안 산 신호 (수 · 평균 R) | 올려서 산 신호 | 그대로 산 신호 |"
    P(hdr)
    P("|---|---|---|---|---|")
    on = base["score"].values
    for k, nm, kind in RULES:
        if kind != "score":
            continue
        off = rebuild(base, ft, weak, off=(k,))
        cut, add, keep = (off >= ms) & (on < ms), (on >= ms) & (off < ms), (on >= ms) & (off >= ms)
        for pn, a, b, tag in periods:
            inp = ((base["entry_date"] >= a) & (base["entry_date"] < b)).values
            cs = [B.stats_trades(base[m & inp]) for m in (cut, add, keep)]
            P(f"| {nm} | {pn}{' (안 씀)' if tag == '안 쓴 기간' else ''} | " + " | ".join(f"{s.get('n', 0)} · {pct(s.get('avgR'), 2)}" for s in cs) + " |")
    P()
    P("## 4. 걸어가며 고르기 (그때까지의 데이터만 보고 점수 기준·손절 방식 선택 → 다음 기간 성적)")
    P()
    P(f"후보: 점수 {', '.join(map(str, THRESHOLDS))} × 손절(금요일 종가+비상 -3% / 장중 자동). 고르는 기준: 연평균 ÷ 최대낙폭이 가장 좋은 것.")
    P()
    P(f"| 시험 기간 | 그때 고른 조합 | 고른 조합 연평균 / 낙폭 | 지금 규칙({ms}점·금요일 종가) 연평균 / 낙폭 |")
    P("|---|---|---|---|")
    for pn, best, c1, c2 in wf:
        P(f"| {pn} | {best[0]}점 · {best[1]} | {pct(c1['cagr'])}% / {pct(c1['mdd'])}% | {pct(c2['cagr'])}% / {pct(c2['mdd'])}% |")
    if picked_r:
        pc = (1 + pd.concat(picked_r)).cumprod() * 100
        fc = (1 + pd.concat(fixed_r)).cumprod() * 100
        c1, c2 = cstat(pc), cstat(fc)
        P(f"| 이어 붙인 전체 | – | {pct(c1['cagr'])}% / {pct(c1['mdd'])}% | {pct(c2['cagr'])}% / {pct(c2['mdd'])}% |")
    P()
    P("## 5. 점수 기준·손절 방식별 기간 성적 (연평균 / 최대낙폭)")
    P()
    P("| 조합 | " + " | ".join(p[0] for p in periods) + " |")
    P("|" + "---|" * (len(periods) + 1))
    for (th, lab), e in combos.items():
        P(f"| {th}점 · {lab} | " + " | ".join(f"{pct(cstat(sl(e, a, b))['cagr'])}% / {pct(cstat(sl(e, a, b))['mdd'])}%" for _, a, b, _ in periods) + " |")
    P()
    if pen_rows:
        P("## 6. 감점 크기 시안: 소재·에너지 -10 · 시장 3단계 -10 을 빼거나 -5로")
        P()
        P("칸마다 '연평균 / 최대낙폭', 괄호는 흔들기에서 지금 규칙보다 연평균이 높은 횟수. 채택 기준: 만든 기간 전체에서 흔들기 8번 중 6번+, 그리고 안 쓴 기간에서도 나빠지지 않을 것.")
        P()
        segs = periods + [("만든 기간 전체", ins, end + pd.Timedelta(days=1), "만든 기간"), ("전체", cal[0], end + pd.Timedelta(days=1), "")]
        hdr = "| 시안 | " + " | ".join(f"{p[0]}{' (안 씀)' if p[3] == '안 쓴 기간' else ''}" for p in segs) + f" | {ms}점+ 신호 수 |"
        P(hdr)
        P("|" + "---|" * (len(segs) + 2))
        e0, sh0 = pen_rows[0][2], pen_rows[0][3]
        for nm, pn, e1, sh, nsig in pen_rows:
            cells = []
            for _, a, b, _ in segs:
                c = cstat(sl(e1, a, b))
                w = "" if e1 is e0 or not sh else f" ({sum(cstat(sl(x, a, b))['cagr'] > cstat(sl(y, a, b))['cagr'] for x, y in zip(sh, sh0))}/{min(len(sh), len(sh0))})"
                cells.append(f"{pct(c['cagr'])}% / {pct(c['mdd'])}%{w}")
            P(f"| {nm} | " + " | ".join(cells) + f" | {nsig} |")
        P()
        P("시장 3단계 신호 성과 (신호 하나씩): 시장 3단계 주에 나온 신호 중 감점 전 점수 80+")
        P()
        P("| 기간 | 시장 3단계 신호 (수 · 승률 · 평균 R) | 그 외 80점+ 신호 |")
        P("|---|---|---|")
        off3 = rebuild(base, ft, weak, off=("mkt3",))
        m3 = (ft["mkt"].values == 3) & (off3 >= ms)
        oth = (ft["mkt"].values != 3) & (base["score"].values >= ms)
        for pn_, a, b, tag in segs:
            inp = ((base["entry_date"] >= a) & (base["entry_date"] < b)).values
            s1, s2_ = B.stats_trades(base[m3 & inp]), B.stats_trades(base[oth & inp])
            P(f"| {pn_} | {s1.get('n', 0)} · {pct(s1.get('win'), 0)}% · {pct(s1.get('avgR'), 2)} | {s2_.get('n', 0)} · {pct(s2_.get('win'), 0)}% · {pct(s2_.get('avgR'), 2)} |")
        P()
        P("소재·에너지 신호 성과: 업종 감점 전 점수 80+")
        P()
        P("| 기간 | 소재·에너지 (수 · 승률 · 평균 R) | 그 외 80점+ 신호 |")
        P("|---|---|---|")
        offs = rebuild(base, ft, weak, off=("sector",))
        mw = base["ticker"].isin(weak).values & (offs >= ms)
        ow = ~base["ticker"].isin(weak).values & (base["score"].values >= ms)
        for pn_, a, b, tag in segs:
            inp = ((base["entry_date"] >= a) & (base["entry_date"] < b)).values
            s1, s2_ = B.stats_trades(base[mw & inp]), B.stats_trades(base[ow & inp])
            P(f"| {pn_} | {s1.get('n', 0)} · {pct(s1.get('win'), 0)}% · {pct(s1.get('avgR'), 2)} | {s2_.get('n', 0)} · {pct(s2_.get('win'), 0)}% · {pct(s2_.get('avgR'), 2)} |")
        P()
    P(f"_실행 {(time.time() - t_all) / 60:.0f}분 · 흔들기 {len(shakes['기준 (지금 규칙)'])}번_")
    text = "\n".join(L)
    os.makedirs(S.OUT, exist_ok=True)
    path = args.out or os.path.join(S.OUT, f"oos_{dt.date.today().isoformat()}.md")
    open(path, "w", encoding="utf-8").write(text)
    print("\n" + text)
    print(f"\n완료 · 보고서 {path}")
    return dict(path=path, verdicts=verdicts, match=match, wf=wf)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    main()
