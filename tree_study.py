# -*- coding: utf-8 -*-
"""
조건 조합 찾기 (점수 합산이 놓치는 것)

점수는 조건별 점수를 더하기만 합니다. 그래서 "업종이 약해도 RS가 오래 강하면 괜찮다"처럼
조건끼리 서로 영향을 주는 경우, 또는 "이것 하나만 걸려도 안 사는 게 낫다"는 거부 조건은 안 보입니다.
이 파일은 과거 신호(사면 어땠을지 R이 붙은 것)마다 그 주의 조건을 한 표로 모은 뒤

  1. 얕은 의사결정나무 (깊이 3, 잎마다 신호 최소 수) — 2006~(규칙을 만든 기간)으로 만들고 2000~2005(안 쓴 기간)로 확인
  2. 거부 조건 찾기 (80점+ 신호 중 하나만 걸려도 성적이 크게 나쁜 조건)
  3. 두 조건 조합 (A가 보통은 나쁜데 B와 같이 있으면 괜찮은 경우 등)

을 찾고, 과최적화를 막으려고
  - 무작위로 섞은 성적에서도 같은 방법으로 찾아 '우연으로도 이 정도는 나온다'는 선과 비교
  - 안 쓴 기간(2000~2005)과 5년 토막마다 같은 방향인지 확인
  - 살아남은 후보는 계좌 시뮬레이션 + 흔들기 8번 (CLAUDE.md 채택 기준: 8번 중 6번 이상)
을 합니다. 실제 규칙·점수는 바꾸지 않습니다 (추천만). 결과 reports/tree_날짜.md
실행: python tree_study.py  (인터넷 필요, 약 20~40분)
"""
import argparse, datetime as dt, math, os, sys, time

import numpy as np
import pandas as pd

import screener as S
import backtest as B
import oos_study as O

CLIP = (-2.0, 10.0)        # 나무·통계용 R 자르기 (큰 대박 몇 개가 평균을 끌고 가지 않게). 표에는 원래 평균 R도 같이
NAMES = {
    "score": "점수", "p_mkt": "시장 점수", "p_sec": "업종 점수", "p_pos": "진입 위치 점수", "p_v": "거래량 점수",
    "p_rs": "RS 점수", "p_risk": "손절 거리 점수", "mkt": "시장 단계", "sec_stage": "업종 단계", "sec_rs": "업종 RS",
    "rs": "RS", "rs_chg": "RS 4주 변화", "rs_streak": "RS 0 위 연속 주", "ext": "30주선 이격 %", "vr": "그 주 거래량 배수",
    "brk_vr": "돌파 주 거래량 배수", "updn": "상승/하락 주 거래량 비", "pbv": "풀백 거래량 배수", "dd52": "52주 고점 대비 %",
    "room": "2년 고점까지 남은 %", "sup_n": "위쪽 매물 주 수", "base_len": "기저 길이(주)", "base_depth": "기저 깊이 %",
    "ma_up_weeks": "30주선 상승 주 수", "ma_rise52": "30주선 52주 상승 %", "ma_up13": "30주선 13주 기울기 %",
    "slope": "30주선 기울기", "crosses52": "52주 30주선 이탈 횟수", "dump13": "최근 13주 대량 급락", "failed_brk": "최근 돌파 실패",
    "min_rel13": "13주 최저 종가/30주선", "squeeze": "볼린저 수축", "atrp": "주간 변동폭 %", "stop_pct": "손절까지 %",
    "logdv": "거래대금(log10 달러)", "mom13": "13주 수익 %", "mom52": "52주 수익 %", "mkt_ext": "S&P 30주선 이격 %",
    "mkt_mom13": "S&P 13주 수익 %", "is_brk": "돌파 신호", "is_b12": "1→2단계 돌파", "is_rt": "돌파선 되돌림 풀백",
    "weak": "소재·에너지", "mid": "중형주", "q_late": "2단계 후반 감점", "q_base": "기저 가감점", "q_trend": "풀백 추세 감점",
    "q_sup": "매물 감점", "sp500": "그때 S&P500 구성 종목", "dv_pct": "그 주 거래대금 순위 %",
}
BINARY = {"dump13", "failed_brk", "squeeze", "is_brk", "is_b12", "is_rt", "weak", "mid", "sp500"}


def fx(v):
    if v is None or pd.isna(v):
        return "–"
    a = abs(v)
    return f"{v:.0f}" if a >= 100 else f"{v:.1f}" if a >= 10 else f"{v:.2f}"


def cond_text(j, op, c):
    nm = NAMES.get(j, j)
    if j in BINARY:
        return f"{nm}{'' if (op == '>' and c < 1) or op == '==1' else ' 아님'}"
    return f"{nm} {'≤' if op == '<=' else '>'} {fx(c)}"


# ---------------- 신호마다 조건 모으기 ----------------
def feature_table(sig, frames, capmap, weak, gspc):
    """신호 주(sig_date) 기준 조건. 전부 그 주 금요일까지의 데이터로 계산 (미래 데이터 없음)"""
    gi = S.indicators(gspc)
    g_ext, g_mom = gi["ext"], gi["close"].pct_change(13) * 100
    out = []
    for t, g in sig.groupby("ticker"):
        f = frames[t]
        pos = f.index.get_indexer(g["sig_date"])
        pr = (f["rs"] > 0).astype(int)
        streak = pr.groupby((pr == 0).cumsum()).cumsum().values
        m13, m52 = (f["close"].pct_change(13) * 100).values, (f["close"].pct_change(52) * 100).values
        for k, i in zip(g.index, pos):
            r = f.iloc[i]
            d = S.row_dict(r)
            d["stage"] = int(r["stage"])
            ms = None if pd.isna(r["mkt"]) else int(r["mkt"])
            ss = None if pd.isna(r["sec_stage"]) else int(r["sec_stage"])
            srs = None if pd.isna(r["sec_rs"]) else r["sec_rs"]
            bd = S.score_v2(d, ms, ss, srs, S.signal_v2(d))[1]
            s = sig.loc[k]
            row = dict(idx=k, p_mkt=bd["market"], p_sec=bd["sector"], p_pos=bd["stock"], p_v=bd["volume"], p_rs=bd["rs"], p_risk=bd["risk"],
                       mkt=ms if ms is not None else np.nan, sec_stage=ss if ss is not None else np.nan, sec_rs=srs if srs is not None else np.nan,
                       rs=r["rs"], rs_chg=r["rs"] - r["rs4"] if pd.notna(r["rs4"]) else np.nan, rs_streak=streak[i], mom13=m13[i], mom52=m52[i],
                       atrp=r["atr10"] / r["close"] * 100 if r["close"] else np.nan, stop_pct=(s["entry"] - s["stop0"]) / s["entry"] * 100,
                       logdv=math.log10(r["dollar_vol"]) if r["dollar_vol"] and r["dollar_vol"] > 0 else np.nan,
                       base_depth=d["base_depth"], mkt_ext=g_ext.asof(s["sig_date"]), mkt_mom13=g_mom.asof(s["sig_date"]),
                       is_brk=float(s["signal"] == "돌파"), is_b12=float(s.get("kind") == "B12"), is_rt=float(s.get("kind") == "RT"),
                       weak=float(t in weak), mid=float(capmap.get(t) == "중형"))
            for c in ("ext", "vr", "brk_vr", "updn", "pbv", "dd52", "room", "sup_n", "base_len", "ma_up_weeks", "ma_rise52", "ma_up13",
                      "slope", "crosses52", "dump13", "failed_brk", "min_rel13", "squeeze", "q_late", "q_base", "q_trend", "q_sup"):
                row[c] = r[c] if c in r.index else np.nan
            out.append(row)
    ft = pd.DataFrame(out).set_index("idx").reindex(sig.index)
    ft["score"] = sig["score"]
    for c in ("dump13", "failed_brk", "squeeze"):
        ft[c] = (pd.to_numeric(ft[c], errors="coerce").fillna(0) > 0).astype(float)
    return ft.apply(pd.to_numeric, errors="coerce")


# ---------------- 얕은 의사결정나무 (직접 구현, 설명 가능하게) ----------------
def make_cuts(X, cols):
    cuts = []
    for j, c in enumerate(cols):
        x = X[:, j]
        x = x[~np.isnan(x)]
        if c in BINARY or len(x) == 0:
            cuts.append(np.array([0.5]))
        else:
            cuts.append(np.unique(np.quantile(x, np.linspace(0.1, 0.9, 9))))
    return cuts


def grow(X, y, idx, depth, min_leaf, cuts, path=()):
    node = dict(n=len(idx), mean=float(y[idx].mean()) if len(idx) else np.nan, path=path)
    if depth == 0 or len(idx) < 2 * min_leaf:
        return node
    yy, tot, n = y[idx], y[idx].sum(), len(idx)
    best = None
    for j in range(X.shape[1]):
        x = X[idx, j]
        for c in cuts[j]:
            m = x <= c                                    # 빈칸(NaN)은 오른쪽
            nl = int(m.sum())
            if nl < min_leaf or n - nl < min_leaf:
                continue
            sl_ = yy[m].sum()
            gain = sl_ * sl_ / nl + (tot - sl_) ** 2 / (n - nl) - tot * tot / n
            if best is None or gain > best[0]:
                best = (gain, j, c, m)
    if best is None or best[0] <= 1e-12:
        return node
    _, j, c, m = best
    node.update(j=j, c=c,
                L=grow(X, y, idx[m], depth - 1, min_leaf, cuts, path + ((j, "<=", c),)),
                R=grow(X, y, idx[~m], depth - 1, min_leaf, cuts, path + ((j, ">", c),)))
    return node


def leaves(node):
    return [node] if "j" not in node else leaves(node["L"]) + leaves(node["R"])


def leaf_of(node, X):
    out = np.zeros(len(X), dtype=int)
    lv = leaves(node)
    for k, l in enumerate(lv):
        m = np.ones(len(X), bool)
        for j, op, c in l["path"]:
            m &= (X[:, j] <= c) if op == "<=" else ~(X[:, j] <= c)
        out[m] = k
    return out, lv


def r2_of(node, X, y):
    if len(y) < 2:
        return np.nan
    lid, lv = leaf_of(node, X)
    pred = np.array([lv[k]["mean"] for k in lid])
    return 1 - ((y - pred) ** 2).sum() / ((y - y.mean()) ** 2).sum()


def shuffle_within(y, groups, rng):
    y2 = y.copy()
    for gv in np.unique(groups):
        m = np.where(groups == gv)[0]
        y2[m] = y[rng.permutation(m)]
    return y2


# ---------------- 거부 조건 · 두 조건 조합 ----------------
def veto_conds(X, cols, q=(0.05, 0.1, 0.2, 0.3, 0.7, 0.8, 0.9, 0.95)):
    out = []
    for j, c in enumerate(cols):
        x = X[:, j]
        if c in BINARY:
            out += [(c, "==1", 0.5, x > 0.5), (c, "==0", 0.5, ~(x > 0.5))]
            continue
        xs = x[~np.isnan(x)]
        if len(xs) < 10:
            continue
        for qq in q:
            v = float(np.quantile(xs, qq))
            out.append((c, "<=", v, x <= v) if qq < 0.5 else (c, ">", v, x > v))
    return out


def veto_text(c, op, v):
    if c in BINARY:
        return f"{NAMES.get(c, c)}{'' if op == '==1' else ' 아님'}"
    return cond_text(c, op, v)


def veto_diffs(masks, y, lo, hi):
    n = len(y)
    res = []
    for m in masks:
        k = int(m.sum())
        if k < max(lo, 1) or k > n * hi or k == n:
            res.append(np.nan)
            continue
        res.append(y[m].mean() - y[~m].mean())
    return np.array(res)


def pair_stats(B_, y, min_cell):
    """B_: (N×K) 0/1 조건표. 조합마다 2×2 칸 평균과 상호작용 = (A&B − 아님A&B) − (A&아님B − 아님A&아님B)"""
    N = len(y)
    Bf = B_.astype(float)
    y2 = y * y
    n11, s11, q11 = Bf.T @ Bf, Bf.T @ (Bf * y[:, None]), Bf.T @ (Bf * y2[:, None])
    na, sa, qa = Bf.sum(0), Bf.T @ y, Bf.T @ y2
    n10, s10, q10 = na[:, None] - n11, sa[:, None] - s11, qa[:, None] - q11
    n01, s01, q01 = n10.T, s10.T, q10.T
    n00 = N - na[:, None] - na[None, :] + n11
    s00, q00 = y.sum() - sa[:, None] - sa[None, :] + s11, y2.sum() - qa[:, None] - qa[None, :] + q11
    cells = []
    with np.errstate(divide="ignore", invalid="ignore"):
        for n_, s_, q_ in ((n11, s11, q11), (n10, s10, q10), (n01, s01, q01), (n00, s00, q00)):
            m_ = s_ / n_
            cells.append((n_, m_, np.maximum(q_ / n_ - m_ * m_, 0)))
        inter = (cells[0][1] - cells[2][1]) - (cells[1][1] - cells[3][1])
        se = np.sqrt(sum(v / n_ for n_, _, v in cells))
        t = inter / se
    ok = np.minimum.reduce([c[0] for c in cells]) >= min_cell
    return inter, np.where(ok, t, np.nan), cells


def main(argv=None, fetch=None, universe=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2000-01-01")
    ap.add_argument("--insample-from", default="2006-01-01")
    ap.add_argument("--periods", default="2000-01-01,2006-01-01,2011-01-01,2016-01-01,2021-01-01")
    ap.add_argument("--min-score", type=int, default=80)
    ap.add_argument("--floor", type=int, default=70, help="이 점수 이상 신호로 나무·조합을 찾음 (80점 근처 결정에 영향 주는 범위)")
    ap.add_argument("--depth", type=int, default=3)
    ap.add_argument("--min-leaf", type=int, default=150)
    ap.add_argument("--nulls", type=int, default=40, help="무작위로 섞은 성적으로 다시 찾는 횟수")
    ap.add_argument("--shakes", type=int, default=8)
    ap.add_argument("--max-cands", type=int, default=6)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    t_all = time.time()
    start, ins = pd.Timestamp(args.start), pd.Timestamp(args.insample_from)
    ms = args.min_score

    # ----- 데이터와 신호 (oos_study 기준 계좌와 같은 신호) -----
    uni = universe or S.load_universe(args.quick)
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
    base = B.collect_variant(frames, start, "base", "stop", caps=capmap, small=dict(out=True), score_col="score2TPt",
                             b12=10, block_rebreak=13, stop_mode="close", emerg=3)
    if base.empty:
        sys.exit("신호가 없습니다.")
    if S.CFG.get("weak_sector_pen"):
        base["score"] = np.clip(base["score"] - np.where(base["ticker"].isin(weak), S.CFG["weak_sector_pen"], 0), 0, 100)
    base = base.reset_index(drop=True)
    qf = dict(o=dfs["QQQ"]["Open"], c=dfs["QQQ"]["Close"], mkt=market, frac=1.0, half3=False, filt=True, band=25) if "QQQ" in dfs else None

    def RP(sg, cal_=cal, order=None):
        return B.run_portfolio(sg, frames, cal_, ms, max_pos=6, fill=qf, max_small=None, caps=capmap, order=order)

    # ----- 조건표 -----
    sub = base[base["score"] >= args.floor].copy()
    print(f"신호 {len(base)}개 중 {args.floor}점+ {len(sub)}개의 조건 모으는 중...")
    ft = feature_table(sub, frames, capmap, weak, dfs["^GSPC"])
    cols = [c for c in NAMES if c in ft.columns and ft[c].notna().mean() > 0.5 and ft[c].nunique() > 1]
    X = ft[cols].values.astype(float)
    Rr = sub["R"].values.astype(float)
    y = np.clip(Rr, *CLIP)
    sd = pd.to_datetime(sub["sig_date"]).values
    pid = np.full(len(sub), -1)
    for k, (_, a, b, _) in enumerate(periods):
        pid[(sd >= np.datetime64(a)) & (sd < np.datetime64(b))] = k
    inn = sd >= np.datetime64(ins)
    oos = ~inn
    year = pd.to_datetime(sd).year.values
    hi = (sub["score"].values >= ms)
    print(f"  조건 {len(cols)}개 · 만든 기간 {inn.sum()}개 · 안 쓴 기간 {oos.sum()}개 · {ms}점+ {hi.sum()}개")
    rng = np.random.default_rng(2026)

    def blk(mask_fn):
        """기간별 값 목록 (마지막은 안 쓴 기간 여부와 함께)"""
        return [(p[0], p[3], mask_fn(pid == k)) for k, p in enumerate(periods)]

    # ----- 1. 나무 -----
    ml = max(args.min_leaf, int(inn.sum() * 0.04))
    idx_in = np.where(inn)[0]
    cuts = make_cuts(X[idx_in], cols)
    tree = grow(X, y, idx_in, args.depth, ml, cuts)
    r2_in = r2_of(tree, X[idx_in], y[idx_in])
    r2_oos = r2_of(tree, X[oos], y[oos]) if oos.sum() > 30 else np.nan
    null_r2 = []
    for _ in range(args.nulls):
        ys = y.copy()
        ys[idx_in] = shuffle_within(y[idx_in], year[idx_in], rng)
        tn = grow(X, ys, idx_in, args.depth, ml, cuts)
        null_r2.append(r2_of(tn, X[idx_in], ys[idx_in]))
    null95 = float(np.quantile(null_r2, 0.95)) if null_r2 else np.nan
    lid, lv = leaf_of(tree, X)
    # 토막 하나씩 빼고 만든 나무가 뺀 토막에서도 좋은 잎·나쁜 잎을 가르는지 (예측 상위 1/3 − 하위 1/3 평균 R)
    lobo = []
    for k, p in enumerate(periods):
        tr = np.where(inn & (pid != k))[0] if p[3] != "안 쓴 기간" else idx_in
        te = np.where(pid == k)[0]
        if len(te) < 30 or len(tr) < 4 * ml:
            continue
        tk = grow(X, y, tr, args.depth, max(args.min_leaf, int(len(tr) * 0.04)), make_cuts(X[tr], cols))
        l2, lv2 = leaf_of(tk, X[te])
        pr = np.array([lv2[q]["mean"] for q in l2])
        if np.ptp(pr) == 0:
            lobo.append((p[0], p[3], np.nan, np.nan, len(te)))
            continue
        lo_, hi_ = np.quantile(pr, 1 / 3), np.quantile(pr, 2 / 3)
        spread = y[te][pr >= hi_].mean() - y[te][pr <= lo_].mean()
        corr = float(pd.Series(pr).rank().corr(pd.Series(y[te]).rank()))
        lobo.append((p[0], p[3], spread, corr, len(te)))

    # ----- 2. 거부 조건 (80점+ 신호) -----
    hin, hoos = hi & inn, hi & oos
    vc = veto_conds(X[hin], cols)
    vmask = [(c, op, v, (X[:, cols.index(c)] > 0.5) if op == "==1" else ~(X[:, cols.index(c)] > 0.5) if op == "==0"
              else (X[:, cols.index(c)] <= v) if op == "<=" else (X[:, cols.index(c)] > v)) for c, op, v, _ in vc]
    vmin = max(min(30, args.min_leaf), int(hin.sum() * 0.03))
    vd_in = veto_diffs([m[hin] for *_, m in vmask], y[hin], vmin, 0.35)
    vnull = []
    hin_i = np.where(hin)[0]
    for _ in range(args.nulls):
        ys = shuffle_within(y[hin_i], year[hin_i], rng)
        vnull.append(np.nanmin(veto_diffs([m[hin_i] for *_, m in vmask], ys, vmin, 0.35)))
    vthr = float(np.quantile(vnull, 0.05)) if vnull else np.nan        # 우연으로도 나오는 가장 나쁜 차이 (5% 선)
    vrows = []
    for k in np.argsort(np.nan_to_num(vd_in, nan=9e9))[:40]:
        if np.isnan(vd_in[k]):
            continue
        c, op, v, m = vmask[k]
        per = []
        for pn, tag, pm in blk(lambda q: q & hi):
            a_, b_ = pm & m, pm & ~m
            per.append((pn, tag, y[a_].mean() - y[b_].mean() if a_.sum() >= 5 and b_.sum() >= 5 else np.nan, int(a_.sum())))
        o_ = [d for pn, tag, d, _ in per if tag == "안 쓴 기간"]
        vrows.append(dict(c=c, op=op, v=v, m=m, d=vd_in[k], share=m[hin].mean() * 100, n=int(m[hin].sum()),
                          rin=Rr[hin & m].mean(), rout=Rr[hin & ~m].mean(), win=(Rr[hin & m] > 0).mean() * 100, win0=(Rr[hin & ~m] > 0).mean() * 100,
                          null=vd_in[k] < vthr, oos=o_[0] if o_ else np.nan,
                          same=sum(1 for _, tag, d, _ in per if pd.notna(d) and d < 0), nper=sum(1 for _, _, d, _ in per if pd.notna(d)), per=per))
    seen, vtop = set(), []
    for r in vrows:
        if r["c"] in seen:
            continue
        seen.add(r["c"]); vtop.append(r)
        if len(vtop) >= 12:
            break

    # ----- 3. 두 조건 조합 (70점+ 신호) -----
    pc, plab = [], []
    for j, c in enumerate(cols):
        x = X[:, j]
        if c in BINARY:
            pc.append(x > 0.5); plab.append((c, "==1", 0.5))
            continue
        xs = x[inn & ~np.isnan(x)]
        if len(xs) < 10:
            continue
        a3, b3 = np.quantile(xs, [1 / 3, 2 / 3])
        pc += [x <= a3, x > b3]; plab += [(c, "<=", a3), (c, ">", b3)]
    Bm = np.array(pc).T
    same_feat = np.array([[a[0] == b[0] for b in plab] for a in plab])
    pmin = max(min(25, args.min_leaf), int(inn.sum() * 0.02))
    inter, tt, cells = pair_stats(Bm[inn], y[inn], pmin)
    tt = np.where(same_feat | np.tril(np.ones_like(same_feat)), np.nan, tt)
    pnull = []
    for _ in range(max(10, args.nulls // 2)):
        ys = shuffle_within(y[inn], year[inn], rng)
        _, t2, _ = pair_stats(Bm[inn], ys, pmin)
        t2 = np.where(same_feat | np.tril(np.ones_like(same_feat)), np.nan, t2)
        pnull.append(np.nanmax(np.abs(t2)) if np.isfinite(t2).any() else np.nan)
    pthr = float(np.nanquantile(pnull, 0.95)) if pnull else np.nan
    prow = []
    order_ = np.argsort(-np.nan_to_num(np.abs(tt), nan=-1), axis=None)
    for flat in order_[:400]:
        a, b = np.unravel_index(flat, tt.shape)
        if not np.isfinite(tt[a, b]):
            break
        A, Bc = Bm[:, a], Bm[:, b]
        cellm = [(A & Bc), (A & ~Bc), (~A & Bc), (~A & ~Bc)]
        per = []
        for pn, tag, pm in blk(lambda q: q):
            ms_ = [y[pm & cm].mean() if (pm & cm).sum() >= 8 else np.nan for cm in cellm]
            per.append((pn, tag, (ms_[0] - ms_[2]) - (ms_[1] - ms_[3]) if not any(np.isnan(ms_)) else np.nan))
        sgn = np.sign(inter[a, b])
        prow.append(dict(a=plab[a], b=plab[b], t=tt[a, b], inter=inter[a, b], null=abs(tt[a, b]) > pthr,
                         cell=[(int((inn & cm).sum()), Rr[inn & cm].mean(), y[inn & cm].mean()) for cm in cellm],
                         oos=[d for _, tag, d in per if tag == "안 쓴 기간"], per=per, mask=cellm,
                         same=sum(1 for _, _, d in per if pd.notna(d) and np.sign(d) == sgn), nper=sum(1 for _, _, d in per if pd.notna(d))))
    pseen, ptop = set(), []
    for r in prow:
        key = frozenset((r["a"][0], r["b"][0]))
        if key in pseen:
            continue
        pseen.add(key); ptop.append(r)
        if len(ptop) >= 10:
            break

    # ----- 4. 후보를 계좌로 시험 -----
    cands = []
    for r in vtop:
        if r["null"] and pd.notna(r["oos"]) and r["oos"] < 0 and sum(a == "veto" and n.startswith("거부") for n, a, _ in cands) < 3:
            cands.append((f"거부: {veto_text(r['c'], r['op'], r['v'])}", "veto", r["m"]))
    hl = [(k, l) for k, l in enumerate(lv) if (lid[inn & hi] == k).sum() >= 30]
    if hl and lv:
        k_bad = min(hl, key=lambda kl: y[inn & hi & (lid == kl[0])].mean())[0]
        if y[inn & hi & (lid == k_bad)].mean() < y[inn & hi].mean() - 0.3:
            cands.append(("나무 나쁜 잎 거부: " + " · ".join(cond_text(cols[j], op, c) for j, op, c in lv[k_bad]["path"]), "veto", lid == k_bad))
        mid_ = inn & (sub["score"].values < ms)
        good = [(k, y[mid_ & (lid == k)].mean()) for k in range(len(lv)) if (mid_ & (lid == k)).sum() >= 30]
        if good:
            k_good, gm = max(good, key=lambda kv: kv[1])
            if gm > y[inn & hi].mean():
                cands.append(("나무 좋은 잎 +10점: " + " · ".join(cond_text(cols[j], op, c) for j, op, c in lv[k_good]["path"]), "plus", lid == k_good))
    for r in ptop[:3]:
        if not r["null"]:
            continue
        worst = int(np.argmin([c[2] if c[0] >= pmin else 9e9 for c in r["cell"]]))
        lab = [("", ""), ("", " 아님"), (" 아님", ""), (" 아님", " 아님")][worst]
        txt = f"{veto_text(*r['a'])}{lab[0]} & {veto_text(*r['b'])}{lab[1]}"
        if r["cell"][worst][2] < y[inn & hi].mean() - 0.3:
            cands.append(("조합 거부: " + txt, "veto", r["mask"][worst]))
    cands = [dict(name=n, act=a, m=m, bonus=10 if a == "plus" else 0) for n, a, m in cands[:args.max_cands]]
    for c in cands:
        if c["name"].startswith("나무"):
            c["path"] = lv[k_good if "좋은" in c["name"] else k_bad]["path"]

    def path_mask(path):
        m = np.ones(len(X), bool)
        for j, op, c in path:
            m &= (X[:, j] <= c) if op == "<=" else ~(X[:, j] <= c)
        return m

    # 이웃 시안: 통과한 나무 후보의 자르는 값을 한 칸씩 옮기거나 더하는 점수를 바꿔도 통하는지 (우연이면 이웃에서 무너짐)
    extra = []
    def add_neighbors(c):
        for q, (j, op, v) in enumerate(c["path"]):
            if cols[j] in BINARY:
                continue
            cs = list(cuts[j])
            k0 = int(np.argmin(np.abs(np.array(cs) - v)))
            for k1 in (k0 - 1, k0 + 1):
                if 0 <= k1 < len(cs):
                    p2 = list(c["path"]); p2[q] = (j, op, cs[k1])
                    extra.append(dict(name="이웃: " + " · ".join(cond_text(cols[a], o, b) for a, o, b in p2) + (f" +{c['bonus']}" if c["act"] == "plus" else " 거부"),
                                      act=c["act"], m=path_mask(p2), bonus=c["bonus"], nb=c["name"]))
        for q in range(len(c["path"])) if len(c["path"]) > 1 else ():
            p2 = c["path"][:q] + c["path"][q + 1:]
            extra.append(dict(name="이웃: " + " · ".join(cond_text(cols[a], o, b) for a, o, b in p2) + (f" +{c['bonus']}" if c["act"] == "plus" else " 거부") + " (조건 하나 뺌)",
                              act=c["act"], m=path_mask(p2), bonus=c["bonus"], nb=c["name"]))
        if c["act"] == "plus":
            for b in (5, 15):
                extra.append(dict(name=f"이웃: 같은 잎 +{b}", act="plus", m=c["m"], bonus=b, nb=c["name"]))
    # 단순 규칙 (탐색용): 나무 첫 갈림(중형/대형)과, 우연 선은 못 넘었지만 모든 토막에서 같은 방향인 거부 조건
    if "mid" in cols:
        extra.append(dict(name="단순: 중형주 -10", act="plus", m=X[:, cols.index("mid")] > 0.5, bonus=-10, nb="단순"))
    for r in vtop:
        if not r["null"] and r["nper"] >= 4 and r["same"] == r["nper"] and pd.notna(r["oos"]) and r["oos"] < 0 and \
                sum(e["nb"] == "단순" for e in extra) < 3:
            extra.append(dict(name=f"단순: 거부 {veto_text(r['c'], r['op'], r['v'])}", act="veto", m=r["m"], bonus=0, nb="단순"))

    def scores_of(c):
        sc = base["score"].values.copy()
        ii = sub.index.values[c["m"]]
        sc[ii] = 0 if c["act"] == "veto" else np.clip(sc[ii] + c["bonus"], 0, 100)
        return base.assign(score=sc)

    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(args.shakes)]
    curves, trn, shakes = {}, {}, {}

    def run_all(items):
        for c in items:
            sg = base if c is None else scores_of(c)
            nm = "기준 (지금 규칙)" if c is None else c["name"]
            e_, t_ = RP(sg)
            curves[nm], trn[nm], shakes[nm] = e_["equity"], t_, []
            for k, seed in plan:
                cal2 = cal[min(k, len(cal) - 20):]
                r2 = np.random.default_rng(seed)
                s2 = sg[sg["entry_date"] >= cal2[0]]
                s2 = s2.assign(score=np.clip(s2["score"] + r2.uniform(-3, 3, len(s2)), 0, 100), rk=r2.random(len(s2)))
                shakes[nm].append(RP(s2, cal_=cal2, order="rk")[0]["equity"])

    print(f"계좌로 시험할 후보 {len(cands)}개 · 흔들기 {args.shakes}번...")
    run_all([None] + cands)
    need = math.ceil(len(plan) * 0.75)

    def wins_of(nm):
        return sum(O.cstat(x)["cagr"] > O.cstat(y_)["cagr"] for x, y_ in zip(shakes[nm], shakes["기준 (지금 규칙)"]))
    # 생존 편향 확인: '중형주 아님'(지금 기준 대형주)과 거래대금(달러 그대로)은 나중에 커진 회사를 미리 아는 셈일 수 있음
    #  → 그때 S&P500 구성 종목 여부, 그 주 전체 종목 중 거래대금 순위(%)로 바꿔도 통하는지
    def add_bias(c):
        core = [(j, op, v) for j, op, v in c["path"] if cols[j] in ("mid", "logdv")]
        if not core:
            return
        if "sp500" not in cols:
            import pit_backtest as PB
            mem = PB.load_members()
            dvp = pd.concat({t: f["dollar_vol"] for t, f in frames.items()}, axis=1).rank(axis=1, pct=True) * 100
            sp, dp = np.zeros(len(sub)), np.full(len(sub), np.nan)
            for t, g in sub.groupby("ticker"):
                ii = sub.index.get_indexer(g.index)
                sp[ii] = PB.member_mask(mem.get(t), g["sig_date"])
                dp[ii] = dvp[t].reindex(g["sig_date"]).values
            X_.append(sp); X_.append(dp); cols.extend(["sp500", "dv_pct"])
        Xa = np.column_stack([X] + X_)
        def mk(path):
            m = np.ones(len(Xa), bool)
            for j, op, v in path:
                m &= (Xa[:, j] <= v) if op == "<=" else ~(Xa[:, j] <= v)
            return m
        js, jd = cols.index("sp500"), cols.index("dv_pct")
        def swap(path, mid=False, dv=False):
            out = []
            for j, op, v in path:
                if mid and cols[j] == "mid":
                    out.append((js, ">" if op == "<=" else "<=", 0.5))
                elif dv and cols[j] == "logdv":
                    share = np.mean(X[inn, j] <= v)
                    out.append((jd, op, float(np.nanquantile(Xa[inn, jd], share))))
                else:
                    out.append((j, op, v))
            return out
        for lab, kw in (("그때 S&P500", dict(mid=True)), ("거래대금 순위", dict(dv=True)), ("둘 다", dict(mid=True, dv=True))):
            for path in ((c["path"], core) if core != c["path"] else (core,)):
                p2 = swap(path, **kw)
                if p2 == path:
                    continue
                extra.append(dict(name=f"생존 편향 확인 ({lab}): " + " · ".join(cond_text(cols[a], o, b) for a, o, b in p2) + f" +{c['bonus']}",
                                  act=c["act"], m=mk(p2), bonus=c["bonus"], nb="편향"))
    X_ = []
    for c in cands:
        if c.get("path") and wins_of(c["name"]) >= need:
            add_neighbors(c)
            add_bias(c)
    print(f"이웃 시안·단순 규칙 {len(extra)}개 시험...")
    run_all(extra)

    # ---------- 보고서 ----------
    L = []
    P = lambda s="": L.append(s)
    pct = lambda x, d=1: "–" if x is None or pd.isna(x) else f"{x:.{d}f}"
    sgn = lambda x, d=2: "–" if x is None or pd.isna(x) else f"{x:+.{d}f}"
    P(f"# 조건 조합 찾기 — 의사결정나무 ({dt.date.today().isoformat()})")
    P()
    P(f"- 데이터 {cal[0].date()} ~ {end.date()} · 종목 {len(frames)}개 · 신호 {len(base)}개 중 {args.floor}점+ {len(sub)}개 ({ms}점+ {hi.sum()}개)")
    P(f"- 만든 기간(찾기): {ins.date()}~ {inn.sum()}개 · 안 쓴 기간(확인): ~{(ins - pd.Timedelta(days=1)).date()} {oos.sum()}개")
    P(f"- R은 신호 하나를 규칙대로 샀다면의 결과 (금요일 종가 손절+비상 -3%, 4단계까지 보유). 찾기·비교는 R을 {CLIP[0]:g}~{CLIP[1]:g}로 자른 값(자른 R)으로, 표에는 원래 평균 R도")
    P(f"- 조건 {len(cols)}개: " + ", ".join(NAMES.get(c, c) for c in cols))
    P()
    P(f"## 1. 의사결정나무 (깊이 {args.depth}, 잎마다 최소 {ml}개, 만든 기간으로 만듦)")
    P()
    P(f"- 설명력(자른 R 분산 중 나무가 설명하는 몫): 만든 기간 {pct(r2_in * 100, 2)}% · 무작위로 섞은 성적에서도 나오는 선(95%) {pct(null95 * 100, 2)}% · 안 쓴 기간 {pct(r2_oos * 100, 2)}%")
    P("- 안 쓴 기간 설명력이 0보다 작으면 나무가 그 기간엔 오히려 틀림")
    P()
    hdr = "| 잎 | 조건 | 만든 기간 수 · 승률 · 평균 R · 자른 R | 80점+ 자른 R | " + " | ".join(f"{p[0]}{' (안 씀)' if p[3] == '안 쓴 기간' else ''}" for p in periods) + " |"
    P(hdr)
    P("|" + "---|" * (hdr.count("|") - 1))
    for k, l in enumerate(lv):
        m = lid == k
        mi = m & inn
        cells_ = []
        for pn, tag, pm in blk(lambda q: q & m):
            cells_.append(f"{pm.sum()} · {pct(y[pm].mean(), 2)}" if pm.sum() >= 5 else f"{pm.sum()} · –")
        P(f"| {k + 1} | {' · '.join(cond_text(cols[j], op, c) for j, op, c in l['path']) or '전체'} | {mi.sum()} · {pct((Rr[mi] > 0).mean() * 100 if mi.sum() else np.nan, 0)}% · "
          f"{pct(Rr[mi].mean() if mi.sum() else np.nan, 2)} · {pct(y[mi].mean() if mi.sum() else np.nan, 2)} | {pct(y[mi & hi].mean() if (mi & hi).sum() >= 5 else np.nan, 2)} | " + " | ".join(cells_) + " |")
    P()
    P("토막 하나씩 빼고 다시 만든 나무로 뺀 토막을 예측 (예측 상위 1/3 − 하위 1/3 자른 R 차이, 순위 상관). +면 나무가 처음 보는 기간에도 좋은·나쁜 신호를 가름.")
    P()
    P("| 시험 토막 | 상위 − 하위 | 순위 상관 | 신호 수 |")
    P("|---|---|---|---|")
    for pn, tag, sp, co, n_ in lobo:
        P(f"| {pn}{' (안 씀, 만든 기간 나무)' if tag == '안 쓴 기간' else ''} | {sgn(sp)} | {sgn(co, 3)} | {n_} |")
    P()
    P(f"## 2. 거부 조건 후보 ({ms}점+ 신호에서 하나만 걸려도 성적이 나쁜 조건)")
    P()
    P(f"만든 기간에서 '걸린 신호 − 안 걸린 신호' 자른 R 차이가 가장 나쁜 조건 (조건마다 가장 나쁜 자르는 값 하나). 걸린 신호 최소 {vmin}개, 35% 이하.")
    P(f"우연 선: 성적을 같은 해 안에서 무작위로 섞었을 때 가장 나쁜 조건의 차이(하위 5%) = {sgn(vthr)}. 이보다 나빠야 '우연 아님'.")
    P()
    P("| 조건 | 걸린 비율 | 걸림 평균 R · 승률 | 안 걸림 평균 R · 승률 | 차이(자른 R) | 우연 선 넘음 | 안 쓴 기간 차이 | 같은 방향 토막 |")
    P("|---|---|---|---|---|---|---|---|")
    for r in vtop:
        P(f"| {veto_text(r['c'], r['op'], r['v'])} | {pct(r['share'], 0)}% ({r['n']}) | {pct(r['rin'], 2)} · {pct(r['win'], 0)}% | {pct(r['rout'], 2)} · {pct(r['win0'], 0)}% | "
          f"{sgn(r['d'])} | {'예' if r['null'] else '아니오'} | {sgn(r['oos'])} | {r['same']}/{r['nper']} |")
    P()
    P("## 3. 두 조건 조합 (서로 영향을 주는 조건)")
    P()
    P("상호작용 = (A이고 B − A 아니고 B) − (A이고 B 아님 − 둘 다 아님). 0이면 점수 더하기로 충분, 크면 '같이 있을 때' 효과가 따로 있음.")
    P(f"우연 선: 무작위로 섞은 성적에서 나오는 가장 큰 t값(95%) = {pct(pthr, 2)}. 칸마다 최소 {pmin}개.")
    P()
    P("| A | B | A·B (수 · 평균 R · 자른 R) | A만 | B만 | 둘 다 아님 | 상호작용 · t | 우연 선 넘음 | 안 쓴 기간 | 같은 방향 토막 |")
    P("|---|---|---|---|---|---|---|---|---|---|")
    for r in ptop:
        c4 = [f"{n_} · {pct(a_, 2)} · {pct(b_, 2)}" for n_, a_, b_ in r["cell"]]
        P(f"| {veto_text(*r['a'])} | {veto_text(*r['b'])} | {c4[0]} | {c4[1]} | {c4[2]} | {c4[3]} | {sgn(r['inter'])} · {pct(r['t'], 1)} | "
          f"{'예' if r['null'] else '아니오'} | {sgn(r['oos'][0]) if r['oos'] else '–'} | {r['same']}/{r['nper']} |")
    P()
    P(f"## 4. 후보를 계좌로 시험 ({ms}점+ · 6종목 · 남는 돈 QQQ · 흔들기 {len(plan)}번)")
    P()
    P("거부 = 그 조건에 걸린 신호를 안 삼 · +10 = 그 잎의 신호에 10점을 더함. 흔들기 = 시작 주 0~52주 늦춤 + 점수 ±3 + 같은 주 순서 무작위 (모든 후보에 같은 계획).")
    P()
    hdr = "| 후보 | 전체 연평균 · 낙폭 (기준 대비) | 흔들기 이김 | " + " | ".join(f"{p[0]}{' (안 씀)' if p[3] == '안 쓴 기간' else ''}" for p in periods) + " | 거래 수 | 판정 |"
    c0 = O.cstat(curves["기준 (지금 규칙)"])
    verdicts = []

    def table(names):
        P(hdr)
        P("|" + "---|" * (hdr.count("|") - 1))
        for nm in names:
            e, c = curves[nm], O.cstat(curves[nm])
            if nm.startswith("기준"):
                P(f"| {nm} | {pct(c['cagr'])}% · {pct(c['mdd'])}% | – | " + " | ".join(f"{pct(O.cstat(O.sl(e, a, b))['cagr'])}%" for _, a, b, _ in periods) + f" | {len(trn[nm])} | – |")
                continue
            wins = wins_of(nm)
            dper = [O.cstat(O.sl(e, a, b))["cagr"] - O.cstat(O.sl(curves["기준 (지금 규칙)"], a, b))["cagr"] for _, a, b, _ in periods]
            d_oos = [d for d, p in zip(dper, periods) if p[3] == "안 쓴 기간"]
            ok_oos = (not d_oos) or (pd.notna(d_oos[0]) and d_oos[0] >= 0)
            ver = "채택 기준 통과" if plan and wins >= need and ok_oos else ("만든 기간에만 도움" if plan and wins >= need else "탈락")
            verdicts.append((nm, ver, wins))
            P(f"| {nm} | {sgn(c['cagr'] - c0['cagr'], 1)}%p · {sgn(c['mdd'] - c0['mdd'], 1)}%p | {wins}/{len(plan)} | " + " | ".join(f"{sgn(d, 1)}%p" for d in dper) + f" | {len(trn[nm])} | {ver} |")
    table(["기준 (지금 규칙)"] + [c["name"] for c in cands])
    P()
    P(f"## 5. 이웃 시안 · 단순 규칙 (탐색용)")
    P()
    P(f"이웃 시안 = 4번에서 통과한 나무 후보의 자르는 값을 한 칸씩 옮기거나 더하는 점수를 바꾼 것. 우연히 맞은 후보면 이웃에서 무너짐 (기준: 흔들기 {need}/{len(plan)} 이상).")
    P("생존 편향 확인 = '중형주 아님'(지금 시가총액 기준)을 '그때 S&P500 구성 종목'으로, 거래대금(달러)을 '그 주 전체 종목 중 거래대금 순위 %'로 바꾼 것. 지금 큰 회사 중 옛날에 거래가 적었던 종목은 '나중에 커진 회사'라 미리 아는 셈일 수 있음.")
    P("단순 규칙 = 나무 첫 갈림(중형주)과, 우연 선은 못 넘었지만 모든 토막에서 같은 방향인 거부 조건. 찾은 뒤에 고른 것이라 통과해도 참고용.")
    P()
    if extra:
        table(["기준 (지금 규칙)"] + [c["name"] for c in extra])
        nbs = [c["name"] for c in extra if c["nb"] not in ("단순", "편향")]
        if nbs:
            P()
            P(f"이웃 시안 통과: {sum(wins_of(n) >= need for n in nbs)}/{len(nbs)}")
    else:
        P("시험할 이웃·단순 규칙 없음")
    P()
    P(f"_실행 {(time.time() - t_all) / 60:.0f}분 · 무작위 섞기 {args.nulls}번_")
    text = "\n".join(L)
    os.makedirs(S.OUT, exist_ok=True)
    path = args.out or os.path.join(S.OUT, f"tree_{dt.date.today().isoformat()}.md")
    open(path, "w", encoding="utf-8").write(text)
    print("\n" + text)
    print(f"\n완료 · 보고서 {path}")
    return dict(path=path, verdicts=verdicts, n=len(sub), leaves=len(lv), cands=len(cands), extra=len(extra))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    main()
