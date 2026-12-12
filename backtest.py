# -*- coding: utf-8 -*-
"""
와인스테인 점수 백테스트
- 스크리너와 똑같은 계산(screener.py)을 과거 매주에 적용합니다. 각 주는 그 주까지의 데이터만 씁니다.
- 매수: 그 주 신호(돌파/풀백) + 점수 기준 이상 → 다음 주 시가에 매수
- 수량: 손절 시 계좌의 1%만 잃도록 (한 종목 최대 25%, 동시 보유 최대 10종목)
- 손절: 초기 손절(최근 10주 저점 아래) → 수익이 초기 손절폭만큼 나거나 3주 이상 수익이면 본전
        → 이후 30주선·최근 8주 저점 중 높은 쪽 아래로 추적 (주중 저가가 닿으면 매도)
        → 종목이 4단계로 바뀌면 다음 주 시가에 매도
- 비교: SPY, QQQ, 같은 종목들을 똑같이 나눠 들고 있었을 때(동일가중)
실행: python backtest.py                (기본: 2006년부터, 점수 80 이상)
      python backtest.py --quick        (나스닥100만, 빠른 확인)
      python backtest.py --start 2010-01-01 --min-score 80
"""
import argparse, datetime as dt, html, math, os, sys, time

import numpy as np
import pandas as pd

import screener as S

BT = {
    "risk_pct": 1.0,      # 한 번 손절 시 계좌 손실 %
    "max_pos": 10,        # 동시 보유 최대 종목 수
    "max_weight": 25.0,   # 한 종목 최대 비중 %
    "max_stop_pct": 20.0, # 초기 손절폭이 이보다 크면 매수 안 함
    "min_stop_pct": 3.0,  # 손절이 이보다 가까우면 이만큼 아래로 (너무 촘촘한 손절로 수량이 과해지는 것 방지)
    "cost_pct": 0.1,      # 매수·매도 각각 수수료+슬리피지 %
    "be_weeks": 3,        # 이 주 수 이상 수익이면 손절을 본전으로
    "signals": ("돌파", "풀백"),
    "no_sector_pts": 12,  # 섹터 ETF가 아직 없던 기간(XLC 2018년 이전 등)은 업종 점수를 중립값으로
}


# ---------------- 신호 만들기 ----------------
def build_frames(dfs, uni):
    bench = dfs["^GSPC"]["Close"]
    print("지표 계산 중...")
    # 시장 단계 (나스닥·S&P 중 나쁜 쪽)
    order = {4: 3, 3: 2, 1: 1, 2: 0}
    mstages = []
    for t in S.MARKET:
        if t in dfs:
            f = S.indicators(dfs[t])
            mstages.append(f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).rename(t))
    mk = pd.concat(mstages, axis=1).reindex(bench.index, method="ffill")
    market = mk.apply(lambda r: max([x for x in r if pd.notna(x)] or [np.nan], key=lambda s: order.get(s, -1) if pd.notna(s) else -1), axis=1)
    # 섹터 ETF 단계·RS
    sec = {}
    for name, etf in S.SECTOR_ETF.items():
        if etf in dfs:
            f = S.indicators(dfs[etf])
            st = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
            rs = S.mansfield_series(f["close"], bench)
            sec[name] = pd.DataFrame({"stage": st, "rs": rs})
    frames = {}
    for i, (t, info) in enumerate(uni.items()):
        if t not in dfs or info.get("bench") != "us":
            continue
        f = S.indicators(dfs[t])
        f["rs"] = S.mansfield_series(f["close"], bench)
        f["rs4"] = f["rs"].shift(4)
        cls = f.apply(S.classify, axis=1)
        f["stage"] = cls.map(lambda x: x[0] if x else np.nan)
        f["stage_label"] = cls.map(lambda x: x[1] if x else None)
        f["mkt"] = market.reindex(f.index, method="ffill")
        s = sec.get(info.get("sector"))
        if s is not None:
            s2 = s.reindex(f.index, method="ffill")
            f["sec_stage"], f["sec_rs"] = s2["stage"], s2["rs"]
        else:
            f["sec_stage"], f["sec_rs"] = np.nan, np.nan
        scores, sigs, scores2, sigs2 = [], [], [], []
        qL, qB, qP, qT, qPt = [], [], [], [], []
        qC, qD, qS, qSu = [], [], [], []
        ddv = f["dd52"].values
        isb = []
        for _, r in f.iterrows():
            if pd.isna(r["stage"]) or pd.isna(r["rs"]):
                scores.append(np.nan); sigs.append(""); scores2.append(np.nan); sigs2.append(""); qL.append(0); qB.append(0); qP.append(False); qT.append(0); qPt.append(0); isb.append(False); qC.append(0); qD.append(0); qS.append(0); qSu.append(0); continue
            d = S.row_dict(r)
            d["stage"] = int(r["stage"])
            ss = None if pd.isna(r["sec_stage"]) else int(r["sec_stage"])
            ms = None if pd.isna(r["mkt"]) else int(r["mkt"])
            sc, bd, _ = S.score_stock(d, ms, ss, None if pd.isna(r["sec_rs"]) else r["sec_rs"])
            if ss is None:
                sc = min(100, sc + BT["no_sector_pts"])
            ok = (r["close"] >= S.CFG["min_price"]) and (r["dollar_vol"] >= S.CFG["min_dollar_vol"])
            scores.append(sc if ok else np.nan)
            sigs.append(S.signal_of(d) if ok else "")
            g2 = S.signal_v2(d)
            sc2 = S.score_v2(d, ms, ss, None if pd.isna(r["sec_rs"]) else r["sec_rs"], g2)[0]
            if ss is None:
                sc2 = min(100, sc2 + round(BT["no_sector_pts"] * 0.8))
            scores2.append(sc2 if ok else np.nan)
            sigs2.append(g2 if ok else "")
            q = S.quality_adj(d, g2)
            qL.append(1 if q["late"] else 0); qB.append(0 if not q["base"] else (1 if q["base"] > 0 else -1)); qP.append(q["pinned"])
            qT.append(q.get("trend", 0)); qPt.append(q.get("pat", 0)); isb.append(g2 == "돌파")
            qC.append(q.get("chop", 0)); qD.append(q.get("dump", 0)); qS.append(1 if q.get("sqz_on") else 0); qSu.append(q.get("sup", 0))
        f["score1"], f["signal1"], f["score2"], f["signal2"] = scores, sigs, scores2, sigs2
        L, B, P = np.array(qL, float), np.array(qB, float), np.array(qP, bool)
        s2 = f["score2"].values
        Bp = np.where(B > 0, 4, np.where(B < 0, -8, 0))
        T, Pt = np.array(qT, float), np.array(qPt, float)
        base = -8 * L + Bp
        dd = np.nan_to_num(ddv, nan=0.0)
        ov = np.where(dd <= -25, -10, np.where(dd <= -15, -5, 0))
        ovp = np.where(np.array(isb), 0, ov)
        f["sqz_on"] = np.array(qS, float)              # 볼린저 수축 뒤 돌파·풀백 (가점 크기와 무관)
        cur = base + T + Pt + f["sqz_on"].values * S.CFG["squeeze_pts"]      # 볼린저 수축 가점 (앱 점수와 같게)
        C, D, Su = np.array(qC, float), np.array(qD, float), np.array(qSu, float)
        if S.CFG["use_supply"]:
            cur = cur + Su                      # 앱과 같게
        for name, a in (("TPt", cur), ("C", cur + C), ("D", cur + D), ("CD", cur + C + D),
                        ("TPtS", cur if S.CFG["use_supply"] else cur + Su), ("TPtS0", cur - Su if S.CFG["use_supply"] else cur)):
            v = np.clip(s2 + a, 0, 100)
            f["score2" + name] = np.where(P, np.minimum(v, 20), v)
        frames[t] = f
        if (i + 1) % 50 == 0:
            print(f"  {i + 1}/{len(uni)}")
    return frames, market


# ---------------- 손절 규칙 후보 ----------------
EXITS = {
    "A 지금 규칙": dict(be_R=1, be_weeks=3, trail="low8ma", desc="1R 수익이나 3주 수익이면 본전 → 30주선·8주 저점 중 높은 쪽 아래로 추적"),
    "B 30주선 추적": dict(be_R=None, be_weeks=None, trail="ma", desc="본전 이동 없음, 손절을 30주선 2% 아래로만 따라 올림"),
    "C 30주선 종가 이탈": dict(be_R=None, be_weeks=None, trail="none", close_exit=True, desc="초기 손절 + 주봉 종가가 30주선 아래면 다음 주 매도"),
    "D 2R 후 30주선": dict(be_R=2, be_weeks=None, trail="ma", trail_after_be=True, desc="2R 수익이 나면 본전, 그 뒤 30주선 2% 아래로 추적"),
    "E 4단계까지 보유": dict(be_R=None, be_weeks=None, trail="none", desc="초기 손절만 두고, 종목이 4단계가 될 때까지 보유"),
}
EXIT = dict(EXITS["A 지금 규칙"])


# ---------------- 거래 한 건 시뮬레이션 ----------------
STOP = {"mode": "base"}     # base = 최근 10주 저점 아래 / entry = 매수 방식별(돌파 -N%, 풀백 = 3주 저점·30주선 아래)


def simulate_trade(f, i, signal=""):
    """i주 신호 → i+1주 시가 매수. (진입일, 청산일, 진입가, 청산가, R배수, 보유주, 청산사유, 초기손절) 또는 None"""
    if i + 1 >= len(f):
        return None
    o, hi, lo, c = f["open"].values, f["high"].values, f["low"].values, f["close"].values
    ma, low8, stg = f["ma30"].values, f["low8"].values, f["stage"].values
    e = o[i + 1]
    s = f["stop"].values[i]
    if STOP["mode"] == "entry" and signal in ("돌파", "풀백"):
        if signal == "돌파":
            s = e * (1 - STOP["pct"] / 100)
        else:
            s = min(f["low3"].values[i] * 0.99, f["ma30"].values[i] * 0.98)
    if e > 0 and s > e * (1 - BT["min_stop_pct"] / 100):
        s = e * (1 - BT["min_stop_pct"] / 100)
    if not (e > s > 0) or (e - s) / e * 100 > BT["max_stop_pct"]:
        return None
    risk = e - s
    s0 = s
    be = False
    X = EXIT
    j = i + 1
    while j < len(f):
        if lo[j] <= s:                                  # 손절 (갭 하락이면 시가)
            px = min(s, o[j])
            return (f.index[i + 1], f.index[j], e, px, (px - e) / risk, j - i - 1, "손절" if px < e else "추적 손절", s0)
        held = j - i
        if not be and X.get("be_R") is not None and (c[j] >= e + X["be_R"] * risk or (X.get("be_weeks") and held >= X["be_weeks"] and c[j] > e)):
            be = True
            s = max(s, e * (1 + 2 * BT["cost_pct"] / 100))
        m = ma[j] if not math.isnan(ma[j]) else 0
        if X["trail"] == "low8ma" and be:
            s = max(s, max(m, low8[j] if not math.isnan(low8[j]) else 0) * 0.99)
        elif X["trail"] == "ma" and (be or not X.get("trail_after_be")):
            s = max(s, m * 0.98)
        if X.get("close_exit") and m and c[j] < m and j + 1 < len(f):   # 주봉 종가 30주선 이탈
            px = o[j + 1]
            return (f.index[i + 1], f.index[j + 1], e, px, (px - e) / risk, j - i, "30주선 종가 이탈", s0)
        if stg[j] == 4 and j + 1 < len(f):           # 4단계 → 다음 주 시가 매도
            px = o[j + 1]
            return (f.index[i + 1], f.index[j + 1], e, px, (px - e) / risk, j - i, "4단계 진입", s0)
        j += 1
    return (f.index[i + 1], None, e, c[-1], (c[-1] - e) / risk, len(f) - i - 2, "보유 중", s0)


def collect_signals(frames, start, min_score_floor=50, ver=1):
    rows = []
    for t, f in frames.items():
        f["score"], f["signal"] = f[f"score{ver}"], f[f"signal{ver}"]
        idx = np.where((f["signal"].isin(BT["signals"])) & (f["score"] >= min_score_floor) & (f.index >= start))[0]
        last = -99
        for i in idx:
            dedupe = i - last <= 4                      # 4주 안에 반복된 신호는 같은 셋업으로 보고 통계에서 제외
            last = i
            tr = simulate_trade(f, i, f["signal"].iloc[i])
            if tr is None:
                continue
            ent, ex, e, px, R, wk, why, s0 = tr
            rows.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px,
                             stop0=s0,
                             R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why,
                             score=float(f["score"].iloc[i]), signal=f["signal"].iloc[i],
                             stage_label=f["stage_label"].iloc[i], dup=dedupe))
    return pd.DataFrame(rows)


# ---------------- 거래량·매수 시점 비교용 ----------------
def _hold_from(f, j0, e, s0, partial_first, vol_check, be=None, mode="intra", dyn_ma=False, emerg=None, ma_exit=None, chand=None):
    """mode: 'intra'=장중 손절가 닿으면 매도(자동 매도) | 'close'=금요일 종가가 손절가 아래면 그 종가에 매도
       dyn_ma: 손절가 대신 '금요일 종가가 30주선 아래면 매도' (s0는 수량 계산용 명목 손절)"""
    ma_v = f["ma30"].values
    """j0주에 e로 매수(partial_first면 그 주 중간 매수). 초기 손절만 두고 4단계까지 보유. vol_check면 매수 주 거래량 확인"""
    o, lo, c, stg, vr = f["open"].values, f["low"].values, f["close"].values, f["stage"].values, f["vr"].values
    risk = e - s0
    j = j0
    if partial_first:
        if c[j] < s0:                                   # 매수한 주에 바로 손절 (장중 순서를 모르니 종가로 판단)
            return (f.index[j], f.index[j], e, s0, -1.0, 0, "손절", s0)
        if vol_check and (vr[j] if not math.isnan(vr[j]) else 0) < vol_check and j + 1 < len(f):
            px = o[j + 1]
            return (f.index[j], f.index[j + 1], e, px, (px - e) / risk, 1, "돌파 거래량 부족", s0)
        j += 1
    s_orig, moved = s0, False
    atr_v = f["atr10"].values if chand else None
    hh = e
    while j < len(f):
        if be and not moved and j - j0 >= be:
            moved = True
            if c[j - 1] > e:                 # 매수 후 be주째 종가가 수익이면 손절선을 매수가로
                s0 = max(s0, e)
        if dyn_ma:
            if c[j] < ma_v[j]:
                px = c[j]
                return (f.index[j0], f.index[j], e, px, (px - e) / risk, j - j0, "30주선 아래 마감", s_orig)
        elif mode == "close":
            if emerg and lo[j] <= s0 * (1 - emerg / 100):        # 비상 손절: 손절가보다 emerg% 아래는 장중 자동 매도
                px = min(o[j], s0 * (1 - emerg / 100))
                return (f.index[j0], f.index[j], e, px, (px - e) / risk, j - j0, "비상 손절", s_orig)
            if c[j] < s0:
                px = c[j]
                return (f.index[j0], f.index[j], e, px, (px - e) / risk, j - j0, "손절(종가)", s_orig)
        elif lo[j] <= s0:
            px = min(s0, o[j])
            return (f.index[j0], f.index[j], e, px, (px - e) / risk, j - j0, "손절" if s0 == s_orig else "본전 손절", s_orig)
        if chand:                               # 샹들리에: 매수 후 최고 종가 - ATR×chand 아래로 금요일 마감하면 매도
            hh = max(hh, c[j])
            if not math.isnan(atr_v[j]) and c[j] < hh - chand * atr_v[j]:
                return (f.index[j0], f.index[j], e, c[j], (c[j] - e) / risk, j - j0, "샹들리에 청산", s_orig)
        if ma_exit is not None and not math.isnan(ma_v[j]) and c[j] < ma_v[j] * (1 - ma_exit / 100):   # 금요일 종가가 30주선 -ma_exit% 아래
            px = c[j]
            return (f.index[j0], f.index[j], e, px, (px - e) / risk, j - j0, "30주선 종가 이탈", s_orig)
        if stg[j] == 4 and j + 1 < len(f):
            px = o[j + 1]
            return (f.index[j0], f.index[j + 1], e, px, (px - e) / risk, j - j0 + 1, "4단계 진입", s0)
        j += 1
    return (f.index[j0], None, e, c[-1], (c[-1] - e) / risk, len(f) - 1 - j0, "보유 중", s0)


def ma_touch_study(frames, start, capmap, n=60, stop_pct=5.0, above_weeks=8):
    """n주선 터치 매수: n주선이 13주 전보다 높고(상승 중) 직전 above_weeks주 연속 종가가 n주선 위였는데, 이번 주 저가가 n주선 +1% 안까지 내려옴
       → n주선 가격(시가가 더 낮으면 시가)에 장중 매수. 손절 = 매수가 -stop_pct%, 금요일 종가 손절 + 비상 -3%, 4단계까지 보유"""
    rows = []
    for t, f in frames.items():
        o, lo, c = f["open"].values, f["low"].values, f["close"].values
        ma = f["close"].rolling(n).mean().values
        ma30, stg, rs, dv = f["ma30"].values, f["stage"].values, f["rs"].values, f["dollar_vol"].values
        N = len(f)
        busy = -1
        for i in range(n + 13, N):
            if i <= busy or f.index[i] < start or math.isnan(ma[i]) or not (ma[i] > ma[i - 13]):
                continue
            if not all(c[i - 1 - k] > ma[i - 1 - k] for k in range(above_weeks)) or not (lo[i] <= ma[i] * 1.01):
                continue
            if c[i] < S.CFG["min_price"] or (dv[i] if not math.isnan(dv[i]) else 0) < S.CFG["min_dollar_vol"]:
                continue
            e = min(o[i], ma[i] * 1.01)
            s0 = e * (1 - stop_pct / 100)
            tr = _hold_from(f, i, e, s0, True, None, mode="close", emerg=3)
            ent, ex, e_, px, R, wk, why, _ = tr
            busy = f.index.get_loc(ex) if ex is not None else N
            rows.append(dict(ticker=t, sig_date=f.index[i], R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why,
                             sm=capmap.get(t) == "소형", st=stg[i], rs=rs[i], u30=c[i] < ma30[i] if not math.isnan(ma30[i]) else False,
                             entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0, mkt=f["mkt"].iloc[i] if "mkt" in f else np.nan))
    return pd.DataFrame(rows)


def reclaim_study(frames, start, capmap, maxk=8):
    """30주선 아래로 1~maxk주 마감했다가 다시 위로 올라선 주에 매수. 손절 = 이탈 기간 최저가 -1%, 금요일 종가 손절 + 비상 -3%, 4단계까지 보유.
       close = 회복한 주 금요일 종가 매수 / intra = 그 주 장중 30주선 돌파 때 매수(그 주 종가가 다시 30주선 아래여도 산 것으로 침)"""
    rows = []
    for t, f in frames.items():
        o, h, lo, c, ma = (f[k].values for k in ("open", "high", "low", "close", "ma30"))
        sl, rs, dv = f["slope"].values, f["rs"].values, f["dollar_vol"].values
        n = len(f)
        busy = {"close": -1, "intra": -1}
        for i in range(maxk + 2, n - 1):
            if f.index[i] < start or math.isnan(ma[i]) or not (c[i - 1] < ma[i - 1]):
                continue
            k = 0
            while k < maxk + 1 and c[i - 1 - k] < ma[i - 1 - k]:
                k += 1
            if k == 0 or k > maxk or math.isnan(ma[i - 1 - k]) or not (sl[i - 1 - k] > 0):   # 이탈 전에는 30주선 위 · 30주선 상승 중이던 종목만
                continue
            if c[i] < S.CFG["min_price"] or (dv[i] if not math.isnan(dv[i]) else 0) < S.CFG["min_dollar_vol"]:
                continue
            low_k = np.nanmin(lo[i - k:i + 1])
            for mode in ("close", "intra"):
                if i <= busy[mode]:
                    continue
                if mode == "close":
                    if not (c[i] > ma[i]):
                        continue
                    e, j0, part = c[i], i + 1, False
                else:
                    if not (h[i] > ma[i]):
                        continue
                    e, j0, part = max(o[i], ma[i]), i, True
                s0 = low_k * 0.99
                if e > 0 and s0 > e * (1 - BT["min_stop_pct"] / 100):
                    s0 = e * (1 - BT["min_stop_pct"] / 100)
                if not (e > s0 > 0) or (e - s0) / e * 100 > BT["max_stop_pct"] or j0 >= n:
                    continue
                tr = _hold_from(f, j0, e, s0, part, None, mode="close", emerg=3)
                ent, ex, e_, px, R, wk, why, _ = tr
                busy[mode] = f.index.get_loc(ex) if ex is not None else n
                rows.append(dict(ticker=t, mode=mode, sig_date=f.index[i], k=k, up=sl[i] > 0, rs=rs[i], sm=capmap.get(t) == "소형",
                                 R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why, stop_pct=(e - s0) / e * 100))
    return pd.DataFrame(rows)


_FR, _SECMAP, _GOLD = {}, {}, {}


def big_winner_study(allsig, at, capmap, buckets):
    """큰 수익(3R+, 5R+) 거래와 나머지 거래의 특징 비교 (신호 시점 값)"""
    d = allsig.copy()
    d["rs_"], d["ext_"], d["mkt_"], d["sec_"], d["vr_"] = at("rs"), at("ext"), at("mkt"), at("sec_stage"), at("vr")
    d["stop_pct"] = (d["entry"] - d["stop0"]) / d["entry"] * 100
    d["cap_"] = d["ticker"].map(capmap).fillna("기타")
    big, huge = d["R"] >= 3, d["R"] >= 5
    print(f"  [큰 수익] 전체 {len(d)}건 · 3R+ {big.sum()}건 ({big.mean() * 100:.1f}%) · 5R+ {huge.sum()}건 ({huge.mean() * 100:.1f}%) · "
          f"3R+ 평균 보유 {d.loc[big, 'weeks'].mean():.0f}주 · 평균 수익 {d.loc[big, 'ret'].mean():.0f}%")
    for nm, col in (("RS", "rs_"), ("30주선 이격 %", "ext_"), ("신호 주 거래량 배수", "vr_"), ("돌파 매수 주 거래량 배수", "evr"),
                    ("기저 길이(주)", "bl"), ("30주선 상승 주수", "upw"), ("30주선 52주 상승률 %", "rise"), ("52주 고점 대비 %", "dd"),
                    ("점수", "score"), ("52주 30주선 이탈 횟수", "x52"), ("손절폭 %", "stop_pct")):
        a_, b_ = d.loc[big, col].dropna(), d.loc[~big, col].dropna()
        if len(a_) and len(b_):
            print(f"  [큰 수익] {nm}: 3R+ 중앙값 {a_.median():.1f} · 나머지 {b_.median():.1f} · 5R+ {d.loc[huge, col].median():.1f}")
    def share(lab, m):
        m = m.fillna(False).astype(bool)
        st = stats_trades(d[m])
        buckets.append(("[큰 수익] " + lab, st))
        print(f"  [큰 수익] {lab}: {m.sum()}건 · 3R+ 비율 {big[m].mean() * 100:.1f}% · 5R+ {huge[m].mean() * 100:.1f}% · 평균 {f_(st.get('avgR'))}R")
    for cp in ("대형", "중형", "소형"):
        share(f"{cp}주", d["cap_"] == cp)
    share("시장 2단계일 때", d["mkt_"] == 2); share("시장 2단계 아닐 때", d["mkt_"] != 2)
    share("업종 2단계일 때", d["sec_"] == 2); share("업종 2단계 아닐 때", d["sec_"] != 2)
    share("돌파 신호", d["signal"] == "돌파"); share("풀백 신호", d["signal"] == "풀백")
    share("1→2단계 돌파", d["kind"] == "B12"); share("2단계 중간 돌파", d["kind"] == "B2")
    share("RS 10 이상", d["rs_"] >= 10); share("RS 0~10", (d["rs_"] >= 0) & (d["rs_"] < 10)); share("RS 0 미만", d["rs_"] < 0)
    share("손절폭 5% 이하", d["stop_pct"] <= 5); share("손절폭 5~10%", (d["stop_pct"] > 5) & (d["stop_pct"] <= 10)); share("손절폭 10% 초과", d["stop_pct"] > 10)
    share("대·중형 · 기저 26주+ · 돌파 거래량 2배+ · RS 0+",
          (d["cap_"] != "소형") & (d["bl"] >= 26) & (d["evr"] >= 2) & (d["rs_"] >= 0) & d["kind"].isin(["B12", "B2"]))
    share("대·중형 · 시장·업종 모두 2단계 · RS 0+", (d["cap_"] != "소형") & (d["mkt_"] == 2) & (d["sec_"] == 2) & (d["rs_"] >= 0))
    # 차트 패턴 (신호 시점)
    if "hhhl" in next(iter(_FR.values())):
        d["hhhl_"], d["lh_"], d["dbl_"], d["tpl_"], d["tl_"] = at("hhhl"), at("lh"), at("dbl13"), at("tpl13"), at("tl13")
        share("고점·저점 모두 높아지는 중 (HH·HL)", d["hhhl_"] == 1); share("고점이 낮아지는 중 (LH)", d["lh_"] == 1)
        share("최근 13주 안 이중 바닥 돌파", d["dbl_"] == 1); share("최근 13주 안 삼중 바닥 돌파", d["tpl_"] == 1)
        share("최근 13주 안 하락 추세선 돌파", d["tl_"] == 1)
        share("패턴 없음 (위 넷 모두 아님)", (d["hhhl_"] != 1) & (d["dbl_"] != 1) & (d["tpl_"] != 1) & (d["tl_"] != 1))
    # 오를 때 거래량 많고 내릴 때 적은 종목 (최근 10주 상승주 거래량 합 ÷ 하락주 거래량 합)
    d["updn_"] = at("updn")
    a_, b_ = d.loc[big, "updn_"].dropna(), d.loc[~big, "updn_"].dropna()
    if len(a_):
        print(f"  [큰 수익] 상승/하락 거래량 비율(10주): 3R+ 중앙값 {a_.median():.2f} · 나머지 {b_.median():.2f}")
    for lab, lo, hi in (("0.9 미만 (내릴 때 거래량 더 많음)", 0, 0.9), ("0.9~1.1", 0.9, 1.1), ("1.1~1.5", 1.1, 1.5), ("1.5~2", 1.5, 2), ("2 이상 (오를 때 거래량 2배+)", 2, 99)):
        share(f"상승/하락 거래량 비율 {lab}", (d["updn_"] >= lo) & (d["updn_"] < hi))
    share("상승/하락 거래량 1.5+ · 대·중형 · RS 0+", (d["updn_"] >= 1.5) & (d["cap_"] != "소형") & (d["rs_"] >= 0))
    # 시장이 약할 때(2단계 아님) 나온 신호: 방어 업종·저베타 vs 그 외
    d["beta_"] = at("beta") if "beta" in next(iter(_FR.values())) else np.nan
    sec = d["ticker"].map(_SECMAP).fillna("")
    gold = d["ticker"].map(_GOLD).fillna(False).astype(bool)
    dfn = sec.isin(["Utilities", "Consumer Staples", "Health Care"]) | gold
    weak = d["mkt_"] != 2
    share("시장 약할 때 · 방어 업종(유틸·필수소비재·헬스케어·금광)", weak & dfn)
    share("시장 약할 때 · 그 외 업종", weak & ~dfn)
    share("시장 약할 때 · 베타 0.8 미만", weak & (d["beta_"] < 0.8))
    share("시장 약할 때 · 베타 0.8~1.3", weak & (d["beta_"] >= 0.8) & (d["beta_"] < 1.3))
    share("시장 약할 때 · 베타 1.3 이상", weak & (d["beta_"] >= 1.3))
    share("시장 약할 때 · 그 외 업종 · 대·중형 · RS 0+", weak & ~dfn & (d["cap_"] != "소형") & (d["rs_"] >= 0))
    share("시장 2단계 · 방어 업종", ~weak & dfn); share("시장 2단계 · 그 외 업종", ~weak & ~dfn)


def supply_study(frames, cal, base_run, sig_s, sig_s0, ms0, mp, fill, msmall, capmap, allsig, at, buckets):
    """위쪽 전고점 매물: 신호별 성과 + 감점 넣고/빼고 포트폴리오 비교. 반환: 곡선 표 행"""
    d = allsig
    d["room_"], d["supn_"], d["deep_"] = at("room"), at("sup_n"), at("deep")
    lg = d["ticker"].map(capmap) != "소형"
    near = (d["room_"] > 0) & (d["room_"] <= S.CFG["supply_room"])
    dense = d["supn_"] >= S.CFG["supply_weeks"]
    for nm, sel in (("돌파", d["kind"].isin(["B12", "B2"])), ("풀백", d["signal"] == "풀백"), ("전체", d["signal"] != "")):
        sel = sel & lg
        for lab, m in (("신고가권 (2년 고점 위)", d["room_"] <= 0), ("위 0~5%에 전고점", (d["room_"] > 0) & (d["room_"] <= 5)),
                       ("위 5~10%", (d["room_"] > 5) & (d["room_"] <= 10)), ("위 10~20%", (d["room_"] > 10) & (d["room_"] <= 20)),
                       ("위 20%+", d["room_"] > 20),
                       (f"위 10% 안 매물 {S.CFG['supply_weeks']}주+ (감점 대상)", near & dense & (d["deep_"] != 1)),
                       ("위 10% 안 매물 · 큰 하락 뒤 긴 기저 (감점 제외)", near & dense & (d["deep_"] == 1)),
                       ("위 10% 안 매물 1~2주", near & ~dense)):
            st = stats_trades(d[sel & m])
            buckets.append((f"[전고점 매물] {nm} · {lab} (대·중형)", st))
            print(f"  [전고점 매물] {nm} · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    rows = []
    for nm, sg in (("감점 없음", sig_s0), (f"감점 -{S.CFG['supply_pts']}", sig_s)):
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[전고점 매물] {nm}", f"위 {S.CFG['supply_room']:.0f}% 안 2년 내 전고점 {S.CFG['supply_weeks']}주+ · 큰 하락 뒤 긴 기저 제외 · 거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


INS_URL = "https://www.sec.gov/files/structureddata/data/form-345-data-sets/{y}q{q}_form345.zip"
INS_PAGES = ("https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets", "https://www.sec.gov/dera/data/form-345")
INS_URLS = (INS_URL, "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{y}q{q}_form345.zip",
            "https://www.sec.gov/files/dera/data/form-345/{y}q{q}_form345.zip")


def _ins_links():
    """SEC 안내 페이지에서 분기 zip 링크를 직접 읽음 (주소 형식이 바뀌어도 맞게)"""
    import re, requests
    links = {}
    for pg in INS_PAGES:
        try:
            r = requests.get(pg, headers={"User-Agent": S.SEC_UA}, timeout=60)
            for u in re.findall(r'href="([^"]*?(\d{4}q\d)_form345\.zip)"', r.text):
                links[u[1]] = u[0] if u[0].startswith("http") else "https://www.sec.gov" + u[0]
            print(f"  [내부자] 안내 페이지 {pg}: {r.status_code} · zip 링크 {len(links)}개" + (f" (예: {next(iter(links.values()))})" if links else ""))
        except Exception as ex:
            print("  [내부자] 안내 페이지 읽기 실패:", pg, ex)
        if links:
            break
    return links


def _ins_read(z, name, cols):
    fn = next((n for n in z.namelist() if n.upper().endswith(name)), None)
    if fn is None:
        return None
    with z.open(fn) as fh:
        d = pd.read_csv(fh, sep="\t", dtype=str, usecols=lambda c: c.upper() in cols, quoting=3, on_bad_lines="skip", encoding_errors="replace")
    d.columns = [c.upper() for c in d.columns]
    return d


def load_insider(start_year=2006):
    """SEC 내부자 거래 데이터 세트(Form 3·4·5, 분기별 zip, 2006년~)에서 장내 매수(P)·매도(S)만.
       결과: 공시 1건당 [ticker, fdate(공시일 = 시장이 아는 날), owner, officer(임원 여부), buy($), sell($)]"""
    import io, zipfile, requests
    out, bad = [], []
    links, good = _ins_links(), None
    today = pd.Timestamp.today()
    for y in range(start_year, today.year + 1):
        for q in range(1, 5):
            if pd.Timestamp(y, 3 * q, 1) > today:
                break
            try:
                cands = ([links[f"{y}q{q}"]] if f"{y}q{q}" in links else []) + ([good] if good else list(INS_URLS))
                for u in cands:
                    r = requests.get(u.format(y=y, q=q), headers={"User-Agent": S.SEC_UA}, timeout=120)
                    time.sleep(0.3)
                    if r.ok:
                        if "{y}" in u and good is None:
                            good = u
                            print("  [내부자] 찾은 주소 형식:", u)
                        break
                if not r.ok:
                    bad.append(f"{y}q{q}:{r.status_code}"); continue
                z = zipfile.ZipFile(io.BytesIO(r.content))
                sub = _ins_read(z, "SUBMISSION.TSV", {"ACCESSION_NUMBER", "FILING_DATE", "ISSUERTRADINGSYMBOL", "DOCUMENT_TYPE"})
                tr = _ins_read(z, "NONDERIV_TRANS.TSV", {"ACCESSION_NUMBER", "TRANS_CODE", "TRANS_SHARES", "TRANS_PRICEPERSHARE"})
                ow = _ins_read(z, "REPORTINGOWNER.TSV", {"ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNER_RELATIONSHIP"})
                if sub is None or tr is None:
                    bad.append(f"{y}q{q}:파일 없음"); continue
                tr = tr[tr["TRANS_CODE"].isin(["P", "S"])].copy()
                tr["v"] = pd.to_numeric(tr["TRANS_SHARES"], errors="coerce") * pd.to_numeric(tr["TRANS_PRICEPERSHARE"], errors="coerce")
                tr = tr[tr["v"] > 0]
                g = tr.pivot_table(index="ACCESSION_NUMBER", columns="TRANS_CODE", values="v", aggfunc="sum").fillna(0)
                g = g.reindex(columns=["P", "S"], fill_value=0).reset_index()
                m = g.merge(sub, on="ACCESSION_NUMBER")
                if ow is not None:
                    ow = ow.drop_duplicates("ACCESSION_NUMBER")
                    m = m.merge(ow, on="ACCESSION_NUMBER", how="left")
                else:
                    m["RPTOWNERCIK"], m["RPTOWNER_RELATIONSHIP"] = m["ACCESSION_NUMBER"], ""
                m = m[m.get("DOCUMENT_TYPE", pd.Series("4", index=m.index)).astype(str).str.startswith("4")]
                fd = pd.to_datetime(m["FILING_DATE"], format="%d-%b-%Y", errors="coerce")
                fd = fd.fillna(pd.to_datetime(m["FILING_DATE"], errors="coerce"))
                out.append(pd.DataFrame({"ticker": m["ISSUERTRADINGSYMBOL"].astype(str).str.upper().str.strip().str.replace(".", "-", regex=False),
                                         "fdate": fd, "owner": m["RPTOWNERCIK"].astype(str),
                                         "officer": m["RPTOWNER_RELATIONSHIP"].astype(str).str.contains("Officer|Director", case=False, na=False),
                                         "buy": m["P"].values, "sell": m["S"].values}).dropna(subset=["fdate"]))
            except Exception as ex:
                bad.append(f"{y}q{q}:{str(ex)[:60]}")
    d = pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["ticker", "fdate", "owner", "officer", "buy", "sell"])
    print(f"  [내부자] SEC 데이터 {len(out)}분기 · 장내 매수 {int((d['buy'] > 0).sum())}건 · 매도 {int((d['sell'] > 0).sum())}건"
          + (f" · 실패 {len(bad)}분기 (예: {bad[:3]})" if bad else ""))
    return d


def insider_weekly(ins, cal_by_t):
    """종목별·주별: 최근 13주(≈90일) 동안 매수한 임원 수·매수액, 매도액 (공시일 기준 → 그 주 금요일에 알 수 있음)"""
    out = {}
    for t, g in ins.groupby("ticker"):
        idx = cal_by_t.get(t)
        if idx is None:
            continue
        wk = idx[np.clip(idx.searchsorted(g["fdate"].values, side="left"), 0, len(idx) - 1)]    # 공시일이 속한 주(주봉 날짜 = 그 주 월요일 이후 첫 봉)
        g = g.assign(wk=wk)
        b = g[(g["buy"] > 0) & g["officer"]]
        bv = b.groupby("wk")["buy"].sum().reindex(idx, fill_value=0)
        sv = g[g["sell"] > 0].groupby("wk")["sell"].sum().reindex(idx, fill_value=0)
        # 13주 창 안의 서로 다른 매수 임원 수
        bw = b[["wk", "owner"]].drop_duplicates()
        cnt = np.zeros(len(idx))
        pos = {d: i for i, d in enumerate(idx)}
        own_hits = {}
        for w_, o in zip(bw["wk"], bw["owner"]):
            own_hits.setdefault(o, []).append(pos[w_])
        for o, ps in own_hits.items():
            mark = np.zeros(len(idx))
            for p_ in ps:
                mark[p_:min(len(idx), p_ + 13)] = 1
            cnt += mark
        out[t] = pd.DataFrame({"nbuy13": cnt, "buy13": bv.rolling(13, min_periods=1).sum().values,
                               "sell13": sv.rolling(13, min_periods=1).sum().values, "buy_wk": bv.values}, index=idx)
    return out


def insider_study(frames, start, capmap, iw):
    """내부자 신호 뒤 4·13·26·52주 수익률 (SPY 대비): 클러스터 매수(13주 안 임원 2명+ 장내 매수, 처음 생긴 주),
       큰 매도(13주 매도 합계 $2천만+ · 매수 없음), 단계별(1단계 바닥 + 내부자 매수가 사용자 아이디어). 생존 편향 있음(지금 지수 종목)"""
    hz = (4, 13, 26, 52)
    ev = []
    for t, f in frames.items():
        w = iw.get(t)
        if w is None:
            continue
        w = w.reindex(f.index).fillna(0)
        c, st, idx, nb, b13, s13 = f["close"].values, f["stage"].values, f.index, w["nbuy13"].values, w["buy13"].values, w["sell13"].values
        n = len(f)
        lastc = lastb = lasts = -99
        for i in range(1, n):
            if idx[i] < start:
                continue
            kind = None
            if nb[i] >= 2 and nb[i - 1] < 2 and i - lastc >= 13:            # 1명 매수 뒤 2명째가 생긴 주도 클러스터로
                kind, lastc = "클러스터 매수", i
            elif nb[i] >= 1 and nb[i - 1] < 1 and i - lastb >= 13:
                kind, lastb = "임원 1명 매수", i
            elif s13[i] >= 2e7 and s13[i - 1] < 2e7 and b13[i] == 0 and i - lasts >= 13:
                kind, lasts = "큰 매도 ($2천만+/13주, 매수 없음)", i
            if not kind:
                continue
            fwd = [(c[i + h] / c[i] - 1) * 100 if i + h < n else np.nan for h in hz]
            ev.append(dict(kind=kind, stage=st[i], cap=capmap.get(t), year=idx[i].year, **{f"r{h}": v for h, v in zip(hz, fwd)}))
    # 기준: 아무 주 (같은 종목들, 4주마다)
    base = []
    for t, f in frames.items():
        c, idx = f["close"].values, f.index
        for i in range(0, len(f) - 1, 4):
            if idx[i] >= start:
                base.append(dict(stage=f["stage"].values[i], cap=capmap.get(t), **{f"r{h}": (c[i + h] / c[i] - 1) * 100 if i + h < len(f) else np.nan for h in hz}))
    ev, base = pd.DataFrame(ev), pd.DataFrame(base)
    def line(lab, d, b=None):
        if not len(d):
            print(f"  [내부자] {lab}: 0건"); return
        med = " · ".join(f"{h}주 {d[f'r{h}'].median():+.1f}%" for h in hz)
        extra = ""
        if b is not None and len(b):
            extra = " (기준 대비 26주 " + f"{d['r26'].median() - b['r26'].median():+.1f}%p" + ", 52주 " + f"{d['r52'].median() - b['r52'].median():+.1f}%p)"
        print(f"  [내부자] {lab}: {len(d)}건 · 중앙값 {med} · 26주 뒤 오른 비율 {(d['r26'] > 0).mean() * 100:.0f}%{extra}")
    line("기준: 아무 주 (전체)", base)
    if not len(ev):
        return
    for k in ("클러스터 매수", "임원 1명 매수", "큰 매도 ($2천만+/13주, 매수 없음)"):
        e = ev[ev["kind"] == k]
        line(k, e, base)
        line(f"{k} · 대·중형", e[e["cap"] != "소형"], base[base["cap"] != "소형"])
        for s_ in (1, 2, 3, 4):
            line(f"{k} · {s_}단계일 때", e[e["stage"] == s_], base[base["stage"] == s_])
    cb = ev[ev["kind"] == "클러스터 매수"]
    for a, b in ((2006, 2010), (2011, 2016), (2017, 2021), (2022, 2030)):
        line(f"클러스터 매수 {a}~{min(b, 2026)}", cb[(cb["year"] >= a) & (cb["year"] <= b)])


def insider_signal_study(allsig, capmap, buckets, iw):
    """앱 매수 신호(대·중형) 중 직전 13주 안 임원 장내 매수가 있던 것 vs 없던 것 / 큰 매도가 있던 것 → 승률·평균 R"""
    d = allsig[allsig["ticker"].map(capmap) != "소형"].copy()
    def get(t, dd, col):
        w = iw.get(t)
        if w is None:
            return np.nan
        k = w.index.searchsorted(dd, side="right") - 1
        return w[col].values[k] if k >= 0 else np.nan
    d["nb"] = [get(t, x, "nbuy13") for t, x in zip(d["ticker"], d["sig_date"])]
    d["s13"] = [get(t, x, "sell13") for t, x in zip(d["ticker"], d["sig_date"])]
    have = d["nb"].notna()
    for lab, m in (("임원 2명+ 매수 (클러스터)", have & (d["nb"] >= 2)), ("임원 1명 매수", have & (d["nb"] == 1)), ("매수 없음", have & (d["nb"] == 0)),
                   ("큰 매도 $2천만+ (매수 없음)", have & (d["nb"] == 0) & (d["s13"] >= 2e7)), ("매도 적음 (<$2백만)", have & (d["s13"] < 2e6)),
                   ("1단계→2단계 돌파 · 임원 매수 있음", have & (d["nb"] >= 1) & (d["kind"] == "B12")), ("1단계→2단계 돌파 · 임원 매수 없음", have & (d["nb"] == 0) & (d["kind"] == "B12"))):
        st = stats_trades(d[m])
        buckets.append((f"[내부자] 매수 신호 직전 13주 {lab} (대·중형)", st))
        print(f"  [내부자] 신호 · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")


def event_study(allsig, capmap, buckets, days=90):
    """돌파 매수 주 거래량이 큰(2배+) 대·중형 돌파 중, 직전 90일 안에 인수합병·주식교환·공개매수 공시가 있던 것 vs 없던 것"""
    d = allsig[allsig["kind"].isin(["B12", "B2"]) & (allsig["ticker"].map(capmap) != "소형") & (allsig["evr"] >= 2)].copy()
    tks = sorted(set(d["ticker"]))
    print(f"  [이벤트 거래량] SEC 공시 확인 {len(tks)}종목...")
    evs = {}
    for i, t in enumerate(tks):
        e = S.sec_events(t, full=True)
        if e is None and not S._SEC["ok"]:
            print("  [이벤트 거래량] SEC 접속 실패 → 건너뜀")
            return
        evs[t] = [pd.Timestamp(x[0]) for x in (e or [])]
        if (i + 1) % 200 == 0:
            print(f"    {i + 1}/{len(tks)}")
    def hit(t, dd):
        return any(0 <= (dd - x).days <= days for x in evs.get(t, []))
    d["ev"] = [hit(t, dd) for t, dd in zip(d["ticker"], d["entry_date"])]
    for lab, m in (("공시 있음 (이벤트 거래량 의심)", d["ev"]), ("공시 없음", ~d["ev"])):
        st = stats_trades(d[m])
        buckets.append((f"[이벤트 거래량] 거래량 2배+ 돌파 · 직전 {days}일 {lab} (대·중형)", st))
        print(f"  [이벤트 거래량] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")


def breadth_study(frames, cal, dfs, market, base_run, ms0, mp, fill, msmall, capmap):
    """와인스타인식 시장 폭: 30주선 위 종목 비율, 52주 신고가-신저가. 지수 4단계 전에 미리 팔기 / 4단계 중에 미리 다시 사기"""
    C = pd.concat({t: f["close"] for t, f in frames.items()}, axis=1).reindex(cal)
    M = pd.concat({t: f["ma30"] for t, f in frames.items()}, axis=1).reindex(cal)
    H = pd.concat({t: f["high"].rolling(52, min_periods=40).max() for t, f in frames.items()}, axis=1).reindex(cal)
    L = pd.concat({t: f["low"].rolling(52, min_periods=40).min() for t, f in frames.items()}, axis=1).reindex(cal)
    Hi = pd.concat({t: f["high"] for t, f in frames.items()}, axis=1).reindex(cal)
    Lo = pd.concat({t: f["low"] for t, f in frames.items()}, axis=1).reindex(cal)
    ok = C.notna() & M.notna()
    n = ok.sum(axis=1).replace(0, np.nan)
    pa = ((C > M) & ok).sum(axis=1) / n * 100                         # 30주선 위 종목 비율 %
    nhnl = (((Hi >= H) & ok).sum(axis=1) - ((Lo <= L) & ok).sum(axis=1)) / n * 100
    nh4 = nhnl.rolling(4, min_periods=1).mean()
    pa10 = pa.rolling(10, min_periods=4).mean()
    fall, rise = pa < pa10, pa > pa10
    mk = market.reindex(cal, method="ffill")
    m4 = mk == 4
    print(f"  [시장 폭] 30주선 위 종목 비율 평균 {pa.mean():.0f}% · 최저 {pa.min():.0f}% ({pa.idxmin().date()}) · 지수 4단계 기간 {m4.mean() * 100:.0f}%")
    rules = [("지수 4단계면 매도 (지금)", m4),
             ("+ 30주선 위 비율 40% 미만·하락 중이면 미리 매도", m4 | ((pa < 40) & fall)),
             ("+ 30주선 위 비율 35% 미만·하락 중이면 미리 매도", m4 | ((pa < 35) & fall)),
             ("+ 신고가-신저가(4주 평균) -3% 미만이면 미리 매도", m4 | (nh4 < -3)),
             ("4단계라도 30주선 위 비율 50% 넘고 상승 중이면 다시 매수", m4 & ~((pa > 50) & rise)),
             ("4단계라도 30주선 위 비율 60% 넘으면 다시 매수", m4 & ~(pa > 60)),
             ("미리 매도(40%·하락) + 미리 매수(50%·상승)", (m4 & ~((pa > 50) & rise)) | (~m4 & (pa < 40) & fall)),
             ("미리 매도(신고가-신저가) + 미리 매수(50%·상승)", (m4 & ~((pa > 50) & rise)) | (~m4 & (nh4 < -3)))]
    rows = []
    qw = dfs["QQQ"]["Close"].reindex(cal, method="ffill") if "QQQ" in dfs else None
    for nm, out in rules:
        out = out.fillna(False).astype(bool)
        st = pd.Series(np.where(out, 4, 2), index=cal)
        sw = int((out != out.shift(1)).sum())
        if qw is not None:
            q = timed(qw / qw.iloc[0] * 100, st)
            rows.append(curve_row(f"[시장 폭] QQQ만 · {nm}", f"현금 기간 {out.mean() * 100:.0f}% · 바꾼 횟수 {sw}번", q))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
        if fill:
            e_, t_ = run_portfolio(base_run[0], frames, cal, ms0, max_pos=mp, fill=dict(fill, mkt=st), max_small=msmall, caps=capmap)
            rows.append(curve_row(f"[시장 폭] 전략(남는 돈 QQQ) · {nm}", f"QQQ 현금 기간 {out.mean() * 100:.0f}% · 거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


def add_rows(frames, sig, line_n=10, strong=True):
    """보유 중 +5% 수익인 종목이 n주선(강한 종목: RS>0·n주선 상승 중)에 닿으면 추매. 손절 = 그 선 -5%. 원래 포지션과 함께 정리"""
    out = []
    for _, r in sig.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j0 = f.index.get_loc(r["entry_date"])
        has_ex = pd.notna(r["exit_date"])
        ex = f.index.get_loc(r["exit_date"]) if has_ex and r["exit_date"] in f.index else len(f) - 1
        o, lo, c = f["open"].values, f["low"].values, f["close"].values
        line = f["close"].rolling(line_n).mean().values if line_n != 30 else f["ma30"].values
        rs = f["rs"].values
        for k in range(j0 + 2, ex):
            ln = line[k - 1]
            if math.isnan(ln) or c[k - 1] <= r["entry"] * 1.05 or c[k - 1] <= ln * 1.01:
                continue
            if strong and not (rs[k - 1] > 0 and line[k - 1] > line[k - 2]):
                continue
            if lo[k] <= ln * 1.01:
                px = min(o[k], ln * 1.01); st = ln * 0.95
                tr = _hold_from(f, k, px, st, True, None)
                xd, xp = tr[1], tr[3]
                if has_ex and (xd is None or xd > r["exit_date"]):
                    xd, xp = r["exit_date"], r["exit"]
                out.append(dict(ticker=r["ticker"], sig_date=f.index[k], entry_date=f.index[k], exit_date=xd, entry=px, exit=xp, stop0=st,
                                R=(xp - px) / (px - st), ret=(xp / px - 1) * 100 - 2 * BT["cost_pct"], weeks=0, why="추매",
                                score=r["score"], signal="추매", stage_label=r.get("stage_label"), dup=False, kind="ADD", add=True))
                break
    return pd.DataFrame(out)


def take_profit(frames, sig, pct):
    """수익이 pct% 나면 그 가격에 팔기 (원래 청산보다 먼저 닿으면)"""
    s2 = sig.copy()
    for i, r in s2.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j0 = f.index.get_loc(r["entry_date"])
        ex = f.index.get_loc(r["exit_date"]) if pd.notna(r["exit_date"]) and r["exit_date"] in f.index else len(f) - 1
        tgt = r["entry"] * (1 + pct / 100)
        hi = f["high"].values
        for k in range(j0 + 1, ex + 1):
            if hi[k] >= tgt:
                px = max(tgt, f["open"].values[k])
                s2.at[i, "exit_date"], s2.at[i, "exit"] = f.index[k], px
                s2.at[i, "R"] = (px - r["entry"]) / (r["entry"] - r["stop0"]) if r["entry"] > r["stop0"] else 0
                s2.at[i, "ret"] = (px / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
                break
    return s2


def add_setup_cols(frames):
    """pb_n = 2단계(30주선 상승) 구간 안에서 이번 터치 전까지 30주선(+3%) 터치 횟수, recov = 2년 안 -40%+ 하락 뒤 30주선 상승 52주 이내"""
    for t, f in frames.items():
        if "recov" in f:
            continue
        up = f["ma_up_weeks"].fillna(0) > 0
        touch = (f["low"] <= f["ma30"] * 1.03) & up
        start = touch & ~touch.shift(1, fill_value=False)
        f["pb_n"] = start.astype(int).groupby((~up).cumsum()).cumsum() - touch.astype(int)   # screener와 같은 정의
        lo104 = f["low"].rolling(104, min_periods=52).min()
        hi156 = f["high"].rolling(156, min_periods=52).max()
        f["recov"] = ((lo104 <= hi156 * 0.6) & (f["ma_up_weeks"] <= 52) & up).astype(float)


def pullback_depth_study(frames, base_run, capmap, buckets):
    """돌파 뒤 되돌림은 어디까지 오나: 대·중형 돌파 신호(1→2·2단계 중간)의 매수 후 13주·26주 안에서 가장 깊이 내려간 곳으로 나눔
       (서로 겹치지 않게 깊은 쪽부터): 30주선 아래 종가 / 30주선 터치(+2% 안, 종가는 지킴) / 돌파선 -3% 아래(30주선 위) / 돌파선 ±3% 되돌림 / 되돌림 없음(돌파선 +3% 위)"""
    sig0 = base_run[0]
    d = sig0[sig0["kind"].isin(["B12", "B2"]) & (sig0["ticker"].map(capmap) != "소형")]
    d = d[~d["dup"]] if "dup" in d else d
    for win in (13, 26):
        lab_of = []
        for r in d.itertuples():
            f = frames.get(r.ticker)
            if f is None or r.entry_date not in f.index:
                lab_of.append(None); continue
            j0 = f.index.get_loc(r.entry_date)
            bl = f["brk_level"].asof(r.sig_date)
            if not bl or pd.isna(bl):
                lab_of.append(None); continue
            w = f.iloc[j0:j0 + win]
            lo, cl, ma = w["low"].values, w["close"].values, w["ma30"].values
            if (cl < ma).any():
                lab = "30주선 아래로 깨짐"
            elif (lo <= ma * 1.02).any():
                lab = "30주선 터치 (지킴)"
            elif lo.min() < bl * 0.97:
                lab = "돌파선 아래 (30주선 위)"
            elif lo.min() <= bl * 1.03:
                lab = "돌파선 되돌림 (±3%)"
            else:
                lab = "되돌림 없음 (돌파선 +3% 위)"
            lab_of.append(lab)
        lab_s = pd.Series(lab_of, index=d.index)
        n_all = lab_s.notna().sum()
        for lab in ("되돌림 없음 (돌파선 +3% 위)", "돌파선 되돌림 (±3%)", "돌파선 아래 (30주선 위)", "30주선 터치 (지킴)", "30주선 아래로 깨짐"):
            m = lab_s == lab
            st = stats_trades(d[m])
            buckets.append((f"[되돌림 깊이 {win}주] {lab}", st))
            print(f"  [되돌림 깊이 {win}주] {lab}: {m.sum()}건 ({m.sum() / max(n_all, 1) * 100:.0f}%) · 그 거래의 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    return []


def ride_study(frames, cal, start, base_run, ms0, mp, fill, msmall, capmap, buckets, n=8):
    """'30주선 타고 오르기': 30주선 상승 30주 이내(2단계 초기) · 최근 13주 안 저가가 30주선 +3% 안까지 온 주 3번+ ·
       그동안 주봉 종가는 30주선 아래로 안 감 · RS 0+ 이고 4주 전보다 높음. 이 패턴의 성과를 다른 신호와 비교하고 점수 가점·추가 매수 시안을 흔들기로 비교"""
    for t, f in frames.items():
        if "ride" in f:
            continue
        upw, lo, c, ma = f["ma_up_weeks"].fillna(0), f["low"], f["close"], f["ma30"]
        near = ((lo <= ma * 1.03) & (c >= ma)).astype(int).rolling(13, min_periods=13).sum()
        below = (c < ma).astype(int).rolling(13, min_periods=13).sum()
        rs, rs4 = f["rs"], f["rs"].shift(4)
        f["ride"] = ((upw >= 1) & (upw <= 30) & (near >= 3) & (below == 0) & (rs >= 0) & (rs > rs4)).astype(float)
    sig0 = base_run[0]
    rd = np.array([frames[t]["ride"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float) == 1
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    def line(lab, d):
        st = stats_trades(d)
        buckets.append((f"[30주선 타기] {lab}", st))
        print(f"  [30주선 타기] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    line("신호 · 30주선 타고 오르는 중", sig0[rd & nd]); line("신호 · 그 외", sig0[~rd & nd])
    line(f"신호 · 30주선 타기 · {ms0}점+", sig0[rd & nd & (sig0['score'].values >= ms0)])
    rows_ = []                                       # 패턴이 처음 나온 주(8주에 한 번) → 다음 주 시가 매수 (풀백식 손절)
    for t, f in frames.items():
        if capmap.get(t) not in ("대형", "중형"):
            continue
        idx = np.where((f["ride"].values == 1) & (f.index >= start))[0]
        last = -99
        for i in idx:
            if i - last < 8:
                continue
            tr = simulate_trade(f, i, "풀백")
            if tr is None:
                continue
            last = i
            ent, ex, e, px, R, wk, why, s0 = tr
            rows_.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0, R=R,
                              ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why, score=85.0, signal="풀백",
                              stage_label="2단계", dup=False, kind="RIDE"))
    ev = pd.DataFrame(rows_)
    line("패턴 첫 주 매수 (대·중형)", ev)
    for tk in ("MRNA", "ILMN", "ACHC", "EHC", "BTSG"):
        if tk in frames:
            f = frames[tk]; ds = f.index[(f["ride"] == 1) & (f.index >= "2025-01-01")]
            print(f"  [30주선 타기] {tk} 패턴 나온 주: " + (", ".join(str(d.date()) for d in ds[:12]) or "없음"))
    variants = [("지금", sig0), ("30주선 타기 신호 +10점", sig0.assign(score=np.clip(sig0["score"].values + np.where(rd, 10, 0), 0, 100))),
                ("30주선 타기 패턴도 매수 (85점으로)", pd.concat([sig0, ev], ignore_index=True) if len(ev) else sig0)]
    rng = np.random.default_rng(29)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[30주선 타기] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [30주선 타기] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def capitulation_study(frames, dfs, start, capmap):
    """'공포 속 매수' 확인: ① 개별주가 30주선보다 크게 아래일 때 ② 바닥권 대량 거래 하락(투매 클라이맥스) ③ QQQ가 30주선보다 크게 아래일 때.
       신호 주 다음 주 시가에 사서 4·13·26주 뒤 종가 수익률·승률과 13주 안 최대 추가 하락을 '아무 주에나 산 경우'와 비교. 같은 종목은 13주에 한 번만"""
    H = (4, 13, 26)
    ev = {}
    def add(key, f, idx):
        o, c, lo = f["open"].values, f["close"].values, f["low"].values
        last = -99
        for i in idx:
            if i - last < 13 or i + 1 + max(H) >= len(f):
                continue
            last = i
            e = o[i + 1]
            if not e > 0:
                continue
            row = {h: c[i + h] / e - 1 for h in H}
            row["dd"] = lo[i + 1:i + 14].min() / e - 1
            ev.setdefault(key, []).append(row)
    for t, f in frames.items():
        cp = capmap.get(t) if capmap.get(t) in ("대형", "중형", "소형") else "소형"
        if len(f) < 60:
            continue
        ok = (f.index >= start)
        ext = (f["close"] / f["ma30"] - 1).values * 100
        vr = (f["vol"] / f["vol"].rolling(10).mean().shift(1)).values
        down = (f["close"] < f["close"].shift(1)).values
        mk = f["mkt"].values
        base = np.where(ok & ~np.isnan(ext))[0][::13]
        add(f"아무 주에나 삼 ({cp})", f, base)
        for th in (25, 35):
            add(f"30주선 -{th}% 아래 ({cp})", f, np.where(ok & (ext <= -th))[0])
        cm = np.where(ok & (vr >= 2) & down & (ext <= -20))[0]          # 투매 뒤 매도 방식 비교 (손절: 투매 주 저가 -1%)
        hi_, lo_, o_, c_, ma_ = f["high"].values, f["low"].values, f["open"].values, f["close"].values, f["ma30"].values
        last = -99
        for i in cm:
            if i - last < 13 or i + 27 >= len(f) or i < 1:
                continue
            last = i
            e, stp = o_[i + 1], lo_[i] * 0.99
            if not (e > stp > 0):
                continue
            for tname, tgt in (("투매 전 주 종가", c_[i - 1]), ("30주선", ma_[i])):
                for mode in ("half", "all"):
                    left, got, done = 1.0, 0.0, False
                    for j in range(i + 1, i + 27):
                        if lo_[j] <= stp:
                            got += left * min(stp, o_[j]); left = 0; break
                        if not done and tgt > e and hi_[j] >= tgt:
                            q = 0.5 if mode == "half" else 1.0
                            got += q * max(tgt, o_[j]); left -= q; done = True
                            if left <= 0:
                                break
                    got += left * c_[i + 26]
                    ev.setdefault(f"투매 뒤 · {tname}에서 {'절반' if mode == 'half' else '전부'} 매도 ({cp})", []).append(
                        {4: np.nan, 13: np.nan, 26: got / e - 1, "dd": lo_[i + 1:i + 14].min() / e - 1})
            got = c_[i + 26]
            k_ = next((j for j in range(i + 1, i + 27) if lo_[j] <= stp), None)
            if k_ is not None:
                got = min(stp, o_[k_])
            ev.setdefault(f"투매 뒤 · 매도 없이 26주 보유 · 손절만 ({cp})", []).append({4: np.nan, 13: np.nan, 26: got / e - 1, "dd": lo_[i + 1:i + 14].min() / e - 1})
        upc = (f["close"] > f["close"].shift(1)).values
        for vm in (2, 3):                                                # 큰 하락 뒤 대량 거래 양봉 (반전 신호)
            add(f"반전: 거래량 {vm}배+ 상승 마감 · 30주선 -20% 아래 ({cp})", f, np.where(ok & (vr >= vm) & upc & (ext <= -20))[0])
        add(f"반전 2배+ 상승 · 시장 3·4단계 ({cp})", f, np.where(ok & (vr >= 2) & upc & (ext <= -20) & np.isin(mk, [3, 4]))[0])
        add(f"반전 2배+ 상승 · 시장 1·2단계 ({cp})", f, np.where(ok & (vr >= 2) & upc & (ext <= -20) & np.isin(mk, [1, 2]))[0])
        for vm in (2, 3):
            m = ok & (vr >= vm) & down & (ext <= -20)
            add(f"투매: 거래량 {vm}배+ 하락 · 30주선 -20% 아래 ({cp})", f, np.where(m)[0])
            if vm == 2:
                add(f"투매 2배+ · 시장 3·4단계 ({cp})", f, np.where(m & np.isin(mk, [3, 4]))[0])
                add(f"투매 2배+ · 시장 1·2단계 ({cp})", f, np.where(m & np.isin(mk, [1, 2]))[0])
    def show(lab, rows):
        if not rows:
            print(f"  [공포 매수] {lab}: 0건"); return
        d = pd.DataFrame(rows)
        parts = [f"{h}주 뒤 평균 {d[h].mean() * 100:+.1f}% (중앙값 {d[h].median() * 100:+.1f}% · 오른 비율 {(d[h] > 0).mean() * 100:.0f}%)" for h in H if d[h].notna().any()]
        print(f"  [공포 매수] {lab}: {len(d)}건 · " + " · ".join(parts) + f" · 13주 안 추가 하락 평균 {d['dd'].mean() * 100:.1f}%")
    for k in sorted(ev, key=lambda x: ({"대형": 0, "중형": 1, "소형": 2}.get(x[-3:-1], 3), x)):
        show(k, ev[k])
    if "QQQ" in dfs:
        q = S.indicators(dfs["QQQ"])
        qe = (q["close"] / q["ma30"] - 1).values * 100
        qok = q.index >= start
        ev.clear()
        add("QQQ 아무 주에나", q, np.where(qok & ~np.isnan(qe))[0][::4])
        for th in (5, 10, 15):
            add(f"QQQ 30주선 -{th}% 아래", q, np.where(qok & (qe <= -th))[0])
        for k in ev:
            show(k, ev[k])
    return []


def reversal_refine_study(frames, start, capmap, base_run, ms0):
    """대량 양봉 반전(거래량 2배+ 상승 마감 · 30주선 -20% 아래)을 더 엄격하게: 종가가 주간 범위 위 1/3 · 다음 주 확인(종가 더 높고 저가 지킴) ·
       최근 90일 인수합병 공시 제외. 손절 폭(반전 주 저가 · 매수가 -10/-20/-30% · 없음)별로 26주 결과와 R을 와인스테인 80점+ 신호와 비교. 대·중형만"""
    use_sec = True
    def has_event(t, d):
        nonlocal use_sec
        if not use_sec:
            return False
        e = S.sec_events(t, full=True)
        if e is None:
            use_sec = False; print("  [반전 정밀] SEC 공시 확인 실패 → 인수합병 거르기 없이 진행"); return False
        return any(0 <= (pd.Timestamp(d) - pd.Timestamp(x[0])).days <= 90 for x in e)
    V = {}
    for t, f in frames.items():
        if capmap.get(t) not in ("대형", "중형") or len(f) < 60:
            continue
        o, h, l, c = f["open"].values, f["high"].values, f["low"].values, f["close"].values
        ext = (f["close"] / f["ma30"] - 1).values * 100
        vr = (f["vol"] / f["vol"].rolling(10).mean().shift(1)).values
        mk = f["mkt"].values
        ok = f.index >= start
        base = ok & (vr >= 2) & (np.r_[False, c[1:] > c[:-1]]) & (ext <= -20)
        rng_ = np.where(h > l, (c - l) / np.where(h > l, h - l, 1), 0)
        strong = rng_ >= 2 / 3
        ft = np.r_[(c[1:] > c[:-1]) & (l[1:] >= l[:-1]), False]                 # 다음 주가 확인해 줌 (i 기준)
        for nm, m, lag in (("기본 (거래량 2배+ 양봉)", base, 0), ("종가가 주간 범위 위 1/3", base & strong, 0),
                           ("다음 주 확인", base & ft, 1), ("위 1/3 + 다음 주 확인", base & strong & ft, 1),
                           ("위 1/3 + 다음 주 확인 · 시장 3·4단계", base & strong & ft & np.isin(mk, [3, 4]), 1)):
            last = -99
            for i in np.where(m)[0]:
                k = i + lag                                                   # 판단한 주 (다음 주 확인이면 그다음 주 끝)
                if k - last < 13 or k + 27 >= len(f):
                    continue
                last = k
                V.setdefault(nm, []).append((t, f.index[k], k, l[i]))
    def hold(f, k, stop):
        o, l, c = f["open"].values, f["low"].values, f["close"].values
        e = o[k + 1]
        for j in range(k + 1, k + 27):
            if stop and l[j] <= stop:
                return min(stop, o[j]) / e - 1, True
        return c[k + 26] / e - 1, False
    sig0 = base_run[0]
    w = sig0[(sig0["score"] >= ms0) & (~sig0["dup"] if "dup" in sig0 else True)]
    sw = stats_trades(w)
    print(f"  [반전 정밀] 비교 기준 · 와인스테인 {ms0}점+ 신호: {sw.get('n', 0)}건 · 승률 {f_(sw.get('win'))}% · 평균 {f_(sw.get('avgR'))}R · 평균 수익 {f_(sw.get('ret'))}% · 평균 보유 {f_(sw.get('weeks'), 0)}주 (손절 있음)")
    for nm, evs in V.items():
        ev2 = [x for x in evs if not has_event(x[0], x[1])] if use_sec else evs
        for sn in ("없음", "반전 주 저가 -1%", "매수가 -10%", "매수가 -20%", "매수가 -30%"):
            rr, Rs, hit = [], [], 0
            for t, d, k, lowi in ev2:
                f = frames[t]; e = f["open"].values[k + 1]
                stop = {"없음": None, "반전 주 저가 -1%": lowi * 0.99, "매수가 -10%": e * 0.9, "매수가 -20%": e * 0.8, "매수가 -30%": e * 0.7}[sn]
                if stop is not None and stop >= e:
                    stop = e * 0.97
                r, sx = hold(f, k, stop)
                rr.append(r); hit += sx
                if stop:
                    Rs.append(r / (1 - stop / e))
            if not rr:
                continue
            a = np.array(rr)
            print(f"  [반전 정밀] {nm} · 손절 {sn}: {len(a)}건" + (f" (인수합병 공시 {len(evs) - len(ev2)}건 뺌)" if use_sec and sn == "없음" else "")
                  + f" · 26주 뒤 이익 비율 {(a > 0).mean() * 100:.0f}% · 평균 {a.mean() * 100:+.1f}% · 중앙값 {np.median(a) * 100:+.1f}%"
                  + (f" · 손절 닿음 {hit / len(a) * 100:.0f}% · 평균 {np.mean(Rs):.2f}R" if Rs else ""))
    return []


def sector_oversold_study(dfs, start, market):
    """업종 ETF 과매도 분할 매수 vs 와인스테인식 업종 ETF 30주선 풀백. 업종 ETF는 망해서 사라질 일이 거의 없어 생존 편향이 작음.
       과매도: 주봉 종가가 30주선 -20/-25% 아래 → 다음 주·4주 뒤·8주 뒤 시가에 1/3씩 매수, 손절 없이 52주 보유.
       풀백: 2단계 + 저가가 30주선 +3% 안 + 종가는 30주선 위 → 다음 주 시가 매수, 주봉 종가가 30주선 -3% 아래면 다음 주 시가 매도, 최대 52주.
       ETF마다 26주에 한 번만. 결과: 52주 수익 · 이익 비율 · 보유 중 최대 하락 · 독립된 사건 수(달 기준)"""
    tks = [t for t in list(dict.fromkeys(list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF))) if t in dfs]
    mk = market
    R = {}
    for t in tks:
        try:
            f = S.indicators(dfs[t])
        except Exception:
            continue
        if len(f) < 80:
            continue
        stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).values
        o, l, c, ma = f["open"].values, f["low"].values, f["close"].values, f["ma30"].values
        ext = (c / ma - 1) * 100
        vr = (f["vol"] / f["vol"].rolling(10).mean().shift(1)).values if "vol" in f else np.full(len(f), np.nan)
        v4 = pd.Series(vr).rolling(4, min_periods=1).max().values
        mkv = mk.reindex(f.index, method="ffill").values
        ok = f.index >= start
        n = len(f)
        def rec(key, i, ret, dd):
            R.setdefault(key, []).append(dict(t=t, d=f.index[i], r=ret, dd=dd))
        def dca(key, m):
            last = -99
            for i in np.where(m)[0]:
                if i - last < 26 or i + 53 >= n:
                    continue
                last = i
                buys = [o[i + 1], o[i + 5], o[i + 9]]
                cost = 3 / sum(1 / b for b in buys)
                rec(key, i, c[i + 52] / cost - 1, np.nanmin(l[i + 1:i + 53]) / cost - 1)
        base = ok & ~np.isnan(ext)
        last = -99
        for i in np.where(base)[0][::13]:
            if i + 53 < n:
                rec("아무 때나 (13주마다 한 번)", i, c[i + 52] / o[i + 1] - 1, np.nanmin(l[i + 1:i + 53]) / o[i + 1] - 1)
        dca("과매도 30주선 -20% 아래 · 3번 나눠 사기", base & (ext <= -20))
        dca("과매도 30주선 -25% 아래 · 3번 나눠 사기", base & (ext <= -25))
        dca("과매도 -20% + 최근 4주 안 거래량 2배+", base & (ext <= -20) & (v4 >= 2))
        dca("과매도 -20% · 시장 3·4단계", base & (ext <= -20) & np.isin(mkv, [3, 4]))
        dca("과매도 -20% · 시장 1·2단계", base & (ext <= -20) & np.isin(mkv, [1, 2]))
        last = -99
        for i in np.where(base & (stg == 2) & (l <= ma * 1.03) & (c >= ma))[0]:
            if i - last < 26 or i + 53 >= n:
                continue
            last = i
            e = o[i + 1]; px = c[i + 52]; lo_ = np.nanmin(l[i + 1:i + 53])
            for j in range(i + 1, i + 52):
                if c[j] < ma[j] * 0.97:
                    px = o[j + 1]; lo_ = np.nanmin(l[i + 1:j + 2]); break
            rec("와인스테인 풀백 (2단계 · 30주선 근처 · 30주선 -3% 깨면 매도)", i, px / e - 1, lo_ / e - 1)
    print(f"  [업종 과매도] 업종 ETF {len(tks)}개 · {start.date() if hasattr(start, 'date') else start}~")
    for k, rows in R.items():
        d = pd.DataFrame(rows)
        months = d["d"].dt.to_period("M").nunique()
        print(f"  [업종 과매도] {k}: {len(d)}건 (서로 다른 달 {months}개) · 52주 뒤 평균 {d['r'].mean() * 100:+.1f}% · 중앙값 {d['r'].median() * 100:+.1f}% · "
              f"이익 비율 {(d['r'] > 0).mean() * 100:.0f}% · 보유 중 최대 하락 평균 {d['dd'].mean() * 100:.1f}% (가장 깊은 {d['dd'].min() * 100:.0f}%)")
        if "과매도 30주선 -20%" in k:
            yrs = d.groupby(d["d"].dt.year)["r"].agg(["count", "mean"])
            print("  [업종 과매도]   연도별 (건수 · 평균): " + ", ".join(f"{y} {int(r['count'])}건 {r['mean'] * 100:+.0f}%" for y, r in yrs.iterrows()))
    return []


def sleeve_combo_study(dfs, cal, market, main_eq):
    """지금 시스템(와인스테인 80점+ · 남는 돈 QQQ)에 '공포 바구니'를 섞으면: 시장 3·4단계 + 업종 ETF 주봉 종가가 30주선 -20% 아래 →
       바구니 돈의 20%를 그 ETF에 3번(그다음 주·4주 뒤·8주 뒤) 나눠 사서 52주 뒤 매도 (손절 없음 · 동시에 최대 5개 · 같은 ETF는 26주에 한 번).
       바구니가 놀 때는 현금(이자 0). 계좌를 매주 '시스템 : 바구니' 비율로 맞춘다고 보고 합침 (근사)"""
    tks = [t for t in list(dict.fromkeys(list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF))) if t in dfs]
    C, E = {}, {}
    mk = market.reindex(cal, method="ffill").values
    for t in tks:
        try:
            f = S.indicators(dfs[t])
        except Exception:
            continue
        C[t] = f["close"].reindex(cal, method="ffill", limit=2).values
        E[t] = ((f["close"] / f["ma30"] - 1) * 100).reindex(cal, method="ffill", limit=2).values
    n = len(cal)
    q = dfs["QQQ"]["Close"].reindex(cal, method="ffill").values if "QQQ" in dfs else np.ones(n)
    def run(idle):
        cash, qsh, pos, last_sig, val, inv, n_ev = 100.0, 0.0, [], {}, [], [], 0
        for i in range(n):
            if idle == "QQQ" and qsh == 0 and cash > 0 and q[i] > 0:
                qsh, cash = cash / q[i], 0.0
            liquid = cash + qsh * q[i]
            for p in list(pos):                                   # 분할 매수 · 52주 뒤 매도
                px = C[p["t"]][i]
                if not (px > 0):
                    continue
                p["last"] = px
                if i in p["buys"] and liquid > 0:
                    amt = min(p["budget"] / 3, liquid)
                    p["sh"] += amt / px; liquid -= amt
                if i >= p["end"]:
                    liquid += p["sh"] * px; pos.remove(p)
            held = sum(p["sh"] * p["last"] for p in pos)
            V = liquid + held
            if i + 1 < n and mk[i] in (3, 4) and len(pos) < 5:
                for t in tks:
                    e = E[t][i]
                    if e == e and e <= -20 and i - last_sig.get(t, -999) >= 26 and len(pos) < 5 and not any(p["t"] == t for p in pos):
                        last_sig[t] = i; n_ev += 1
                        pos.append(dict(t=t, sh=0.0, last=C[t][i], budget=V * 0.2, buys={i + 1, i + 5, i + 9}, end=i + 53))
            if idle == "QQQ" and q[i] > 0:
                qsh, cash = liquid / q[i], 0.0
            else:
                cash, qsh = liquid, 0.0
            val.append(V); inv.append(held / V if V > 0 else 0)
        return pd.Series(val, index=cal), float(np.mean(inv)), n_ev
    me = main_eq.reindex(cal, method="ffill").dropna()
    rm = me.pct_change().fillna(0)
    def show(nm, eq):
        st = stats_curve(eq)
        yr = eq.resample("YE").last().pct_change() * 100
        g = lambda y: yr.get(pd.Timestamp(f"{y}-12-31"), np.nan)
        print(f"  [공포 바구니] {nm}: 연평균 {f_(st.get('cagr'))}% · 최대낙폭 {f_(st.get('mdd'))}% · 2008 {f_(g(2008))}% · 2009 {f_(g(2009))}% · 2020 {f_(g(2020))}% · 2022 {f_(g(2022))}% · 2023 {f_(g(2023))}%")
    show("지금 시스템만", me / me.iloc[0] * 100)
    for idle, lab in (("cash", "놀 때 현금"), ("QQQ", "놀 때 QQQ")):
        sl, inv, n_ev = run(idle)
        sl = sl.reindex(me.index)
        rs = sl.pct_change().fillna(0)
        print(f"  [공포 바구니] ({lab}) 매수 사건 {n_ev}건 · 바구니 돈 중 업종 ETF에 들어간 비율 평균 {inv * 100:.0f}%")
        show(f"바구니만 ({lab})", sl / sl.iloc[0] * 100)
        for w in (0.05, 0.10, 0.20):
            show(f"시스템 {int(round((1 - w) * 100))}% + 바구니 {int(w * 100)}% ({lab})", (1 + (1 - w) * rm + w * rs).cumprod() * 100)
    return []


def sector_r_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, secmap):
    """업종별 신호 성과: 평균 R · 승률 · 평균 수익 % · 평균 손절 폭 % (덜 오르는 업종이 R로도 덜 버는지) + 업종 하나씩 뺀 포트폴리오"""
    sig0 = base_run[0]
    nd = ~sig0["dup"] if "dup" in sig0 else pd.Series(True, index=sig0.index)
    d = sig0[nd].copy()
    d["sec"] = d["ticker"].map(secmap).fillna("기타")
    d["stopp"] = (d["entry"] - d["stop0"]) / d["entry"] * 100
    rows = []
    for sec, g in d.groupby("sec"):
        a, b = stats_trades(g), stats_trades(g[g["score"] >= ms0])
        rows.append((sec, len(g), a, b, g["stopp"].median(), (g["R"] >= 3).mean() * 100))
    rows.sort(key=lambda r: -(r[3].get("avgR") or -9) if r[3].get("n", 0) >= 15 else 9)
    for sec, n, a, b, sp, big in rows:
        if n < 30:
            continue
        print(f"  [업종별 R] {sec}: 모든 신호 {n}건 · 승률 {f_(a.get('win'))}% · 평균 {f_(a.get('avgR'))}R · 평균 수익 {f_(a.get('ret'))}% · 손절 폭 중앙값 {sp:.1f}% · 3R+ {big:.0f}% | "
              f"{ms0}점+ {b.get('n', 0)}건 · 승률 {f_(b.get('win'))}% · 평균 {f_(b.get('avgR'))}R · 평균 수익 {f_(b.get('ret'))}%")
    e0, t0 = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    c0 = stats_curve(e0["equity"])
    print(f"  [업종별 R] 포트폴리오 · 지금: 연평균 {f_(c0.get('cagr'))}% · 최대낙폭 {f_(c0.get('mdd'))}%")
    big_secs = [r[0] for r in rows if r[3].get("n", 0) >= 40]
    for sec in big_secs:
        sg = sig0[sig0["ticker"].map(secmap).fillna("기타") != sec]
        e_, _ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        c = stats_curve(e_["equity"])
        print(f"  [업종별 R] 포트폴리오 · {sec} 빼면: 연평균 {f_(c.get('cagr'))}% · 최대낙폭 {f_(c.get('mdd'))}%")
    return []


def sector_tilt_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, secmap, n=8):
    """업종 가점·감점 시안을 흔들기로: 소재·에너지 -10 / 안 삼 · 기술·경기소비재·헬스케어 +5 · 둘 다"""
    sig0 = base_run[0]
    sec = sig0["ticker"].map(secmap).fillna("")
    weak = sec.isin(["Materials", "Energy"]).values
    strong = sec.isin(["Information Technology", "Consumer Discretionary", "Health Care"]).values
    sc = sig0["score"].values
    variants = [("지금 (소재·에너지 -10 반영됨)", sig0), ("소재·에너지 감점 없음", sig0.assign(score=np.clip(sc + np.where(weak, 10, 0), 0, 100))),
                ("소재·에너지 안 삼", sig0[~weak]), ("기술·경기소비재·헬스케어 +5점", sig0.assign(score=np.clip(sc + np.where(strong, 5, 0), 0, 100))),
                ("둘 다 (소재·에너지 -10 · 셋 +5)", sig0.assign(score=np.clip(sc - np.where(weak, 10, 0) + np.where(strong, 5, 0), 0, 100)))]
    rng = np.random.default_rng(43)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 200:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md)
    base = res[next(iter(res))][2]
    for nm, (c1, nt, cg, md) in res.items():
        win = "" if nm == next(iter(res)) else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [업종 가감점] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 | 흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% "
              f"(하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")
    return []


def _cash_mix(ret, rf, stg, base, w3, w4=0.0):
    """지난주 단계(stg, 이미 한 주 미룸)로 지수 비중을 정하고 나머지는 현금(이자 rf, 주간). base=평소 지수 비중, w3=3단계 비중, w4=4단계 비중"""
    w = np.where(stg == 4, w4, np.where(stg == 3, w3, base))
    return np.cumprod(1 + w * ret + (1 - w) * rf), w


CASH_RULES = (("그냥 100% 보유", 1.0, 1.0, 1.0), ("4단계면 현금 (지금 규칙)", 1.0, 1.0, 0.0),
              ("현금 10% 고정 + 4단계 현금", 0.9, 0.9, 0.0), ("현금 20% 고정 + 4단계 현금", 0.8, 0.8, 0.0),
              ("현금 30% 고정 + 4단계 현금", 0.7, 0.7, 0.0), ("3단계면 절반 + 4단계 현금", 1.0, 0.5, 0.0),
              ("현금 20% + 3단계면 절반(40%) + 4단계 현금", 0.8, 0.4, 0.0), ("3·4단계면 현금", 1.0, 0.0, 0.0))


DEFENSIVE = {"Consumer Staples", "Health Care", "Utilities"}


def market_defensive_study(frames, sig, secmap, ms0):
    """시장이 나쁠 때(3단계) 방어 업종(필수소비재·헬스케어·유틸리티) 신호가 더 잘 되는지: 시장 단계 × 업종 성격별 승률·평균 R.
       시장 3단계 신호는 앱에서 -10점이라 80점에 덜 닿으므로, 점수 70+도 같이 봄"""
    s0 = sig[~sig["dup"]] if "dup" in sig else sig
    mk = []
    for t, d in zip(s0["ticker"], s0["sig_date"]):
        f = frames.get(t)
        if f is None or "mkt" not in f:
            mk.append(np.nan); continue
        k = f.index.searchsorted(d, side="right") - 1
        mk.append(f["mkt"].values[k] if k >= 0 else np.nan)
    s0 = s0.assign(_mk=mk, _def=s0["ticker"].map(lambda t: secmap.get(t) in DEFENSIVE))
    for scope, base in (("모든 신호", s0), ("70점+", s0[s0["score"] >= 70]), (f"{ms0}점+", s0[s0["score"] >= ms0])):
        for mlab, mv in (("시장 2단계", 2), ("시장 3단계", 3), ("시장 1단계", 1), ("시장 4단계", 4)):
            for dlab, dv in (("방어 업종", True), ("그 외 업종", False)):
                x = base[(base["_mk"] == mv) & (base["_def"] == dv)]
                t_ = stats_trades(x)
                if t_.get("n"):
                    print(f"  [방어주] {scope} · {mlab} · {dlab}: {t_['n']}건 · 승률 {f_(t_.get('win'))}% · 평균 {f_(t_.get('avgR'))}R · 수익 중앙값 {f_(x['ret'].median())}%")
    for sec in sorted(DEFENSIVE):
        for mlab, mv in (("시장 2단계", 2), ("시장 3단계", 3)):
            x = s0[(s0["_mk"] == mv) & (s0["ticker"].map(secmap) == sec) & (s0["score"] >= 70)]
            t_ = stats_trades(x)
            if t_.get("n"):
                print(f"  [방어주] 70점+ · {sec} · {mlab}: {t_['n']}건 · 승률 {f_(t_.get('win'))}% · 평균 {f_(t_.get('avgR'))}R")


def cheap_bigcap_study(frames, capmap, focus=("GOOGL", "GOOG", "AAPL", "MSFT", "AMZN", "META", "NVDA")):
    """'싸 보이는' 대형주: 4단계(30주선 하락) + 30주선보다 15% 이상 아래로 처음 내려간 주에 샀다면 이후 13·26·52주 수익,
       26주 안 추가 최대 하락, 26주 안 30주선 위 회복 비율 (대형주만, 한 번 들어가면 26주 동안 같은 종목 재진입 없음)"""
    rows = []
    for t, f in frames.items():
        if capmap.get(t) != "대형" or "stage" not in f:
            continue
        c, st, ma = f["close"].values, f["stage"].values, f["ma30"].values
        last = -999
        for k in range(31, len(f) - 1):
            if k - last < 26 or not (st[k] == 4 and ma[k] < ma[k - 1] and c[k] <= ma[k] * 0.85):
                continue
            last = k
            def fwd(n):
                return (c[k + n] / c[k] - 1) * 100 if k + n < len(c) else np.nan
            w = c[k + 1:k + 27]
            dd = (w.min() / c[k] - 1) * 100 if len(w) else np.nan
            rec = bool(len(w) and (w > ma[k + 1:k + 27][:len(w)]).any())
            rows.append((t, f.index[k], fwd(13), fwd(26), fwd(52), dd, rec))
    r = pd.DataFrame(rows, columns=["t", "d", "f13", "f26", "f52", "dd26", "rec26"])
    if r.empty:
        print("  [싼 대형주] 해당 없음"); return
    print(f"  [싼 대형주] 대형주 4단계 + 30주선 -15% 아래 처음 진입: {len(r)}건 ({r['t'].nunique()}종목)")
    for col, nm in (("f13", "13주 뒤"), ("f26", "26주 뒤"), ("f52", "52주 뒤")):
        x = r[col].dropna()
        print(f"  [싼 대형주] {nm}: 평균 {f_(x.mean())}% · 중앙값 {f_(x.median())}% · 오른 비율 {f_((x > 0).mean() * 100, 0)}% · 하위 10% {f_(x.quantile(0.1))}%")
    print(f"  [싼 대형주] 26주 안 추가 최대 하락: 중앙값 {f_(r['dd26'].median())}% · 하위 10% {f_(r['dd26'].quantile(0.1))}% · "
          f"26주 안에 30주선 위로 한 번이라도 회복 {f_(r['rec26'].mean() * 100, 0)}%")
    for t in focus:
        x = r[r["t"] == t]
        for _, q in x.iterrows():
            print(f"  [싼 대형주] {t} {q['d'].date()}: 13주 {f_(q['f13'])}% · 26주 {f_(q['f26'])}% · 52주 {f_(q['f52'])}% · 26주 안 추가 최대 하락 {f_(q['dd26'])}%")


def midterm_study():
    """미국 중간선거(11월 첫 월요일 다음 화요일) 전후 S&P500: 선거일 종가 → 그해 연말 · 3개월 · 6개월 · 1년 뒤, 선거 해 연간 수익률과 연중 최대 낙폭"""
    import yfinance as yf
    d = yf.download("^GSPC", start="1945-01-01", interval="1d", auto_adjust=False, progress=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    c = d["Close"].dropna()
    if len(c) < 1000:
        print("  [중간선거] 데이터 부족"); return
    rows = []
    for y in range(1946, dt.date.today().year + 1, 4):
        nov1 = dt.date(y, 11, 1)
        eday = nov1 + dt.timedelta(days=(7 - nov1.weekday()) % 7 + 1)          # 11월 첫 월요일 다음 날
        e = c[:pd.Timestamp(eday)]
        if not len(e):
            continue
        p0 = e.iloc[-1]
        def at(days=None, ye=False):
            if ye:
                x = c[:pd.Timestamp(y, 12, 31)]
            else:
                x = c[:pd.Timestamp(eday) + pd.Timedelta(days=days)]
                if x.index[-1] < pd.Timestamp(eday) + pd.Timedelta(days=days - 5):
                    return np.nan
            return (x.iloc[-1] / p0 - 1) * 100
        yr = c[(c.index >= pd.Timestamp(y, 1, 1)) & (c.index <= pd.Timestamp(y, 12, 31))]
        ann = (yr.iloc[-1] / c[:pd.Timestamp(y - 1, 12, 31)].iloc[-1] - 1) * 100 if len(yr) else np.nan
        mdd = (yr / yr.cummax() - 1).min() * 100 if len(yr) else np.nan
        after = c[(c.index > pd.Timestamp(eday)) & (c.index <= pd.Timestamp(eday) + pd.Timedelta(days=365))]
        dd_after = (after.min() / p0 - 1) * 100 if len(after) else np.nan
        rows.append((y, eday, ann, mdd, at(ye=True), at(91), at(182), at(365), dd_after))
        print(f"  [중간선거] {y} (선거일 {eday}): 그해 연간 {f_(ann)}% · 그해 연중 최대낙폭 {f_(mdd)}% | 선거일→연말 {f_(at(ye=True))}% · 3개월 {f_(at(91))}% · "
              f"6개월 {f_(at(182))}% · 1년 {f_(at(365))}% · 1년 안 선거일 대비 최저 {f_(dd_after)}%")
    r = pd.DataFrame(rows, columns=["y", "d", "ann", "mdd", "ye", "m3", "m6", "y1", "dd"])
    for col, nm in (("ye", "선거일→연말"), ("m3", "3개월"), ("m6", "6개월"), ("y1", "1년"), ("ann", "선거 해 연간")):
        x = r[col].dropna()
        if len(x):
            print(f"  [중간선거] 요약 · {nm}: 평균 {f_(x.mean())}% · 중앙값 {f_(x.median())}% · 오른 해 {int((x > 0).sum())}/{len(x)} · 최악 {f_(x.min())}%")


def _sector_age(frames, sig):
    """신호 주에 업종이 2단계가 된 지 몇 주인지 (2단계 아니면 0)"""
    pre = {}
    for t, f in frames.items():
        if "sec_stage" not in f:
            continue
        ss = f["sec_stage"].values
        run = np.zeros(len(ss), int)
        for k in range(len(ss)):
            run[k] = (run[k - 1] + 1 if k else 1) if ss[k] == 2 else 0
        pre[t] = (f.index, run)
    out = []
    for t, d in zip(sig["ticker"], sig["sig_date"]):
        if t not in pre:
            out.append(0); continue
        ix, run = pre[t]
        k = ix.searchsorted(d, side="right") - 1
        out.append(int(run[k]) if k >= 0 else 0)
    return np.array(out)


def sector_age_tilt_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=8):
    """순환매 가점 시안: 업종이 2단계가 된 지 26주 이내 신호에 가점 (조건별 효과: 80점+ 시장 2단계에서 26주 이내 약 3.4R vs 그 뒤 약 2.4R)"""
    sig0 = base_run[0]
    age = _sector_age(frames, sig0)
    sc = sig0["score"].values
    young, mid = (age >= 1) & (age <= 26), (age >= 27) & (age <= 52)
    V = [("지금", sig0),
         ("업종 2단계 26주 이내 +5", sig0.assign(score=np.clip(sc + np.where(young, 5, 0), 0, 100))),
         ("업종 2단계 26주 이내 +10", sig0.assign(score=np.clip(sc + np.where(young, 10, 0), 0, 100))),
         ("26주 이내 +5 · 27~52주 -5", sig0.assign(score=np.clip(sc + np.where(young, 5, 0) - np.where(mid, 5, 0), 0, 100)))]
    rng = np.random.default_rng(67)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg in V:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md, stats_trades(t_))
    base = res["지금"][2]
    for nm, (c1, nt, cg, md, ts) in res.items():
        win = "" if nm == "지금" else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [순환매 가점] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 (평균 {f_(ts.get('avgR'))}R) | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · "
              f"낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")


def sector_age_study(frames, sig, ms0):
    """순환매 조건별 효과: 신호 주에 업종이 2단계가 된 지 몇 주인지 · 업종 RS가 언제 0 위로 올라왔는지 · 시장 단계별
       (점수 반영 전, 조건 자체의 승률·평균 R만 봄)"""
    pre = {}
    for t, f in frames.items():
        if "sec_stage" not in f:
            continue
        ss = f["sec_stage"].values
        run = np.zeros(len(ss), int)
        for k in range(len(ss)):
            run[k] = (run[k - 1] + 1 if k else 1) if ss[k] == 2 else 0
        rs = f["sec_rs"].values if "sec_rs" in f else np.full(len(ss), np.nan)
        pos = np.zeros(len(rs), int)                      # 업종 RS가 연속으로 0 위였던 주 수
        for k in range(len(rs)):
            pos[k] = (pos[k - 1] + 1 if k else 1) if (rs[k] == rs[k] and rs[k] > 0) else 0
        mk = f["mkt"].values if "mkt" in f else np.full(len(ss), np.nan)
        pre[t] = (f.index, ss, run, rs, pos, mk)
    s0 = sig[~sig["dup"]] if "dup" in sig else sig
    A, R, P, M = [], [], [], []
    for t, d in zip(s0["ticker"], s0["sig_date"]):
        if t not in pre:
            A.append(np.nan); R.append(np.nan); P.append(np.nan); M.append(np.nan); continue
        ix, ss, run, rs, pos, mk = pre[t]
        k = ix.searchsorted(d, side="right") - 1
        if k < 0:
            A.append(np.nan); R.append(np.nan); P.append(np.nan); M.append(np.nan); continue
        A.append(run[k] if ss[k] == 2 else -(ss[k] if ss[k] == ss[k] else 9))
        R.append(rs[k]); P.append(pos[k]); M.append(mk[k])
    s0 = s0.assign(_age=A, _srs=R, _pos=P, _mk=M)
    groups = [("업종 2단계 1~8주 (막 돌아섬)", (s0["_age"] >= 1) & (s0["_age"] <= 8)),
              ("업종 2단계 9~26주", (s0["_age"] >= 9) & (s0["_age"] <= 26)),
              ("업종 2단계 27~52주", (s0["_age"] >= 27) & (s0["_age"] <= 52)),
              ("업종 2단계 53주+ (후반)", s0["_age"] >= 53),
              ("업종 1단계", s0["_age"] == -1), ("업종 3단계", s0["_age"] == -3), ("업종 4단계", s0["_age"] == -4),
              ("업종 RS 0 위로 올라온 지 1~8주 (새 주도)", (s0["_pos"] >= 1) & (s0["_pos"] <= 8)),
              ("업종 RS 0 위 9~26주", (s0["_pos"] >= 9) & (s0["_pos"] <= 26)),
              ("업종 RS 0 위 27주+", s0["_pos"] >= 27),
              ("업종 RS 0 아래", s0["_srs"] <= 0)]
    for scope, base in (("모든 신호", s0), (f"{ms0}점+", s0[s0["score"] >= ms0])):
        for nm, m in groups:
            x = base[m.reindex(base.index, fill_value=False)]
            t_ = stats_trades(x)
            if not t_.get("n"):
                continue
            print(f"  [업종 나이] {scope} · {nm}: {t_['n']}건 · 승률 {f_(t_.get('win'))}% · 평균 {f_(t_.get('avgR'))}R · "
                  f"수익 중앙값 {f_(x['ret'].median())}% · 평균 보유 {f_(t_.get('weeks'), 0)}주")
    hi = s0[s0["score"] >= ms0]
    for mlab, mv in (("시장 2단계", 2), ("시장 3단계", 3), ("시장 1단계", 1)):
        for nm, m in groups[:4]:
            x = hi[m.reindex(hi.index, fill_value=False) & (hi["_mk"] == mv)]
            t_ = stats_trades(x)
            if t_.get("n"):
                print(f"  [업종 나이] {ms0}점+ · {mlab} · {nm}: {t_['n']}건 · 승률 {f_(t_.get('win'))}% · 평균 {f_(t_.get('avgR'))}R")


def fail_exit(sig):
    """매수 스톱으로 샀는데 그 주 금요일 종가가 돌파선 아래로 밀렸으면(가짜 돌파) 다음 주 월요일 시가에 매도"""
    s2 = sig.copy()
    if "conf" not in s2:
        return s2
    m = (s2["conf"] == False) & s2["nxd"].notna() & (s2["exit_date"].isna() | (s2["exit_date"] > s2["entry_date"]))
    for i in s2.index[m]:
        r = s2.loc[i]
        risk = r["entry"] - r["stop0"]
        px = r["nxo"]
        s2.loc[i, ["exit_date", "exit", "why"]] = [r["nxd"], px, "가짜 돌파 정리"]
        s2.loc[i, "R"] = (px - r["entry"]) / risk if risk > 0 else 0
        s2.loc[i, "ret"] = (px / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
    return s2


def entry_mode_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, mk, n=8):
    """돌파 매수 시점 비교 (풀백 신호는 그대로): 장중 매수 스톱(지금) / 금요일 종가 확인 → 월요일 시가 /
       종가 확인 + 그 주 거래량 1.5배 → 월요일 시가 / 매수 스톱 + 금요일에 돌파선 아래로 밀리면 월요일 시가 매도"""
    sig0 = base_run[0]
    bk = sig0[sig0["kind"].isin(["B12", "B2"])] if "kind" in sig0 else sig0.iloc[0:0]
    if "conf" in bk:
        for lab, m in (("금요일 종가가 돌파선 위 (진짜 돌파)", bk["conf"] == True), ("금요일 종가가 돌파선 아래로 밀림 (가짜 돌파)", bk["conf"] == False)):
            for hi in (False, True):
                x = bk[m & (bk["score"] >= ms0)] if hi else bk[m]
                t_ = stats_trades(x)
                print(f"  [매수 시점] 장중 매수 스톱 · {lab} · {'%d점+' % ms0 if hi else '모든 신호'}: {t_.get('n', 0)}건 · 승률 {f_(t_.get('win'))}% · 평균 {f_(t_.get('avgR'))}R")
        print(f"  [매수 시점] 장중 매수 스톱 중 가짜 돌파 비율: {(bk['conf'] == False).mean() * 100:.0f}% (80점+ {(bk[bk['score'] >= ms0]['conf'] == False).mean() * 100:.0f}%)")
    V = [("장중 매수 스톱 (지금)", sig0)]
    for nm, rule in (("금요일 종가 확인 → 월요일 시가", "close"), ("종가 확인 + 거래량 1.5배 → 월요일 시가", "closevol")):
        try:
            V.append((nm, mk(rule)))
        except Exception as ex:
            print(f"  [매수 시점] {nm} 신호 실패: {ex}")
    V.append(("매수 스톱 + 가짜 돌파면 월요일 시가 매도", fail_exit(sig0)))
    for nm, sg in V:
        b = sg[sg["kind"].isin(["B12", "B2"]) & (sg["score"] >= ms0)] if "kind" in sg else sg
        t_ = stats_trades(b)
        gp = b["gap_pct"] if "gap_pct" in b and len(b) else pd.Series(dtype=float)
        gp = (gp.clip(lower=0) if "스톱" in nm else gp).median() if len(gp) else np.nan     # 매수 스톱은 돌파선 아래에서 체결될 수 없음
        print(f"  [매수 시점] {nm} · {ms0}점+ 돌파 거래: {t_.get('n', 0)}건 · 승률 {f_(t_.get('win'))}% · 평균 {f_(t_.get('avgR'))}R · "
              f"평균 수익 {f_(t_.get('ret'))}% · 매수가가 돌파선보다 중앙값 {f_(gp)}% 위")
    rng = np.random.default_rng(61)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg in V:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md)
    base = res[V[0][0]][2]
    for nm, (c1, nt, cg, md) in res.items():
        win = "" if nm == V[0][0] else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [매수 시점] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 | 흔들기 {len(cg)}번 중앙값 "
              f"{f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")


def cash_study(dfs, cal, start):
    """현금 비중 비교 (지수만): 고정 현금 10·20·30%, 3단계면 절반 등. 현금 이자는 미국 3개월 국채(^IRX) 실제 금리,
       못 받으면 연 3%. 지난주 금요일 종가의 단계로 이번 주 비중을 정함(매주 맞춤, 수수료 무시)"""
    dd = daily_close(["^IRX"], (pd.Timestamp(start) - pd.Timedelta(days=400)).date().isoformat())
    irx = dd.get("^IRX")
    for tk in ("QQQ", "SPY"):
        if tk not in dfs:
            continue
        f = S.indicators(dfs[tk])
        stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
        f = f.reindex(cal, method="ffill"); stg = stg.reindex(cal, method="ffill").shift(1).values
        c = f["close"].values
        ret = np.r_[0, c[1:] / c[:-1] - 1]
        if irx is not None and len(irx):
            rf = (weekly_of(irx, cal).ffill().bfill().values / 100) / 52
            note = "현금 이자 = 3개월 국채 실제 금리"
        else:
            rf = np.full(len(cal), 0.03 / 52); note = "현금 이자 연 3%"
        rf = np.r_[0, rf[:-1]]
        print(f"  [현금 비중] {tk} · {note} · 기간 {cal[0].date()}~{cal[-1].date()}")
        for nm, b, w3, w4 in CASH_RULES:
            eq, w = _cash_mix(ret, rf, stg, b, w3, w4)
            e = pd.Series(eq * 100, index=cal)
            r_ = curve_row(f"[현금 비중] {tk} · {nm}", "", e)
            y = e.resample("YE").last().pct_change() * 100
            y20 = y.get(pd.Timestamp("2020-12-31"), np.nan)
            cur = (e.iloc[-1] / e.max() - 1) * 100
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 2008 {f_(r_['y08'])}% · 2020 {f_(y20)}% · "
                  f"2022 {f_(r_['y22'])}% · 최악의 해 {f_(r_['worst'])}% · 지금 고점 대비 {f_(cur)}% · 평균 지수 비중 {np.nanmean(w) * 100:.0f}% · 지금 비중 {w[-1] * 100:.0f}%")
    # 긴 기간 (S&P500 1928~ · 나스닥 1971~, 현금 이자 연 3% 고정 · 배당 제외)
    try:
        import yfinance as yf
        for tk, nm, st0 in (("^GSPC", "S&P500", "1927-12-01"), ("^IXIC", "나스닥", "1971-02-01")):
            d = yf.download(tk, start=st0, interval="1wk", auto_adjust=False, progress=False)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            d = d[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
            if len(d) < 200:
                continue
            f = S.indicators(d)
            stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).shift(1).values
            c = f["close"].values
            ret = np.r_[0, c[1:] / c[:-1] - 1]
            rf = np.full(len(c), 0.03 / 52)
            for nm2, b, w3, w4 in CASH_RULES:
                eq, w = _cash_mix(ret, rf, stg, b, w3, w4)
                e = pd.Series(eq, index=f.index); e = e[e.index >= f.index[60]]
                st = stats_curve(e)
                y = (e.resample("YE").last().pct_change() * 100).iloc[1:]
                print(f"  [현금 비중] {nm} {e.index[0].year}~ · {nm2}: 연평균 {f_(st.get('cagr'))}% · 최대낙폭 {f_(st.get('mdd'))}% · 최악의 해 {f_(y.min())}% · "
                      f"마이너스 해 {int((y < 0).sum())}/{len(y)} (현금 이자 연 3%·배당 제외)")
    except Exception as ex:
        print("  [현금 비중] 긴 기간 실패:", ex)


def time_stop(frames, sig, weeks, min_ret):
    """시간 손절: 산 지 weeks주가 지난 주 금요일 종가가 매수가 +min_ret% 미만이면 그 종가에 매도 (원래 청산이 더 빠르면 그대로)"""
    s2 = sig.copy()
    for i, r in s2.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j = f.index.get_loc(r["entry_date"]) + weeks
        if j >= len(f):
            continue
        d = f.index[j]
        if pd.notna(r["exit_date"]) and r["exit_date"] <= d:
            continue
        c = f["close"].iloc[j]
        if c < r["entry"] * (1 + min_ret / 100):
            risk = r["entry"] - r["stop0"]
            s2.at[i, "exit_date"], s2.at[i, "exit"], s2.at[i, "why"] = d, c, "시간 손절"
            s2.at[i, "R"] = (c - r["entry"]) / risk if risk > 0 else 0
            s2.at[i, "ret"] = (c / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
    return s2


def sec_quarterly_growth(frames):
    """SEC 분기 순이익(NetIncomeLoss, 달력 분기)으로 종목별 '쓸 수 있게 된 날짜 → 전년 같은 분기 대비 성장률' 표.
       분기 끝 + 60일 뒤부터 쓴 것으로 봄 (10-Q 마감 40~45일 + 여유). 전년 분기가 적자·0이면 성장률 없음"""
    import requests
    ua = " ".join((os.environ.get("SEC_UA") or "").split())
    if not ua:
        print("  [실적 성장] SEC_UA가 없어 건너뜀"); return {}
    H = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
    def get(url):
        for k in range(3):
            try:
                r = requests.get(url, headers=H, timeout=30); time.sleep(0.15)
                if r.status_code == 404:
                    return None
                r.raise_for_status(); return r.json()
            except Exception:
                time.sleep(2)
        return None
    tk = get("https://www.sec.gov/files/company_tickers.json")
    if not tk:
        print("  [실적 성장] SEC 종목 목록 실패"); return {}
    cik2t = {}
    for v in tk.values():
        t = str(v["ticker"]).upper().replace(".", "-")
        if t in frames:
            cik2t.setdefault(int(v["cik_str"]), t)
    ni = {}   # ticker -> {(y, q): 순이익}
    for y in range(2008, dt.date.today().year + 1):
        for q in (1, 2, 3, 4):
            js = get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/NetIncomeLoss/USD/CY{y}Q{q}.json")
            if not js:
                continue
            for row in js.get("data", []):
                t = cik2t.get(int(row.get("cik", 0)))
                if t:
                    ni.setdefault(t, {})[(y, q)] = float(row["val"])
    out = {}
    for t, m in ni.items():
        rows = []
        for (y, q), v in sorted(m.items()):
            pv = m.get((y - 1, q))
            if pv is None:
                g = np.nan
            elif pv > 0:
                g = (v / pv - 1) * 100
            elif v > 0:
                g = np.inf          # 적자 → 흑자 전환
            else:
                g = -np.inf if v < pv else np.nan   # 적자가 커지면 -무한, 줄면 판단 안 함
            qend = pd.Timestamp(y, q * 3, 1) + pd.offsets.MonthEnd(0)
            rows.append((qend + pd.Timedelta(days=60), g, v))
        if rows:
            out[t] = pd.DataFrame(rows, columns=["avail", "g", "ni"]).set_index("avail").sort_index()
    print(f"  [실적 성장] 분기 순이익 받은 종목 {len(out)}개")
    return out


def beat_index_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=8):
    """지수를 이기기 위한 장치들을 흔들기 8번으로 비교: ① 종목·QQQ 비중 ② 실적 성장 가감점(SEC) ③ 추매(피라미딩) ④ 시간 손절"""
    sig0 = base_run[0]
    V = [("지금 (남는 돈 QQQ)", sig0, {}),
         ("① QQQ 채우기 없음 (종목+현금)", sig0, dict(fill=None)),
         ("① 종목 합계 50%까지 (나머지 QQQ)", sig0, dict(stk_cap=50)),
         ("① 종목 합계 30%까지 (나머지 QQQ)", sig0, dict(stk_cap=30))]
    try:
        G = sec_quarterly_growth(frames)
    except Exception as ex:
        print("  [지수 이기기] 실적 받기 실패:", ex); G = {}
    if G:
        def look(t, d):
            g = G.get(t)
            if g is None:
                return np.nan, np.nan
            h = g[g.index <= d]
            if not len(h):
                return np.nan, np.nan
            h = h.iloc[-3:]
            g1 = h["g"].iloc[-1]
            g0 = h["g"].iloc[-2] if len(h) > 1 else np.nan
            return g1, g0
        gg = np.array([look(t, d) for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
        g1, g0 = gg[:, 0], gg[:, 1]
        fast = g1 >= 25
        accel = fast & (np.nan_to_num(g1, nan=-1e9) > np.nan_to_num(g0, nan=1e9))
        bad = (g1 < 0)
        hi = sig0["score"].values >= ms0
        nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
        for lab, m in (("성장 25%+", fast), ("성장 25%+ & 빨라짐", accel), ("성장 0~25%", (g1 >= 0) & (g1 < 25)), ("역성장·적자 커짐", bad),
                       ("데이터 없음", np.isnan(g1))):
            a, b = stats_trades(sig0[m & nd]), stats_trades(sig0[m & nd & hi])
            print(f"  [지수 이기기] 실적 {lab}: 모든 신호 {a.get('n', 0)}건 승률 {f_(a.get('win'))}% 평균 {f_(a.get('avgR'))}R · "
                  f"{ms0}점+ {b.get('n', 0)}건 승률 {f_(b.get('win'))}% 평균 {f_(b.get('avgR'))}R")
        sc = sig0["score"].values
        V += [("② 실적 성장 25%+ +5", sig0.assign(score=np.clip(sc + np.where(fast, 5, 0), 0, 100)), {}),
              ("② 역성장·적자 커짐 -5", sig0.assign(score=np.clip(sc - np.where(bad, 5, 0), 0, 100)), {}),
              ("② 둘 다 (+5 / -5)", sig0.assign(score=np.clip(sc + np.where(fast, 5, 0) - np.where(bad, 5, 0), 0, 100)), {})]
    a10, a30 = add_rows(frames, sig0, 10, True), add_rows(frames, sig0, 30, False)
    if len(a10):
        V.append(("③ 10주선 눌림 추매 (+5% 수익 중·위험 절반)", pd.concat([sig0, a10], ignore_index=True), {}))
    if len(a30):
        V.append(("③ 30주선 눌림 추매 (+5% 수익 중·위험 절반)", pd.concat([sig0, a30], ignore_index=True), {}))
    for w, mr in ((12, 5), (16, 5), (26, 10)):
        V.append((f"④ 시간 손절 {w}주 뒤 +{mr}% 미만이면 매도", time_stop(frames, sig0, w, mr), {}))
    rng = np.random.default_rng(53)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg, kw in V:
        kw = dict(dict(fill=fill), **kw)
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, max_small=msmall, caps=capmap, **kw)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, max_small=msmall, caps=capmap, order="rk", **kw)
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md, e_["stk"].mean(), e_["etf"].mean())
    base = res[V[0][0]][2]
    for nm, (c1, nt, cg, md, stk, etf) in res.items():
        win = "" if nm == V[0][0] else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [지수 이기기] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 · 평균 비중 종목 {stk:.0f}% + QQQ {etf:.0f}% | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · "
              f"낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")


def breakout_ext_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=8):
    """돌파 신호의 30주선 이격 감점 시안: 지금은 돌파면 이격과 관계없이 진입 위치 만점에 가까움 → 이격 10%+ 돌파 감점을 흔들기로 비교"""
    sig0 = base_run[0]
    ext = np.array([frames[t]["ext"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    brk = (sig0["signal"].values == "돌파")
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    hi = sig0["score"].values >= ms0
    for lab, m in (("0~5%", (ext >= 0) & (ext < 5)), ("5~10%", (ext >= 5) & (ext < 10)), ("10~15%", (ext >= 10) & (ext < 15)),
                   ("15~20%", (ext >= 15) & (ext < 20)), ("20%+", ext >= 20)):
        a, b = stats_trades(sig0[brk & m & nd]), stats_trades(sig0[brk & m & nd & hi])
        print(f"  [돌파 이격] 돌파 신호 · 30주선 +{lab}: 모든 신호 {a.get('n', 0)}건 승률 {f_(a.get('win'))}% 평균 {f_(a.get('avgR'))}R · "
              f"{ms0}점+ {b.get('n', 0)}건 승률 {f_(b.get('win'))}% 평균 {f_(b.get('avgR'))}R")
    sc = sig0["score"].values
    pen1 = np.where(brk & (ext >= 10) & (ext < 15), 5, 0) + np.where(brk & (ext >= 15) & (ext < 20), 10, 0)
    variants = [("지금", sig0), ("돌파 이격 10~15% -5 · 15~20% -10", sig0.assign(score=np.clip(sc - pen1, 0, 100))),
                ("돌파 이격 10%+ -10", sig0.assign(score=np.clip(sc - np.where(brk & (ext >= 10) & (ext < 20), 10, 0), 0, 100))),
                ("돌파 이격 12%+ 안 삼", sig0[~(brk & (ext >= 12))])]
    rng = np.random.default_rng(47)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 200:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md)
    base = res["지금"][2]
    for nm, (c1, nt, cg, md) in res.items():
        win = "" if nm == "지금" else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [돌파 이격] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 | 흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% "
              f"(하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")
    return []


VALUE_CURVES = {}


def value_study(frames, dfs, uni, capmap, cal, n_hold=30):
    """가치투자 백테스트 (SEC 재무 데이터 · 2010년~). 매년 5월 첫 주에 지난해 재무로 골라 1년 보유, 같은 비중.
       시가총액 = 그해 6월 말 유통주식 시가(EntityPublicFloat) × 지금 주가/그때 주가 (분할 영향 없음).
       재무는 연말 결산 뒤 4개월 넘게 지난 5월에만 써서 미래 정보를 안 씀. 금융·보험·유틸리티·부동산은 뺌 (마법공식 관례).
       지금 종목 목록만 쓰므로 상장폐지 종목이 빠짐 → 결과가 실제보다 좋게 나올 수 있음"""
    import requests
    ua = " ".join((os.environ.get("SEC_UA") or "").split())      # 붙여넣을 때 섞인 줄바꿈·공백 정리
    if not ua:
        print("  [가치] SEC_UA가 없어 건너뜀"); return []
    H = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
    def get(url):
        for k in range(3):
            try:
                r = requests.get(url, headers=H, timeout=30); time.sleep(0.15)
                if r.status_code == 404:
                    return None
                r.raise_for_status(); return r.json()
            except Exception as ex:
                if k == 2:
                    print(f"  [가치] 받기 실패 {url.rsplit('/', 3)[-3:]}: {ex}")
                time.sleep(2)
        return None
    tk = get("https://www.sec.gov/files/company_tickers.json")
    if not tk:
        print("  [가치] SEC 종목 목록을 못 받음 → 건너뜀"); return []
    cik2t = {}
    for v in tk.values():
        t = str(v["ticker"]).upper().replace(".", "-")
        if t in frames:
            cik2t.setdefault(int(v["cik_str"]), t)
    print(f"  [가치] SEC 종목 연결 {len(cik2t)}개")
    y_last = pd.Timestamp.today().year - 1
    years = list(range(2008, y_last + 1))
    C = {"oi": ("us-gaap", "OperatingIncomeLoss", "USD", ""), "ni": ("us-gaap", "NetIncomeLoss", "USD", ""),
         "cfo": ("us-gaap", "NetCashProvidedByUsedInOperatingActivities", "USD", ""),
         "capex": ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment", "USD", ""),
         "assets": ("us-gaap", "Assets", "USD", "Q4I"), "float": ("dei", "EntityPublicFloat", "USD", "Q2I"),
         "rev": ("us-gaap", "Revenues", "USD", ""), "rev2": ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax", "USD", ""),
         "inv": ("us-gaap", "InventoryNet", "USD", "Q4I"), "eq": ("us-gaap", "StockholdersEquity", "USD", "Q4I"),
         "ltd": ("us-gaap", "LongTermDebtNoncurrent", "USD", "Q4I"), "ltd2": ("us-gaap", "LongTermDebt", "USD", "Q4I"),
         "div": ("us-gaap", "PaymentsOfDividends", "USD", ""), "div2": ("us-gaap", "PaymentsOfDividendsCommonStock", "USD", ""),
         "ca": ("us-gaap", "AssetsCurrent", "USD", "Q4I"), "cl": ("us-gaap", "LiabilitiesCurrent", "USD", "Q4I")}
    F = {}
    for key, (tax, con, unit, suf) in C.items():
        cnt = []
        for y in years:
            d = get(f"https://data.sec.gov/api/xbrl/frames/{tax}/{con}/{unit}/CY{y}{suf}.json")
            m = {}
            for row in (d or {}).get("data", []):
                t = cik2t.get(int(row["cik"]))
                if t:
                    m[t] = float(row["val"])
            F[(key, y)] = m
            cnt.append(len(m))
        print(f"  [가치] {key}: 연도별 종목 수 {cnt}")
    bad = ("financ", "utilit", "real estate", "bank", "insur", "금융", "유틸", "부동산", "은행", "보험", "증권")
    elig = [t for t in frames if capmap.get(t) in ("대형", "중형") and not any(b in str((uni.get(t) or {}).get("sector") or "").lower() for b in bad)]
    Cl = pd.concat({t: frames[t]["close"] for t in elig}, axis=1).reindex(cal, method="ffill", limit=2)
    Op = pd.concat({t: frames[t]["open"] for t in elig}, axis=1).reindex(cal)
    Stg = pd.concat({t: frames[t]["stage"] for t in elig}, axis=1).reindex(cal, method="ffill", limit=2)
    def rank_year(Y, at):
        """Y년 5월 리밸런스: Y-1년 재무 · at = 리밸런스 직전 주 (가격 기준)"""
        fy = Y - 1
        d0 = Cl.index[Cl.index.searchsorted(pd.Timestamp(f"{fy}-06-30")) - 1] if Cl.index[0] < pd.Timestamp(f"{fy}-06-30") else None
        rows = []
        for t in elig:
            fl, oi, a = F.get(("float", fy), {}).get(t), F.get(("oi", fy), {}).get(t), F.get(("assets", fy), {}).get(t)
            p_now = Cl.at[at, t] if at in Cl.index else np.nan
            p0 = Cl.at[d0, t] if d0 is not None else np.nan
            if not fl or fl < 5e8 or oi is None or not a or not (p_now > 0) or not (p0 > 0):
                continue
            mc = fl * p_now / p0
            ni, cfo, cx = F.get(("ni", fy), {}).get(t), F.get(("cfo", fy), {}).get(t), F.get(("capex", fy), {}).get(t) or 0.0
            g_ = lambda k, y: F.get((k, y), {}).get(t)
            ni3 = g_("ni", fy - 3)
            gr = ((ni / ni3) ** (1 / 3) - 1) if (ni is not None and ni3 is not None and ni > 0 and ni3 > 0) else np.nan
            pe_ = mc / ni if (ni is not None and ni > 0) else np.nan
            dv = (g_("div", fy) or g_("div2", fy) or 0.0) / mc
            rv, rv1 = g_("rev", fy) or g_("rev2", fy), g_("rev", fy - 1) or g_("rev2", fy - 1)
            iv, iv1 = g_("inv", fy), g_("inv", fy - 1)
            inv_bad = bool(iv and iv1 and rv and rv1 and iv1 > 0 and rv1 > 0 and (iv / iv1) > (rv / rv1) * 1.1)
            eqv, debt = g_("eq", fy), g_("ltd", fy) if g_("ltd", fy) is not None else g_("ltd2", fy)
            de = (debt or 0.0) / eqv if eqv and eqv > 0 else np.nan
            rows.append(dict(t=t, mc=mc, ey=oi / mc, roa=oi / a, pe=(ni / mc) if ni is not None else np.nan,
                             fcf=((cfo - cx) / mc) if cfo is not None else np.nan, stg=Stg.at[at, t] if at in Stg.index else np.nan,
                             gr=gr, peg=(pe_ / (gr * 100)) if (pe_ > 0 and gr > 0) else np.nan,
                             lyn=((gr + dv) * 100 / pe_) if (pe_ > 0 and gr == gr) else np.nan, de=de, inv_bad=inv_bad,
                             pb=(mc / eqv) if eqv and eqv > 0 else np.nan, pe2=pe_,
                             cr=(g_("ca", fy) / g_("cl", fy)) if (g_("ca", fy) and g_("cl", fy)) else np.nan,
                             nloss=sum(1 for y in range(fy - 4, fy + 1) if (g_("ni", y) is not None and g_("ni", y) <= 0)),
                             nyrs=sum(1 for y in range(fy - 4, fy + 1) if g_("ni", y) is not None),
                             roe_min=min([g_("ni", y) / g_("eq", y) for y in range(fy - 4, fy + 1) if g_("ni", y) is not None and g_("eq", y)] or [np.nan]),
                             roe_n=sum(1 for y in range(fy - 4, fy + 1) if g_("ni", y) is not None and g_("eq", y) and g_("eq", y) > 0)))
        d = pd.DataFrame(rows)
        if d.empty:
            return d
        pos = d[d["ey"] > 0].copy()
        pos["magic"] = pos["ey"].rank(ascending=False) + pos["roa"].rank(ascending=False)
        return d.merge(pos[["t", "magic"]], on="t", how="left")
    rebal = []
    for Y in range(2010, y_last + 2):
        k = Cl.index.searchsorted(pd.Timestamp(f"{Y}-05-01"))
        if 1 <= k < len(Cl.index):
            rebal.append((Y, k))
    picks = {}
    for Y, k in rebal:
        d = rank_year(Y, Cl.index[k - 1])
        if d.empty:
            continue
        mg = d.dropna(subset=["magic"]).sort_values("magic")
        picks[Y] = {"모든 대·중형 (같은 비중)": list(d["t"]),
                    "마법공식 상위 30": list(mg["t"][:n_hold]),
                    "FCF 수익률 상위 30": list(d[d["fcf"] > 0].sort_values("fcf", ascending=False)["t"][:n_hold]),
                    "이익수익률(낮은 PER) 상위 30": list(d[d["pe"] > 0].sort_values("pe", ascending=False)["t"][:n_hold]),
                    "마법공식 상위 30 · 1·2단계만": list(mg[mg["stg"].isin([1, 2])]["t"][:n_hold]),
                    "마법공식 상위 30 · 2단계만": list(mg[mg["stg"] == 2]["t"][:n_hold]),
                    "마법공식 상위 30 · 4단계 되면 팔고 현금": list(mg["t"][:n_hold])}
        pg = d[(d["gr"] >= 0.05) & (d["peg"] > 0)].sort_values("peg")
        ly = d[(d["gr"] >= 0.15) & (d["gr"] <= 0.5) & (d["peg"] <= 1) & ~d["inv_bad"] & ~(d["de"] > 0.5)].sort_values("peg")
        picks[Y].update({"[린치] PEG 낮은 30 (성장 5%+)": list(pg["t"][:n_hold]),
                         "[린치] 종합 (성장 15~50% · PEG≤1 · 부채 적음 · 재고 정상)": list(ly["t"][:n_hold]),
                         "[린치] 종합 · 2단계만": list(ly[ly["stg"] == 2]["t"][:n_hold]),
                         "[린치] 린치 비율 2 이상": list(d[d["lyn"] >= 2].sort_values("lyn", ascending=False)["t"][:n_hold])})
        gd = d[(d["pe2"] > 0) & (d["pe2"] <= 15) & (d["pb"] > 0) & (d["pe2"] * d["pb"] <= 22.5) & ~(d["cr"] < 2) & d["cr"].notna()
               & (d["nloss"] == 0) & (d["nyrs"] >= 3)].assign(gx=lambda x: x["pe2"] * x["pb"]).sort_values("gx")
        gn = d[(d["pe2"] > 0) & (d["pb"] > 0) & (d["pe2"] * d["pb"] <= 22.5)].assign(gx=lambda x: x["pe2"] * x["pb"]).sort_values("gx")
        bq = d[(d["roe_min"] >= 0.15) & (d["roe_n"] >= 3) & (d["nloss"] == 0) & ~(d["de"] > 0.5) & (d["fcf"] > 0)]
        picks[Y].update({"[그레이엄] 방어적 투자자 (PER≤15·PER×PBR≤22.5·유동비율≥2·적자 없음)": list(gd["t"][:n_hold]),
                         "[그레이엄] 그레이엄 수보다 싼 30 (PER×PBR 낮은 순)": list(gn["t"][:n_hold]),
                         "[버핏] 우량 (ROE 15%+ 꾸준·부채 적음·적자 없음) · FCF 수익률 높은 30": list(bq.sort_values("fcf", ascending=False)["t"][:n_hold]),
                         "[버핏] 우량 · FCF 수익률 4%+만": list(bq[bq["fcf"] >= 0.04].sort_values("fcf", ascending=False)["t"][:n_hold]),
                         "[버핏] 우량 · FCF 높은 30 · 2단계만": list(bq[bq["stg"] == 2].sort_values("fcf", ascending=False)["t"][:n_hold])})
        print(f"  [가치] {Y}년 린치 종합 {len(ly)}개 · PEG 후보 {len(pg)}개 · 그레이엄 방어적 {len(gd)}개 · 버핏 우량 {len(bq)}개")
        print(f"  [가치] {Y}년 5월: 후보 {len(d)}개 · 마법공식 상위 5 {list(mg['t'][:5])}")
    if not picks:
        print("  [가치] 고를 종목이 없음 → 건너뜀"); return []
    idx = Cl.index
    starts = [k for Y, k in rebal if Y in picks]
    plist = [(Y, k) for Y, k in rebal if Y in picks]
    def run(name):
        sell4 = name.endswith("현금")
        eq, val = {}, 100.0
        for n_, (Y, k) in enumerate(plist):
            k2 = plist[n_ + 1][1] if n_ + 1 < len(plist) else len(idx) - 1
            ts = [t for t in picks[Y][name] if Cl.iloc[k][t] > 0]
            if not ts:
                for jj in range(k, k2 + 1):
                    eq[idx[jj]] = val
                continue
            sh = {t: val / len(ts) / Cl.iloc[k][t] for t in ts}
            last = {t: Cl.iloc[k][t] for t in ts}
            cash = 0.0
            for jj in range(k, k2 + 1):
                for t in list(sh):
                    px = Cl.iloc[jj][t]
                    if px > 0:
                        last[t] = px
                    if sell4 and jj > k and jj < k2 and Stg.iloc[jj][t] == 4:
                        o_ = Op.iloc[jj + 1][t]
                        cash += sh.pop(t) * (o_ if o_ > 0 else last[t])
                eq[idx[jj]] = cash + sum(sh[t] * last[t] for t in sh)
            val = eq[idx[k2]]
        return pd.Series(eq).sort_index()
    out = {}
    for name in picks[next(iter(picks))]:
        try:
            out[name] = run(name)
        except Exception as ex:
            print(f"  [가치] {name} 계산 실패: {ex}")
    e0 = idx[starts[0]]
    for b in ("SPY", "QQQ"):
        if b in dfs:
            s_ = dfs[b]["Close"].reindex(idx, method="ffill")
            out[f"{b} 그냥 보유"] = (s_ / s_.loc[e0] * 100)[idx >= e0]
    VALUE_CURVES.clear(); VALUE_CURVES.update(out)
    spy = out.get("SPY 그냥 보유")
    rows = []
    for name, eq in out.items():
        c = stats_curve(eq)
        a, b = stats_curve(eq[eq.index < pd.Timestamp("2018-05-01")]), stats_curve(eq[eq.index >= pd.Timestamp("2018-05-01")])
        win = ""
        if spy is not None and not name.startswith("SPY"):
            ks = [idx[k] for k in starts] + [idx[-1]]
            r1 = [eq.asof(ks[i + 1]) / eq.asof(ks[i]) - spy.asof(ks[i + 1]) / spy.asof(ks[i]) for i in range(len(ks) - 1)]
            win = f" · SPY보다 나은 해 {sum(x > 0 for x in r1)}/{len(r1)}"
        e1 = eq[eq.diff().fillna(0) != 0]
        sw = ""
        if spy is not None and len(e1) and e1.index[0] > eq.index[0] + pd.Timedelta(days=200):
            sw = f" · (첫 매수 {e1.index[0].date()}부터) 같은 기간 이 전략 {f_(stats_curve(eq[eq.index >= e1.index[0]]).get('cagr'))}% vs SPY {f_(stats_curve(spy[spy.index >= e1.index[0]]).get('cagr'))}%"
        print(f"  [가치] {name}: 연평균 {f_(c.get('cagr'))}% · 최대낙폭 {f_(c.get('mdd'))}% · 2010~2018 {f_(a.get('cagr'))}% · 2018~ {f_(b.get('cagr'))}%{win}{sw}")
        rows.append(curve_row(f"[가치] {name}", "SEC 재무 · 매년 5월 교체", eq))
    Y = max(picks)
    d = rank_year(Y + 1 if Y + 1 <= y_last + 1 else Y, idx[-1])
    if not d.empty:
        mg = d.dropna(subset=["magic"]).sort_values("magic").head(20)
        ly = d[(d["gr"] >= 0.15) & (d["gr"] <= 0.5) & (d["peg"] <= 1) & ~d["inv_bad"] & ~(d["de"] > 0.5)].sort_values("peg").head(20)
        print("  [가치] 지금 린치 종합 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · PEG {r.peg:.2f} · 성장 {r.gr * 100:.0f}%)" for r in ly.itertuples()))
        bq = d[(d["roe_min"] >= 0.15) & (d["roe_n"] >= 3) & (d["nloss"] == 0) & ~(d["de"] > 0.5) & (d["fcf"] > 0)].sort_values("fcf", ascending=False).head(20)
        print("  [가치] 지금 버핏 우량 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · FCF {r.fcf * 100:.1f}% · 최저 ROE {r.roe_min * 100:.0f}%)" for r in bq.itertuples()))
        gd = d[(d["pe2"] > 0) & (d["pe2"] <= 15) & (d["pb"] > 0) & (d["pe2"] * d["pb"] <= 22.5) & ~(d["cr"] < 2) & d["cr"].notna() & (d["nloss"] == 0)].sort_values("pe2").head(20)
        print("  [가치] 지금 그레이엄 방어적 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · PER {r.pe2:.1f} · PBR {r.pb:.1f})" for r in gd.itertuples()))
        print("  [가치] 지금 마법공식 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · 이익수익률 {r.ey * 100:.0f}%)" for r in mg.itertuples()))
    return rows


def _french_table(text):
    """케네스 프렌치 CSV의 첫 표(월별 · 가치가중)를 DataFrame으로 (% 수익률 → 소수)"""
    import re
    lines = text.splitlines()
    i = next(k for k, l in enumerate(lines) if re.match(r"^\s*\d{6}\s*,", l))
    head = [h.strip() for h in lines[i - 1].split(",")]
    rows = []
    for l in lines[i:]:
        if not re.match(r"^\s*\d{6}\s*,", l):
            break
        rows.append([x.strip() for x in l.split(",")])
    df = pd.DataFrame([r[1:] for r in rows], columns=head[1:len(rows[0])], index=pd.to_datetime([r[0] for r in rows], format="%Y%m"))
    return df.apply(pd.to_numeric, errors="coerce").replace([-99.99, -999], np.nan) / 100


def french_study():
    """케네스 프렌치 데이터 라이브러리(1926년~, 상장폐지 종목 포함 · 생존 편향 없음)로 가치·수익성(우량)·모멘텀(추세)·크기 효과를 100년 동안 확인"""
    import io, zipfile, requests
    base = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
    def get(name):
        r = requests.get(base + name, timeout=60, headers={"User-Agent": "Mozilla/5.0 (research backtest)"})
        r.raise_for_status()
        z = zipfile.ZipFile(io.BytesIO(r.content))
        return _french_table(z.read(z.namelist()[0]).decode("latin-1"))
    ff = get("F-F_Research_Data_Factors_CSV.zip")
    mkt = (ff["Mkt-RF"] + ff["RF"]).rename("시장 전체")
    sets = {"가치(장부가/시가)": ("Portfolios_Formed_on_BE-ME_CSV.zip", "Hi 10", "Lo 10", "싼 10%", "비싼 10%"),
            "수익성(영업이익/자본 · 버핏식 우량)": ("Portfolios_Formed_on_OP_CSV.zip", "Hi 10", "Lo 10", "수익성 높은 10%", "낮은 10%"),
            "모멘텀(지난 12개월 · 추세)": ("10_Portfolios_Prior_12_2_CSV.zip", "Hi PRIOR", "Lo PRIOR", "많이 오른 10%", "많이 내린 10%"),
            "크기(시가총액)": ("Portfolios_Formed_on_ME_CSV.zip", "Lo 10", "Hi 10", "가장 작은 10%", "가장 큰 10%")}
    S_ = {}
    for nm, (fn_, a, b, la, lb) in sets.items():
        try:
            t = get(fn_)
            S_[f"{nm} · {la}"], S_[f"{nm} · {lb}"] = t[a], t[b]
        except Exception as ex:
            print(f"  [100년] {nm} 받기 실패: {ex}")
    hv, hm = S_.get("가치(장부가/시가) · 싼 10%"), S_.get("모멘텀(지난 12개월 · 추세) · 많이 오른 10%")
    if hv is not None and hm is not None:
        S_["가치 싼 10% + 모멘텀 오른 10% 반반 (매달 맞춤)"] = pd.concat([hv, hm], axis=1).dropna().mean(axis=1)
    S_["시장 전체"] = mkt
    eras = [("1927~1962", "1927-01", "1962-12"), ("1963~1999", "1963-01", "1999-12"), ("2000~2009", "2000-01", "2009-12"), ("2010~", "2010-01", "2100-12")]
    def st(r):
        r = r.dropna()
        if len(r) < 24:
            return None, None
        eq = (1 + r).cumprod()
        return ((eq.iloc[-1]) ** (12 / len(r)) - 1) * 100, (eq / eq.cummax() - 1).min() * 100
    for nm, r in S_.items():
        c, m = st(r)
        parts = []
        for en, a, b in eras:
            ce, _ = st(r[(r.index >= a) & (r.index <= b)])
            parts.append(f"{en} {f_(ce)}%")
        print(f"  [100년] {nm} ({r.dropna().index[0].year}~): 연평균 {f_(c)}% · 최대낙폭 {f_(m)}% · " + " · ".join(parts))
    return []


def fred_series(sid):
    """FRED(미국 연준 경제 데이터) 일별 시계열 (키 없이 CSV)"""
    import io, requests
    for k in range(3):                           # FRED가 가끔 느려서 3번까지 다시 시도
        try:
            r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", timeout=120, headers={"User-Agent": "Mozilla/5.0 (research backtest)"})
            r.raise_for_status(); break
        except Exception:
            if k == 2:
                raise
            time.sleep(10)
    d = pd.read_csv(io.StringIO(r.text))
    d.columns = ["date", "v"]
    return pd.Series(pd.to_numeric(d["v"], errors="coerce").values, index=pd.to_datetime(d["date"])).dropna()


def macro_study(dfs, cal, market, base_run, ms0):
    """공포 지수(VIX)·신용 스프레드(하이일드 회사채 - 국채, FRED)가 와인스테인 규칙과 어울리는지:
       ① VIX 높을 때 QQQ를 산 뒤 수익 ② QQQ 사고팔기: 와인스테인(시장 4단계면 현금)에 VIX 바닥 재매수·신용 스프레드 경고를 섞으면
       ③ 개별주 신호를 낸 주의 VIX·신용 스프레드에 따라 성과가 다른가"""
    if "^VIX" not in dfs or "QQQ" not in dfs:
        print("  [공포 지표] VIX·QQQ 데이터 없음 → 건너뜀"); return []
    vix = dfs["^VIX"]["Close"].reindex(cal, method="ffill")
    qo, qc = dfs["QQQ"]["Open"].reindex(cal, method="ffill"), dfs["QQQ"]["Close"].reindex(cal, method="ffill")
    mk = market.reindex(cal, method="ffill").shift(1)                     # 지난주 판단으로 이번 주 행동
    hy, hy_nm = None, ""
    if "HYG" in dfs and "IEF" in dfs:                # FRED는 GitHub 서버에서 자주 막혀서 ETF 비율로: 하이일드÷국채가 26주 평균보다 3% 넘게 낮으면 경고
        hy = (dfs["HYG"]["Close"] / dfs["IEF"]["Close"].reindex(dfs["HYG"].index, method="ffill")).reindex(cal, method="ffill")
        hy_nm = "신용 시장(HYG÷IEF)"
    if hy is not None:
        widen = (hy < hy.rolling(26).mean() * 0.97)
        print(f"  [공포 지표] {hy_nm}: 지금 {hy.iloc[-1]:.3f} · 26주 평균 {hy.rolling(26).mean().iloc[-1]:.3f} · 경고(26주 평균보다 3% 넘게 낮음) 비율 {widen.mean() * 100:.0f}%")
    print(f"  [공포 지표] VIX 지금 {vix.iloc[-1]:.1f} · 52주 최고 {vix.iloc[-52:].max():.1f}")
    # ① VIX 높을 때 QQQ 매수 뒤
    c, o = qc.values, qo.values
    def fwd(lab, idx):
        rows, last = [], -99
        for i in idx:
            if i - last < 13 or i + 53 >= len(cal):
                continue
            last = i; e = o[i + 1]
            rows.append({h: c[i + h] / e - 1 for h in (13, 26, 52)} | {"dd": np.nanmin(c[i + 1:i + 14]) / e - 1})
        if not rows:
            print(f"  [공포 지표] {lab}: 0건"); return
        d = pd.DataFrame(rows)
        print(f"  [공포 지표] {lab}: {len(d)}건 · " + " · ".join(f"{h}주 뒤 평균 {d[h].mean() * 100:+.1f}% (오른 비율 {(d[h] > 0).mean() * 100:.0f}%)" for h in (13, 26, 52))
              + f" · 13주 안 추가 하락 평균 {d['dd'].mean() * 100:.1f}%")
    v = vix.values; m4 = vix.rolling(4).max().values; mkv = mk.values
    allw = np.arange(len(cal))
    fwd("QQQ 아무 주에나", allw[::4])
    for th in (25, 30, 40):
        fwd(f"QQQ · VIX {th} 이상인 주", np.where(v >= th)[0])
    peak = (m4 >= 35) & (v <= m4 * 0.8)
    fwd("QQQ · VIX 35+ 찍고 20% 내려온 주 (공포 정점 지남)", np.where(peak)[0])
    fwd("QQQ · VIX 30+ · 시장 4단계", np.where((v >= 30) & (mkv == 4))[0])
    fwd("QQQ · VIX 30+ · 시장 4단계 아님", np.where((v >= 30) & (mkv != 4))[0])
    if hy is not None:
        fwd(f"QQQ · {hy_nm} 경고 중", np.where(widen.values)[0])
    # ② QQQ 사고팔기
    def sim(name, inpos):
        eq, sh, cash, n_in = [], 0.0, 100.0, 0
        for i in range(len(cal)):
            want = bool(inpos[i])
            if want and sh == 0 and o[i] > 0:
                sh, cash = cash / o[i], 0.0
            elif not want and sh > 0 and o[i] > 0:
                cash, sh = sh * o[i], 0.0
            n_in += want
            eq.append(cash + sh * c[i])
        e = pd.Series(eq, index=cal)
        st = stats_curve(e)
        yr = e.resample("YE").last().pct_change() * 100
        g = lambda y: yr.get(pd.Timestamp(f"{y}-12-31"), np.nan)
        print(f"  [공포 지표] QQQ {name}: 연평균 {f_(st.get('cagr'))}% · 최대낙폭 {f_(st.get('mdd'))}% · 보유 {n_in / len(cal) * 100:.0f}% · "
              f"2008 {f_(g(2008))}% · 2020 {f_(g(2020))}% · 2022 {f_(g(2022))}%")
    hold = np.ones(len(cal), bool)
    w4 = mkv != 4
    sim("그냥 보유", hold)
    sim("와인스테인 (시장 4단계면 현금)", w4)
    re_ = w4.copy(); k_end = -1
    for i in range(len(cal)):
        if peak[i - 1] if i > 0 else False:
            k_end = i + 26
        if i <= k_end:
            re_[i] = True
    sim("와인스테인 + VIX 공포 정점 지나면 26주 다시 보유", re_)
    if hy is not None:
        wv = np.r_[False, widen.values[:-1]]
        sim(f"{hy_nm} 경고면 현금", ~wv)
        sim(f"와인스테인 + {hy_nm} 경고면 현금", w4 & ~wv)
        sim(f"와인스테인 + {hy_nm} 경고면 현금 + VIX 정점 재매수", (w4 & ~wv) | (re_ & ~w4))
    # ③ 개별주 신호와 VIX·스프레드
    sig0 = base_run[0]
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    sv = np.array([vix.asof(d) for d in sig0["sig_date"]], dtype=float)
    hi = sig0["score"].values >= ms0
    for lab, m in (("VIX 15 미만", sv < 15), ("VIX 15~25", (sv >= 15) & (sv < 25)), ("VIX 25~35", (sv >= 25) & (sv < 35)), ("VIX 35 이상", sv >= 35)):
        a, b = stats_trades(sig0[m & nd]), stats_trades(sig0[m & nd & hi])
        print(f"  [공포 지표] 개별주 신호 · {lab}: 모든 신호 {a.get('n', 0)}건 평균 {f_(a.get('avgR'))}R 승률 {f_(a.get('win'))}% · {ms0}점+ {b.get('n', 0)}건 평균 {f_(b.get('avgR'))}R 승률 {f_(b.get('win'))}%")
    if hy is not None:
        sw = np.array([bool(widen.asof(d)) if pd.notna(widen.asof(d)) else False for d in sig0["sig_date"]])
        for lab, m in ((f"{hy_nm} 경고 중", sw), (f"{hy_nm} 정상", ~sw)):
            a, b = stats_trades(sig0[m & nd]), stats_trades(sig0[m & nd & hi])
            print(f"  [공포 지표] 개별주 신호 · {lab}: 모든 신호 {a.get('n', 0)}건 평균 {f_(a.get('avgR'))}R 승률 {f_(a.get('win'))}% · {ms0}점+ {b.get('n', 0)}건 평균 {f_(b.get('avgR'))}R 승률 {f_(b.get('win'))}%")
    return []


def index_long_study():
    """와인스테인 시장 단계 규칙을 지수로 오래 확인 (S&P500 1928년~ · 나스닥 1971년~). 지수는 상장폐지 문제 없음.
       가격 지수라 배당(S&P 연 2~4%)은 빠지고, 현금 이자도 0으로 둠 (두 효과가 어느 정도 상쇄)"""
    import yfinance as yf
    for tk, nm, st0 in (("^GSPC", "S&P500", "1927-12-01"), ("^IXIC", "나스닥", "1971-02-01")):
        try:
            d = yf.download(tk, start=st0, interval="1wk", auto_adjust=False, progress=False)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            d = d[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
        except Exception as ex:
            print(f"  [긴 기간] {nm} 받기 실패: {ex}"); continue
        if len(d) < 200:
            print(f"  [긴 기간] {nm} 데이터 부족 ({len(d)}주)"); continue
        f = S.indicators(d)
        stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).shift(1).values      # 지난주 판단 → 이번 주 행동
        c = f["close"].values
        ret = np.r_[0, c[1:] / c[:-1] - 1]
        idx = f.index
        def run(lab, inpos):
            eq = np.cumprod(1 + np.where(inpos, ret, 0.0))
            e = pd.Series(eq, index=idx)
            e = e[idx >= idx[60]]
            st = stats_curve(e)
            eras = [("~1949", None, "1949-12-31"), ("1950~1979", "1950-01-01", "1979-12-31"), ("1980~1999", "1980-01-01", "1999-12-31"),
                    ("2000~2009", "2000-01-01", "2009-12-31"), ("2010~", "2010-01-01", None)]
            parts = []
            for en, a, b in eras:
                m = np.ones(len(e), bool)
                if a: m &= e.index >= pd.Timestamp(a)
                if b: m &= e.index <= pd.Timestamp(b)
                if m.sum() > 52:
                    parts.append(f"{en} {f_(stats_curve(e[m]).get('cagr'))}% (낙폭 {f_(stats_curve(e[m]).get('mdd'))}%)")
            print(f"  [긴 기간] {nm} {lab} ({e.index[0].year}~): 연평균 {f_(st.get('cagr'))}% · 최대낙폭 {f_(st.get('mdd'))}% · 보유 {np.mean(inpos[60:]) * 100:.0f}% · " + " · ".join(parts))
        run("그냥 보유", np.ones(len(c), bool))
        run("4단계면 현금 (지금 규칙)", stg != 4)
        run("2단계일 때만 보유", stg == 2)
        run("3·4단계면 현금", ~np.isin(stg, [3, 4]))
    return []


def threshold_study(frames, cal, base_run, mp, fill, msmall, capmap, n=8, levels=(70, 72, 75, 78, 80, 85)):
    """매수 점수 기준(70~85점)을 흔들기(시작 주 무작위 + 점수 ±3 흔들기)로 비교 · 80점과 비교해 나은 횟수도 셈"""
    sig0 = base_run[0]
    rng = np.random.default_rng(41)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows, res = [], {}
    for ms in levels:
        e_, t_ = run_portfolio(sig0, frames, cal, ms, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[점수 기준] {ms}점 이상 매수", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 200:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sig0[sig0["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[ms] = (cg, md)
    base = res.get(80, ([], []))[0]
    for (ms, (cg, md)), r_ in zip(res.items(), rows):
        win = sum(1 for a, b in zip(cg, base) if a > b) if ms != 80 else None
        print(f"  [점수 기준] {ms}점 이상: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · {r_['desc']} | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · "
              f"낙폭 중앙값 {f_(np.nanmedian(md))}% (가장 깊은 {f_(np.nanmin(md))}%)" + (f" · 80점보다 나은 횟수 {win}/{min(len(cg), len(base))}" if win is not None else ""))
    return rows


def chop_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=8):
    """'30주선 왕복': 신호 전 2년(104주) 동안 주봉 종가가 30주선 위아래로 오간 횟수. 자주 오간 종목의 돌파·풀백 성과가 나쁜지 보고
       감점·제외 시안을 흔들기로 비교"""
    for t, f in frames.items():
        if "x30" in f:
            continue
        up = (f["close"] > f["ma30"]).astype(float).where(f["ma30"].notna())
        f["x30"] = (up.diff().abs() == 1).astype(float).rolling(104, min_periods=78).sum()
    sig0 = base_run[0]
    xs = np.array([frames[t]["x30"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    ok = ~np.isnan(xs)
    q1, q2 = np.nanpercentile(xs[ok & nd], [33, 67])
    print(f"  [30주선 왕복] 2년 왕복 횟수 하위 1/3 ≤ {q1:.0f}번 · 상위 1/3 ≥ {q2:.0f}번 (중앙값 {np.nanmedian(xs[ok & nd]):.0f}번)")
    hi80 = sig0["score"].values >= ms0
    for lab, m in ((f"적게 왕복 (≤{q1:.0f}번)", xs <= q1), (f"중간 ({q1:.0f}~{q2:.0f}번)", (xs > q1) & (xs < q2)), (f"자주 왕복 (≥{q2:.0f}번)", xs >= q2)):
        for nm, mm in (("모든 신호", m & nd & ok), (f"{ms0}점+", m & nd & ok & hi80)):
            st = stats_trades(sig0[mm])
            print(f"  [30주선 왕복] {nm} · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for tk in ("ATR", "FTV", "EG", "BRK-B", "MOH", "POOL"):
        if tk in frames:
            v = frames[tk]["x30"].dropna()
            print(f"  [30주선 왕복] {tk} 지금 2년 왕복 {v.iloc[-1]:.0f}번" if len(v) else f"  [30주선 왕복] {tk} 자료 부족")
    hit = (xs >= q2) & ok
    variants = [("지금", sig0), (f"자주 왕복(≥{q2:.0f}번) -10점", sig0.assign(score=np.clip(sig0["score"].values - np.where(hit, 10, 0), 0, 100))),
                (f"자주 왕복(≥{q2:.0f}번) 안 삼", sig0[~hit]), (f"적게 왕복(≤{q1:.0f}번) +5점", sig0.assign(score=np.clip(sig0["score"].values + np.where((xs <= q1) & ok, 5, 0), 0, 100)))]
    rng = np.random.default_rng(37)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[30주선 왕복] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 200:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [30주선 왕복] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def sector_conc_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, secmap, n=8):
    """업종 분산 vs 강한 업종 집중: 지금(제한 없음) / 업종당 최대 1·2종목 / 그 주 업종 ETF RS 상위 2·3개 업종 종목만 / 상위 3개 + 업종당 최대 3.
       흔들기 n번(시작 주·순서)으로 중앙값 비교"""
    sig0 = base_run[0]
    rep = {}
    for t, f in frames.items():                     # 업종마다 대표 종목의 업종 ETF RS(sec_rs)
        sc_ = secmap.get(t)
        if sc_ and sc_ not in rep and "sec_rs" in f and f["sec_rs"].notna().sum() > 100:
            rep[sc_] = f["sec_rs"]
    R = pd.DataFrame(rep).reindex(cal, method="ffill")
    rank = R.rank(axis=1, ascending=False)
    rk = np.array([rank[secmap.get(t)].asof(d) if secmap.get(t) in rank else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    for lab, m in (("업종 RS 1~2위", rk <= 2), ("업종 RS 3~5위", (rk >= 3) & (rk <= 5)), ("업종 RS 6위 이하", rk >= 6)):
        st = stats_trades(sig0[m & nd])
        print(f"  [업종 집중] 신호 · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    variants = [("지금 (업종 제한 없음)", sig0, None), ("분산: 업종당 최대 2종목", sig0, 2), ("분산: 업종당 최대 1종목", sig0, 1),
                ("집중: 업종 RS 상위 3개 업종만", sig0[rk <= 3], None), ("집중: 업종 RS 상위 2개 업종만", sig0[rk <= 2], None),
                ("집중: 상위 3개 업종 + 업종당 최대 3종목", sig0[rk <= 3], 3)]
    rng = np.random.default_rng(23)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg, msec in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, max_sector=msec, secmap=secmap if msec else None)
        rows.append(curve_row(f"[업종 집중] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk", max_sector=msec, secmap=secmap if msec else None)
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [업종 집중] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 · 2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def inverse_study(dfs, cal, start):
    """인버스(PSQ) 비교. PSQ 주간 수익 ≈ -QQQ 주간 수익(실제는 매일 리셋이라 횡보장에선 더 손해, 비용 연 0.95% 반영).
       그냥 보유 / 4단계면 현금(지금) / 4단계면 PSQ 50%·100% / 반등 실패·4단계면 PSQ 100% → 주봉 종가 30주선 위면 QQQ 복귀.
       이번 주 종가로 정하고 다음 주 수익부터 반영."""
    flat = S.CFG["flat_pct"]
    if "QQQ" not in dfs:
        return
    f = S.indicators(dfs["QQQ"])
    stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
    f = f.reindex(cal, method="ffill"); stg = stg.reindex(cal, method="ffill")
    o, h, c, ma, sl = f["open"].values, f["high"].values, f["close"].values, f["ma30"].values, f["slope"].values
    st4 = (stg == 4).values
    below = c < ma
    fail = (sl <= flat) & np.r_[False, below[:-1]] & (h >= ma * 0.99) & below & (c < o)
    ret = pd.Series(c, index=cal).pct_change().fillna(0).values
    fee = 0.0095 / 52
    def run(rule):
        pos, eq, wk_inv = 1.0, [1.0], 0
        for k in range(1, len(cal)):
            r = pos * ret[k] if pos >= 0 else (-pos) * (-ret[k] - fee)
            eq.append(eq[-1] * (1 + r))
            if pos < 0:
                wk_inv += 1
            if rule == "hold":
                pos = 1.0
            elif rule == "cash":
                pos = 0.0 if st4[k] else 1.0
            elif rule in ("p50", "p100"):
                pos = (-0.5 if rule == "p50" else -1.0) if st4[k] else 1.0
            elif rule in ("fail", "fail50"):
                inv = -1.0 if rule == "fail" else -0.5
                if st4[k] or fail[k]:
                    pos = inv
                elif not below[k]:
                    pos = 1.0
        e = pd.Series(eq, index=cal) * 100
        return e[e.index >= pd.Timestamp(start)], wk_inv
    for nm, rule in (("그냥 보유", "hold"), ("4단계면 현금 (지금)", "cash"), ("4단계면 PSQ 50%", "p50"),
                     ("4단계면 PSQ 100%", "p100"), ("반등 실패·4단계면 PSQ 50% (30주선 위 복귀)", "fail50"),
                     ("반등 실패·4단계면 PSQ 100% (30주선 위 복귀)", "fail")):
        e, wi = run(rule)
        r_ = curve_row(f"[인버스] QQQ · {nm}", f"인버스 보유 {wi}주", e)
        y20 = (e.resample("YE").last().pct_change() * 100).get(pd.Timestamp("2020-12-31"), np.nan)
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2020 {f_(y20)}% · 2022 {f_(r_['y22'])}% · 최악의 해 {f_(r_['worst'])}% · {r_['desc']}")


def value_weinstein_compare(curves, w_eq):
    """같은 기간(가치 첫 리밸런스~) 와인스테인 시스템 vs 가치 전략, 그리고 50:50 섞기(4주마다 리밸런스)."""
    if not curves:
        print("  [가치 vs 와인스테인] 가치 곡선 없음 (SEC 데이터 실패?)")
        return
    t0 = min(e.dropna().index[0] for e in curves.values())
    w = w_eq.dropna(); w = w[w.index >= t0]
    def show(nm, e):
        e = e.dropna()
        a = stats_curve(e)
        b = stats_curve(e[e.index >= pd.Timestamp("2018-05-01")])
        print(f"  [가치 vs 와인스테인] {nm}: 연평균 {f_(a.get('cagr'))}% · 최대낙폭 {f_(a.get('mdd'))}% · 2018~ {f_(b.get('cagr'))}% "
              f"(낙폭 {f_(b.get('mdd'))}%) · 기간 {e.index[0].date()}~{e.index[-1].date()}")
    show("와인스테인 시스템", w)
    for nm, e in curves.items():
        e2 = e.reindex(w.index, method="ffill").dropna()
        show(nm, e2)
        if "그냥 보유" in nm:
            continue
        df = pd.concat([w, e2], axis=1).dropna()
        df.columns = ["w", "v"]
        r = df.pct_change().fillna(0).values
        ww, out = np.array([0.5, 0.5]), []
        for k in range(len(r)):
            ww = ww * (1 + r[k])
            out.append(ww.sum())
            if k % 4 == 3:
                ww = np.full(2, ww.sum() / 2)
        show(f"50:50 와인스테인 + {nm}", pd.Series(out, index=df.index) * 100)
    cr = pd.concat([w.pct_change()] + [curves[n].reindex(w.index, method="ffill").pct_change().rename(n) for n in curves], axis=1).dropna()
    if len(cr.columns) > 1:
        print("  [가치 vs 와인스테인] 주간 수익 상관계수: " + " · ".join(f"{n} {cr.iloc[:, 0].corr(cr[n]):.2f}" for n in cr.columns[1:]))


def index_exit_study(dfs, cal, start):
    """지수(QQQ·SPY) 매도 시점 비교: 그냥 보유 / 4단계면 현금(지금) / 30주선 아래 주봉 마감 즉시 매도 /
       30주선 평평·하락 중 아래에서 반등해 30주선(99%+)에 닿고 실패(음봉·종가 30주선 아래)하면 매도 (+4단계) /
       반등 실패에 절반·4단계에 전부. 재진입: 주봉 종가가 30주선 위이고 4단계 아님. 이번 주 종가로 정하고 다음 주 수익부터 반영(수수료 무시)"""
    flat = S.CFG["flat_pct"]
    rows = []
    for tk in ("QQQ", "SPY"):
        if tk not in dfs:
            continue
        f = S.indicators(dfs[tk])
        stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
        f["ma60"] = f["close"].rolling(60, min_periods=40).mean()
        f = f.reindex(cal, method="ffill"); stg = stg.reindex(cal, method="ffill")
        o, h, c, ma, sl = f["open"].values, f["high"].values, f["close"].values, f["ma30"].values, f["slope"].values
        st4 = (stg == 4).values
        below = c < ma
        below60 = c < f["ma60"].values
        fail = (sl <= flat) & np.r_[False, below[:-1]] & (h >= ma * 0.99) & below & (c < o)
        ret = pd.Series(c, index=cal).pct_change().fillna(0).values
        def run(rule):
            pos, w, sw, eq = 1.0, [], 0, [1.0]
            for k in range(1, len(cal)):
                eq.append(eq[-1] * (1 + pos * ret[k]))
                new = pos
                if rule == "hold":
                    new = 1.0
                elif rule == "st4":
                    new = 0.0 if st4[k] else 1.0
                elif rule == "below":
                    new = 0.0 if below[k] else 1.0
                elif rule == "fail":
                    if st4[k] or fail[k]:
                        new = 0.0
                    elif not below[k]:
                        new = 1.0
                elif rule == "half":
                    if st4[k]:
                        new = 0.0
                    elif fail[k]:
                        new = min(pos, 0.5)
                    elif not below[k]:
                        new = 1.0
                elif rule in ("b30h", "b30h60"):   # 30주선 아래 마감이면 절반, 반등 실패·4단계(b30h60은 60주선 아래 마감도)면 전부, 30주선 위 마감에 다시 전부
                    if st4[k] or fail[k] or (rule == "b30h60" and below60[k]):
                        new = 0.0
                    elif below[k]:
                        new = min(pos, 0.5)
                    else:
                        new = 1.0
                elif rule in ("f60h", "f60a", "f60r"):   # 반등 실패·4단계는 전부, 60주선 아래 주봉 마감이면 절반(f60h·f60r) 또는 전부(f60a)
                    if st4[k] or fail[k]:
                        new = 0.0
                    elif below60[k]:
                        new = min(pos, 0.0 if rule == "f60a" else 0.5)
                    elif pos == 0.5 and rule == "f60r":         # 60주선 위로 돌아오면 다시 전부
                        new = 1.0
                    elif not below[k]:                          # 그 외엔 30주선 위 마감에 다시 전부
                        new = 1.0
                if new != pos:
                    sw += 1
                pos = new
            e = pd.Series(eq, index=cal) * 100
            return e[e.index >= pd.Timestamp(start)], sw
        for nm, rule in (("그냥 보유", "hold"), ("4단계면 현금 (지금)", "st4"), ("30주선 아래 마감 즉시 매도", "below"),
                         ("30주선 반등 실패면 매도 (+4단계)", "fail"), ("반등 실패에 절반 · 4단계에 전부", "half"),
                         ("반등 실패 + 60주선 아래 마감이면 절반 (30주선 회복에 복귀)", "f60h"),
                         ("반등 실패 + 60주선 아래 마감이면 전부 (30주선 회복에 복귀)", "f60a"),
                         ("반등 실패 + 60주선 아래 마감이면 절반 (60주선 회복에 복귀)", "f60r"),
                         ("30주선 아래 마감 절반 · 반등 실패·4단계에 전부", "b30h"),
                         ("30주선 아래 마감 절반 · 반등 실패·4단계·60주선 아래에 전부", "b30h60")):
            e, sw = run(rule)
            yrs = max((e.index[-1] - e.index[0]).days / 365.25, 1)
            r_ = curve_row(f"[지수 매도] {tk} · {nm}", f"매매 {sw}번 (연 {sw / yrs:.1f}번)", e)
            rows.append(r_)
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · 최악의 해 {f_(r_['worst'])}% · {r_['desc']}")
        print(f"  [지수 매도] {tk} 반등 실패 신호가 나온 주: " + ", ".join(str(d.date()) for d in cal[fail & (cal >= pd.Timestamp(start))][:40]))
    return rows


def gate_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets, n=10):
    """덧셈 점수(80점+) vs '관문 → 셋업 → 순위': 관문(종목 1·2단계, 시장 4단계 아님, RS 0+, 이격 20% 이하, 손절폭 12% 이하)을
       모두 통과하고 셋업 A(26주+ 기저 돌파·거래량 2배) / B(2단계 첫·두번째 30주선 눌림) / C(큰 하락 뒤 회복 초기 돌파·첫 두 눌림) 중
       하나면 매수, 같은 주엔 RS 높은 순. 흔들기 n번(시작 주·순서)"""
    sig0 = base_run[0]
    add_setup_cols(frames)
    at = lambda col, dcol="sig_date": np.array([frames[t][col].asof(x) if t in frames and col in frames[t] else np.nan
                                                 for t, x in zip(sig0["ticker"], sig0[dcol])], dtype=float)
    st, mk, rs, ext, bl, pbn, rec = at("stage"), at("mkt"), at("rs"), at("ext"), at("base_len"), at("pb_n"), at("recov")
    evr = at("vr", "entry_date")
    stop_pct = ((sig0["entry"] - sig0["stop0"]) / sig0["entry"] * 100).values
    brk, pb = sig0["kind"].isin(["B12", "B2"]).values, (sig0["signal"] == "풀백").values
    gate = np.isin(st, [1, 2]) & (mk != 4) & (rs >= 0) & (ext <= 20) & (stop_pct <= 12)
    A = brk & (bl >= 26) & (evr >= 2)
    A15 = brk & (bl >= 26) & (evr >= 1.5)
    B = pb & (pbn <= 1)
    C = (rec == 1) & (brk | (pb & (pbn <= 1)))
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    for lab, m in (("관문 통과", gate), ("관문 · 셋업 A (기저 26주+ 돌파 · 거래량 2배)", gate & A), ("관문 · 셋업 B (첫·두번째 30주선 눌림)", gate & B),
                   ("관문 · 셋업 C (큰 하락 뒤 회복 초기)", gate & C), ("관문 · 셋업 A·B·C 중 하나", gate & (A | B | C)),
                   ("관문 · 셋업 없음", gate & ~(A | B | C)), ("관문 탈락", ~gate), (f"{ms0}점+", sig0["score"].values >= ms0),
                   (f"{ms0}점+ · 관문 탈락", (sig0["score"].values >= ms0) & ~gate)):
        s_ = stats_trades(sig0[m & nd])
        buckets.append((f"[관문·셋업] {lab}", s_))
        print(f"  [관문·셋업] {lab}: {s_.get('n', 0)}건 · 승률 {f_(s_.get('win'))}% · 평균 {f_(s_.get('avgR'))}R · 3R+ {f_(s_.get('big'))}% · 평균 수익 {f_(s_.get('ret'))}%")
    rsr = -np.nan_to_num(rs, nan=0.0)
    m5 = gate & ((A | B | C) | (sig0["score"].values >= ms0))
    variants = [("지금: 덧셈 점수 80점+", sig0, ms0, False),
                ("관문 + 셋업 A·B·C · RS 순", sig0[gate & (A | B | C)].assign(score=100.0, rk=rsr[gate & (A | B | C)]), 0, True),
                ("관문 + 셋업 (A는 거래량 1.5배) · RS 순", sig0[gate & (A15 | B | C)].assign(score=100.0, rk=rsr[gate & (A15 | B | C)]), 0, True),
                ("관문 + 80점+", sig0[gate], ms0, False),
                ("관문 + (셋업 또는 80점+) · 셋업 먼저", sig0[m5].assign(score=np.where((A | B | C)[m5], 100.0, sig0["score"].values[m5])), ms0, False)]
    rng = np.random.default_rng(19)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg, th, by_rs in variants:
        e_, t_ = run_portfolio(sg, frames, cal, th, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk" if by_rs else None)
        rows.append(curve_row(f"[관문·셋업] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 300:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            if by_rs:   # RS 순서는 유지하고 아주 작게만 흔듦
                sg2 = sg2.assign(rk=sg2["rk"] + r2.uniform(-0.5, 0.5, len(sg2)))
            else:
                sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, th, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [관문·셋업] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 · "
              f"~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% | 흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% "
              f"(하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def extended_study(frames, cal, start, base_run, ms0, mp, fill, msmall, capmap, buckets, n=8):
    """이격(30주선 대비 %)이 클 때 사도 되나: 2단계·대·중형·RS 0+ 종목이 52주 신고가로 주봉 마감한 주(8주에 한 번)를 매수 후보로 두고
       이격 구간별 성과, '이격 상관없이 산다' vs '이격 30/20/15% 넘으면 안 산다' 포트폴리오(남는 돈 QQQ) 비교. 손절은 돌파와 같은 매수가 -5%"""
    rows_ = []
    for t, f in frames.items():
        if capmap.get(t) not in ("대형", "중형"):
            continue
        c, ext, rs, st, upw = f["close"].values, f["ext"].values, f["rs"].values, f["stage"].values, f["ma_up_weeks"].values
        hi52 = f["close"].rolling(52, min_periods=40).max().values
        last = -99
        for i in np.where((f.index >= start) & (c >= hi52) & (st == 2) & (rs >= 0) & (upw > 0))[0]:
            if i - last < 8:
                continue
            tr = simulate_trade(f, i, "돌파")
            if tr is None:
                continue
            last = i
            ent, ex, e, px, R, wk, why, s0 = tr
            rows_.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0, R=R,
                              ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why, score=100.0, signal="돌파",
                              stage_label="2단계", dup=False, kind="NH", ext=float(ext[i])))
    d = pd.DataFrame(rows_)
    if d.empty:
        return []
    for lo, hi in ((0, 10), (10, 15), (15, 20), (20, 30), (30, 50), (50, 999)):
        m = (d["ext"] >= lo) & (d["ext"] < hi)
        st = stats_trades(d[m])
        buckets.append((f"[이격] 신고가 매수 · 30주선 +{lo}~{hi if hi < 999 else ''}%", st))
        print(f"  [이격] 신고가 매수 · 30주선 +{lo}~{hi if hi < 999 else ''}%: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · "
              f"평균 수익 {f_(st.get('ret'))}% · 3R+ {f_(st.get('big'))}% · 평균 보유 {f_(st.get('weeks'), 0)}주")
    rng = np.random.default_rng(17)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg in (("신고가 · 이격 상관없이 삼", d), ("신고가 · 이격 30% 넘으면 안 삼", d[d["ext"] < 30]),
                   ("신고가 · 이격 20% 넘으면 안 삼", d[d["ext"] < 20]), ("신고가 · 이격 15% 넘으면 안 삼", d[d["ext"] < 15]),
                   ("지금 앱 (80점+, 이격 20%+ 감점)", base_run[0])):
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[이격] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0 if nm.startswith("지금") else 0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [이격] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def setup_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets, n=12):
    """정석 셋업 확인: 2단계 몇 번째 30주선 눌림인지(첫 눌림 vs 3번째+), 2단계 나이(30주선 상승 주수),
       큰 하락(-40%+) 뒤 첫 2단계(회복 초기), 업종 1단계 vs 2단계. 점수 가감 시안을 흔들기 n번으로 비교"""
    sig0 = base_run[0]
    add_setup_cols(frames)
    at = lambda col: np.array([frames[t][col].asof(x) if t in frames else np.nan for t, x in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    pbn, upw, rec, ss = at("pb_n"), at("ma_up_weeks"), at("recov"), at("sec_stage")
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    pb = (sig0["signal"] == "풀백").values
    brk = sig0["kind"].isin(["B12", "B2"]).values
    sc = sig0["score"].values
    def line(lab, m):
        st = stats_trades(sig0[m & nd])
        buckets.append((f"[정석 셋업] {lab}", st))
        print(f"  [정석 셋업] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for lab, m in (("첫 30주선 눌림", pbn == 0), ("2번째 눌림", pbn == 1), ("3번째 눌림", pbn == 2), ("4번째+ 눌림", pbn >= 3)):
        line(f"풀백 · {lab}", pb & m)
        line(f"풀백 · {lab} · {ms0}점+", pb & m & (sc >= ms0))
    for lo, hi in ((0, 13), (13, 26), (26, 52), (52, 78), (78, 999)):
        line(f"2단계 나이 {lo}~{hi if hi < 999 else ''}주 · 전체", (upw >= lo) & (upw < hi))
    line("큰 하락 뒤 회복 초기 · 돌파", brk & (rec == 1)); line("그 외 · 돌파", brk & (rec != 1))
    line("큰 하락 뒤 회복 초기 · 풀백", pb & (rec == 1)); line("그 외 · 풀백", pb & (rec != 1))
    line("큰 하락 뒤 회복 초기 · 첫·두번째 눌림", pb & (rec == 1) & (pbn <= 1))
    for k in (1, 2, 3):
        line(f"업종 {k}단계 · 전체", ss == k); line(f"업종 {k}단계 · {ms0}점+", (ss == k) & (sc >= ms0))
    adj = {"지금": np.zeros(len(sig0)),
           "첫 눌림 +10 · 4번째+ 눌림 -10": np.where(pb & (pbn == 0), 10, 0) + np.where(pb & (pbn >= 3), -10, 0),
           "큰 하락 뒤 회복 초기(돌파·첫 두 눌림) +8": np.where((rec == 1) & (brk | (pb & (pbn <= 1))), 8, 0),
           "업종 1단계도 2단계와 같은 점수(+4)": np.where(ss == 1, 4, 0),
           "셋 모두": np.where(pb & (pbn == 0), 10, 0) + np.where(pb & (pbn >= 3), -10, 0)
                     + np.where((rec == 1) & (brk | (pb & (pbn <= 1))), 8, 0) + np.where(ss == 1, 4, 0)}
    rng = np.random.default_rng(13)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, a in adj.items():
        sgA = sig0.assign(score=np.clip(sig0["score"].values + a, 0, 100))
        e_, t_ = run_portfolio(sgA, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[정석 셋업] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 300:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sgA[sgA["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [정석 셋업] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def gray_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets, n=12):
    """회색지대(60~79점) 매수: 점수대별 신호 성과, 회색지대가 된 이유별 성과, 매수 기준 점수별 포트폴리오(시작 주·순서 흔들어 n번)"""
    sig0 = base_run[0]
    d = sig0[~sig0["dup"]] if "dup" in sig0 else sig0
    at = lambda col, dcol: np.array([frames[t][col].asof(x) if t in frames else np.nan for t, x in zip(d["ticker"], d[dcol])], dtype=float)
    ext, rs, ss, vr = at("ext", "sig_date"), at("rs", "sig_date"), at("sec_stage", "sig_date"), at("vr", "entry_date")
    stop_pct = ((d["entry"] - d["stop0"]) / d["entry"] * 100).values
    sc = d["score"].values
    def line(lab, m):
        st = stats_trades(d[m])
        buckets.append((f"[회색지대] {lab}", st))
        print(f"  [회색지대] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for lo, hi in ((80, 101), (75, 80), (70, 75), (60, 70), (50, 60)):
        line(f"{lo}~{hi - 1 if hi < 101 else 100}점", (sc >= lo) & (sc < hi))
    g = (sc >= 60) & (sc < 80)
    for lab, m in (("과열 (30주선 +15% 넘음)", ext > 15), ("RS 0 미만", rs < 0), ("업종 2단계 아님", ss != 2),
                   ("돌파 주 거래량 1.5배 미만", d["kind"].isin(["B12", "B2"]).values & (vr < 1.5)), ("손절폭 10% 넘음", stop_pct > 10)):
        line(f"60~79점 · {lab}", g & m)
        line(f"80점+ · {lab}", (sc >= 80) & m)
    rows = []
    rng = np.random.default_rng(11)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    for th in (80, 75, 70, 60):
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 360:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sig0[sig0["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e_, _ = run_portfolio(sg2, frames, cal2, th, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e_["equity"])
            cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        if cg:
            cg, md = np.array(cg, float), np.array(md, float)
            print(f"  [회색지대 흔들기 {len(cg)}번] {th}점 이상 매수: 연평균 중앙값 {f_(np.nanmedian(cg))}% · 하위 10% {f_(np.nanpercentile(cg, 10))}% · "
                  f"상위 10% {f_(np.nanpercentile(cg, 90))}% · 최대낙폭 중앙값 {f_(np.nanmedian(md))}% · 나쁜 쪽 10% {f_(np.nanpercentile(md, 10))}%")
    for th in (80, 70, 60):                       # 개별주만 (남는 돈 현금)
        e_, t_ = run_portfolio(sig0, frames, cal, th, max_pos=mp, fill=None, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[회색지대] 개별주만 {th}점 이상 · 남는 돈 현금", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def swap_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    """자리가 꽉 찼을 때 '확실히 좋은' 새 신호면 가장 약한 보유 종목을 팔고 갈아타기.
       확실히 좋은 = 1→2단계 돌파 · 대·중형 · 기저 26주+ · RS 0+ · (돌파 주 거래량 2배+) · (업종이 최근 13주 안에 1→2단계로 전환). 반환: 곡선 표 행"""
    sig0 = base_run[0]
    at = lambda col, dcol: np.array([frames[t][col].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0[dcol])], dtype=float)
    evr, bl, rs, ss = at("vr", "entry_date"), at("base_len", "sig_date"), at("rs", "sig_date"), at("sec_stage", "sig_date")
    def sec_turn(t, d):
        f = frames.get(t)
        if f is None:
            return False
        x = f["sec_stage"].loc[:d].tail(14)
        return len(x) > 1 and x.iloc[-1] == 2 and (x.iloc[:-1] == 1).any()
    turn = np.array([sec_turn(t, d) for t, d in zip(sig0["ticker"], sig0["sig_date"])])
    b12 = (sig0["kind"] == "B12").values & (sig0["ticker"].map(capmap) != "소형").values & (bl >= 26) & (rs >= 0)
    grades = {"A급 + 업종 1→2 전환": b12 & (evr >= 2) & turn, "A급 (업종 조건 없음)": b12 & (evr >= 2),
              "A급 + 업종 전환 (거래량 조건 없음)": b12 & turn}
    for nm, m in grades.items():
        st = stats_trades(sig0[m & ~sig0["dup"].values])
        print(f"  [갈아타기 A급] 신호 · {nm}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    orig = {(r.ticker, r.entry_date): r.R for r in sig0.itertuples()}
    rows = []
    e0, t0 = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    rows.append(curve_row("[갈아타기 A급] 지금 (갈아타기 없음)", f"거래 {len(t0)}건", e0["equity"]))
    for gnm in grades:
        for mode, mlab in (("worst", "점수 가장 낮은 종목"), ("worst_r", "수익률 가장 낮은 종목"), ("weak", "약해진 종목만")):
            if gnm != "A급 + 업종 1→2 전환" and mode != "worst":
                continue
            sg = sig0.assign(rot_ok=grades[gnm])
            e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, rotate=mode, rot_min=0, fill=fill, max_small=msmall, caps=capmap)
            sw = t_[t_["why"] == "갈아타기"] if len(t_) else t_
            lost = [orig.get((r.ticker, r.entry_date), np.nan) for r in sw.itertuples()] if len(sw) else []
            got = t_[t_["entry_date"].isin(sw["exit_date"]) & (t_["why"] != "갈아타기")] if len(sw) else sw   # 갈아탄 주에 새로 산 종목 (근사)
            rows.append(curve_row(f"[갈아타기 A급] {gnm} 오면 {mlab} 팔기", f"갈아타기 {len(sw)}번 · 거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
            if len(sw):
                print(f"    판 종목: 판 시점 평균 {sw['R'].mean():.2f}R · 계속 들고 있었다면 평균 {np.nanmean(lost):.2f}R  |  그 주 새로 산 종목 평균 {got['R'].mean():.2f}R ({len(got)}건)")
    return rows


def robust_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=20):
    """경로 의존성 확인: 시작 주(0~52주 늦춤)와 같은 주 신호 순서(점수 ±3 흔들기)를 무작위로 바꿔 n번 돌린 연평균 분포. 반환: 표 행"""
    sig0 = base_run[0]
    cap = sig0["ticker"].map(capmap)
    evr = np.array([frames[t]["vr"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["entry_date"])], dtype=float)
    bl = np.array([frames[t]["base_len"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    rs = np.array([frames[t]["rs"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    a_ = sig0["kind"].isin(["B12", "B2"]).values & (cap != "소형").values & (bl >= 26) & (evr >= 2) & (rs >= 0)
    sets = [("지금", sig0, mp, None), ("대형만", sig0[cap == "대형"], mp, None), ("중형만", sig0[cap == "중형"], mp, None),
            ("A급 돌파만 · 4종목 · 25%", sig0[a_].assign(score=100.0), 4, 25)]
    rng = np.random.default_rng(7)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    old_w = BT["max_weight"]
    try:
        for nm, sg, mp_, mw in sets:
            t0 = time.time()
            BT["max_weight"] = mw or old_w
            cg, md = [], []
            for k, seed in plan:
                if time.time() - t0 > 480:                    # 한 묶음에 8분 넘으면 여기까지
                    break
                r2 = np.random.default_rng(seed)
                cal2 = cal[k:]
                sg2 = sg[sg["entry_date"] >= cal2[0]]
                sg2 = sg2.assign(rk=r2.random(len(sg2)))
                if mw is None:                                # A급은 모두 100점이라 순서만 무작위
                    sg2["score"] = np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100)
                e_, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp_, fill=fill, max_small=msmall, caps=capmap, order="rk")
                c_ = stats_curve(e_["equity"])
                cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
            cg, md = np.array(cg, float), np.array(md, float)
            if not len(cg):
                continue
            row = dict(name=nm, n=len(cg), med=np.nanmedian(cg), p10=np.nanpercentile(cg, 10), p90=np.nanpercentile(cg, 90),
                       mdd_med=np.nanmedian(md), mdd_p10=np.nanpercentile(md, 10))
            rows.append(row)
            print(f"  [흔들기 {len(cg)}번] {nm}: 연평균 중앙값 {f_(row['med'])}% · 하위 10% {f_(row['p10'])}% · 상위 10% {f_(row['p90'])}% · "
                  f"최대낙폭 중앙값 {f_(row['mdd_med'])}% · 나쁜 쪽 10% {f_(row['mdd_p10'])}%")
    finally:
        BT["max_weight"] = old_w
    return rows


def pit_size_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets):
    """크기를 '지금 속한 지수'가 아니라 신호 그 주의 거래대금(10주 평균) 순위로 나눔: 상위 20% 대형 · 20~50% 중형 · 하위 50% 소형.
       지금 대형인 종목 중 예전엔 작았다가 큰 종목(사후 선택)을 걸러 보기 위함. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    us = [t for t in frames if capmap.get(t) in ("대형", "중형", "소형")]
    DV = pd.concat({t: (frames[t]["close"] * frames[t]["vol"]).rolling(10).mean() for t in us}, axis=1).reindex(cal, method="ffill")
    P = DV.rank(axis=1, pct=True)
    lab = lambda p: np.where(p >= 0.8, "대형", np.where(p >= 0.5, "중형", np.where(np.isnan(p), "", "소형")))
    pa = np.array([P[t].asof(d) if t in P else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    s_all = sig0.assign(pit=lab(pa), cur=sig0["ticker"].map(capmap).fillna(""))
    d = s_all[~s_all["dup"]] if "dup" in s_all else s_all
    d = d[d["pit"] != ""]
    brk = d["kind"].isin(["B12", "B2"])
    def line(nm, m):
        m = m.fillna(False).astype(bool)
        st = stats_trades(d[m])
        buckets.append((f"[그때 크기] {nm}", st))
        print(f"  [그때 크기] {nm}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for cp in ("대형", "중형", "소형"):
        line(f"지금 기준 {cp}", d["cur"] == cp)
    for cp in ("대형", "중형", "소형"):
        line(f"그때 거래대금 기준 {cp}", d["pit"] == cp)
    for a in ("대형", "중형", "소형"):
        for b in ("대형", "중형", "소형"):
            line(f"지금 {a} · 그때 {b}", (d["cur"] == a) & (d["pit"] == b))
    for cp in ("대형", "중형", "소형"):
        line(f"그때 {cp} · 돌파", (d["pit"] == cp) & brk)
        line(f"그때 {cp} · {ms0}점+", (d["pit"] == cp) & (d["score"] >= ms0))
    rows = []
    for nm, sg in (("지금", s_all), ("그때 소형인 신호 제외", s_all[s_all["pit"] != "소형"]), ("지금 소형인 신호 제외", s_all[s_all["cur"] != "소형"]),
                   ("그때 대형인 신호만", s_all[s_all["pit"] == "대형"])):
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[그때 크기] 포트폴리오 · {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    # 소형주 돌파: +pct% 익절 vs 원래대로 보유
    def wk(x):
        return (pd.to_datetime(x["exit_date"]) - pd.to_datetime(x["entry_date"])).dt.days / 7
    for nm, m in (("그때 소형 · 돌파", (d["pit"] == "소형") & brk), ("지금 소형 · 돌파", (d["cur"] == "소형") & brk),
                  ("그때 소형 · 돌파 · RS 0+", (d["pit"] == "소형") & brk & (np.array([frames[t]["rs"].asof(x) for t, x in zip(d["ticker"], d["sig_date"])]) >= 0)),
                  ("그때 대·중형 · 돌파 (비교)", (d["pit"] != "소형") & brk)):
        base = d[m.fillna(False).astype(bool)]
        if base.empty:
            continue
        for pct in (None, 20, 30, 50):
            x = base if pct is None else take_profit(frames, base, pct)
            st, w = stats_trades(x), wk(x)
            per = x["ret"].sum() / max(w.sum(), 1)
            how = "원래대로 보유" if pct is None else f"+{pct}% 익절"
            buckets.append((f"[소형 익절] {nm} · {how}", st))
            print(f"  [소형 익절] {nm} · {how}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 평균 수익 {f_(st.get('ret'))}% · "
                  f"평균 보유 {w.mean():.0f}주 · 보유 1주당 {per:.2f}%")
    # 소형 돌파만 담는 계좌 (남는 돈 현금): 보유 vs +30% 익절
    sm = s_all[(s_all["pit"] == "소형") & s_all["kind"].isin(["B12", "B2"])]
    for ms in (60, 70):
        for pct in (None, 30):
            sg = sm if pct is None else take_profit(frames, sm[sm["score"] >= ms], pct)
            e_, t_ = run_portfolio(sg, frames, cal, ms, max_pos=6, fill=None, caps=capmap)
            how = "보유" if pct is None else f"+{pct}% 익절"
            rows.append(curve_row(f"[소형 익절] 소형 돌파만 {ms}점+ · {how} · 남는 돈 현금", f"거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def a_grade_study(frames, cal, dfs, base_run, ms0, mp, fill, msmall, capmap):
    """A급 돌파(대·중형 · 기저 26주+ · 돌파 주 거래량 2배+ · RS 0+)만 사기, 종목 수 줄여 집중, 지수 코어와 섞기. 반환: 곡선 표 행
       돌파 주 거래량은 그 주가 끝나야 알 수 있음 → 실제로는 금요일 장 마감 전 확인 후 매수에 가까움"""
    sig0 = base_run[0].copy()
    vr_at = lambda col, dcol: [frames[t][col].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0[dcol])]
    evr = np.array(vr_at("vr", "entry_date"), dtype=float)
    bl = np.array(vr_at("base_len", "sig_date"), dtype=float)
    rs = np.array(vr_at("rs", "sig_date"), dtype=float)
    brk = sig0["kind"].isin(["B12", "B2"]).values & (sig0["ticker"].map(capmap) != "소형").values
    a_nov = brk & (bl >= 26) & (rs >= 0)
    a_ = a_nov & (evr >= 2)
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    for lab, m in (("A급 (거래량 2배+)", a_), ("A급에서 거래량 조건 뺌", a_nov)):
        st = stats_trades(sig0[m & nd])
        print(f"  [A급 돌파] 신호 · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    only = lambda m: sig0[m].assign(score=100.0)
    first = lambda m: sig0.assign(score=np.where(m, 100.0, sig0["score"]))
    grid = [("지금", sig0, mp, None, None),
            ("A급만 · 최대 6종목", only(a_), mp, None, None),
            ("A급만 · 최대 4종목 · 한 종목 25%", only(a_), 4, None, 25),
            ("A급만 · 최대 3종목 · 한 종목 33% · 손절 위험 2%", only(a_), 3, 2.0, 34),
            ("A급(거래량 조건 없음)만 · 최대 6종목", only(a_nov), mp, None, None),
            ("A급(거래량 조건 없음)만 · 최대 4종목 · 한 종목 25%", only(a_nov), 4, None, 25),
            ("A급 먼저 + 나머지 80점+ · 최대 6종목", first(a_), mp, None, None),
            ("A급 먼저 + 나머지 80점+ · 최대 5종목 · 한 종목 20%", first(a_), 5, None, 20)]
    rows, curves = [], {}
    old_r, old_w = BT["risk_pct"], BT["max_weight"]
    try:
        for nm, sg, mp_, rk, mw in grid:
            BT["risk_pct"], BT["max_weight"] = rk or old_r, mw or old_w
            e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp_, fill=fill, max_small=msmall, caps=capmap)
            curves[nm] = e_["equity"]
            rows.append(curve_row(f"[A급 돌파] {nm}", f"개별주 평균 {e_['stk'].mean():.0f}% · 거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    finally:
        BT["risk_pct"], BT["max_weight"] = old_r, old_w
    if "QQQ" in dfs:                                   # 지수 코어 + 위성(전략) 섞기, 4주마다 비중 맞춤
        qw = dfs["QQQ"]["Close"].reindex(cal, method="ffill").bfill()
        QQQ = qw / qw.iloc[0] * 100
        fq = S.indicators(dfs["QQQ"])
        qst = fq.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).reindex(cal, method="ffill")
        cores = {"QQQ 보유": QQQ, "QQQ 4단계면 현금": timed(QQQ, qst)}
        best = max((k for k in curves if k != "지금"), key=lambda k: stats_curve(curves[k]).get("cagr") or -99)
        for cn, cs in cores.items():
            rows.append(curve_row(f"[지수 비중] {cn} 100%", "", cs))
            for sn in ("지금", best):
                sat = curves[sn].reindex(cal, method="ffill").bfill()
                for w in (0.8, 0.7, 0.6, 0.5):
                    rows.append(curve_row(f"[지수 비중] {cn} {int(w * 100)} + {sn} {int(round((1 - w) * 100))}", "4주마다 비중 맞춤", mix([cs, sat], [w, 1 - w])))
        for r_ in rows:
            if r_["name"].startswith("[지수 비중]"):
                print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                      f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


def sector_rs_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, secmap, buckets):
    """같은 업종(GICS 섹터) 안에서 RS 순위: 그 주 업종 내 RS 백분위, 같은 주 같은 업종 신호 중 RS 1등 여부"""
    sig0 = base_run[0]
    RS = pd.concat({t: f["rs"] for t, f in frames.items()}, axis=1).reindex(cal)
    pct = pd.DataFrame(index=cal, columns=RS.columns, dtype=float)
    by = {}
    for t in RS.columns:
        by.setdefault(secmap.get(t) or "기타", []).append(t)
    for sec, cols in by.items():
        if len(cols) >= 5:
            pct[cols] = RS[cols].rank(axis=1, pct=True)
    d = sig0[~sig0["dup"]].copy() if "dup" in sig0 else sig0.copy()
    d = d[d["ticker"].map(capmap) != "소형"]
    d["sec"] = d["ticker"].map(secmap).fillna("기타")
    d["pct"] = [pct[t].asof(dd) if t in pct else np.nan for t, dd in zip(d["ticker"], d["sig_date"])]
    d["rs_"] = [RS[t].asof(dd) if t in RS else np.nan for t, dd in zip(d["ticker"], d["sig_date"])]
    d["rank_wk"] = d.groupby(["sec", "sig_date"])["rs_"].rank(ascending=False, method="first")
    d["n_wk"] = d.groupby(["sec", "sig_date"])["rs_"].transform("count")
    hi = d["score"] >= ms0
    for lab, m in [("업종 내 RS 상위 10%", d["pct"] >= 0.9), ("업종 내 RS 상위 10~25%", (d["pct"] >= 0.75) & (d["pct"] < 0.9)),
                   ("업종 내 RS 25~50%", (d["pct"] >= 0.5) & (d["pct"] < 0.75)), ("업종 내 RS 하위 50%", d["pct"] < 0.5),
                   (f"{ms0}점+ · 업종 내 RS 상위 25%", hi & (d["pct"] >= 0.75)), (f"{ms0}점+ · 업종 내 RS 25~50%", hi & (d["pct"] >= 0.5) & (d["pct"] < 0.75)),
                   (f"{ms0}점+ · 업종 내 RS 하위 50%", hi & (d["pct"] < 0.5)),
                   ("같은 주 같은 업종 신호 2개+ 중 RS 1등", (d["n_wk"] >= 2) & (d["rank_wk"] == 1)),
                   ("같은 주 같은 업종 신호 2개+ 중 2등 이하", (d["n_wk"] >= 2) & (d["rank_wk"] > 1))]:
        st = stats_trades(d[m.fillna(False).astype(bool)])
        buckets.append((f"[업종 RS 순위] {lab} (대·중형)", st))
        print(f"  [업종 RS 순위] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    rows = []
    s_all = sig0.copy()
    pa = np.array([pct[t].asof(dd) if t in pct else np.nan for t, dd in zip(s_all["ticker"], s_all["sig_date"])], dtype=float)
    for nm, fn in (("지금", None), ("업종 내 RS 상위 25%면 +5점", lambda sg: sg.assign(score=np.where(pa >= 0.75, sg["score"] + 5, sg["score"]))),
                   ("업종 내 RS 하위 50%면 사지 않음", lambda sg: sg[~(pa < 0.5)]),
                   ("같은 점수면 업종 내 RS 높은 순으로", lambda sg: sg.assign(rk=-np.nan_to_num(pa, nan=0.0)))):
        sg = s_all if fn is None else fn(s_all)
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk" if "rk" in sg else None)
        rows.append(curve_row(f"[업종 RS 순위] 포트폴리오 · {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


def climax_exit(frames, sig, thr, mode):
    """30주선 대비 thr% 넘게 오르면(과열): mode 'half' = 그 주 종가에 절반 매도·나머지는 원래 규칙 /
       'half10' = 절반 매도·나머지는 금요일 종가가 10주선 아래면 다음 주 시가 매도 / 'all10' = 전부 10주선 이탈 때 매도.
       절반 매도는 두 청산가를 반씩 섞은 값으로 근사 (먼저 판 돈의 재투자는 반영 안 함)"""
    s2 = sig.copy()
    n_hit = 0
    for i, r in s2.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j0 = f.index.get_loc(r["entry_date"])
        has_ex = pd.notna(r["exit_date"]) and r["exit_date"] in f.index
        ex = f.index.get_loc(r["exit_date"]) if has_ex else len(f) - 1
        c, o, ma, ma10 = f["close"].values, f["open"].values, f["ma30"].values, f["close"].rolling(10).mean().values
        k = next((j for j in range(j0 + 1, ex) if not math.isnan(ma[j]) and c[j] / ma[j] - 1 >= thr / 100), None)
        if k is None:
            continue
        n_hit += 1
        p_half = c[k]
        p_rest, d_rest = r["exit"], r["exit_date"]
        if mode in ("half10", "all10"):
            j = next((j for j in range(k + 1, ex) if not math.isnan(ma10[j]) and c[j] < ma10[j]), None)
            if j is not None and j + 1 < len(f):
                p_rest, d_rest = o[j + 1], f.index[j + 1]
        px = p_rest if mode == "all10" else 0.5 * p_half + 0.5 * p_rest
        s2.at[i, "exit"], s2.at[i, "exit_date"] = px, d_rest
        s2.at[i, "R"] = (px - r["entry"]) / (r["entry"] - r["stop0"]) if r["entry"] > r["stop0"] else 0
        s2.at[i, "ret"] = (px / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
    return s2, n_hit


def ext_exit(frames, sig, thr, mode):
    """보유 중 금요일 주봉 종가가 30주선 대비 thr% 넘게 오르면(이격):
       'half'    = 그 종가에 절반 매도 · 나머지는 원래 규칙(손절·4단계)
       'half10'  = 절반 매도 · 나머지는 금요일 종가가 10주선 아래면 그 종가에 매도 (원래 규칙이 먼저면 그대로)
       'trail10' = 팔지 않고 손절선만 10주선으로 (금요일 종가가 10주선 아래면 전부 매도)
       'all'     = 그 종가에 전부 매도
       절반 매도는 x1_date·x1로 남겨 run_portfolio가 실제로 반만 팔고 그 돈을 굴림. R·수익률은 두 가격을 반씩 섞은 값"""
    s2 = sig.copy()
    s2["x1_date"], s2["x1"] = pd.NaT, np.nan
    n_hit = 0
    for i, r in s2.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j0 = f.index.get_loc(r["entry_date"])
        has_ex = pd.notna(r["exit_date"]) and r["exit_date"] in f.index
        ex = f.index.get_loc(r["exit_date"]) if has_ex else len(f) - 1
        c, ma = f["close"].values, f["ma30"].values
        k = next((j for j in range(j0, ex) if not math.isnan(ma[j]) and c[j] / ma[j] - 1 >= thr / 100), None)
        if k is None:
            continue
        n_hit += 1
        p_rest, d_rest = r["exit"], r["exit_date"]
        if mode == "all":
            p_rest, d_rest = c[k], f.index[k]
        elif mode in ("half10", "trail10"):
            ma10 = f["close"].rolling(10).mean().values
            j = next((j for j in range(k + 1, ex) if not math.isnan(ma10[j]) and c[j] < ma10[j]), None)
            if j is not None:
                p_rest, d_rest = c[j], f.index[j]
        if mode in ("half", "half10"):
            s2.at[i, "x1_date"], s2.at[i, "x1"] = f.index[k], c[k]
            px = 0.5 * c[k] + 0.5 * p_rest
        else:
            px = p_rest
        s2.at[i, "exit"], s2.at[i, "exit_date"] = p_rest, d_rest
        s2.at[i, "R"] = (px - r["entry"]) / (r["entry"] - r["stop0"]) if r["entry"] > r["stop0"] else 0
        s2.at[i, "ret"] = (px / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
        s2.at[i, "why"] = {"all": f"이격 {thr}% 매도", "trail10": "10주선 이탈"}.get(mode, r["why"]) if d_rest != r["exit_date"] or mode == "all" else r["why"]
    return s2, n_hit


def index_out_series(dfs, tk="QQQ"):
    """지수 매도 신호를 시장 단계처럼 만든 것 (4 = 지수 팔아 둠, 2 = 보유). 앱 규칙과 같게:
       4단계거나 30주선 반등 실패(30주선 평평·하락 중 아래에서 올라와 닿고 음봉·종가 30주선 아래)면 매도 → 주봉 종가가 30주선 위 + 4단계 아니면 다시 보유"""
    f = S.indicators(dfs[tk])
    stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).values
    o, h, c, ma, sl = f["open"].values, f["high"].values, f["close"].values, f["ma30"].values, f["slope"].values
    below = c < ma
    fail = (sl <= S.CFG["flat_pct"]) & np.r_[False, below[:-1]] & (h >= ma * 0.99) & below & (c < o)
    out, st = [], 2
    for k in range(len(f)):
        if stg[k] == 4 or fail[k]:
            st = 4
        elif st == 4 and not below[k]:
            st = 2
        out.append(st)
    return pd.Series(out, index=f.index, dtype=float)


def ext_exit_study(frames, cal, dfs, base_run, ms0, msmall, capmap, secmap, n=8):
    """이격 매도 비교 (내 규칙 포트폴리오): 80점+ · 1회 손절 위험 0.5% · 최대 6종목 · 업종당 1종목 · 이격 15% 넘으면 안 삼 ·
       개별주 합계 50% 이하(나머지는 QQQ, 지수 4단계·30주선 반등 실패 때 QQQ 매도) · 매도는 금요일 종가 손절(비상 -3%)·4단계.
       보유 종목이 30주선 +30/40/50% 넘으면 ① 절반 매도 ② 절반 매도 + 나머지 10주선 이탈 ③ 손절선만 10주선 ④ 전부 매도 vs 그냥 보유.
       흔들기 n번: 시작 주(0~52주 늦춤)·같은 주 신호 순서(점수 ±3)를 무작위로 바꿔 다시 돌림 (모든 방식에 같은 흔들기 사용)"""
    if "QQQ" not in dfs:
        return []
    sig0 = base_run[0]
    ext = np.array([frames[t]["ext"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    sg_b = sig0[ext < 15].copy()
    q = dfs["QQQ"]
    fill = dict(o=q["Open"], c=q["Close"], mkt=index_out_series(dfs), frac=1.0, half3=False, filt=True, band=25)
    rng = np.random.default_rng(23)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    kw = dict(max_pos=6, fill=fill, max_small=msmall, caps=capmap, secmap=secmap, stk_cap=50)
    variants = [("그냥 보유 (지금 규칙)", None, None)]
    for thr in (30, 40, 50):
        for mode, nm in (("half", "① 절반 매도 · 나머지 원래대로"), ("half10", "② 절반 매도 · 나머지 10주선 이탈 때"),
                         ("trail10", "③ 팔지 않고 손절선만 10주선"), ("all", "④ 전부 매도")):
            variants.append((f"+{thr}% 넘으면 {nm}", thr, mode))
    rows, base_cg = [], None
    old_r = BT["risk_pct"]
    BT["risk_pct"] = 0.5
    try:
        for nm, thr, mode in variants:
            t0 = time.time()
            sg, nh = (sg_b, 0) if thr is None else ext_exit(frames, sg_b, thr, mode)
            e_, t_ = run_portfolio(sg, frames, cal, ms0, **kw)
            cg, md = [], []
            for k, seed in plan:
                if time.time() - t0 > 400:
                    break
                r2 = np.random.default_rng(seed)
                cal2 = cal[k:]
                sg2 = sg[sg["entry_date"] >= cal2[0]]
                sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
                e2, _ = run_portfolio(sg2, frames, cal2, ms0, order="rk", **kw)
                c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
            cg, md = np.array(cg, float), np.array(md, float)
            if base_cg is None:
                base_cg = cg
            m = min(len(cg), len(base_cg))
            win = int((cg[:m] > base_cg[:m]).sum())
            ts = stats_trades(t_)
            shake = (f"흔들기 {len(cg)}번: 연평균 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · "
                     f"낙폭 중앙값 {f_(np.nanmedian(md))}%" + ("" if thr is None else f" · 그냥 보유보다 나은 횟수 {win}/{m}")) if len(cg) else "흔들기 없음"
            desc = ((f"이격 도달 {nh}건 · " if thr is not None else "") +
                    f"거래 {len(t_)}건 · 승률 {f_(ts.get('win'))}% · 평균 {f_(ts.get('avgR'), 2)}R · 평균 보유 {f_(ts.get('weeks'), 0)}주 · "
                    f"평균 비중: 종목 {e_['stk'].mean():.0f}% + QQQ {e_['etf'].mean():.0f}% | {shake}")
            r_ = curve_row(f"[이격 매도] {nm}", desc, e_["equity"])
            r_["shake"] = dict(n=len(cg), med=np.nanmedian(cg) if len(cg) else np.nan, mdd=np.nanmedian(md) if len(md) else np.nan, win=win, m=m)
            rows.append(r_)
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {desc}")
    finally:
        BT["risk_pct"] = old_r
    return rows


def climax_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    sig0 = base_run[0]
    rows = []
    e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    rows.append(curve_row("[과열] 지금 (그냥 보유)", f"거래 {len(t_)}건", e_["equity"]))
    for thr in (50, 80, 100):
        for mode, nm in (("half", "절반 매도 · 나머지 원래대로"), ("half10", "절반 매도 · 나머지 10주선 이탈 때 매도"), ("all10", "매도 없이 손절만 10주선으로")):
            sg, nh = climax_exit(frames, sig0, thr, mode)
            e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
            rows.append(curve_row(f"[과열] 30주선 +{thr}% 넘으면 {nm}", f"과열 도달 신호 {nh}건 · 거래 {len(t_)}건", e_["equity"]))
    for r_ in rows:
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def addon_profit_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    """추매(10주선·30주선)와 '조금 오르면 팔기'(익절)·갈아타기를 포트폴리오로 비교"""
    sig0 = base_run[0]
    rows = []
    def run(nm, sg, **kw):
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, **kw)
        na = int((t_["signal"] == "추매").sum()) if len(t_) and "signal" in t_ else 0
        rows.append(curve_row(nm, f"거래 {len(t_)}건 (추매 {na}건) · 승률 {f_(stats_trades(t_).get('win'))}%", e_["equity"]))
    run("[추매·익절] 지금 (추매 없음, 4단계·손절까지 보유)", sig0)
    a10 = add_rows(frames, sig0, 10, True)
    a30 = add_rows(frames, sig0, 30, False)
    print(f"  [추매·익절] 추매 후보 10주선 {len(a10)}건 · 30주선 {len(a30)}건")
    if len(a10):
        run("[추매·익절] + 10주선 추매 (수익 +5%·RS>0, 위험 절반)", pd.concat([sig0, a10], ignore_index=True))
    if len(a30):
        run("[추매·익절] + 30주선 추매 (수익 +5%, 위험 절반)", pd.concat([sig0, a30], ignore_index=True))
    for pct in (10, 20, 30, 50):
        run(f"[추매·익절] +{pct}% 오르면 팔기 (익절)", take_profit(frames, sig0, pct))
    run("[추매·익절] 더 좋은 신호가 오면 약한 보유 종목 팔고 갈아타기", sig0, rotate="weak", rot_min=85)
    run("[추매·익절] 25점 이상 높은 신호가 오면 갈아타기", sig0, rotate="gap", rot_min=85)
    for r_ in rows:
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def touch10_portfolio_study(frames, cal, start, base_run, ms0, mp, fill, msmall, capmap):
    """10주선 터치 매수를 앱 신호에 더했을 때 포트폴리오 (대·중형 · 2단계 · RS 0+ · 30주선 위 · 시장 4단계 아님)"""
    sig0 = base_run[0]
    rows = []
    base = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    rows.append(curve_row("[10주선 포트폴리오] 지금 신호만", f"거래 {len(base[1])}건", base[0]["equity"]))
    for sp in (5.0, 8.0):
        mt = ma_touch_study(frames, start, capmap, n=10, stop_pct=sp)
        if mt.empty:
            continue
        ok = (~mt["sm"]) & (mt["st"] == 2) & (mt["rs"] >= 0) & (~mt["u30"]) & (mt["mkt"] != 4)
        t10 = mt[ok].copy()
        t10["signal"], t10["kind"], t10["dup"], t10["stage_label"] = "10주선", "T10", False, "2단계"
        print(f"  [10주선 포트폴리오] 손절 -{sp:.0f}% 조건 맞는 신호 {len(t10)}건 · 평균 {f_(stats_trades(t10).get('avgR'))}R")
        for nm, sc, only in (("지금 신호 + 10주선(점수 80, 같은 순위)", 80, False), ("지금 신호 + 10주선(점수 95, 먼저 삼)", 95, False),
                             ("지금 신호 + 10주선(점수 70, 남는 자리만)", ms0 - 0.5, False), ("10주선 신호만", 80, True)):
            t_ = t10.copy(); t_["score"] = sc
            cols = [c for c in sig0.columns if c in t_.columns]
            sg = t_[cols] if only else pd.concat([sig0, t_[cols]], ignore_index=True)
            mn = min(ms0, sc) if sc < ms0 else ms0
            e_, tr_ = run_portfolio(sg, frames, cal, mn, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
            k10 = int((tr_["signal"] == "10주선").sum()) if len(tr_) else 0
            rows.append(curve_row(f"[10주선 포트폴리오] 손절 -{sp:.0f}% · {nm}", f"거래 {len(tr_)}건 (10주선 {k10}건) · 승률 {f_(stats_trades(tr_).get('win'))}%", e_["equity"]))
    for r_ in rows:
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def sizing_study(frames, cal, base_run, ms0, fill, msmall, capmap):
    """종목 수·한 번 손절 위험·한 종목 상한 조합별 결과. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    rows = []
    old_r, old_w = BT["risk_pct"], BT["max_weight"]
    grid = [(6, 1.0, 25), (4, 1.0, 25), (5, 1.0, 25), (8, 1.0, 25), (10, 1.0, 25),
            (6, 1.5, 25), (6, 2.0, 25), (5, 1.5, 25), (4, 2.0, 25), (8, 1.5, 25), (6, 1.0, 20), (6, 1.5, 20)]
    for ms in (65, 70, 75, 80, 85):              # 개별주만(남는 돈 현금)일 때 매수 기준 점수
        e_, t_ = run_portfolio(sig0, frames, cal, ms, max_pos=6, fill=None, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[개별주만] {ms}점 이상 매수 · 남는 돈 현금", f"개별주 평균 {e_['stk'].mean():.0f}% · 거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    try:
        for mp_, rk, mw in grid:
            BT["risk_pct"], BT["max_weight"] = rk, mw
            e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp_, fill=fill, max_small=msmall, caps=capmap)
            cap = min(mw, 100 / mp_)
            rows.append(curve_row(f"[비중] 최대 {mp_}종목 · 손절 위험 {rk:g}% · 한 종목 최대 {cap:.0f}%",
                                  f"평균 보유 {e_['n'].mean():.1f}종목 · 개별주 평균 {e_['stk'].mean():.0f}% · 거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    finally:
        BT["risk_pct"], BT["max_weight"] = old_r, old_w
    return rows


def fill_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, extra=()):
    """남는 돈 처리: QQQ로 채우기(지금) vs 현금으로 두기 vs 리밸런싱 폭을 넓혀 QQQ 매매 줄이기. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    yrs = max((cal[-1] - cal[0]).days / 365.25, 1)
    rows = []
    vs = [("현금으로 둠 (개별주만)", None)]
    if fill:
        vs += [("QQQ로 채움 · 차이 10%면 맞춤", dict(fill, band=10)), ("QQQ로 채움 · 차이 25%면 맞춤 (지금)", fill),
               ("QQQ로 채움 · 4단계에도 안 팖", dict(fill, filt=False, band=25))] + list(extra)
    for nm, fl in vs:
        e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fl, max_small=msmall, caps=capmap)
        tx = e_.attrs.get("etf_tx", 0)
        rows.append(curve_row(f"[남는 돈] {nm}", f"주식 평균 비중 {e_['stk'].mean():.0f}% · QQQ {e_['etf'].mean():.0f}% · QQQ 매매 연 {tx / yrs:.1f}회 · 개별주 거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def pause_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    """손절이 연속으로 나면 몇 주 쉬기(또는 위험 절반)가 나은지. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    rows = []
    vs = [("쉬지 않음 (지금)", None)] + [(f"{n}연속 손절 → {k}주 쉼", (n, k, "stop")) for n in (2, 3, 4) for k in (4, 8, 13)] + \
         [(f"{n}연속 손절 → {k}주 위험 절반", (n, k, "half")) for n, k in ((2, 8), (3, 8), (3, 13))]
    for nm, pz in vs:
        e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, pause=pz)
        rows.append(curve_row(f"[연속 손절] {nm}", f"쉰 횟수 {e_.attrs.get('n_pause', 0)}번 · 거래 {len(t_)}건 · 승률 {f_(stats_trades(t_).get('win'))}%", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    # 손절이 연속으로 난 뒤 다음 거래의 성과 (실제 거래 순서)
    t0 = base_run[2].sort_values("entry_date") if len(base_run[2]) else None
    if t0 is not None and "exit_date" in t0:
        ex = t0.dropna(subset=["exit_date"]).sort_values("exit_date")
        for n in (1, 2, 3):
            nxt = []
            for _, r in t0.iterrows():
                prev = ex[ex["exit_date"] < r["entry_date"]].tail(n)
                if len(prev) == n and (prev["R"] <= 0).all():
                    nxt.append(r)
            st = stats_trades(pd.DataFrame(nxt)) if nxt else dict(n=0)
            print(f"  [연속 손절] 직전 {n}건이 모두 손절일 때 다음 거래: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R")
    return rows


def pullback_quality_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets):
    """풀백 신호: RS가 떨어지는 중·고점이 낮아지는 중이면 성과가 나쁜지, 감점하면 포트폴리오가 나아지는지"""
    for f in frames.values():
        if "rs13d" not in f:
            f["rs13d"] = f["rs"] - f["rs"].shift(13)
            f["rs_off"] = f["rs"] - f["rs"].rolling(26, min_periods=8).max()
            hi = f["high"]
            f["lh_big"] = (hi.rolling(13).max() < hi.shift(13).rolling(26).max() * 0.97).astype(float)   # 최근 13주 고점이 그 전 26주 고점보다 3%+ 낮음
    sig0 = base_run[0]
    def at(col, df):
        return np.array([frames[t][col].asof(d) for t, d in zip(df["ticker"], df["sig_date"])], dtype=float)
    a = sig0[~sig0["dup"]].copy() if "dup" in sig0 else sig0.copy()
    a = a[(a["signal"] == "풀백") & (a["ticker"].map(capmap) != "소형")]
    if a.empty:
        return []
    a["rs13d"], a["rs_off"], a["lh"], a["lhb"], a["rs_"] = at("rs13d", a), at("rs_off", a), at("lh", a) if "lh" in next(iter(frames.values())) else np.nan, at("lh_big", a), at("rs", a)
    fall = (a["rs13d"] <= -10)
    off = (a["rs_off"] <= -20)
    for lab, m in [("전체", a["rs13d"].notna()), ("RS 13주 동안 10 이상 하락", fall), ("RS 13주 변화 -10~0", (a["rs13d"] > -10) & (a["rs13d"] <= 0)), ("RS 13주 상승", a["rs13d"] > 0),
                   ("RS가 26주 최고보다 20 이상 아래", off), ("RS 26주 최고 근처(-20 이내)", a["rs_off"] > -20),
                   ("작은 고점이 낮아짐(LH)", a["lh"] == 1), ("큰 흐름 고점 낮아짐(13주 고점 < 그 전 26주 고점 -3%)", a["lhb"] == 1), ("큰 흐름 고점 낮아지지 않음", a["lhb"] == 0),
                   ("RS 하락 + 큰 흐름 고점 낮아짐 (KRYS 유형)", fall & (a["lhb"] == 1)), ("둘 다 아님", ~fall & (a["lhb"] == 0))]:
        st = stats_trades(a[m.fillna(False).astype(bool)])
        buckets.append((f"[풀백 품질] {lab} (대·중형, {ms0}점 이상 포함 전체 신호)", st))
        print(f"  [풀백 품질] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    rows = []
    s_all = sig0.copy()
    pb = (s_all["signal"] == "풀백")
    rsd, lhb = at("rs13d", s_all), at("lh_big", s_all)
    for nm, cond, pts in (("감점 없음 (지금)", None, 0), ("RS 13주 -10 이상 하락 풀백 -8", rsd <= -10, 8), ("큰 흐름 고점 낮아진 풀백 -8", lhb == 1, 8),
                          ("RS 하락 + 고점 낮아짐 풀백 -10", (rsd <= -10) & (lhb == 1), 10)):
        sg = s_all.copy()
        if cond is not None:
            sg.loc[pb & cond, "score"] = sg.loc[pb & cond, "score"] - pts
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[풀백 품질] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · 2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


def pullback_vol_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets):
    """풀백 신호: 고점에서 내려오는 동안 거래량이 줄었나(건강한 풀백) 늘었나(매물).
       고점 = 신호 전 13주 최고가 주. 되돌림 거래량 = 고점 다음 주~신호 주 평균, 상승 거래량 = 고점까지 10주 평균.
       가장 큰 하락 주 거래량 = 되돌림 중 종가 하락 주 거래량 최대 / 10주 평균(vavg)"""
    sig0 = base_run[0]
    a = sig0[~sig0["dup"]].copy() if "dup" in sig0 else sig0.copy()
    a = a[(a["signal"] == "풀백") & (a["ticker"].map(capmap) != "소형")]
    if a.empty:
        return []
    def feats(df):
        r1, r2 = [], []
        for t, d in zip(df["ticker"], df["sig_date"]):
            f = frames[t]
            try:
                i = f.index.get_loc(d)
            except KeyError:
                r1.append(np.nan); r2.append(np.nan); continue
            if i < 25:
                r1.append(np.nan); r2.append(np.nan); continue
            hi = f["high"].values[i - 12:i + 1]
            h = i - 12 + int(np.argmax(hi))
            v, c = f["vol"].values, f["close"].values
            pb = v[h + 1:i + 1] if h < i else v[i:i + 1]
            up = v[max(h - 9, 0):h + 1]
            r1.append(np.nanmean(pb) / np.nanmean(up) if np.nanmean(up) > 0 else np.nan)
            dn = [v[k] for k in range(max(h + 1, 1), i + 1) if c[k] < c[k - 1]]
            av = f["vavg"].values[i]
            r2.append(max(dn) / av if dn and av and av > 0 else 0.0)
        return np.array(r1, dtype=float), np.array(r2, dtype=float)
    a["pbv"], a["dnmax"] = feats(a)
    for lab, m in [("전체", a["pbv"].notna()),
                   ("되돌림 거래량 상승 때의 0.7배 미만 (크게 줄어듦)", a["pbv"] < 0.7),
                   ("0.7~1.0배 (조금 줄어듦)", (a["pbv"] >= 0.7) & (a["pbv"] < 1.0)),
                   ("1.0~1.3배 (비슷하거나 조금 늘어남)", (a["pbv"] >= 1.0) & (a["pbv"] < 1.3)),
                   ("1.3배 이상 (늘어남 = 매물)", a["pbv"] >= 1.3),
                   ("되돌림 중 하락 주 거래량 2배+ 있음", a["dnmax"] >= 2),
                   ("되돌림 중 하락 주 거래량 1.5배 미만만", a["dnmax"] < 1.5),
                   ("줄어듦(1.0 미만) + 큰 하락 주 없음(1.5 미만)", (a["pbv"] < 1.0) & (a["dnmax"] < 1.5)),
                   ("늘어남(1.0 이상) + 큰 하락 주 있음(2배+)", (a["pbv"] >= 1.0) & (a["dnmax"] >= 2))]:
        st = stats_trades(a[m.fillna(False).astype(bool)])
        buckets.append((f"[풀백 거래량] {lab} (대·중형 풀백 신호)", st))
        print(f"  [풀백 거래량] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    rows = []
    s_all = sig0.copy()
    pb = (s_all["signal"] == "풀백").values
    pbv, dnmax = np.full(len(s_all), np.nan), np.full(len(s_all), np.nan)
    if pb.any():
        x1, x2 = feats(s_all[pb])
        pbv[pb], dnmax[pb] = x1, x2
    sc = s_all["score"].values
    # 지금 점수에는 '거래량 늘어난 풀백(1.3배+) -8'이 이미 들어 있음 (screener 2026-12 채택) → 조용한 풀백 가점만 비교
    V = [("지금 (늘어난 풀백 -8 포함)", np.zeros(len(sc))),
         ("+ 크게 줄어든 풀백(0.7배 미만) +5", np.where(pb & (pbv < 0.7), 5, 0)),
         ("+ 크게 줄어든 풀백(0.7배 미만) +3", np.where(pb & (pbv < 0.7), 3, 0)),
         ("+ 줄어든 풀백(0.8배 미만) +5", np.where(pb & (pbv < 0.8), 5, 0)),
         ("+ 줄어든 풀백(0.8배 미만) +3", np.where(pb & (pbv < 0.8), 3, 0)),
         ("감점 없이 되돌림 (비교용)", np.where(pb & (pbv >= 1.3), 8, 0))]
    rng = np.random.default_rng(61)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg in V:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md)
    base = res[V[0][0]][2]
    for nm, (c1, nt, cg, md) in res.items():
        win = "" if nm == V[0][0] else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [매수 시점] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 | 흔들기 {len(cg)}번 중앙값 "
              f"{f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")


def cash_study(dfs, cal, start):
    """현금 비중 비교 (지수만): 고정 현금 10·20·30%, 3단계면 절반 등. 현금 이자는 미국 3개월 국채(^IRX) 실제 금리,
       못 받으면 연 3%. 지난주 금요일 종가의 단계로 이번 주 비중을 정함(매주 맞춤, 수수료 무시)"""
    dd = daily_close(["^IRX"], (pd.Timestamp(start) - pd.Timedelta(days=400)).date().isoformat())
    irx = dd.get("^IRX")
    for tk in ("QQQ", "SPY"):
        if tk not in dfs:
            continue
        f = S.indicators(dfs[tk])
        stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
        f = f.reindex(cal, method="ffill"); stg = stg.reindex(cal, method="ffill").shift(1).values
        c = f["close"].values
        ret = np.r_[0, c[1:] / c[:-1] - 1]
        if irx is not None and len(irx):
            rf = (weekly_of(irx, cal).ffill().bfill().values / 100) / 52
            note = "현금 이자 = 3개월 국채 실제 금리"
        else:
            rf = np.full(len(cal), 0.03 / 52); note = "현금 이자 연 3%"
        rf = np.r_[0, rf[:-1]]
        print(f"  [현금 비중] {tk} · {note} · 기간 {cal[0].date()}~{cal[-1].date()}")
        for nm, b, w3, w4 in CASH_RULES:
            eq, w = _cash_mix(ret, rf, stg, b, w3, w4)
            e = pd.Series(eq * 100, index=cal)
            r_ = curve_row(f"[현금 비중] {tk} · {nm}", "", e)
            y = e.resample("YE").last().pct_change() * 100
            y20 = y.get(pd.Timestamp("2020-12-31"), np.nan)
            cur = (e.iloc[-1] / e.max() - 1) * 100
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 2008 {f_(r_['y08'])}% · 2020 {f_(y20)}% · "
                  f"2022 {f_(r_['y22'])}% · 최악의 해 {f_(r_['worst'])}% · 지금 고점 대비 {f_(cur)}% · 평균 지수 비중 {np.nanmean(w) * 100:.0f}% · 지금 비중 {w[-1] * 100:.0f}%")
    # 긴 기간 (S&P500 1928~ · 나스닥 1971~, 현금 이자 연 3% 고정 · 배당 제외)
    try:
        import yfinance as yf
        for tk, nm, st0 in (("^GSPC", "S&P500", "1927-12-01"), ("^IXIC", "나스닥", "1971-02-01")):
            d = yf.download(tk, start=st0, interval="1wk", auto_adjust=False, progress=False)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            d = d[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
            if len(d) < 200:
                continue
            f = S.indicators(d)
            stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).shift(1).values
            c = f["close"].values
            ret = np.r_[0, c[1:] / c[:-1] - 1]
            rf = np.full(len(c), 0.03 / 52)
            for nm2, b, w3, w4 in CASH_RULES:
                eq, w = _cash_mix(ret, rf, stg, b, w3, w4)
                e = pd.Series(eq, index=f.index); e = e[e.index >= f.index[60]]
                st = stats_curve(e)
                y = (e.resample("YE").last().pct_change() * 100).iloc[1:]
                print(f"  [현금 비중] {nm} {e.index[0].year}~ · {nm2}: 연평균 {f_(st.get('cagr'))}% · 최대낙폭 {f_(st.get('mdd'))}% · 최악의 해 {f_(y.min())}% · "
                      f"마이너스 해 {int((y < 0).sum())}/{len(y)} (현금 이자 연 3%·배당 제외)")
    except Exception as ex:
        print("  [현금 비중] 긴 기간 실패:", ex)


def time_stop(frames, sig, weeks, min_ret):
    """시간 손절: 산 지 weeks주가 지난 주 금요일 종가가 매수가 +min_ret% 미만이면 그 종가에 매도 (원래 청산이 더 빠르면 그대로)"""
    s2 = sig.copy()
    for i, r in s2.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j = f.index.get_loc(r["entry_date"]) + weeks
        if j >= len(f):
            continue
        d = f.index[j]
        if pd.notna(r["exit_date"]) and r["exit_date"] <= d:
            continue
        c = f["close"].iloc[j]
        if c < r["entry"] * (1 + min_ret / 100):
            risk = r["entry"] - r["stop0"]
            s2.at[i, "exit_date"], s2.at[i, "exit"], s2.at[i, "why"] = d, c, "시간 손절"
            s2.at[i, "R"] = (c - r["entry"]) / risk if risk > 0 else 0
            s2.at[i, "ret"] = (c / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
    return s2


def sec_quarterly_growth(frames):
    """SEC 분기 순이익(NetIncomeLoss, 달력 분기)으로 종목별 '쓸 수 있게 된 날짜 → 전년 같은 분기 대비 성장률' 표.
       분기 끝 + 60일 뒤부터 쓴 것으로 봄 (10-Q 마감 40~45일 + 여유). 전년 분기가 적자·0이면 성장률 없음"""
    import requests
    ua = " ".join((os.environ.get("SEC_UA") or "").split())
    if not ua:
        print("  [실적 성장] SEC_UA가 없어 건너뜀"); return {}
    H = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
    def get(url):
        for k in range(3):
            try:
                r = requests.get(url, headers=H, timeout=30); time.sleep(0.15)
                if r.status_code == 404:
                    return None
                r.raise_for_status(); return r.json()
            except Exception:
                time.sleep(2)
        return None
    tk = get("https://www.sec.gov/files/company_tickers.json")
    if not tk:
        print("  [실적 성장] SEC 종목 목록 실패"); return {}
    cik2t = {}
    for v in tk.values():
        t = str(v["ticker"]).upper().replace(".", "-")
        if t in frames:
            cik2t.setdefault(int(v["cik_str"]), t)
    ni = {}   # ticker -> {(y, q): 순이익}
    for y in range(2008, dt.date.today().year + 1):
        for q in (1, 2, 3, 4):
            js = get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/NetIncomeLoss/USD/CY{y}Q{q}.json")
            if not js:
                continue
            for row in js.get("data", []):
                t = cik2t.get(int(row.get("cik", 0)))
                if t:
                    ni.setdefault(t, {})[(y, q)] = float(row["val"])
    out = {}
    for t, m in ni.items():
        rows = []
        for (y, q), v in sorted(m.items()):
            pv = m.get((y - 1, q))
            if pv is None:
                g = np.nan
            elif pv > 0:
                g = (v / pv - 1) * 100
            elif v > 0:
                g = np.inf          # 적자 → 흑자 전환
            else:
                g = -np.inf if v < pv else np.nan   # 적자가 커지면 -무한, 줄면 판단 안 함
            qend = pd.Timestamp(y, q * 3, 1) + pd.offsets.MonthEnd(0)
            rows.append((qend + pd.Timedelta(days=60), g, v))
        if rows:
            out[t] = pd.DataFrame(rows, columns=["avail", "g", "ni"]).set_index("avail").sort_index()
    print(f"  [실적 성장] 분기 순이익 받은 종목 {len(out)}개")
    return out


def beat_index_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=8):
    """지수를 이기기 위한 장치들을 흔들기 8번으로 비교: ① 종목·QQQ 비중 ② 실적 성장 가감점(SEC) ③ 추매(피라미딩) ④ 시간 손절"""
    sig0 = base_run[0]
    V = [("지금 (남는 돈 QQQ)", sig0, {}),
         ("① QQQ 채우기 없음 (종목+현금)", sig0, dict(fill=None)),
         ("① 종목 합계 50%까지 (나머지 QQQ)", sig0, dict(stk_cap=50)),
         ("① 종목 합계 30%까지 (나머지 QQQ)", sig0, dict(stk_cap=30))]
    try:
        G = sec_quarterly_growth(frames)
    except Exception as ex:
        print("  [지수 이기기] 실적 받기 실패:", ex); G = {}
    if G:
        def look(t, d):
            g = G.get(t)
            if g is None:
                return np.nan, np.nan
            h = g[g.index <= d]
            if not len(h):
                return np.nan, np.nan
            h = h.iloc[-3:]
            g1 = h["g"].iloc[-1]
            g0 = h["g"].iloc[-2] if len(h) > 1 else np.nan
            return g1, g0
        gg = np.array([look(t, d) for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
        g1, g0 = gg[:, 0], gg[:, 1]
        fast = g1 >= 25
        accel = fast & (np.nan_to_num(g1, nan=-1e9) > np.nan_to_num(g0, nan=1e9))
        bad = (g1 < 0)
        hi = sig0["score"].values >= ms0
        nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
        for lab, m in (("성장 25%+", fast), ("성장 25%+ & 빨라짐", accel), ("성장 0~25%", (g1 >= 0) & (g1 < 25)), ("역성장·적자 커짐", bad),
                       ("데이터 없음", np.isnan(g1))):
            a, b = stats_trades(sig0[m & nd]), stats_trades(sig0[m & nd & hi])
            print(f"  [지수 이기기] 실적 {lab}: 모든 신호 {a.get('n', 0)}건 승률 {f_(a.get('win'))}% 평균 {f_(a.get('avgR'))}R · "
                  f"{ms0}점+ {b.get('n', 0)}건 승률 {f_(b.get('win'))}% 평균 {f_(b.get('avgR'))}R")
        sc = sig0["score"].values
        V += [("② 실적 성장 25%+ +5", sig0.assign(score=np.clip(sc + np.where(fast, 5, 0), 0, 100)), {}),
              ("② 역성장·적자 커짐 -5", sig0.assign(score=np.clip(sc - np.where(bad, 5, 0), 0, 100)), {}),
              ("② 둘 다 (+5 / -5)", sig0.assign(score=np.clip(sc + np.where(fast, 5, 0) - np.where(bad, 5, 0), 0, 100)), {})]
    a10, a30 = add_rows(frames, sig0, 10, True), add_rows(frames, sig0, 30, False)
    if len(a10):
        V.append(("③ 10주선 눌림 추매 (+5% 수익 중·위험 절반)", pd.concat([sig0, a10], ignore_index=True), {}))
    if len(a30):
        V.append(("③ 30주선 눌림 추매 (+5% 수익 중·위험 절반)", pd.concat([sig0, a30], ignore_index=True), {}))
    for w, mr in ((12, 5), (16, 5), (26, 10)):
        V.append((f"④ 시간 손절 {w}주 뒤 +{mr}% 미만이면 매도", time_stop(frames, sig0, w, mr), {}))
    rng = np.random.default_rng(53)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg, kw in V:
        kw = dict(dict(fill=fill), **kw)
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, max_small=msmall, caps=capmap, **kw)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, max_small=msmall, caps=capmap, order="rk", **kw)
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md, e_["stk"].mean(), e_["etf"].mean())
    base = res[V[0][0]][2]
    for nm, (c1, nt, cg, md, stk, etf) in res.items():
        win = "" if nm == V[0][0] else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [지수 이기기] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 · 평균 비중 종목 {stk:.0f}% + QQQ {etf:.0f}% | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · "
              f"낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")


def breakout_ext_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=8):
    """돌파 신호의 30주선 이격 감점 시안: 지금은 돌파면 이격과 관계없이 진입 위치 만점에 가까움 → 이격 10%+ 돌파 감점을 흔들기로 비교"""
    sig0 = base_run[0]
    ext = np.array([frames[t]["ext"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    brk = (sig0["signal"].values == "돌파")
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    hi = sig0["score"].values >= ms0
    for lab, m in (("0~5%", (ext >= 0) & (ext < 5)), ("5~10%", (ext >= 5) & (ext < 10)), ("10~15%", (ext >= 10) & (ext < 15)),
                   ("15~20%", (ext >= 15) & (ext < 20)), ("20%+", ext >= 20)):
        a, b = stats_trades(sig0[brk & m & nd]), stats_trades(sig0[brk & m & nd & hi])
        print(f"  [돌파 이격] 돌파 신호 · 30주선 +{lab}: 모든 신호 {a.get('n', 0)}건 승률 {f_(a.get('win'))}% 평균 {f_(a.get('avgR'))}R · "
              f"{ms0}점+ {b.get('n', 0)}건 승률 {f_(b.get('win'))}% 평균 {f_(b.get('avgR'))}R")
    sc = sig0["score"].values
    pen1 = np.where(brk & (ext >= 10) & (ext < 15), 5, 0) + np.where(brk & (ext >= 15) & (ext < 20), 10, 0)
    variants = [("지금", sig0), ("돌파 이격 10~15% -5 · 15~20% -10", sig0.assign(score=np.clip(sc - pen1, 0, 100))),
                ("돌파 이격 10%+ -10", sig0.assign(score=np.clip(sc - np.where(brk & (ext >= 10) & (ext < 20), 10, 0), 0, 100))),
                ("돌파 이격 12%+ 안 삼", sig0[~(brk & (ext >= 12))])]
    rng = np.random.default_rng(47)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res = {}
    for nm, sg in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        c1 = stats_curve(e_["equity"])
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 200:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (c1, len(t_), cg, md)
    base = res["지금"][2]
    for nm, (c1, nt, cg, md) in res.items():
        win = "" if nm == "지금" else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [돌파 이격] {nm}: 한 번 연평균 {f_(c1.get('cagr'))}% · 최대낙폭 {f_(c1.get('mdd'))}% · 거래 {nt}건 | 흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% "
              f"(하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%{win}")
    return []


VALUE_CURVES = {}


def value_study(frames, dfs, uni, capmap, cal, n_hold=30):
    """가치투자 백테스트 (SEC 재무 데이터 · 2010년~). 매년 5월 첫 주에 지난해 재무로 골라 1년 보유, 같은 비중.
       시가총액 = 그해 6월 말 유통주식 시가(EntityPublicFloat) × 지금 주가/그때 주가 (분할 영향 없음).
       재무는 연말 결산 뒤 4개월 넘게 지난 5월에만 써서 미래 정보를 안 씀. 금융·보험·유틸리티·부동산은 뺌 (마법공식 관례).
       지금 종목 목록만 쓰므로 상장폐지 종목이 빠짐 → 결과가 실제보다 좋게 나올 수 있음"""
    import requests
    ua = " ".join((os.environ.get("SEC_UA") or "").split())      # 붙여넣을 때 섞인 줄바꿈·공백 정리
    if not ua:
        print("  [가치] SEC_UA가 없어 건너뜀"); return []
    H = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
    def get(url):
        for k in range(3):
            try:
                r = requests.get(url, headers=H, timeout=30); time.sleep(0.15)
                if r.status_code == 404:
                    return None
                r.raise_for_status(); return r.json()
            except Exception as ex:
                if k == 2:
                    print(f"  [가치] 받기 실패 {url.rsplit('/', 3)[-3:]}: {ex}")
                time.sleep(2)
        return None
    tk = get("https://www.sec.gov/files/company_tickers.json")
    if not tk:
        print("  [가치] SEC 종목 목록을 못 받음 → 건너뜀"); return []
    cik2t = {}
    for v in tk.values():
        t = str(v["ticker"]).upper().replace(".", "-")
        if t in frames:
            cik2t.setdefault(int(v["cik_str"]), t)
    print(f"  [가치] SEC 종목 연결 {len(cik2t)}개")
    y_last = pd.Timestamp.today().year - 1
    years = list(range(2008, y_last + 1))
    C = {"oi": ("us-gaap", "OperatingIncomeLoss", "USD", ""), "ni": ("us-gaap", "NetIncomeLoss", "USD", ""),
         "cfo": ("us-gaap", "NetCashProvidedByUsedInOperatingActivities", "USD", ""),
         "capex": ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment", "USD", ""),
         "assets": ("us-gaap", "Assets", "USD", "Q4I"), "float": ("dei", "EntityPublicFloat", "USD", "Q2I"),
         "rev": ("us-gaap", "Revenues", "USD", ""), "rev2": ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax", "USD", ""),
         "inv": ("us-gaap", "InventoryNet", "USD", "Q4I"), "eq": ("us-gaap", "StockholdersEquity", "USD", "Q4I"),
         "ltd": ("us-gaap", "LongTermDebtNoncurrent", "USD", "Q4I"), "ltd2": ("us-gaap", "LongTermDebt", "USD", "Q4I"),
         "div": ("us-gaap", "PaymentsOfDividends", "USD", ""), "div2": ("us-gaap", "PaymentsOfDividendsCommonStock", "USD", ""),
         "ca": ("us-gaap", "AssetsCurrent", "USD", "Q4I"), "cl": ("us-gaap", "LiabilitiesCurrent", "USD", "Q4I")}
    F = {}
    for key, (tax, con, unit, suf) in C.items():
        cnt = []
        for y in years:
            d = get(f"https://data.sec.gov/api/xbrl/frames/{tax}/{con}/{unit}/CY{y}{suf}.json")
            m = {}
            for row in (d or {}).get("data", []):
                t = cik2t.get(int(row["cik"]))
                if t:
                    m[t] = float(row["val"])
            F[(key, y)] = m
            cnt.append(len(m))
        print(f"  [가치] {key}: 연도별 종목 수 {cnt}")
    bad = ("financ", "utilit", "real estate", "bank", "insur", "금융", "유틸", "부동산", "은행", "보험", "증권")
    elig = [t for t in frames if capmap.get(t) in ("대형", "중형") and not any(b in str((uni.get(t) or {}).get("sector") or "").lower() for b in bad)]
    Cl = pd.concat({t: frames[t]["close"] for t in elig}, axis=1).reindex(cal, method="ffill", limit=2)
    Op = pd.concat({t: frames[t]["open"] for t in elig}, axis=1).reindex(cal)
    Stg = pd.concat({t: frames[t]["stage"] for t in elig}, axis=1).reindex(cal, method="ffill", limit=2)
    def rank_year(Y, at):
        """Y년 5월 리밸런스: Y-1년 재무 · at = 리밸런스 직전 주 (가격 기준)"""
        fy = Y - 1
        d0 = Cl.index[Cl.index.searchsorted(pd.Timestamp(f"{fy}-06-30")) - 1] if Cl.index[0] < pd.Timestamp(f"{fy}-06-30") else None
        rows = []
        for t in elig:
            fl, oi, a = F.get(("float", fy), {}).get(t), F.get(("oi", fy), {}).get(t), F.get(("assets", fy), {}).get(t)
            p_now = Cl.at[at, t] if at in Cl.index else np.nan
            p0 = Cl.at[d0, t] if d0 is not None else np.nan
            if not fl or fl < 5e8 or oi is None or not a or not (p_now > 0) or not (p0 > 0):
                continue
            mc = fl * p_now / p0
            ni, cfo, cx = F.get(("ni", fy), {}).get(t), F.get(("cfo", fy), {}).get(t), F.get(("capex", fy), {}).get(t) or 0.0
            g_ = lambda k, y: F.get((k, y), {}).get(t)
            ni3 = g_("ni", fy - 3)
            gr = ((ni / ni3) ** (1 / 3) - 1) if (ni is not None and ni3 is not None and ni > 0 and ni3 > 0) else np.nan
            pe_ = mc / ni if (ni is not None and ni > 0) else np.nan
            dv = (g_("div", fy) or g_("div2", fy) or 0.0) / mc
            rv, rv1 = g_("rev", fy) or g_("rev2", fy), g_("rev", fy - 1) or g_("rev2", fy - 1)
            iv, iv1 = g_("inv", fy), g_("inv", fy - 1)
            inv_bad = bool(iv and iv1 and rv and rv1 and iv1 > 0 and rv1 > 0 and (iv / iv1) > (rv / rv1) * 1.1)
            eqv, debt = g_("eq", fy), g_("ltd", fy) if g_("ltd", fy) is not None else g_("ltd2", fy)
            de = (debt or 0.0) / eqv if eqv and eqv > 0 else np.nan
            rows.append(dict(t=t, mc=mc, ey=oi / mc, roa=oi / a, pe=(ni / mc) if ni is not None else np.nan,
                             fcf=((cfo - cx) / mc) if cfo is not None else np.nan, stg=Stg.at[at, t] if at in Stg.index else np.nan,
                             gr=gr, peg=(pe_ / (gr * 100)) if (pe_ > 0 and gr > 0) else np.nan,
                             lyn=((gr + dv) * 100 / pe_) if (pe_ > 0 and gr == gr) else np.nan, de=de, inv_bad=inv_bad,
                             pb=(mc / eqv) if eqv and eqv > 0 else np.nan, pe2=pe_,
                             cr=(g_("ca", fy) / g_("cl", fy)) if (g_("ca", fy) and g_("cl", fy)) else np.nan,
                             nloss=sum(1 for y in range(fy - 4, fy + 1) if (g_("ni", y) is not None and g_("ni", y) <= 0)),
                             nyrs=sum(1 for y in range(fy - 4, fy + 1) if g_("ni", y) is not None),
                             roe_min=min([g_("ni", y) / g_("eq", y) for y in range(fy - 4, fy + 1) if g_("ni", y) is not None and g_("eq", y)] or [np.nan]),
                             roe_n=sum(1 for y in range(fy - 4, fy + 1) if g_("ni", y) is not None and g_("eq", y) and g_("eq", y) > 0)))
        d = pd.DataFrame(rows)
        if d.empty:
            return d
        pos = d[d["ey"] > 0].copy()
        pos["magic"] = pos["ey"].rank(ascending=False) + pos["roa"].rank(ascending=False)
        return d.merge(pos[["t", "magic"]], on="t", how="left")
    rebal = []
    for Y in range(2010, y_last + 2):
        k = Cl.index.searchsorted(pd.Timestamp(f"{Y}-05-01"))
        if 1 <= k < len(Cl.index):
            rebal.append((Y, k))
    picks = {}
    for Y, k in rebal:
        d = rank_year(Y, Cl.index[k - 1])
        if d.empty:
            continue
        mg = d.dropna(subset=["magic"]).sort_values("magic")
        picks[Y] = {"모든 대·중형 (같은 비중)": list(d["t"]),
                    "마법공식 상위 30": list(mg["t"][:n_hold]),
                    "FCF 수익률 상위 30": list(d[d["fcf"] > 0].sort_values("fcf", ascending=False)["t"][:n_hold]),
                    "이익수익률(낮은 PER) 상위 30": list(d[d["pe"] > 0].sort_values("pe", ascending=False)["t"][:n_hold]),
                    "마법공식 상위 30 · 1·2단계만": list(mg[mg["stg"].isin([1, 2])]["t"][:n_hold]),
                    "마법공식 상위 30 · 2단계만": list(mg[mg["stg"] == 2]["t"][:n_hold]),
                    "마법공식 상위 30 · 4단계 되면 팔고 현금": list(mg["t"][:n_hold])}
        pg = d[(d["gr"] >= 0.05) & (d["peg"] > 0)].sort_values("peg")
        ly = d[(d["gr"] >= 0.15) & (d["gr"] <= 0.5) & (d["peg"] <= 1) & ~d["inv_bad"] & ~(d["de"] > 0.5)].sort_values("peg")
        picks[Y].update({"[린치] PEG 낮은 30 (성장 5%+)": list(pg["t"][:n_hold]),
                         "[린치] 종합 (성장 15~50% · PEG≤1 · 부채 적음 · 재고 정상)": list(ly["t"][:n_hold]),
                         "[린치] 종합 · 2단계만": list(ly[ly["stg"] == 2]["t"][:n_hold]),
                         "[린치] 린치 비율 2 이상": list(d[d["lyn"] >= 2].sort_values("lyn", ascending=False)["t"][:n_hold])})
        gd = d[(d["pe2"] > 0) & (d["pe2"] <= 15) & (d["pb"] > 0) & (d["pe2"] * d["pb"] <= 22.5) & ~(d["cr"] < 2) & d["cr"].notna()
               & (d["nloss"] == 0) & (d["nyrs"] >= 3)].assign(gx=lambda x: x["pe2"] * x["pb"]).sort_values("gx")
        gn = d[(d["pe2"] > 0) & (d["pb"] > 0) & (d["pe2"] * d["pb"] <= 22.5)].assign(gx=lambda x: x["pe2"] * x["pb"]).sort_values("gx")
        bq = d[(d["roe_min"] >= 0.15) & (d["roe_n"] >= 3) & (d["nloss"] == 0) & ~(d["de"] > 0.5) & (d["fcf"] > 0)]
        picks[Y].update({"[그레이엄] 방어적 투자자 (PER≤15·PER×PBR≤22.5·유동비율≥2·적자 없음)": list(gd["t"][:n_hold]),
                         "[그레이엄] 그레이엄 수보다 싼 30 (PER×PBR 낮은 순)": list(gn["t"][:n_hold]),
                         "[버핏] 우량 (ROE 15%+ 꾸준·부채 적음·적자 없음) · FCF 수익률 높은 30": list(bq.sort_values("fcf", ascending=False)["t"][:n_hold]),
                         "[버핏] 우량 · FCF 수익률 4%+만": list(bq[bq["fcf"] >= 0.04].sort_values("fcf", ascending=False)["t"][:n_hold]),
                         "[버핏] 우량 · FCF 높은 30 · 2단계만": list(bq[bq["stg"] == 2].sort_values("fcf", ascending=False)["t"][:n_hold])})
        print(f"  [가치] {Y}년 린치 종합 {len(ly)}개 · PEG 후보 {len(pg)}개 · 그레이엄 방어적 {len(gd)}개 · 버핏 우량 {len(bq)}개")
        print(f"  [가치] {Y}년 5월: 후보 {len(d)}개 · 마법공식 상위 5 {list(mg['t'][:5])}")
    if not picks:
        print("  [가치] 고를 종목이 없음 → 건너뜀"); return []
    idx = Cl.index
    starts = [k for Y, k in rebal if Y in picks]
    plist = [(Y, k) for Y, k in rebal if Y in picks]
    def run(name):
        sell4 = name.endswith("현금")
        eq, val = {}, 100.0
        for n_, (Y, k) in enumerate(plist):
            k2 = plist[n_ + 1][1] if n_ + 1 < len(plist) else len(idx) - 1
            ts = [t for t in picks[Y][name] if Cl.iloc[k][t] > 0]
            if not ts:
                for jj in range(k, k2 + 1):
                    eq[idx[jj]] = val
                continue
            sh = {t: val / len(ts) / Cl.iloc[k][t] for t in ts}
            last = {t: Cl.iloc[k][t] for t in ts}
            cash = 0.0
            for jj in range(k, k2 + 1):
                for t in list(sh):
                    px = Cl.iloc[jj][t]
                    if px > 0:
                        last[t] = px
                    if sell4 and jj > k and jj < k2 and Stg.iloc[jj][t] == 4:
                        o_ = Op.iloc[jj + 1][t]
                        cash += sh.pop(t) * (o_ if o_ > 0 else last[t])
                eq[idx[jj]] = cash + sum(sh[t] * last[t] for t in sh)
            val = eq[idx[k2]]
        return pd.Series(eq).sort_index()
    out = {}
    for name in picks[next(iter(picks))]:
        try:
            out[name] = run(name)
        except Exception as ex:
            print(f"  [가치] {name} 계산 실패: {ex}")
    e0 = idx[starts[0]]
    for b in ("SPY", "QQQ"):
        if b in dfs:
            s_ = dfs[b]["Close"].reindex(idx, method="ffill")
            out[f"{b} 그냥 보유"] = (s_ / s_.loc[e0] * 100)[idx >= e0]
    VALUE_CURVES.clear(); VALUE_CURVES.update(out)
    spy = out.get("SPY 그냥 보유")
    rows = []
    for name, eq in out.items():
        c = stats_curve(eq)
        a, b = stats_curve(eq[eq.index < pd.Timestamp("2018-05-01")]), stats_curve(eq[eq.index >= pd.Timestamp("2018-05-01")])
        win = ""
        if spy is not None and not name.startswith("SPY"):
            ks = [idx[k] for k in starts] + [idx[-1]]
            r1 = [eq.asof(ks[i + 1]) / eq.asof(ks[i]) - spy.asof(ks[i + 1]) / spy.asof(ks[i]) for i in range(len(ks) - 1)]
            win = f" · SPY보다 나은 해 {sum(x > 0 for x in r1)}/{len(r1)}"
        e1 = eq[eq.diff().fillna(0) != 0]
        sw = ""
        if spy is not None and len(e1) and e1.index[0] > eq.index[0] + pd.Timedelta(days=200):
            sw = f" · (첫 매수 {e1.index[0].date()}부터) 같은 기간 이 전략 {f_(stats_curve(eq[eq.index >= e1.index[0]]).get('cagr'))}% vs SPY {f_(stats_curve(spy[spy.index >= e1.index[0]]).get('cagr'))}%"
        print(f"  [가치] {name}: 연평균 {f_(c.get('cagr'))}% · 최대낙폭 {f_(c.get('mdd'))}% · 2010~2018 {f_(a.get('cagr'))}% · 2018~ {f_(b.get('cagr'))}%{win}{sw}")
        rows.append(curve_row(f"[가치] {name}", "SEC 재무 · 매년 5월 교체", eq))
    Y = max(picks)
    d = rank_year(Y + 1 if Y + 1 <= y_last + 1 else Y, idx[-1])
    if not d.empty:
        mg = d.dropna(subset=["magic"]).sort_values("magic").head(20)
        ly = d[(d["gr"] >= 0.15) & (d["gr"] <= 0.5) & (d["peg"] <= 1) & ~d["inv_bad"] & ~(d["de"] > 0.5)].sort_values("peg").head(20)
        print("  [가치] 지금 린치 종합 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · PEG {r.peg:.2f} · 성장 {r.gr * 100:.0f}%)" for r in ly.itertuples()))
        bq = d[(d["roe_min"] >= 0.15) & (d["roe_n"] >= 3) & (d["nloss"] == 0) & ~(d["de"] > 0.5) & (d["fcf"] > 0)].sort_values("fcf", ascending=False).head(20)
        print("  [가치] 지금 버핏 우량 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · FCF {r.fcf * 100:.1f}% · 최저 ROE {r.roe_min * 100:.0f}%)" for r in bq.itertuples()))
        gd = d[(d["pe2"] > 0) & (d["pe2"] <= 15) & (d["pb"] > 0) & (d["pe2"] * d["pb"] <= 22.5) & ~(d["cr"] < 2) & d["cr"].notna() & (d["nloss"] == 0)].sort_values("pe2").head(20)
        print("  [가치] 지금 그레이엄 방어적 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · PER {r.pe2:.1f} · PBR {r.pb:.1f})" for r in gd.itertuples()))
        print("  [가치] 지금 마법공식 상위 20: " + ", ".join(f"{r.t}({int(r.stg) if pd.notna(r.stg) else '-'}단계 · 이익수익률 {r.ey * 100:.0f}%)" for r in mg.itertuples()))
    return rows


def _french_table(text):
    """케네스 프렌치 CSV의 첫 표(월별 · 가치가중)를 DataFrame으로 (% 수익률 → 소수)"""
    import re
    lines = text.splitlines()
    i = next(k for k, l in enumerate(lines) if re.match(r"^\s*\d{6}\s*,", l))
    head = [h.strip() for h in lines[i - 1].split(",")]
    rows = []
    for l in lines[i:]:
        if not re.match(r"^\s*\d{6}\s*,", l):
            break
        rows.append([x.strip() for x in l.split(",")])
    df = pd.DataFrame([r[1:] for r in rows], columns=head[1:len(rows[0])], index=pd.to_datetime([r[0] for r in rows], format="%Y%m"))
    return df.apply(pd.to_numeric, errors="coerce").replace([-99.99, -999], np.nan) / 100


def french_study():
    """케네스 프렌치 데이터 라이브러리(1926년~, 상장폐지 종목 포함 · 생존 편향 없음)로 가치·수익성(우량)·모멘텀(추세)·크기 효과를 100년 동안 확인"""
    import io, zipfile, requests
    base = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
    def get(name):
        r = requests.get(base + name, timeout=60, headers={"User-Agent": "Mozilla/5.0 (research backtest)"})
        r.raise_for_status()
        z = zipfile.ZipFile(io.BytesIO(r.content))
        return _french_table(z.read(z.namelist()[0]).decode("latin-1"))
    ff = get("F-F_Research_Data_Factors_CSV.zip")
    mkt = (ff["Mkt-RF"] + ff["RF"]).rename("시장 전체")
    sets = {"가치(장부가/시가)": ("Portfolios_Formed_on_BE-ME_CSV.zip", "Hi 10", "Lo 10", "싼 10%", "비싼 10%"),
            "수익성(영업이익/자본 · 버핏식 우량)": ("Portfolios_Formed_on_OP_CSV.zip", "Hi 10", "Lo 10", "수익성 높은 10%", "낮은 10%"),
            "모멘텀(지난 12개월 · 추세)": ("10_Portfolios_Prior_12_2_CSV.zip", "Hi PRIOR", "Lo PRIOR", "많이 오른 10%", "많이 내린 10%"),
            "크기(시가총액)": ("Portfolios_Formed_on_ME_CSV.zip", "Lo 10", "Hi 10", "가장 작은 10%", "가장 큰 10%")}
    S_ = {}
    for nm, (fn_, a, b, la, lb) in sets.items():
        try:
            t = get(fn_)
            S_[f"{nm} · {la}"], S_[f"{nm} · {lb}"] = t[a], t[b]
        except Exception as ex:
            print(f"  [100년] {nm} 받기 실패: {ex}")
    hv, hm = S_.get("가치(장부가/시가) · 싼 10%"), S_.get("모멘텀(지난 12개월 · 추세) · 많이 오른 10%")
    if hv is not None and hm is not None:
        S_["가치 싼 10% + 모멘텀 오른 10% 반반 (매달 맞춤)"] = pd.concat([hv, hm], axis=1).dropna().mean(axis=1)
    S_["시장 전체"] = mkt
    eras = [("1927~1962", "1927-01", "1962-12"), ("1963~1999", "1963-01", "1999-12"), ("2000~2009", "2000-01", "2009-12"), ("2010~", "2010-01", "2100-12")]
    def st(r):
        r = r.dropna()
        if len(r) < 24:
            return None, None
        eq = (1 + r).cumprod()
        return ((eq.iloc[-1]) ** (12 / len(r)) - 1) * 100, (eq / eq.cummax() - 1).min() * 100
    for nm, r in S_.items():
        c, m = st(r)
        parts = []
        for en, a, b in eras:
            ce, _ = st(r[(r.index >= a) & (r.index <= b)])
            parts.append(f"{en} {f_(ce)}%")
        print(f"  [100년] {nm} ({r.dropna().index[0].year}~): 연평균 {f_(c)}% · 최대낙폭 {f_(m)}% · " + " · ".join(parts))
    return []


def fred_series(sid):
    """FRED(미국 연준 경제 데이터) 일별 시계열 (키 없이 CSV)"""
    import io, requests
    for k in range(3):                           # FRED가 가끔 느려서 3번까지 다시 시도
        try:
            r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", timeout=120, headers={"User-Agent": "Mozilla/5.0 (research backtest)"})
            r.raise_for_status(); break
        except Exception:
            if k == 2:
                raise
            time.sleep(10)
    d = pd.read_csv(io.StringIO(r.text))
    d.columns = ["date", "v"]
    return pd.Series(pd.to_numeric(d["v"], errors="coerce").values, index=pd.to_datetime(d["date"])).dropna()


def macro_study(dfs, cal, market, base_run, ms0):
    """공포 지수(VIX)·신용 스프레드(하이일드 회사채 - 국채, FRED)가 와인스테인 규칙과 어울리는지:
       ① VIX 높을 때 QQQ를 산 뒤 수익 ② QQQ 사고팔기: 와인스테인(시장 4단계면 현금)에 VIX 바닥 재매수·신용 스프레드 경고를 섞으면
       ③ 개별주 신호를 낸 주의 VIX·신용 스프레드에 따라 성과가 다른가"""
    if "^VIX" not in dfs or "QQQ" not in dfs:
        print("  [공포 지표] VIX·QQQ 데이터 없음 → 건너뜀"); return []
    vix = dfs["^VIX"]["Close"].reindex(cal, method="ffill")
    qo, qc = dfs["QQQ"]["Open"].reindex(cal, method="ffill"), dfs["QQQ"]["Close"].reindex(cal, method="ffill")
    mk = market.reindex(cal, method="ffill").shift(1)                     # 지난주 판단으로 이번 주 행동
    hy, hy_nm = None, ""
    if "HYG" in dfs and "IEF" in dfs:                # FRED는 GitHub 서버에서 자주 막혀서 ETF 비율로: 하이일드÷국채가 26주 평균보다 3% 넘게 낮으면 경고
        hy = (dfs["HYG"]["Close"] / dfs["IEF"]["Close"].reindex(dfs["HYG"].index, method="ffill")).reindex(cal, method="ffill")
        hy_nm = "신용 시장(HYG÷IEF)"
    if hy is not None:
        widen = (hy < hy.rolling(26).mean() * 0.97)
        print(f"  [공포 지표] {hy_nm}: 지금 {hy.iloc[-1]:.3f} · 26주 평균 {hy.rolling(26).mean().iloc[-1]:.3f} · 경고(26주 평균보다 3% 넘게 낮음) 비율 {widen.mean() * 100:.0f}%")
    print(f"  [공포 지표] VIX 지금 {vix.iloc[-1]:.1f} · 52주 최고 {vix.iloc[-52:].max():.1f}")
    # ① VIX 높을 때 QQQ 매수 뒤
    c, o = qc.values, qo.values
    def fwd(lab, idx):
        rows, last = [], -99
        for i in idx:
            if i - last < 13 or i + 53 >= len(cal):
                continue
            last = i; e = o[i + 1]
            rows.append({h: c[i + h] / e - 1 for h in (13, 26, 52)} | {"dd": np.nanmin(c[i + 1:i + 14]) / e - 1})
        if not rows:
            print(f"  [공포 지표] {lab}: 0건"); return
        d = pd.DataFrame(rows)
        print(f"  [공포 지표] {lab}: {len(d)}건 · " + " · ".join(f"{h}주 뒤 평균 {d[h].mean() * 100:+.1f}% (오른 비율 {(d[h] > 0).mean() * 100:.0f}%)" for h in (13, 26, 52))
              + f" · 13주 안 추가 하락 평균 {d['dd'].mean() * 100:.1f}%")
    v = vix.values; m4 = vix.rolling(4).max().values; mkv = mk.values
    allw = np.arange(len(cal))
    fwd("QQQ 아무 주에나", allw[::4])
    for th in (25, 30, 40):
        fwd(f"QQQ · VIX {th} 이상인 주", np.where(v >= th)[0])
    peak = (m4 >= 35) & (v <= m4 * 0.8)
    fwd("QQQ · VIX 35+ 찍고 20% 내려온 주 (공포 정점 지남)", np.where(peak)[0])
    fwd("QQQ · VIX 30+ · 시장 4단계", np.where((v >= 30) & (mkv == 4))[0])
    fwd("QQQ · VIX 30+ · 시장 4단계 아님", np.where((v >= 30) & (mkv != 4))[0])
    if hy is not None:
        fwd(f"QQQ · {hy_nm} 경고 중", np.where(widen.values)[0])
    # ② QQQ 사고팔기
    def sim(name, inpos):
        eq, sh, cash, n_in = [], 0.0, 100.0, 0
        for i in range(len(cal)):
            want = bool(inpos[i])
            if want and sh == 0 and o[i] > 0:
                sh, cash = cash / o[i], 0.0
            elif not want and sh > 0 and o[i] > 0:
                cash, sh = sh * o[i], 0.0
            n_in += want
            eq.append(cash + sh * c[i])
        e = pd.Series(eq, index=cal)
        st = stats_curve(e)
        yr = e.resample("YE").last().pct_change() * 100
        g = lambda y: yr.get(pd.Timestamp(f"{y}-12-31"), np.nan)
        print(f"  [공포 지표] QQQ {name}: 연평균 {f_(st.get('cagr'))}% · 최대낙폭 {f_(st.get('mdd'))}% · 보유 {n_in / len(cal) * 100:.0f}% · "
              f"2008 {f_(g(2008))}% · 2020 {f_(g(2020))}% · 2022 {f_(g(2022))}%")
    hold = np.ones(len(cal), bool)
    w4 = mkv != 4
    sim("그냥 보유", hold)
    sim("와인스테인 (시장 4단계면 현금)", w4)
    re_ = w4.copy(); k_end = -1
    for i in range(len(cal)):
        if peak[i - 1] if i > 0 else False:
            k_end = i + 26
        if i <= k_end:
            re_[i] = True
    sim("와인스테인 + VIX 공포 정점 지나면 26주 다시 보유", re_)
    if hy is not None:
        wv = np.r_[False, widen.values[:-1]]
        sim(f"{hy_nm} 경고면 현금", ~wv)
        sim(f"와인스테인 + {hy_nm} 경고면 현금", w4 & ~wv)
        sim(f"와인스테인 + {hy_nm} 경고면 현금 + VIX 정점 재매수", (w4 & ~wv) | (re_ & ~w4))
    # ③ 개별주 신호와 VIX·스프레드
    sig0 = base_run[0]
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    sv = np.array([vix.asof(d) for d in sig0["sig_date"]], dtype=float)
    hi = sig0["score"].values >= ms0
    for lab, m in (("VIX 15 미만", sv < 15), ("VIX 15~25", (sv >= 15) & (sv < 25)), ("VIX 25~35", (sv >= 25) & (sv < 35)), ("VIX 35 이상", sv >= 35)):
        a, b = stats_trades(sig0[m & nd]), stats_trades(sig0[m & nd & hi])
        print(f"  [공포 지표] 개별주 신호 · {lab}: 모든 신호 {a.get('n', 0)}건 평균 {f_(a.get('avgR'))}R 승률 {f_(a.get('win'))}% · {ms0}점+ {b.get('n', 0)}건 평균 {f_(b.get('avgR'))}R 승률 {f_(b.get('win'))}%")
    if hy is not None:
        sw = np.array([bool(widen.asof(d)) if pd.notna(widen.asof(d)) else False for d in sig0["sig_date"]])
        for lab, m in ((f"{hy_nm} 경고 중", sw), (f"{hy_nm} 정상", ~sw)):
            a, b = stats_trades(sig0[m & nd]), stats_trades(sig0[m & nd & hi])
            print(f"  [공포 지표] 개별주 신호 · {lab}: 모든 신호 {a.get('n', 0)}건 평균 {f_(a.get('avgR'))}R 승률 {f_(a.get('win'))}% · {ms0}점+ {b.get('n', 0)}건 평균 {f_(b.get('avgR'))}R 승률 {f_(b.get('win'))}%")
    return []


def index_long_study():
    """와인스테인 시장 단계 규칙을 지수로 오래 확인 (S&P500 1928년~ · 나스닥 1971년~). 지수는 상장폐지 문제 없음.
       가격 지수라 배당(S&P 연 2~4%)은 빠지고, 현금 이자도 0으로 둠 (두 효과가 어느 정도 상쇄)"""
    import yfinance as yf
    for tk, nm, st0 in (("^GSPC", "S&P500", "1927-12-01"), ("^IXIC", "나스닥", "1971-02-01")):
        try:
            d = yf.download(tk, start=st0, interval="1wk", auto_adjust=False, progress=False)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            d = d[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
        except Exception as ex:
            print(f"  [긴 기간] {nm} 받기 실패: {ex}"); continue
        if len(d) < 200:
            print(f"  [긴 기간] {nm} 데이터 부족 ({len(d)}주)"); continue
        f = S.indicators(d)
        stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).shift(1).values      # 지난주 판단 → 이번 주 행동
        c = f["close"].values
        ret = np.r_[0, c[1:] / c[:-1] - 1]
        idx = f.index
        def run(lab, inpos):
            eq = np.cumprod(1 + np.where(inpos, ret, 0.0))
            e = pd.Series(eq, index=idx)
            e = e[idx >= idx[60]]
            st = stats_curve(e)
            eras = [("~1949", None, "1949-12-31"), ("1950~1979", "1950-01-01", "1979-12-31"), ("1980~1999", "1980-01-01", "1999-12-31"),
                    ("2000~2009", "2000-01-01", "2009-12-31"), ("2010~", "2010-01-01", None)]
            parts = []
            for en, a, b in eras:
                m = np.ones(len(e), bool)
                if a: m &= e.index >= pd.Timestamp(a)
                if b: m &= e.index <= pd.Timestamp(b)
                if m.sum() > 52:
                    parts.append(f"{en} {f_(stats_curve(e[m]).get('cagr'))}% (낙폭 {f_(stats_curve(e[m]).get('mdd'))}%)")
            print(f"  [긴 기간] {nm} {lab} ({e.index[0].year}~): 연평균 {f_(st.get('cagr'))}% · 최대낙폭 {f_(st.get('mdd'))}% · 보유 {np.mean(inpos[60:]) * 100:.0f}% · " + " · ".join(parts))
        run("그냥 보유", np.ones(len(c), bool))
        run("4단계면 현금 (지금 규칙)", stg != 4)
        run("2단계일 때만 보유", stg == 2)
        run("3·4단계면 현금", ~np.isin(stg, [3, 4]))
    return []


def threshold_study(frames, cal, base_run, mp, fill, msmall, capmap, n=8, levels=(70, 72, 75, 78, 80, 85)):
    """매수 점수 기준(70~85점)을 흔들기(시작 주 무작위 + 점수 ±3 흔들기)로 비교 · 80점과 비교해 나은 횟수도 셈"""
    sig0 = base_run[0]
    rng = np.random.default_rng(41)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows, res = [], {}
    for ms in levels:
        e_, t_ = run_portfolio(sig0, frames, cal, ms, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[점수 기준] {ms}점 이상 매수", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 200:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sig0[sig0["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[ms] = (cg, md)
    base = res.get(80, ([], []))[0]
    for (ms, (cg, md)), r_ in zip(res.items(), rows):
        win = sum(1 for a, b in zip(cg, base) if a > b) if ms != 80 else None
        print(f"  [점수 기준] {ms}점 이상: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · {r_['desc']} | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · "
              f"낙폭 중앙값 {f_(np.nanmedian(md))}% (가장 깊은 {f_(np.nanmin(md))}%)" + (f" · 80점보다 나은 횟수 {win}/{min(len(cg), len(base))}" if win is not None else ""))
    return rows


def chop_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=8):
    """'30주선 왕복': 신호 전 2년(104주) 동안 주봉 종가가 30주선 위아래로 오간 횟수. 자주 오간 종목의 돌파·풀백 성과가 나쁜지 보고
       감점·제외 시안을 흔들기로 비교"""
    for t, f in frames.items():
        if "x30" in f:
            continue
        up = (f["close"] > f["ma30"]).astype(float).where(f["ma30"].notna())
        f["x30"] = (up.diff().abs() == 1).astype(float).rolling(104, min_periods=78).sum()
    sig0 = base_run[0]
    xs = np.array([frames[t]["x30"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    ok = ~np.isnan(xs)
    q1, q2 = np.nanpercentile(xs[ok & nd], [33, 67])
    print(f"  [30주선 왕복] 2년 왕복 횟수 하위 1/3 ≤ {q1:.0f}번 · 상위 1/3 ≥ {q2:.0f}번 (중앙값 {np.nanmedian(xs[ok & nd]):.0f}번)")
    hi80 = sig0["score"].values >= ms0
    for lab, m in ((f"적게 왕복 (≤{q1:.0f}번)", xs <= q1), (f"중간 ({q1:.0f}~{q2:.0f}번)", (xs > q1) & (xs < q2)), (f"자주 왕복 (≥{q2:.0f}번)", xs >= q2)):
        for nm, mm in (("모든 신호", m & nd & ok), (f"{ms0}점+", m & nd & ok & hi80)):
            st = stats_trades(sig0[mm])
            print(f"  [30주선 왕복] {nm} · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for tk in ("ATR", "FTV", "EG", "BRK-B", "MOH", "POOL"):
        if tk in frames:
            v = frames[tk]["x30"].dropna()
            print(f"  [30주선 왕복] {tk} 지금 2년 왕복 {v.iloc[-1]:.0f}번" if len(v) else f"  [30주선 왕복] {tk} 자료 부족")
    hit = (xs >= q2) & ok
    variants = [("지금", sig0), (f"자주 왕복(≥{q2:.0f}번) -10점", sig0.assign(score=np.clip(sig0["score"].values - np.where(hit, 10, 0), 0, 100))),
                (f"자주 왕복(≥{q2:.0f}번) 안 삼", sig0[~hit]), (f"적게 왕복(≤{q1:.0f}번) +5점", sig0.assign(score=np.clip(sig0["score"].values + np.where((xs <= q1) & ok, 5, 0), 0, 100)))]
    rng = np.random.default_rng(37)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[30주선 왕복] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 200:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [30주선 왕복] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def sector_conc_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, secmap, n=8):
    """업종 분산 vs 강한 업종 집중: 지금(제한 없음) / 업종당 최대 1·2종목 / 그 주 업종 ETF RS 상위 2·3개 업종 종목만 / 상위 3개 + 업종당 최대 3.
       흔들기 n번(시작 주·순서)으로 중앙값 비교"""
    sig0 = base_run[0]
    rep = {}
    for t, f in frames.items():                     # 업종마다 대표 종목의 업종 ETF RS(sec_rs)
        sc_ = secmap.get(t)
        if sc_ and sc_ not in rep and "sec_rs" in f and f["sec_rs"].notna().sum() > 100:
            rep[sc_] = f["sec_rs"]
    R = pd.DataFrame(rep).reindex(cal, method="ffill")
    rank = R.rank(axis=1, ascending=False)
    rk = np.array([rank[secmap.get(t)].asof(d) if secmap.get(t) in rank else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    for lab, m in (("업종 RS 1~2위", rk <= 2), ("업종 RS 3~5위", (rk >= 3) & (rk <= 5)), ("업종 RS 6위 이하", rk >= 6)):
        st = stats_trades(sig0[m & nd])
        print(f"  [업종 집중] 신호 · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    variants = [("지금 (업종 제한 없음)", sig0, None), ("분산: 업종당 최대 2종목", sig0, 2), ("분산: 업종당 최대 1종목", sig0, 1),
                ("집중: 업종 RS 상위 3개 업종만", sig0[rk <= 3], None), ("집중: 업종 RS 상위 2개 업종만", sig0[rk <= 2], None),
                ("집중: 상위 3개 업종 + 업종당 최대 3종목", sig0[rk <= 3], 3)]
    rng = np.random.default_rng(23)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg, msec in variants:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, max_sector=msec, secmap=secmap if msec else None)
        rows.append(curve_row(f"[업종 집중] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk", max_sector=msec, secmap=secmap if msec else None)
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [업종 집중] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 · 2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def inverse_study(dfs, cal, start):
    """인버스(PSQ) 비교. PSQ 주간 수익 ≈ -QQQ 주간 수익(실제는 매일 리셋이라 횡보장에선 더 손해, 비용 연 0.95% 반영).
       그냥 보유 / 4단계면 현금(지금) / 4단계면 PSQ 50%·100% / 반등 실패·4단계면 PSQ 100% → 주봉 종가 30주선 위면 QQQ 복귀.
       이번 주 종가로 정하고 다음 주 수익부터 반영."""
    flat = S.CFG["flat_pct"]
    if "QQQ" not in dfs:
        return
    f = S.indicators(dfs["QQQ"])
    stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
    f = f.reindex(cal, method="ffill"); stg = stg.reindex(cal, method="ffill")
    o, h, c, ma, sl = f["open"].values, f["high"].values, f["close"].values, f["ma30"].values, f["slope"].values
    st4 = (stg == 4).values
    below = c < ma
    fail = (sl <= flat) & np.r_[False, below[:-1]] & (h >= ma * 0.99) & below & (c < o)
    ret = pd.Series(c, index=cal).pct_change().fillna(0).values
    fee = 0.0095 / 52
    def run(rule):
        pos, eq, wk_inv = 1.0, [1.0], 0
        for k in range(1, len(cal)):
            r = pos * ret[k] if pos >= 0 else (-pos) * (-ret[k] - fee)
            eq.append(eq[-1] * (1 + r))
            if pos < 0:
                wk_inv += 1
            if rule == "hold":
                pos = 1.0
            elif rule == "cash":
                pos = 0.0 if st4[k] else 1.0
            elif rule in ("p50", "p100"):
                pos = (-0.5 if rule == "p50" else -1.0) if st4[k] else 1.0
            elif rule in ("fail", "fail50"):
                inv = -1.0 if rule == "fail" else -0.5
                if st4[k] or fail[k]:
                    pos = inv
                elif not below[k]:
                    pos = 1.0
        e = pd.Series(eq, index=cal) * 100
        return e[e.index >= pd.Timestamp(start)], wk_inv
    for nm, rule in (("그냥 보유", "hold"), ("4단계면 현금 (지금)", "cash"), ("4단계면 PSQ 50%", "p50"),
                     ("4단계면 PSQ 100%", "p100"), ("반등 실패·4단계면 PSQ 50% (30주선 위 복귀)", "fail50"),
                     ("반등 실패·4단계면 PSQ 100% (30주선 위 복귀)", "fail")):
        e, wi = run(rule)
        r_ = curve_row(f"[인버스] QQQ · {nm}", f"인버스 보유 {wi}주", e)
        y20 = (e.resample("YE").last().pct_change() * 100).get(pd.Timestamp("2020-12-31"), np.nan)
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2020 {f_(y20)}% · 2022 {f_(r_['y22'])}% · 최악의 해 {f_(r_['worst'])}% · {r_['desc']}")


def value_weinstein_compare(curves, w_eq):
    """같은 기간(가치 첫 리밸런스~) 와인스테인 시스템 vs 가치 전략, 그리고 50:50 섞기(4주마다 리밸런스)."""
    if not curves:
        print("  [가치 vs 와인스테인] 가치 곡선 없음 (SEC 데이터 실패?)")
        return
    t0 = min(e.dropna().index[0] for e in curves.values())
    w = w_eq.dropna(); w = w[w.index >= t0]
    def show(nm, e):
        e = e.dropna()
        a = stats_curve(e)
        b = stats_curve(e[e.index >= pd.Timestamp("2018-05-01")])
        print(f"  [가치 vs 와인스테인] {nm}: 연평균 {f_(a.get('cagr'))}% · 최대낙폭 {f_(a.get('mdd'))}% · 2018~ {f_(b.get('cagr'))}% "
              f"(낙폭 {f_(b.get('mdd'))}%) · 기간 {e.index[0].date()}~{e.index[-1].date()}")
    show("와인스테인 시스템", w)
    for nm, e in curves.items():
        e2 = e.reindex(w.index, method="ffill").dropna()
        show(nm, e2)
        if "그냥 보유" in nm:
            continue
        df = pd.concat([w, e2], axis=1).dropna()
        df.columns = ["w", "v"]
        r = df.pct_change().fillna(0).values
        ww, out = np.array([0.5, 0.5]), []
        for k in range(len(r)):
            ww = ww * (1 + r[k])
            out.append(ww.sum())
            if k % 4 == 3:
                ww = np.full(2, ww.sum() / 2)
        show(f"50:50 와인스테인 + {nm}", pd.Series(out, index=df.index) * 100)
    cr = pd.concat([w.pct_change()] + [curves[n].reindex(w.index, method="ffill").pct_change().rename(n) for n in curves], axis=1).dropna()
    if len(cr.columns) > 1:
        print("  [가치 vs 와인스테인] 주간 수익 상관계수: " + " · ".join(f"{n} {cr.iloc[:, 0].corr(cr[n]):.2f}" for n in cr.columns[1:]))


def index_exit_study(dfs, cal, start):
    """지수(QQQ·SPY) 매도 시점 비교: 그냥 보유 / 4단계면 현금(지금) / 30주선 아래 주봉 마감 즉시 매도 /
       30주선 평평·하락 중 아래에서 반등해 30주선(99%+)에 닿고 실패(음봉·종가 30주선 아래)하면 매도 (+4단계) /
       반등 실패에 절반·4단계에 전부. 재진입: 주봉 종가가 30주선 위이고 4단계 아님. 이번 주 종가로 정하고 다음 주 수익부터 반영(수수료 무시)"""
    flat = S.CFG["flat_pct"]
    rows = []
    for tk in ("QQQ", "SPY"):
        if tk not in dfs:
            continue
        f = S.indicators(dfs[tk])
        stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
        f["ma60"] = f["close"].rolling(60, min_periods=40).mean()
        f = f.reindex(cal, method="ffill"); stg = stg.reindex(cal, method="ffill")
        o, h, c, ma, sl = f["open"].values, f["high"].values, f["close"].values, f["ma30"].values, f["slope"].values
        st4 = (stg == 4).values
        below = c < ma
        below60 = c < f["ma60"].values
        fail = (sl <= flat) & np.r_[False, below[:-1]] & (h >= ma * 0.99) & below & (c < o)
        ret = pd.Series(c, index=cal).pct_change().fillna(0).values
        def run(rule):
            pos, w, sw, eq = 1.0, [], 0, [1.0]
            for k in range(1, len(cal)):
                eq.append(eq[-1] * (1 + pos * ret[k]))
                new = pos
                if rule == "hold":
                    new = 1.0
                elif rule == "st4":
                    new = 0.0 if st4[k] else 1.0
                elif rule == "below":
                    new = 0.0 if below[k] else 1.0
                elif rule == "fail":
                    if st4[k] or fail[k]:
                        new = 0.0
                    elif not below[k]:
                        new = 1.0
                elif rule == "half":
                    if st4[k]:
                        new = 0.0
                    elif fail[k]:
                        new = min(pos, 0.5)
                    elif not below[k]:
                        new = 1.0
                elif rule in ("b30h", "b30h60"):   # 30주선 아래 마감이면 절반, 반등 실패·4단계(b30h60은 60주선 아래 마감도)면 전부, 30주선 위 마감에 다시 전부
                    if st4[k] or fail[k] or (rule == "b30h60" and below60[k]):
                        new = 0.0
                    elif below[k]:
                        new = min(pos, 0.5)
                    else:
                        new = 1.0
                elif rule in ("f60h", "f60a", "f60r"):   # 반등 실패·4단계는 전부, 60주선 아래 주봉 마감이면 절반(f60h·f60r) 또는 전부(f60a)
                    if st4[k] or fail[k]:
                        new = 0.0
                    elif below60[k]:
                        new = min(pos, 0.0 if rule == "f60a" else 0.5)
                    elif pos == 0.5 and rule == "f60r":         # 60주선 위로 돌아오면 다시 전부
                        new = 1.0
                    elif not below[k]:                          # 그 외엔 30주선 위 마감에 다시 전부
                        new = 1.0
                if new != pos:
                    sw += 1
                pos = new
            e = pd.Series(eq, index=cal) * 100
            return e[e.index >= pd.Timestamp(start)], sw
        for nm, rule in (("그냥 보유", "hold"), ("4단계면 현금 (지금)", "st4"), ("30주선 아래 마감 즉시 매도", "below"),
                         ("30주선 반등 실패면 매도 (+4단계)", "fail"), ("반등 실패에 절반 · 4단계에 전부", "half"),
                         ("반등 실패 + 60주선 아래 마감이면 절반 (30주선 회복에 복귀)", "f60h"),
                         ("반등 실패 + 60주선 아래 마감이면 전부 (30주선 회복에 복귀)", "f60a"),
                         ("반등 실패 + 60주선 아래 마감이면 절반 (60주선 회복에 복귀)", "f60r"),
                         ("30주선 아래 마감 절반 · 반등 실패·4단계에 전부", "b30h"),
                         ("30주선 아래 마감 절반 · 반등 실패·4단계·60주선 아래에 전부", "b30h60")):
            e, sw = run(rule)
            yrs = max((e.index[-1] - e.index[0]).days / 365.25, 1)
            r_ = curve_row(f"[지수 매도] {tk} · {nm}", f"매매 {sw}번 (연 {sw / yrs:.1f}번)", e)
            rows.append(r_)
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · 최악의 해 {f_(r_['worst'])}% · {r_['desc']}")
        print(f"  [지수 매도] {tk} 반등 실패 신호가 나온 주: " + ", ".join(str(d.date()) for d in cal[fail & (cal >= pd.Timestamp(start))][:40]))
    return rows


def gate_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets, n=10):
    """덧셈 점수(80점+) vs '관문 → 셋업 → 순위': 관문(종목 1·2단계, 시장 4단계 아님, RS 0+, 이격 20% 이하, 손절폭 12% 이하)을
       모두 통과하고 셋업 A(26주+ 기저 돌파·거래량 2배) / B(2단계 첫·두번째 30주선 눌림) / C(큰 하락 뒤 회복 초기 돌파·첫 두 눌림) 중
       하나면 매수, 같은 주엔 RS 높은 순. 흔들기 n번(시작 주·순서)"""
    sig0 = base_run[0]
    add_setup_cols(frames)
    at = lambda col, dcol="sig_date": np.array([frames[t][col].asof(x) if t in frames and col in frames[t] else np.nan
                                                 for t, x in zip(sig0["ticker"], sig0[dcol])], dtype=float)
    st, mk, rs, ext, bl, pbn, rec = at("stage"), at("mkt"), at("rs"), at("ext"), at("base_len"), at("pb_n"), at("recov")
    evr = at("vr", "entry_date")
    stop_pct = ((sig0["entry"] - sig0["stop0"]) / sig0["entry"] * 100).values
    brk, pb = sig0["kind"].isin(["B12", "B2"]).values, (sig0["signal"] == "풀백").values
    gate = np.isin(st, [1, 2]) & (mk != 4) & (rs >= 0) & (ext <= 20) & (stop_pct <= 12)
    A = brk & (bl >= 26) & (evr >= 2)
    A15 = brk & (bl >= 26) & (evr >= 1.5)
    B = pb & (pbn <= 1)
    C = (rec == 1) & (brk | (pb & (pbn <= 1)))
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    for lab, m in (("관문 통과", gate), ("관문 · 셋업 A (기저 26주+ 돌파 · 거래량 2배)", gate & A), ("관문 · 셋업 B (첫·두번째 30주선 눌림)", gate & B),
                   ("관문 · 셋업 C (큰 하락 뒤 회복 초기)", gate & C), ("관문 · 셋업 A·B·C 중 하나", gate & (A | B | C)),
                   ("관문 · 셋업 없음", gate & ~(A | B | C)), ("관문 탈락", ~gate), (f"{ms0}점+", sig0["score"].values >= ms0),
                   (f"{ms0}점+ · 관문 탈락", (sig0["score"].values >= ms0) & ~gate)):
        s_ = stats_trades(sig0[m & nd])
        buckets.append((f"[관문·셋업] {lab}", s_))
        print(f"  [관문·셋업] {lab}: {s_.get('n', 0)}건 · 승률 {f_(s_.get('win'))}% · 평균 {f_(s_.get('avgR'))}R · 3R+ {f_(s_.get('big'))}% · 평균 수익 {f_(s_.get('ret'))}%")
    rsr = -np.nan_to_num(rs, nan=0.0)
    m5 = gate & ((A | B | C) | (sig0["score"].values >= ms0))
    variants = [("지금: 덧셈 점수 80점+", sig0, ms0, False),
                ("관문 + 셋업 A·B·C · RS 순", sig0[gate & (A | B | C)].assign(score=100.0, rk=rsr[gate & (A | B | C)]), 0, True),
                ("관문 + 셋업 (A는 거래량 1.5배) · RS 순", sig0[gate & (A15 | B | C)].assign(score=100.0, rk=rsr[gate & (A15 | B | C)]), 0, True),
                ("관문 + 80점+", sig0[gate], ms0, False),
                ("관문 + (셋업 또는 80점+) · 셋업 먼저", sig0[m5].assign(score=np.where((A | B | C)[m5], 100.0, sig0["score"].values[m5])), ms0, False)]
    rng = np.random.default_rng(19)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg, th, by_rs in variants:
        e_, t_ = run_portfolio(sg, frames, cal, th, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk" if by_rs else None)
        rows.append(curve_row(f"[관문·셋업] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 300:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            if by_rs:   # RS 순서는 유지하고 아주 작게만 흔듦
                sg2 = sg2.assign(rk=sg2["rk"] + r2.uniform(-0.5, 0.5, len(sg2)))
            else:
                sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, th, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [관문·셋업] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 · "
              f"~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% | 흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% "
              f"(하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def extended_study(frames, cal, start, base_run, ms0, mp, fill, msmall, capmap, buckets, n=8):
    """이격(30주선 대비 %)이 클 때 사도 되나: 2단계·대·중형·RS 0+ 종목이 52주 신고가로 주봉 마감한 주(8주에 한 번)를 매수 후보로 두고
       이격 구간별 성과, '이격 상관없이 산다' vs '이격 30/20/15% 넘으면 안 산다' 포트폴리오(남는 돈 QQQ) 비교. 손절은 돌파와 같은 매수가 -5%"""
    rows_ = []
    for t, f in frames.items():
        if capmap.get(t) not in ("대형", "중형"):
            continue
        c, ext, rs, st, upw = f["close"].values, f["ext"].values, f["rs"].values, f["stage"].values, f["ma_up_weeks"].values
        hi52 = f["close"].rolling(52, min_periods=40).max().values
        last = -99
        for i in np.where((f.index >= start) & (c >= hi52) & (st == 2) & (rs >= 0) & (upw > 0))[0]:
            if i - last < 8:
                continue
            tr = simulate_trade(f, i, "돌파")
            if tr is None:
                continue
            last = i
            ent, ex, e, px, R, wk, why, s0 = tr
            rows_.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0, R=R,
                              ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why, score=100.0, signal="돌파",
                              stage_label="2단계", dup=False, kind="NH", ext=float(ext[i])))
    d = pd.DataFrame(rows_)
    if d.empty:
        return []
    for lo, hi in ((0, 10), (10, 15), (15, 20), (20, 30), (30, 50), (50, 999)):
        m = (d["ext"] >= lo) & (d["ext"] < hi)
        st = stats_trades(d[m])
        buckets.append((f"[이격] 신고가 매수 · 30주선 +{lo}~{hi if hi < 999 else ''}%", st))
        print(f"  [이격] 신고가 매수 · 30주선 +{lo}~{hi if hi < 999 else ''}%: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · "
              f"평균 수익 {f_(st.get('ret'))}% · 3R+ {f_(st.get('big'))}% · 평균 보유 {f_(st.get('weeks'), 0)}주")
    rng = np.random.default_rng(17)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, sg in (("신고가 · 이격 상관없이 삼", d), ("신고가 · 이격 30% 넘으면 안 삼", d[d["ext"] < 30]),
                   ("신고가 · 이격 20% 넘으면 안 삼", d[d["ext"] < 20]), ("신고가 · 이격 15% 넘으면 안 삼", d[d["ext"] < 15]),
                   ("지금 앱 (80점+, 이격 20%+ 감점)", base_run[0])):
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[이격] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0 if nm.startswith("지금") else 0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [이격] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def setup_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets, n=12):
    """정석 셋업 확인: 2단계 몇 번째 30주선 눌림인지(첫 눌림 vs 3번째+), 2단계 나이(30주선 상승 주수),
       큰 하락(-40%+) 뒤 첫 2단계(회복 초기), 업종 1단계 vs 2단계. 점수 가감 시안을 흔들기 n번으로 비교"""
    sig0 = base_run[0]
    add_setup_cols(frames)
    at = lambda col: np.array([frames[t][col].asof(x) if t in frames else np.nan for t, x in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    pbn, upw, rec, ss = at("pb_n"), at("ma_up_weeks"), at("recov"), at("sec_stage")
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    pb = (sig0["signal"] == "풀백").values
    brk = sig0["kind"].isin(["B12", "B2"]).values
    sc = sig0["score"].values
    def line(lab, m):
        st = stats_trades(sig0[m & nd])
        buckets.append((f"[정석 셋업] {lab}", st))
        print(f"  [정석 셋업] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for lab, m in (("첫 30주선 눌림", pbn == 0), ("2번째 눌림", pbn == 1), ("3번째 눌림", pbn == 2), ("4번째+ 눌림", pbn >= 3)):
        line(f"풀백 · {lab}", pb & m)
        line(f"풀백 · {lab} · {ms0}점+", pb & m & (sc >= ms0))
    for lo, hi in ((0, 13), (13, 26), (26, 52), (52, 78), (78, 999)):
        line(f"2단계 나이 {lo}~{hi if hi < 999 else ''}주 · 전체", (upw >= lo) & (upw < hi))
    line("큰 하락 뒤 회복 초기 · 돌파", brk & (rec == 1)); line("그 외 · 돌파", brk & (rec != 1))
    line("큰 하락 뒤 회복 초기 · 풀백", pb & (rec == 1)); line("그 외 · 풀백", pb & (rec != 1))
    line("큰 하락 뒤 회복 초기 · 첫·두번째 눌림", pb & (rec == 1) & (pbn <= 1))
    for k in (1, 2, 3):
        line(f"업종 {k}단계 · 전체", ss == k); line(f"업종 {k}단계 · {ms0}점+", (ss == k) & (sc >= ms0))
    adj = {"지금": np.zeros(len(sig0)),
           "첫 눌림 +10 · 4번째+ 눌림 -10": np.where(pb & (pbn == 0), 10, 0) + np.where(pb & (pbn >= 3), -10, 0),
           "큰 하락 뒤 회복 초기(돌파·첫 두 눌림) +8": np.where((rec == 1) & (brk | (pb & (pbn <= 1))), 8, 0),
           "업종 1단계도 2단계와 같은 점수(+4)": np.where(ss == 1, 4, 0),
           "셋 모두": np.where(pb & (pbn == 0), 10, 0) + np.where(pb & (pbn >= 3), -10, 0)
                     + np.where((rec == 1) & (brk | (pb & (pbn <= 1))), 8, 0) + np.where(ss == 1, 4, 0)}
    rng = np.random.default_rng(13)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    for nm, a in adj.items():
        sgA = sig0.assign(score=np.clip(sig0["score"].values + a, 0, 100))
        e_, t_ = run_portfolio(sgA, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[정석 셋업] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 300:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sgA[sgA["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        r_ = rows[-1]
        print(f"  [정석 셋업] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 거래 {len(t_)}건 | "
              f"흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · 낙폭 중앙값 {f_(np.nanmedian(md))}%")
    return rows


def gray_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets, n=12):
    """회색지대(60~79점) 매수: 점수대별 신호 성과, 회색지대가 된 이유별 성과, 매수 기준 점수별 포트폴리오(시작 주·순서 흔들어 n번)"""
    sig0 = base_run[0]
    d = sig0[~sig0["dup"]] if "dup" in sig0 else sig0
    at = lambda col, dcol: np.array([frames[t][col].asof(x) if t in frames else np.nan for t, x in zip(d["ticker"], d[dcol])], dtype=float)
    ext, rs, ss, vr = at("ext", "sig_date"), at("rs", "sig_date"), at("sec_stage", "sig_date"), at("vr", "entry_date")
    stop_pct = ((d["entry"] - d["stop0"]) / d["entry"] * 100).values
    sc = d["score"].values
    def line(lab, m):
        st = stats_trades(d[m])
        buckets.append((f"[회색지대] {lab}", st))
        print(f"  [회색지대] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for lo, hi in ((80, 101), (75, 80), (70, 75), (60, 70), (50, 60)):
        line(f"{lo}~{hi - 1 if hi < 101 else 100}점", (sc >= lo) & (sc < hi))
    g = (sc >= 60) & (sc < 80)
    for lab, m in (("과열 (30주선 +15% 넘음)", ext > 15), ("RS 0 미만", rs < 0), ("업종 2단계 아님", ss != 2),
                   ("돌파 주 거래량 1.5배 미만", d["kind"].isin(["B12", "B2"]).values & (vr < 1.5)), ("손절폭 10% 넘음", stop_pct > 10)):
        line(f"60~79점 · {lab}", g & m)
        line(f"80점+ · {lab}", (sc >= 80) & m)
    rows = []
    rng = np.random.default_rng(11)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    for th in (80, 75, 70, 60):
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 360:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sig0[sig0["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e_, _ = run_portfolio(sg2, frames, cal2, th, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e_["equity"])
            cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        if cg:
            cg, md = np.array(cg, float), np.array(md, float)
            print(f"  [회색지대 흔들기 {len(cg)}번] {th}점 이상 매수: 연평균 중앙값 {f_(np.nanmedian(cg))}% · 하위 10% {f_(np.nanpercentile(cg, 10))}% · "
                  f"상위 10% {f_(np.nanpercentile(cg, 90))}% · 최대낙폭 중앙값 {f_(np.nanmedian(md))}% · 나쁜 쪽 10% {f_(np.nanpercentile(md, 10))}%")
    for th in (80, 70, 60):                       # 개별주만 (남는 돈 현금)
        e_, t_ = run_portfolio(sig0, frames, cal, th, max_pos=mp, fill=None, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[회색지대] 개별주만 {th}점 이상 · 남는 돈 현금", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · 2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def swap_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    """자리가 꽉 찼을 때 '확실히 좋은' 새 신호면 가장 약한 보유 종목을 팔고 갈아타기.
       확실히 좋은 = 1→2단계 돌파 · 대·중형 · 기저 26주+ · RS 0+ · (돌파 주 거래량 2배+) · (업종이 최근 13주 안에 1→2단계로 전환). 반환: 곡선 표 행"""
    sig0 = base_run[0]
    at = lambda col, dcol: np.array([frames[t][col].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0[dcol])], dtype=float)
    evr, bl, rs, ss = at("vr", "entry_date"), at("base_len", "sig_date"), at("rs", "sig_date"), at("sec_stage", "sig_date")
    def sec_turn(t, d):
        f = frames.get(t)
        if f is None:
            return False
        x = f["sec_stage"].loc[:d].tail(14)
        return len(x) > 1 and x.iloc[-1] == 2 and (x.iloc[:-1] == 1).any()
    turn = np.array([sec_turn(t, d) for t, d in zip(sig0["ticker"], sig0["sig_date"])])
    b12 = (sig0["kind"] == "B12").values & (sig0["ticker"].map(capmap) != "소형").values & (bl >= 26) & (rs >= 0)
    grades = {"A급 + 업종 1→2 전환": b12 & (evr >= 2) & turn, "A급 (업종 조건 없음)": b12 & (evr >= 2),
              "A급 + 업종 전환 (거래량 조건 없음)": b12 & turn}
    for nm, m in grades.items():
        st = stats_trades(sig0[m & ~sig0["dup"].values])
        print(f"  [갈아타기 A급] 신호 · {nm}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    orig = {(r.ticker, r.entry_date): r.R for r in sig0.itertuples()}
    rows = []
    e0, t0 = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    rows.append(curve_row("[갈아타기 A급] 지금 (갈아타기 없음)", f"거래 {len(t0)}건", e0["equity"]))
    for gnm in grades:
        for mode, mlab in (("worst", "점수 가장 낮은 종목"), ("worst_r", "수익률 가장 낮은 종목"), ("weak", "약해진 종목만")):
            if gnm != "A급 + 업종 1→2 전환" and mode != "worst":
                continue
            sg = sig0.assign(rot_ok=grades[gnm])
            e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, rotate=mode, rot_min=0, fill=fill, max_small=msmall, caps=capmap)
            sw = t_[t_["why"] == "갈아타기"] if len(t_) else t_
            lost = [orig.get((r.ticker, r.entry_date), np.nan) for r in sw.itertuples()] if len(sw) else []
            got = t_[t_["entry_date"].isin(sw["exit_date"]) & (t_["why"] != "갈아타기")] if len(sw) else sw   # 갈아탄 주에 새로 산 종목 (근사)
            rows.append(curve_row(f"[갈아타기 A급] {gnm} 오면 {mlab} 팔기", f"갈아타기 {len(sw)}번 · 거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
            if len(sw):
                print(f"    판 종목: 판 시점 평균 {sw['R'].mean():.2f}R · 계속 들고 있었다면 평균 {np.nanmean(lost):.2f}R  |  그 주 새로 산 종목 평균 {got['R'].mean():.2f}R ({len(got)}건)")
    return rows


def robust_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, n=20):
    """경로 의존성 확인: 시작 주(0~52주 늦춤)와 같은 주 신호 순서(점수 ±3 흔들기)를 무작위로 바꿔 n번 돌린 연평균 분포. 반환: 표 행"""
    sig0 = base_run[0]
    cap = sig0["ticker"].map(capmap)
    evr = np.array([frames[t]["vr"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["entry_date"])], dtype=float)
    bl = np.array([frames[t]["base_len"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    rs = np.array([frames[t]["rs"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    a_ = sig0["kind"].isin(["B12", "B2"]).values & (cap != "소형").values & (bl >= 26) & (evr >= 2) & (rs >= 0)
    sets = [("지금", sig0, mp, None), ("대형만", sig0[cap == "대형"], mp, None), ("중형만", sig0[cap == "중형"], mp, None),
            ("A급 돌파만 · 4종목 · 25%", sig0[a_].assign(score=100.0), 4, 25)]
    rng = np.random.default_rng(7)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows = []
    old_w = BT["max_weight"]
    try:
        for nm, sg, mp_, mw in sets:
            t0 = time.time()
            BT["max_weight"] = mw or old_w
            cg, md = [], []
            for k, seed in plan:
                if time.time() - t0 > 480:                    # 한 묶음에 8분 넘으면 여기까지
                    break
                r2 = np.random.default_rng(seed)
                cal2 = cal[k:]
                sg2 = sg[sg["entry_date"] >= cal2[0]]
                sg2 = sg2.assign(rk=r2.random(len(sg2)))
                if mw is None:                                # A급은 모두 100점이라 순서만 무작위
                    sg2["score"] = np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100)
                e_, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp_, fill=fill, max_small=msmall, caps=capmap, order="rk")
                c_ = stats_curve(e_["equity"])
                cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
            cg, md = np.array(cg, float), np.array(md, float)
            if not len(cg):
                continue
            row = dict(name=nm, n=len(cg), med=np.nanmedian(cg), p10=np.nanpercentile(cg, 10), p90=np.nanpercentile(cg, 90),
                       mdd_med=np.nanmedian(md), mdd_p10=np.nanpercentile(md, 10))
            rows.append(row)
            print(f"  [흔들기 {len(cg)}번] {nm}: 연평균 중앙값 {f_(row['med'])}% · 하위 10% {f_(row['p10'])}% · 상위 10% {f_(row['p90'])}% · "
                  f"최대낙폭 중앙값 {f_(row['mdd_med'])}% · 나쁜 쪽 10% {f_(row['mdd_p10'])}%")
    finally:
        BT["max_weight"] = old_w
    return rows


def pit_size_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets):
    """크기를 '지금 속한 지수'가 아니라 신호 그 주의 거래대금(10주 평균) 순위로 나눔: 상위 20% 대형 · 20~50% 중형 · 하위 50% 소형.
       지금 대형인 종목 중 예전엔 작았다가 큰 종목(사후 선택)을 걸러 보기 위함. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    us = [t for t in frames if capmap.get(t) in ("대형", "중형", "소형")]
    DV = pd.concat({t: (frames[t]["close"] * frames[t]["vol"]).rolling(10).mean() for t in us}, axis=1).reindex(cal, method="ffill")
    P = DV.rank(axis=1, pct=True)
    lab = lambda p: np.where(p >= 0.8, "대형", np.where(p >= 0.5, "중형", np.where(np.isnan(p), "", "소형")))
    pa = np.array([P[t].asof(d) if t in P else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    s_all = sig0.assign(pit=lab(pa), cur=sig0["ticker"].map(capmap).fillna(""))
    d = s_all[~s_all["dup"]] if "dup" in s_all else s_all
    d = d[d["pit"] != ""]
    brk = d["kind"].isin(["B12", "B2"])
    def line(nm, m):
        m = m.fillna(False).astype(bool)
        st = stats_trades(d[m])
        buckets.append((f"[그때 크기] {nm}", st))
        print(f"  [그때 크기] {nm}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for cp in ("대형", "중형", "소형"):
        line(f"지금 기준 {cp}", d["cur"] == cp)
    for cp in ("대형", "중형", "소형"):
        line(f"그때 거래대금 기준 {cp}", d["pit"] == cp)
    for a in ("대형", "중형", "소형"):
        for b in ("대형", "중형", "소형"):
            line(f"지금 {a} · 그때 {b}", (d["cur"] == a) & (d["pit"] == b))
    for cp in ("대형", "중형", "소형"):
        line(f"그때 {cp} · 돌파", (d["pit"] == cp) & brk)
        line(f"그때 {cp} · {ms0}점+", (d["pit"] == cp) & (d["score"] >= ms0))
    rows = []
    for nm, sg in (("지금", s_all), ("그때 소형인 신호 제외", s_all[s_all["pit"] != "소형"]), ("지금 소형인 신호 제외", s_all[s_all["cur"] != "소형"]),
                   ("그때 대형인 신호만", s_all[s_all["pit"] == "대형"])):
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[그때 크기] 포트폴리오 · {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    # 소형주 돌파: +pct% 익절 vs 원래대로 보유
    def wk(x):
        return (pd.to_datetime(x["exit_date"]) - pd.to_datetime(x["entry_date"])).dt.days / 7
    for nm, m in (("그때 소형 · 돌파", (d["pit"] == "소형") & brk), ("지금 소형 · 돌파", (d["cur"] == "소형") & brk),
                  ("그때 소형 · 돌파 · RS 0+", (d["pit"] == "소형") & brk & (np.array([frames[t]["rs"].asof(x) for t, x in zip(d["ticker"], d["sig_date"])]) >= 0)),
                  ("그때 대·중형 · 돌파 (비교)", (d["pit"] != "소형") & brk)):
        base = d[m.fillna(False).astype(bool)]
        if base.empty:
            continue
        for pct in (None, 20, 30, 50):
            x = base if pct is None else take_profit(frames, base, pct)
            st, w = stats_trades(x), wk(x)
            per = x["ret"].sum() / max(w.sum(), 1)
            how = "원래대로 보유" if pct is None else f"+{pct}% 익절"
            buckets.append((f"[소형 익절] {nm} · {how}", st))
            print(f"  [소형 익절] {nm} · {how}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 평균 수익 {f_(st.get('ret'))}% · "
                  f"평균 보유 {w.mean():.0f}주 · 보유 1주당 {per:.2f}%")
    # 소형 돌파만 담는 계좌 (남는 돈 현금): 보유 vs +30% 익절
    sm = s_all[(s_all["pit"] == "소형") & s_all["kind"].isin(["B12", "B2"])]
    for ms in (60, 70):
        for pct in (None, 30):
            sg = sm if pct is None else take_profit(frames, sm[sm["score"] >= ms], pct)
            e_, t_ = run_portfolio(sg, frames, cal, ms, max_pos=6, fill=None, caps=capmap)
            how = "보유" if pct is None else f"+{pct}% 익절"
            rows.append(curve_row(f"[소형 익절] 소형 돌파만 {ms}점+ · {how} · 남는 돈 현금", f"거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def a_grade_study(frames, cal, dfs, base_run, ms0, mp, fill, msmall, capmap):
    """A급 돌파(대·중형 · 기저 26주+ · 돌파 주 거래량 2배+ · RS 0+)만 사기, 종목 수 줄여 집중, 지수 코어와 섞기. 반환: 곡선 표 행
       돌파 주 거래량은 그 주가 끝나야 알 수 있음 → 실제로는 금요일 장 마감 전 확인 후 매수에 가까움"""
    sig0 = base_run[0].copy()
    vr_at = lambda col, dcol: [frames[t][col].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0[dcol])]
    evr = np.array(vr_at("vr", "entry_date"), dtype=float)
    bl = np.array(vr_at("base_len", "sig_date"), dtype=float)
    rs = np.array(vr_at("rs", "sig_date"), dtype=float)
    brk = sig0["kind"].isin(["B12", "B2"]).values & (sig0["ticker"].map(capmap) != "소형").values
    a_nov = brk & (bl >= 26) & (rs >= 0)
    a_ = a_nov & (evr >= 2)
    nd = ~sig0["dup"].values if "dup" in sig0 else np.ones(len(sig0), bool)
    for lab, m in (("A급 (거래량 2배+)", a_), ("A급에서 거래량 조건 뺌", a_nov)):
        st = stats_trades(sig0[m & nd])
        print(f"  [A급 돌파] 신호 · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    only = lambda m: sig0[m].assign(score=100.0)
    first = lambda m: sig0.assign(score=np.where(m, 100.0, sig0["score"]))
    grid = [("지금", sig0, mp, None, None),
            ("A급만 · 최대 6종목", only(a_), mp, None, None),
            ("A급만 · 최대 4종목 · 한 종목 25%", only(a_), 4, None, 25),
            ("A급만 · 최대 3종목 · 한 종목 33% · 손절 위험 2%", only(a_), 3, 2.0, 34),
            ("A급(거래량 조건 없음)만 · 최대 6종목", only(a_nov), mp, None, None),
            ("A급(거래량 조건 없음)만 · 최대 4종목 · 한 종목 25%", only(a_nov), 4, None, 25),
            ("A급 먼저 + 나머지 80점+ · 최대 6종목", first(a_), mp, None, None),
            ("A급 먼저 + 나머지 80점+ · 최대 5종목 · 한 종목 20%", first(a_), 5, None, 20)]
    rows, curves = [], {}
    old_r, old_w = BT["risk_pct"], BT["max_weight"]
    try:
        for nm, sg, mp_, rk, mw in grid:
            BT["risk_pct"], BT["max_weight"] = rk or old_r, mw or old_w
            e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp_, fill=fill, max_small=msmall, caps=capmap)
            curves[nm] = e_["equity"]
            rows.append(curve_row(f"[A급 돌파] {nm}", f"개별주 평균 {e_['stk'].mean():.0f}% · 거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    finally:
        BT["risk_pct"], BT["max_weight"] = old_r, old_w
    if "QQQ" in dfs:                                   # 지수 코어 + 위성(전략) 섞기, 4주마다 비중 맞춤
        qw = dfs["QQQ"]["Close"].reindex(cal, method="ffill").bfill()
        QQQ = qw / qw.iloc[0] * 100
        fq = S.indicators(dfs["QQQ"])
        qst = fq.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).reindex(cal, method="ffill")
        cores = {"QQQ 보유": QQQ, "QQQ 4단계면 현금": timed(QQQ, qst)}
        best = max((k for k in curves if k != "지금"), key=lambda k: stats_curve(curves[k]).get("cagr") or -99)
        for cn, cs in cores.items():
            rows.append(curve_row(f"[지수 비중] {cn} 100%", "", cs))
            for sn in ("지금", best):
                sat = curves[sn].reindex(cal, method="ffill").bfill()
                for w in (0.8, 0.7, 0.6, 0.5):
                    rows.append(curve_row(f"[지수 비중] {cn} {int(w * 100)} + {sn} {int(round((1 - w) * 100))}", "4주마다 비중 맞춤", mix([cs, sat], [w, 1 - w])))
        for r_ in rows:
            if r_["name"].startswith("[지수 비중]"):
                print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                      f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


def sector_rs_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, secmap, buckets):
    """같은 업종(GICS 섹터) 안에서 RS 순위: 그 주 업종 내 RS 백분위, 같은 주 같은 업종 신호 중 RS 1등 여부"""
    sig0 = base_run[0]
    RS = pd.concat({t: f["rs"] for t, f in frames.items()}, axis=1).reindex(cal)
    pct = pd.DataFrame(index=cal, columns=RS.columns, dtype=float)
    by = {}
    for t in RS.columns:
        by.setdefault(secmap.get(t) or "기타", []).append(t)
    for sec, cols in by.items():
        if len(cols) >= 5:
            pct[cols] = RS[cols].rank(axis=1, pct=True)
    d = sig0[~sig0["dup"]].copy() if "dup" in sig0 else sig0.copy()
    d = d[d["ticker"].map(capmap) != "소형"]
    d["sec"] = d["ticker"].map(secmap).fillna("기타")
    d["pct"] = [pct[t].asof(dd) if t in pct else np.nan for t, dd in zip(d["ticker"], d["sig_date"])]
    d["rs_"] = [RS[t].asof(dd) if t in RS else np.nan for t, dd in zip(d["ticker"], d["sig_date"])]
    d["rank_wk"] = d.groupby(["sec", "sig_date"])["rs_"].rank(ascending=False, method="first")
    d["n_wk"] = d.groupby(["sec", "sig_date"])["rs_"].transform("count")
    hi = d["score"] >= ms0
    for lab, m in [("업종 내 RS 상위 10%", d["pct"] >= 0.9), ("업종 내 RS 상위 10~25%", (d["pct"] >= 0.75) & (d["pct"] < 0.9)),
                   ("업종 내 RS 25~50%", (d["pct"] >= 0.5) & (d["pct"] < 0.75)), ("업종 내 RS 하위 50%", d["pct"] < 0.5),
                   (f"{ms0}점+ · 업종 내 RS 상위 25%", hi & (d["pct"] >= 0.75)), (f"{ms0}점+ · 업종 내 RS 25~50%", hi & (d["pct"] >= 0.5) & (d["pct"] < 0.75)),
                   (f"{ms0}점+ · 업종 내 RS 하위 50%", hi & (d["pct"] < 0.5)),
                   ("같은 주 같은 업종 신호 2개+ 중 RS 1등", (d["n_wk"] >= 2) & (d["rank_wk"] == 1)),
                   ("같은 주 같은 업종 신호 2개+ 중 2등 이하", (d["n_wk"] >= 2) & (d["rank_wk"] > 1))]:
        st = stats_trades(d[m.fillna(False).astype(bool)])
        buckets.append((f"[업종 RS 순위] {lab} (대·중형)", st))
        print(f"  [업종 RS 순위] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    rows = []
    s_all = sig0.copy()
    pa = np.array([pct[t].asof(dd) if t in pct else np.nan for t, dd in zip(s_all["ticker"], s_all["sig_date"])], dtype=float)
    for nm, fn in (("지금", None), ("업종 내 RS 상위 25%면 +5점", lambda sg: sg.assign(score=np.where(pa >= 0.75, sg["score"] + 5, sg["score"]))),
                   ("업종 내 RS 하위 50%면 사지 않음", lambda sg: sg[~(pa < 0.5)]),
                   ("같은 점수면 업종 내 RS 높은 순으로", lambda sg: sg.assign(rk=-np.nan_to_num(pa, nan=0.0)))):
        sg = s_all if fn is None else fn(s_all)
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk" if "rk" in sg else None)
        rows.append(curve_row(f"[업종 RS 순위] 포트폴리오 · {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


def climax_exit(frames, sig, thr, mode):
    """30주선 대비 thr% 넘게 오르면(과열): mode 'half' = 그 주 종가에 절반 매도·나머지는 원래 규칙 /
       'half10' = 절반 매도·나머지는 금요일 종가가 10주선 아래면 다음 주 시가 매도 / 'all10' = 전부 10주선 이탈 때 매도.
       절반 매도는 두 청산가를 반씩 섞은 값으로 근사 (먼저 판 돈의 재투자는 반영 안 함)"""
    s2 = sig.copy()
    n_hit = 0
    for i, r in s2.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j0 = f.index.get_loc(r["entry_date"])
        has_ex = pd.notna(r["exit_date"]) and r["exit_date"] in f.index
        ex = f.index.get_loc(r["exit_date"]) if has_ex else len(f) - 1
        c, o, ma, ma10 = f["close"].values, f["open"].values, f["ma30"].values, f["close"].rolling(10).mean().values
        k = next((j for j in range(j0 + 1, ex) if not math.isnan(ma[j]) and c[j] / ma[j] - 1 >= thr / 100), None)
        if k is None:
            continue
        n_hit += 1
        p_half = c[k]
        p_rest, d_rest = r["exit"], r["exit_date"]
        if mode in ("half10", "all10"):
            j = next((j for j in range(k + 1, ex) if not math.isnan(ma10[j]) and c[j] < ma10[j]), None)
            if j is not None and j + 1 < len(f):
                p_rest, d_rest = o[j + 1], f.index[j + 1]
        px = p_rest if mode == "all10" else 0.5 * p_half + 0.5 * p_rest
        s2.at[i, "exit"], s2.at[i, "exit_date"] = px, d_rest
        s2.at[i, "R"] = (px - r["entry"]) / (r["entry"] - r["stop0"]) if r["entry"] > r["stop0"] else 0
        s2.at[i, "ret"] = (px / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
    return s2, n_hit


def ext_exit(frames, sig, thr, mode):
    """보유 중 금요일 주봉 종가가 30주선 대비 thr% 넘게 오르면(이격):
       'half'    = 그 종가에 절반 매도 · 나머지는 원래 규칙(손절·4단계)
       'half10'  = 절반 매도 · 나머지는 금요일 종가가 10주선 아래면 그 종가에 매도 (원래 규칙이 먼저면 그대로)
       'trail10' = 팔지 않고 손절선만 10주선으로 (금요일 종가가 10주선 아래면 전부 매도)
       'all'     = 그 종가에 전부 매도
       절반 매도는 x1_date·x1로 남겨 run_portfolio가 실제로 반만 팔고 그 돈을 굴림. R·수익률은 두 가격을 반씩 섞은 값"""
    s2 = sig.copy()
    s2["x1_date"], s2["x1"] = pd.NaT, np.nan
    n_hit = 0
    for i, r in s2.iterrows():
        f = frames.get(r["ticker"])
        if f is None or r["entry_date"] not in f.index:
            continue
        j0 = f.index.get_loc(r["entry_date"])
        has_ex = pd.notna(r["exit_date"]) and r["exit_date"] in f.index
        ex = f.index.get_loc(r["exit_date"]) if has_ex else len(f) - 1
        c, ma = f["close"].values, f["ma30"].values
        k = next((j for j in range(j0, ex) if not math.isnan(ma[j]) and c[j] / ma[j] - 1 >= thr / 100), None)
        if k is None:
            continue
        n_hit += 1
        p_rest, d_rest = r["exit"], r["exit_date"]
        if mode == "all":
            p_rest, d_rest = c[k], f.index[k]
        elif mode in ("half10", "trail10"):
            ma10 = f["close"].rolling(10).mean().values
            j = next((j for j in range(k + 1, ex) if not math.isnan(ma10[j]) and c[j] < ma10[j]), None)
            if j is not None:
                p_rest, d_rest = c[j], f.index[j]
        if mode in ("half", "half10"):
            s2.at[i, "x1_date"], s2.at[i, "x1"] = f.index[k], c[k]
            px = 0.5 * c[k] + 0.5 * p_rest
        else:
            px = p_rest
        s2.at[i, "exit"], s2.at[i, "exit_date"] = p_rest, d_rest
        s2.at[i, "R"] = (px - r["entry"]) / (r["entry"] - r["stop0"]) if r["entry"] > r["stop0"] else 0
        s2.at[i, "ret"] = (px / r["entry"] - 1) * 100 - 2 * BT["cost_pct"]
        s2.at[i, "why"] = {"all": f"이격 {thr}% 매도", "trail10": "10주선 이탈"}.get(mode, r["why"]) if d_rest != r["exit_date"] or mode == "all" else r["why"]
    return s2, n_hit


def index_out_series(dfs, tk="QQQ"):
    """지수 매도 신호를 시장 단계처럼 만든 것 (4 = 지수 팔아 둠, 2 = 보유). 앱 규칙과 같게:
       4단계거나 30주선 반등 실패(30주선 평평·하락 중 아래에서 올라와 닿고 음봉·종가 30주선 아래)면 매도 → 주봉 종가가 30주선 위 + 4단계 아니면 다시 보유"""
    f = S.indicators(dfs[tk])
    stg = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).values
    o, h, c, ma, sl = f["open"].values, f["high"].values, f["close"].values, f["ma30"].values, f["slope"].values
    below = c < ma
    fail = (sl <= S.CFG["flat_pct"]) & np.r_[False, below[:-1]] & (h >= ma * 0.99) & below & (c < o)
    out, st = [], 2
    for k in range(len(f)):
        if stg[k] == 4 or fail[k]:
            st = 4
        elif st == 4 and not below[k]:
            st = 2
        out.append(st)
    return pd.Series(out, index=f.index, dtype=float)


def ext_exit_study(frames, cal, dfs, base_run, ms0, msmall, capmap, secmap, n=8):
    """이격 매도 비교 (내 규칙 포트폴리오): 80점+ · 1회 손절 위험 0.5% · 최대 6종목 · 업종당 1종목 · 이격 15% 넘으면 안 삼 ·
       개별주 합계 50% 이하(나머지는 QQQ, 지수 4단계·30주선 반등 실패 때 QQQ 매도) · 매도는 금요일 종가 손절(비상 -3%)·4단계.
       보유 종목이 30주선 +30/40/50% 넘으면 ① 절반 매도 ② 절반 매도 + 나머지 10주선 이탈 ③ 손절선만 10주선 ④ 전부 매도 vs 그냥 보유.
       흔들기 n번: 시작 주(0~52주 늦춤)·같은 주 신호 순서(점수 ±3)를 무작위로 바꿔 다시 돌림 (모든 방식에 같은 흔들기 사용)"""
    if "QQQ" not in dfs:
        return []
    sig0 = base_run[0]
    ext = np.array([frames[t]["ext"].asof(d) if t in frames else np.nan for t, d in zip(sig0["ticker"], sig0["sig_date"])], dtype=float)
    sg_b = sig0[ext < 15].copy()
    q = dfs["QQQ"]
    fill = dict(o=q["Open"], c=q["Close"], mkt=index_out_series(dfs), frac=1.0, half3=False, filt=True, band=25)
    rng = np.random.default_rng(23)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    kw = dict(max_pos=6, fill=fill, max_small=msmall, caps=capmap, secmap=secmap, stk_cap=50)
    variants = [("그냥 보유 (지금 규칙)", None, None)]
    for thr in (30, 40, 50):
        for mode, nm in (("half", "① 절반 매도 · 나머지 원래대로"), ("half10", "② 절반 매도 · 나머지 10주선 이탈 때"),
                         ("trail10", "③ 팔지 않고 손절선만 10주선"), ("all", "④ 전부 매도")):
            variants.append((f"+{thr}% 넘으면 {nm}", thr, mode))
    rows, base_cg = [], None
    old_r = BT["risk_pct"]
    BT["risk_pct"] = 0.5
    try:
        for nm, thr, mode in variants:
            t0 = time.time()
            sg, nh = (sg_b, 0) if thr is None else ext_exit(frames, sg_b, thr, mode)
            e_, t_ = run_portfolio(sg, frames, cal, ms0, **kw)
            cg, md = [], []
            for k, seed in plan:
                if time.time() - t0 > 400:
                    break
                r2 = np.random.default_rng(seed)
                cal2 = cal[k:]
                sg2 = sg[sg["entry_date"] >= cal2[0]]
                sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
                e2, _ = run_portfolio(sg2, frames, cal2, ms0, order="rk", **kw)
                c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
            cg, md = np.array(cg, float), np.array(md, float)
            if base_cg is None:
                base_cg = cg
            m = min(len(cg), len(base_cg))
            win = int((cg[:m] > base_cg[:m]).sum())
            ts = stats_trades(t_)
            shake = (f"흔들기 {len(cg)}번: 연평균 중앙값 {f_(np.nanmedian(cg))}% (하위 10% {f_(np.nanpercentile(cg, 10))}% · 상위 10% {f_(np.nanpercentile(cg, 90))}%) · "
                     f"낙폭 중앙값 {f_(np.nanmedian(md))}%" + ("" if thr is None else f" · 그냥 보유보다 나은 횟수 {win}/{m}")) if len(cg) else "흔들기 없음"
            desc = ((f"이격 도달 {nh}건 · " if thr is not None else "") +
                    f"거래 {len(t_)}건 · 승률 {f_(ts.get('win'))}% · 평균 {f_(ts.get('avgR'), 2)}R · 평균 보유 {f_(ts.get('weeks'), 0)}주 · "
                    f"평균 비중: 종목 {e_['stk'].mean():.0f}% + QQQ {e_['etf'].mean():.0f}% | {shake}")
            r_ = curve_row(f"[이격 매도] {nm}", desc, e_["equity"])
            r_["shake"] = dict(n=len(cg), med=np.nanmedian(cg) if len(cg) else np.nan, mdd=np.nanmedian(md) if len(md) else np.nan, win=win, m=m)
            rows.append(r_)
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {desc}")
    finally:
        BT["risk_pct"] = old_r
    return rows


def climax_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    sig0 = base_run[0]
    rows = []
    e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    rows.append(curve_row("[과열] 지금 (그냥 보유)", f"거래 {len(t_)}건", e_["equity"]))
    for thr in (50, 80, 100):
        for mode, nm in (("half", "절반 매도 · 나머지 원래대로"), ("half10", "절반 매도 · 나머지 10주선 이탈 때 매도"), ("all10", "매도 없이 손절만 10주선으로")):
            sg, nh = climax_exit(frames, sig0, thr, mode)
            e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
            rows.append(curve_row(f"[과열] 30주선 +{thr}% 넘으면 {nm}", f"과열 도달 신호 {nh}건 · 거래 {len(t_)}건", e_["equity"]))
    for r_ in rows:
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def addon_profit_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    """추매(10주선·30주선)와 '조금 오르면 팔기'(익절)·갈아타기를 포트폴리오로 비교"""
    sig0 = base_run[0]
    rows = []
    def run(nm, sg, **kw):
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, **kw)
        na = int((t_["signal"] == "추매").sum()) if len(t_) and "signal" in t_ else 0
        rows.append(curve_row(nm, f"거래 {len(t_)}건 (추매 {na}건) · 승률 {f_(stats_trades(t_).get('win'))}%", e_["equity"]))
    run("[추매·익절] 지금 (추매 없음, 4단계·손절까지 보유)", sig0)
    a10 = add_rows(frames, sig0, 10, True)
    a30 = add_rows(frames, sig0, 30, False)
    print(f"  [추매·익절] 추매 후보 10주선 {len(a10)}건 · 30주선 {len(a30)}건")
    if len(a10):
        run("[추매·익절] + 10주선 추매 (수익 +5%·RS>0, 위험 절반)", pd.concat([sig0, a10], ignore_index=True))
    if len(a30):
        run("[추매·익절] + 30주선 추매 (수익 +5%, 위험 절반)", pd.concat([sig0, a30], ignore_index=True))
    for pct in (10, 20, 30, 50):
        run(f"[추매·익절] +{pct}% 오르면 팔기 (익절)", take_profit(frames, sig0, pct))
    run("[추매·익절] 더 좋은 신호가 오면 약한 보유 종목 팔고 갈아타기", sig0, rotate="weak", rot_min=85)
    run("[추매·익절] 25점 이상 높은 신호가 오면 갈아타기", sig0, rotate="gap", rot_min=85)
    for r_ in rows:
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def touch10_portfolio_study(frames, cal, start, base_run, ms0, mp, fill, msmall, capmap):
    """10주선 터치 매수를 앱 신호에 더했을 때 포트폴리오 (대·중형 · 2단계 · RS 0+ · 30주선 위 · 시장 4단계 아님)"""
    sig0 = base_run[0]
    rows = []
    base = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    rows.append(curve_row("[10주선 포트폴리오] 지금 신호만", f"거래 {len(base[1])}건", base[0]["equity"]))
    for sp in (5.0, 8.0):
        mt = ma_touch_study(frames, start, capmap, n=10, stop_pct=sp)
        if mt.empty:
            continue
        ok = (~mt["sm"]) & (mt["st"] == 2) & (mt["rs"] >= 0) & (~mt["u30"]) & (mt["mkt"] != 4)
        t10 = mt[ok].copy()
        t10["signal"], t10["kind"], t10["dup"], t10["stage_label"] = "10주선", "T10", False, "2단계"
        print(f"  [10주선 포트폴리오] 손절 -{sp:.0f}% 조건 맞는 신호 {len(t10)}건 · 평균 {f_(stats_trades(t10).get('avgR'))}R")
        for nm, sc, only in (("지금 신호 + 10주선(점수 80, 같은 순위)", 80, False), ("지금 신호 + 10주선(점수 95, 먼저 삼)", 95, False),
                             ("지금 신호 + 10주선(점수 70, 남는 자리만)", ms0 - 0.5, False), ("10주선 신호만", 80, True)):
            t_ = t10.copy(); t_["score"] = sc
            cols = [c for c in sig0.columns if c in t_.columns]
            sg = t_[cols] if only else pd.concat([sig0, t_[cols]], ignore_index=True)
            mn = min(ms0, sc) if sc < ms0 else ms0
            e_, tr_ = run_portfolio(sg, frames, cal, mn, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
            k10 = int((tr_["signal"] == "10주선").sum()) if len(tr_) else 0
            rows.append(curve_row(f"[10주선 포트폴리오] 손절 -{sp:.0f}% · {nm}", f"거래 {len(tr_)}건 (10주선 {k10}건) · 승률 {f_(stats_trades(tr_).get('win'))}%", e_["equity"]))
    for r_ in rows:
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def sizing_study(frames, cal, base_run, ms0, fill, msmall, capmap):
    """종목 수·한 번 손절 위험·한 종목 상한 조합별 결과. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    rows = []
    old_r, old_w = BT["risk_pct"], BT["max_weight"]
    grid = [(6, 1.0, 25), (4, 1.0, 25), (5, 1.0, 25), (8, 1.0, 25), (10, 1.0, 25),
            (6, 1.5, 25), (6, 2.0, 25), (5, 1.5, 25), (4, 2.0, 25), (8, 1.5, 25), (6, 1.0, 20), (6, 1.5, 20)]
    for ms in (65, 70, 75, 80, 85):              # 개별주만(남는 돈 현금)일 때 매수 기준 점수
        e_, t_ = run_portfolio(sig0, frames, cal, ms, max_pos=6, fill=None, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[개별주만] {ms}점 이상 매수 · 남는 돈 현금", f"개별주 평균 {e_['stk'].mean():.0f}% · 거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    try:
        for mp_, rk, mw in grid:
            BT["risk_pct"], BT["max_weight"] = rk, mw
            e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp_, fill=fill, max_small=msmall, caps=capmap)
            cap = min(mw, 100 / mp_)
            rows.append(curve_row(f"[비중] 최대 {mp_}종목 · 손절 위험 {rk:g}% · 한 종목 최대 {cap:.0f}%",
                                  f"평균 보유 {e_['n'].mean():.1f}종목 · 개별주 평균 {e_['stk'].mean():.0f}% · 거래 {len(t_)}건", e_["equity"]))
            r_ = rows[-1]
            print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
                  f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    finally:
        BT["risk_pct"], BT["max_weight"] = old_r, old_w
    return rows


def fill_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, extra=()):
    """남는 돈 처리: QQQ로 채우기(지금) vs 현금으로 두기 vs 리밸런싱 폭을 넓혀 QQQ 매매 줄이기. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    yrs = max((cal[-1] - cal[0]).days / 365.25, 1)
    rows = []
    vs = [("현금으로 둠 (개별주만)", None)]
    if fill:
        vs += [("QQQ로 채움 · 차이 10%면 맞춤", dict(fill, band=10)), ("QQQ로 채움 · 차이 25%면 맞춤 (지금)", fill),
               ("QQQ로 채움 · 4단계에도 안 팖", dict(fill, filt=False, band=25))] + list(extra)
    for nm, fl in vs:
        e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fl, max_small=msmall, caps=capmap)
        tx = e_.attrs.get("etf_tx", 0)
        rows.append(curve_row(f"[남는 돈] {nm}", f"주식 평균 비중 {e_['stk'].mean():.0f}% · QQQ {e_['etf'].mean():.0f}% · QQQ 매매 연 {tx / yrs:.1f}회 · 개별주 거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    return rows


def pause_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap):
    """손절이 연속으로 나면 몇 주 쉬기(또는 위험 절반)가 나은지. 반환: 곡선 표 행"""
    sig0 = base_run[0]
    rows = []
    vs = [("쉬지 않음 (지금)", None)] + [(f"{n}연속 손절 → {k}주 쉼", (n, k, "stop")) for n in (2, 3, 4) for k in (4, 8, 13)] + \
         [(f"{n}연속 손절 → {k}주 위험 절반", (n, k, "half")) for n, k in ((2, 8), (3, 8), (3, 13))]
    for nm, pz in vs:
        e_, t_ = run_portfolio(sig0, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, pause=pz)
        rows.append(curve_row(f"[연속 손절] {nm}", f"쉰 횟수 {e_.attrs.get('n_pause', 0)}번 · 거래 {len(t_)}건 · 승률 {f_(stats_trades(t_).get('win'))}%", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · "
              f"2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}% · {r_['desc']}")
    # 손절이 연속으로 난 뒤 다음 거래의 성과 (실제 거래 순서)
    t0 = base_run[2].sort_values("entry_date") if len(base_run[2]) else None
    if t0 is not None and "exit_date" in t0:
        ex = t0.dropna(subset=["exit_date"]).sort_values("exit_date")
        for n in (1, 2, 3):
            nxt = []
            for _, r in t0.iterrows():
                prev = ex[ex["exit_date"] < r["entry_date"]].tail(n)
                if len(prev) == n and (prev["R"] <= 0).all():
                    nxt.append(r)
            st = stats_trades(pd.DataFrame(nxt)) if nxt else dict(n=0)
            print(f"  [연속 손절] 직전 {n}건이 모두 손절일 때 다음 거래: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R")
    return rows


def pullback_quality_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets):
    """풀백 신호: RS가 떨어지는 중·고점이 낮아지는 중이면 성과가 나쁜지, 감점하면 포트폴리오가 나아지는지"""
    for f in frames.values():
        if "rs13d" not in f:
            f["rs13d"] = f["rs"] - f["rs"].shift(13)
            f["rs_off"] = f["rs"] - f["rs"].rolling(26, min_periods=8).max()
            hi = f["high"]
            f["lh_big"] = (hi.rolling(13).max() < hi.shift(13).rolling(26).max() * 0.97).astype(float)   # 최근 13주 고점이 그 전 26주 고점보다 3%+ 낮음
    sig0 = base_run[0]
    def at(col, df):
        return np.array([frames[t][col].asof(d) for t, d in zip(df["ticker"], df["sig_date"])], dtype=float)
    a = sig0[~sig0["dup"]].copy() if "dup" in sig0 else sig0.copy()
    a = a[(a["signal"] == "풀백") & (a["ticker"].map(capmap) != "소형")]
    if a.empty:
        return []
    a["rs13d"], a["rs_off"], a["lh"], a["lhb"], a["rs_"] = at("rs13d", a), at("rs_off", a), at("lh", a) if "lh" in next(iter(frames.values())) else np.nan, at("lh_big", a), at("rs", a)
    fall = (a["rs13d"] <= -10)
    off = (a["rs_off"] <= -20)
    for lab, m in [("전체", a["rs13d"].notna()), ("RS 13주 동안 10 이상 하락", fall), ("RS 13주 변화 -10~0", (a["rs13d"] > -10) & (a["rs13d"] <= 0)), ("RS 13주 상승", a["rs13d"] > 0),
                   ("RS가 26주 최고보다 20 이상 아래", off), ("RS 26주 최고 근처(-20 이내)", a["rs_off"] > -20),
                   ("작은 고점이 낮아짐(LH)", a["lh"] == 1), ("큰 흐름 고점 낮아짐(13주 고점 < 그 전 26주 고점 -3%)", a["lhb"] == 1), ("큰 흐름 고점 낮아지지 않음", a["lhb"] == 0),
                   ("RS 하락 + 큰 흐름 고점 낮아짐 (KRYS 유형)", fall & (a["lhb"] == 1)), ("둘 다 아님", ~fall & (a["lhb"] == 0))]:
        st = stats_trades(a[m.fillna(False).astype(bool)])
        buckets.append((f"[풀백 품질] {lab} (대·중형, {ms0}점 이상 포함 전체 신호)", st))
        print(f"  [풀백 품질] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    rows = []
    s_all = sig0.copy()
    pb = (s_all["signal"] == "풀백")
    rsd, lhb = at("rs13d", s_all), at("lh_big", s_all)
    for nm, cond, pts in (("감점 없음 (지금)", None, 0), ("RS 13주 -10 이상 하락 풀백 -8", rsd <= -10, 8), ("큰 흐름 고점 낮아진 풀백 -8", lhb == 1, 8),
                          ("RS 하락 + 고점 낮아짐 풀백 -10", (rsd <= -10) & (lhb == 1), 10)):
        sg = s_all.copy()
        if cond is not None:
            sg.loc[pb & cond, "score"] = sg.loc[pb & cond, "score"] - pts
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[풀백 품질] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · 2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
    return rows


def pullback_vol_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, buckets):
    """풀백 신호: 고점에서 내려오는 동안 거래량이 줄었나(건강한 풀백) 늘었나(매물).
       고점 = 신호 전 13주 최고가 주. 되돌림 거래량 = 고점 다음 주~신호 주 평균, 상승 거래량 = 고점까지 10주 평균.
       가장 큰 하락 주 거래량 = 되돌림 중 종가 하락 주 거래량 최대 / 10주 평균(vavg)"""
    sig0 = base_run[0]
    a = sig0[~sig0["dup"]].copy() if "dup" in sig0 else sig0.copy()
    a = a[(a["signal"] == "풀백") & (a["ticker"].map(capmap) != "소형")]
    if a.empty:
        return []
    def feats(df):
        r1, r2 = [], []
        for t, d in zip(df["ticker"], df["sig_date"]):
            f = frames[t]
            try:
                i = f.index.get_loc(d)
            except KeyError:
                r1.append(np.nan); r2.append(np.nan); continue
            if i < 25:
                r1.append(np.nan); r2.append(np.nan); continue
            hi = f["high"].values[i - 12:i + 1]
            h = i - 12 + int(np.argmax(hi))
            v, c = f["vol"].values, f["close"].values
            pb = v[h + 1:i + 1] if h < i else v[i:i + 1]
            up = v[max(h - 9, 0):h + 1]
            r1.append(np.nanmean(pb) / np.nanmean(up) if np.nanmean(up) > 0 else np.nan)
            dn = [v[k] for k in range(max(h + 1, 1), i + 1) if c[k] < c[k - 1]]
            av = f["vavg"].values[i]
            r2.append(max(dn) / av if dn and av and av > 0 else 0.0)
        return np.array(r1, dtype=float), np.array(r2, dtype=float)
    a["pbv"], a["dnmax"] = feats(a)
    for lab, m in [("전체", a["pbv"].notna()),
                   ("되돌림 거래량 상승 때의 0.7배 미만 (크게 줄어듦)", a["pbv"] < 0.7),
                   ("0.7~1.0배 (조금 줄어듦)", (a["pbv"] >= 0.7) & (a["pbv"] < 1.0)),
                   ("1.0~1.3배 (비슷하거나 조금 늘어남)", (a["pbv"] >= 1.0) & (a["pbv"] < 1.3)),
                   ("1.3배 이상 (늘어남 = 매물)", a["pbv"] >= 1.3),
                   ("되돌림 중 하락 주 거래량 2배+ 있음", a["dnmax"] >= 2),
                   ("되돌림 중 하락 주 거래량 1.5배 미만만", a["dnmax"] < 1.5),
                   ("줄어듦(1.0 미만) + 큰 하락 주 없음(1.5 미만)", (a["pbv"] < 1.0) & (a["dnmax"] < 1.5)),
                   ("늘어남(1.0 이상) + 큰 하락 주 있음(2배+)", (a["pbv"] >= 1.0) & (a["dnmax"] >= 2))]:
        st = stats_trades(a[m.fillna(False).astype(bool)])
        buckets.append((f"[풀백 거래량] {lab} (대·중형 풀백 신호)", st))
        print(f"  [풀백 거래량] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")
    rows = []
    s_all = sig0.copy()
    pb = (s_all["signal"] == "풀백").values
    pbv, dnmax = np.full(len(s_all), np.nan), np.full(len(s_all), np.nan)
    if pb.any():
        x1, x2 = feats(s_all[pb])
        pbv[pb], dnmax[pb] = x1, x2
    sc = s_all["score"].values
    V = [("조정 없음 (지금)", np.zeros(len(sc))),
         ("거래량 늘어난 풀백(1.3배+) -8", np.where(pb & (pbv >= 1.3), -8, 0)),
         ("거래량 늘어난 풀백(1.3배+) -5", np.where(pb & (pbv >= 1.3), -5, 0)),
         ("거래량 늘어난 풀백(1.2배+) -8", np.where(pb & (pbv >= 1.2), -8, 0)),
         ("하락 주 거래량 2배+ 풀백 -8", np.where(pb & (dnmax >= 2), -8, 0)),
         ("늘어난 -8 + 크게 줄어든(0.7배 미만) +5", np.where(pb & (pbv >= 1.3), -8, 0) + np.where(pb & (pbv < 0.7), 5, 0))]
    rng = np.random.default_rng(61)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(8)]
    res = {}
    for nm, adj in V:
        sg = s_all.assign(score=np.clip(sc + adj, 0, 100))
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[풀백 거래량] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        print(f"  {r_['name']}: 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · 2016~ {f_(r_['b'].get('cagr'))}% · 2008 {f_(r_['y08'])}% · 2022 {f_(r_['y22'])}%")
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 300:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (cg, md)
    base, bmd = res[V[0][0]]
    for nm, (cg, md) in res.items():
        win = "" if nm == V[0][0] else (f" · 지금보다 연평균 나은 횟수 {sum(1 for x, y in zip(cg, base) if x > y)}/{min(len(cg), len(base))}"
                                        f" · 낙폭 나은 횟수 {sum(1 for x, y in zip(md, bmd) if x > y)}/{min(len(md), len(bmd))}")
        print(f"  [풀백 거래량 흔들기 {len(cg)}번] {nm}: 연평균 중앙값 {f_(np.nanmedian(cg) if cg else np.nan)}% · 최대낙폭 중앙값 {f_(np.nanmedian(md) if md else np.nan)}%{win}")
    return rows


def vol2_study(allsig, frames, capmap, buckets):
    """늦은 요일 돌파는 주봉 거래량이 작게 보일 수 있음 → 돌파 주 + 다음 주 거래량(돌파 전 10주 평균 대비)으로 다시 보기"""
    d = allsig[allsig["kind"].isin(["B12", "B2"]) & (allsig["ticker"].map(capmap) != "소형")].copy()
    v1, v2 = [], []
    for t, dd in zip(d["ticker"], d["entry_date"]):
        f = frames[t]
        try:
            i = f.index.get_loc(dd)
        except KeyError:
            v1.append(np.nan); v2.append(np.nan); continue
        avg = f["vavg"].iloc[i]
        if not avg or np.isnan(avg) or i + 1 >= len(f):
            v1.append(np.nan); v2.append(np.nan); continue
        v1.append(f["vol"].iloc[i] / avg); v2.append((f["vol"].iloc[i] + f["vol"].iloc[i + 1]) / (2 * avg))
    d["v1"], d["v2"] = v1, v2
    for lab, m in [("돌파 주 2배+", d["v1"] >= 2), ("돌파 주 2배 미만", d["v1"] < 2),
                   ("돌파 주 2배 미만 → 2주 평균 2배+ (늦게 확인)", (d["v1"] < 2) & (d["v2"] >= 2)),
                   ("돌파 주 2배 미만 → 2주 평균 1.5~2배", (d["v1"] < 2) & (d["v2"] >= 1.5) & (d["v2"] < 2)),
                   ("돌파 주 2배 미만 → 2주 평균도 1.5배 미만", (d["v1"] < 2) & (d["v2"] < 1.5)),
                   ("2주 평균 2배+ (돌파 주 여부 무관)", d["v2"] >= 2), ("2주 평균 2배 미만", d["v2"] < 2)]:
        st = stats_trades(d[m.fillna(False)])
        buckets.append((f"[2주 거래량] {lab} (대·중형 돌파)", st))
        print(f"  [2주 거래량] {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}%")


def universe_study(frames, cal, base_run, ms0, mp, fill, msmall, capmap, srcmap):
    """종목 범위별 같은 전략: 원래 지수 목록만 / + 해외 ADR / + 나스닥 시총 2조원+ 추가 종목. 반환: 곡선 표 행"""
    sig0, eq0, _ = base_run
    src = sig0["ticker"].map(srcmap).fillna("mine")
    base = src.isin(["sp500", "ndx", "sp400", "r2000", "mine"])
    adr = src.isin(["adr", "adr_mid"])
    nas = src == "nasdaq"
    rows = []
    for nm, m in (("원래 지수 목록만 (S&P500·400·나스닥100·러셀2000)", base), ("원래 + 해외 ADR", base | adr),
                  ("원래 + 나스닥 시총 2조원+ 추가", base | nas), ("전체 (지금 앱)", base | adr | nas)):
        e_, t_ = run_portfolio(sig0[m], frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[종목 범위] {nm}", f"같은 규칙 · 거래 {len(t_)}건", e_["equity"]))
    cl = sig0[~sig0["dup"]] if "dup" in sig0 else sig0
    cs = cl["ticker"].map(srcmap).fillna("mine")
    for nm, m in (("원래 지수", cs.isin(["sp500", "ndx", "sp400", "r2000", "mine"])), ("해외 ADR", cs.isin(["adr", "adr_mid"])), ("나스닥 추가", cs == "nasdaq")):
        st = stats_trades(cl[m & (cl["score"] >= ms0)])
        print(f"  [종목 범위] {nm} 종목의 {ms0}점+ 신호: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R")
    for r in rows:
        print(f"  {r['name']}: 연평균 {f_(r['c'].get('cagr'))}% · 최대낙폭 {f_(r['c'].get('mdd'))}% · 앞 {f_(r['a'].get('cagr'))}% · 뒤 {f_(r['b'].get('cagr'))}% · {r['desc']}")
    return rows


def crash_study(frames, start, capmap, earn):
    """2단계 종목이 한 주에 -10% 이상 급락(거래량 1.5배+)한 뒤: 그 주 종가가 30주선을 지켰는지에 따라 이후 수익률.
       실적 발표 주(그 주 안에 실적일) 여부도 나눔. 기준선: 2단계 종목의 아무 주."""
    ev, base = [], []
    hz = (4, 13, 26, 52)
    for t, f in frames.items():
        if capmap.get(t) == "소형":
            continue
        c, ma, st, vr, idx = f["close"].values, f["ma30"].values, f["stage"].values, f["vr"].values, f.index
        n = len(f)
        ds = earn.get(t)
        last = -99
        for i in range(1, n - 1):
            if idx[i] < start or st[i - 1] != 2 or math.isnan(ma[i]):
                continue
            wk = c[i] / c[i - 1] - 1
            fwd = [(c[i + h] / c[i] - 1) * 100 if i + h < n else np.nan for h in hz]
            if i % 4 == 0:
                base.append(fwd)
            if wk > -0.10 or (vr[i] if not math.isnan(vr[i]) else 0) < 1.5 or i - last < 13:
                continue
            last = i
            held = c[i] >= ma[i]
            e = np.nan
            if ds is not None and len(ds):
                k = ds.searchsorted(idx[i] - pd.Timedelta(days=8))
                e = float(k < len(ds) and ds[k] <= idx[i])
            brk13 = bool((c[i + 1:min(n, i + 14)] < ma[i + 1:min(n, i + 14)] * 0.97).any())
            ev.append(dict(held=held, earn=e, drop=wk * 100, brk13=brk13, cap=capmap.get(t), **{f"r{h}": v for h, v in zip(hz, fwd)}))
    ev = pd.DataFrame(ev)
    b = pd.DataFrame(base, columns=[f"r{h}" for h in hz])
    def line(lab, d):
        if not len(d):
            print(f"  [급락 후] {lab}: 0건"); return
        med = " · ".join(f"{h}주 {d[f'r{h}'].median():+.1f}%" for h in hz)
        win = (d["r26"] > 0).mean() * 100
        extra = f" · 13주 안 30주선 -3% 이탈 {d['brk13'].mean() * 100:.0f}%" if "brk13" in d else ""
        print(f"  [급락 후] {lab}: {len(d)}건 · 중앙값 {med} · 26주 뒤 오른 비율 {win:.0f}%{extra}")
    line("기준: 2단계 대·중형주 아무 주", b)
    if len(ev):
        line("2단계 대·중형 주간 -10%+ 급락 (거래량 1.5배+) 전체", ev)
        line("· 그 주 종가가 30주선 위 (지킴)", ev[ev["held"]])
        line("· 그 주 종가가 30주선 아래 (깨짐)", ev[~ev["held"]])
        line("· 실적 발표 주 급락 · 30주선 지킴", ev[(ev["earn"] == 1) & ev["held"]])
        line("· 실적 발표 주 급락 · 30주선 깨짐", ev[(ev["earn"] == 1) & ~ev["held"]])
        line("· 실적 아닌 급락 · 30주선 지킴", ev[(ev["earn"] == 0) & ev["held"]])
        line("· 30주선 지킴 · 급락 -10~-15%", ev[ev["held"] & (ev["drop"] > -15)])
        line("· 30주선 지킴 · 급락 -15% 이상", ev[ev["held"] & (ev["drop"] <= -15)])
        h_ = ev[ev["held"]]
        line("· 30주선 지킴 · 이후 13주 안 30주선 안 깨짐", h_[~h_["brk13"]])
        line("· 30주선 지킴 · 이후 13주 안 30주선 깨짐", h_[h_["brk13"]])


def crash2_study(frames, start, capmap):
    """사용자 관찰 검증: 2단계 종목이 큰 거래량(2배+)으로 한 주 -15% 넘게 빠졌지만 종가가 30주선 위일 때
       → 4·13·26주 뒤 급락 전 종가 회복 비율, 수익률 중앙값, 그 사이 30주선(종가 -3%) 이탈 비율. 비교: 같은 급락인데 30주선 아래 마감"""
    hz = (4, 13, 26)
    ev = []
    for t, f in frames.items():
        c, ma, st, vr, idx = f["close"].values, f["ma30"].values, f["stage"].values, f["vr"].values, f.index
        n, last = len(f), -99
        for i in range(1, n - 1):
            if idx[i] < start or st[i - 1] != 2 or math.isnan(ma[i]) or i - last < 13:
                continue
            wk = c[i] / c[i - 1] - 1
            if wk > -0.15 or (0 if math.isnan(vr[i]) else vr[i]) < 2:
                continue
            last = i
            row = dict(held=c[i] >= ma[i], cap=capmap.get(t), drop=wk * 100)
            for h in hz:
                j = min(n - 1, i + h)
                if i + h >= n:
                    row.update({f"rec{h}": np.nan, f"r{h}": np.nan, f"brk{h}": np.nan})
                    continue
                row[f"rec{h}"] = float((c[i + 1:j + 1] >= c[i - 1]).any())          # 급락 전 종가 회복
                row[f"r{h}"] = (c[j] / c[i] - 1) * 100
                row[f"brk{h}"] = float((c[i + 1:j + 1] < ma[i + 1:j + 1] * 0.97).any())
            ev.append(row)
    ev = pd.DataFrame(ev)
    if not len(ev):
        print("  [급락2] 0건"); return
    def line(lab, d):
        if not len(d):
            print(f"  [급락2] {lab}: 0건"); return
        parts = " · ".join(f"{h}주 회복 {d[f'rec{h}'].mean() * 100:.0f}% 수익 {d[f'r{h}'].median():+.1f}% 이탈 {d[f'brk{h}'].mean() * 100:.0f}%" for h in hz)
        print(f"  [급락2] {lab}: {len(d)}건 · {parts}")
    line("2단계 · 거래량 2배+ · 주간 -15%+ · 종가 30주선 위", ev[ev["held"]])
    line("같은 급락 · 종가 30주선 아래", ev[~ev["held"]])
    line("30주선 위 · 대·중형", ev[ev["held"] & (ev["cap"] != "소형")])
    line("30주선 위 · 소형", ev[ev["held"] & (ev["cap"] == "소형")])
    line("30주선 위 · 급락 -25% 이상", ev[ev["held"] & (ev["drop"] <= -25)])
    print("  [급락2] 회복 = 그 기간 안에 급락 전 주 종가 이상으로 마감한 비율 · 이탈 = 주봉 종가가 30주선 -3% 아래로 간 비율 (참고용)")


def short4_study(frames, start, capmap):
    """4단계 종목 숏 (참고용): 30주선이 내려가는 4단계에서 주가가 30주선 근처(고가 97%+)까지 반등했다가 음봉으로 30주선 아래 마감
       → 다음 주 시가에 숏. 손절: 주봉 종가가 신호 주 고가 위. 청산: 주봉 종가가 30주선 위(4단계 끝) 또는 52주. 비용 왕복 0.3%"""
    rows = []
    for t, f in frames.items():
        o, h, c, ma, sl, st = (f[k].values for k in ("open", "high", "close", "ma30", "slope", "stage"))
        mk, idx, dv = f["mkt"].values, f.index, f["dollar_vol"].values
        n, i = len(f), 1
        while i < n - 2:
            ok = (idx[i] >= start and st[i] == 4 and not math.isnan(ma[i]) and sl[i] < -S.CFG["flat_pct"] and c[i - 1] < ma[i - 1]
                  and h[i] >= ma[i] * 0.97 and c[i] < ma[i] and c[i] < o[i] and dv[i] >= S.CFG["min_dollar_vol"] and c[i] >= S.CFG["min_price"])
            if not ok:
                i += 1; continue
            e, stop = o[i + 1], h[i] * 1.01
            if not (stop > e > 0):
                i += 1; continue
            x, why = None, "52주"
            for j in range(i + 1, min(n, i + 53)):
                if c[j] >= stop:
                    x, why = c[j], "손절"; break
                if c[j] > ma[j]:
                    x, why = c[j], "30주선 회복"; break
            if x is None:
                j = min(n - 1, i + 52); x = c[j]
            ret = (e / x - 1) * 100 - 0.3                    # 숏 수익 (가격이 내리면 +)
            R = (e - x) / (stop - e)
            rows.append(dict(ret=ret, R=R, weeks=j - i, why=why, cap=capmap.get(t), mkt=mk[i], year=idx[i].year))
            i = j + 1
    d = pd.DataFrame(rows)
    if not len(d):
        print("  [숏] 0건"); return
    def line(lab, x):
        if not len(x):
            print(f"  [숏] {lab}: 0건"); return
        print(f"  [숏] {lab}: {len(x)}건 · 승률 {(x['ret'] > 0).mean() * 100:.0f}% · 평균 {x['R'].mean():+.2f}R · 수익 중앙값 {x['ret'].median():+.1f}% · 평균 보유 {x['weeks'].mean():.0f}주")
    line("4단계 30주선 반등 실패 숏 전체", d)
    line("대·중형", d[d["cap"] != "소형"])
    line("소형", d[d["cap"] == "소형"])
    for m in (1, 2, 3, 4):
        line(f"시장 {m}단계일 때", d[d["mkt"] == m])
    for a, b in ((2006, 2009), (2010, 2015), (2016, 2021), (2022, 2030)):
        line(f"{a}~{min(b, 2026)}", d[(d["year"] >= a) & (d["year"] <= b)])
    print("  [숏] 청산 이유: " + " · ".join(f"{k} {v}건" for k, v in d["why"].value_counts().items()) + " (참고용 · 공매도 비용·배당 미반영)")


def pattern_flags(f, k=3):
    """주봉 패턴 (그 주까지 확인된 고점·저점만 사용 → 미래 정보 없음). 고점·저점 = 앞뒤 k주 중 최고·최저 (k주 뒤에 확정)
       hhhl: 최근 고점 2개·저점 2개가 모두 높아짐 / lh: 최근 고점 2개가 낮아짐
       dbl / tpl: 이중·삼중 바닥 넥라인(바닥 사이 고점) 종가 돌파한 주 / tl: 낮아지는 고점 2개를 이은 하락 추세선을 종가로 돌파한 주"""
    h, l, c = f["high"].values, f["low"].values, f["close"].values
    n = len(f)
    hhhl, lh, dbl, tpl, tl = (np.zeros(n) for _ in range(5))
    ph, pl = [], []           # 확정된 (위치, 값)
    used_dbl, used_tl = -1, -1
    for j in range(2 * k + 1, n):
        i = j - k               # 이번 주에 확정되는 후보
        w = slice(i - k, i + k + 1)
        if h[i] == np.nanmax(h[w]):
            ph.append((i, h[i]))
        if l[i] == np.nanmin(l[w]):
            pl.append((i, l[i]))
        if len(ph) >= 2 and len(pl) >= 2:
            hhhl[j] = float(ph[-1][1] > ph[-2][1] and pl[-1][1] > pl[-2][1])
        if len(ph) >= 2:
            lh[j] = float(ph[-1][1] < ph[-2][1])
            (i1, v1), (i2, v2) = ph[-2], ph[-1]
            if v2 < v1 and i2 > i1 and i2 > used_tl:
                line = lambda x: v1 + (v2 - v1) * (x - i1) / (i2 - i1)
                if c[j] > line(j) and c[j - 1] <= line(j - 1):
                    tl[j] = 1.0; used_tl = i2
        if len(pl) >= 2:
            (a1, b1), (a2, b2) = pl[-2], pl[-1]
            if a2 - a1 >= 4 and abs(b2 / b1 - 1) <= 0.03 and a2 > used_dbl:
                mids = [v for x, v in ph if a1 < x < a2]
                if mids and c[j] > max(mids) and c[j - 1] <= max(mids):
                    if len(pl) >= 3 and pl[-2][0] - pl[-3][0] >= 4 and abs(pl[-3][1] / b1 - 1) <= 0.04:
                        tpl[j] = 1.0
                    else:
                        dbl[j] = 1.0
                    used_dbl = a2
    f["hhhl"], f["lh"], f["dbl"], f["tpl"], f["tl"] = hhhl, lh, dbl, tpl, tl
    for col in ("dbl", "tpl", "tl"):
        f[col + "13"] = pd.Series(f[col].values, index=f.index).rolling(13, min_periods=1).max().values


def pattern_study(frames, start, capmap):
    """패턴이 완성된(돌파한) 주 종가에 샀다면 이후 수익률 (대·중형). 기준: 아무 주"""
    hz = (13, 26, 52)
    ev = {}
    base = []
    for t, f in frames.items():
        if capmap.get(t) == "소형":
            continue
        if "dbl" not in f:
            pattern_flags(f)
        c, ma, st, idx = f["close"].values, f["ma30"].values, f["stage"].values, f.index
        n = len(f)
        cols = {"이중 바닥 넥라인 돌파": f["dbl"].values, "삼중 바닥 넥라인 돌파": f["tpl"].values, "하락 추세선 돌파": f["tl"].values,
                "고점·저점 높아지기 시작 (HH·HL)": f["hhhl"].values, "고점 낮아지기 시작 (LH)": f["lh"].values,
                "역헤드앤숄더 돌파": f["ihs"].values if "ihs" in f else np.zeros(n), "헤드앤숄더 천장 완성": f["hs_top"].values if "hs_top" in f else np.zeros(n)}
        prev = {k: 0 for k in cols}
        for i in range(1, n):
            if idx[i] < start:
                continue
            fwd = [(c[i + h] / c[i] - 1) * 100 if i + h < n else np.nan for h in hz]
            if i % 4 == 0:
                base.append(fwd)
            for nm, a in cols.items():
                v = a[i] if not (isinstance(a[i], float) and math.isnan(a[i])) else 0
                if v > 0 and prev[nm] <= 0:
                    above = (not math.isnan(ma[i])) and c[i] > ma[i]
                    ev.setdefault(nm, []).append(fwd + [above, st[i]])
                prev[nm] = v
    def line(lab, rows):
        if not len(rows):
            print(f"  [패턴] {lab}: 0건"); return
        d = np.array([r[:3] for r in rows], float)
        med = " · ".join(f"{h}주 {np.nanmedian(d[:, j]):+.1f}%" for j, h in enumerate(hz))
        print(f"  [패턴] {lab}: {len(rows)}건 · 중앙값 {med} · 26주 뒤 오른 비율 {np.nanmean(d[:, 1] > 0) * 100:.0f}%")
    line("기준: 대·중형주 아무 주", base)
    for nm, rows in ev.items():
        line(nm, rows)
        line(f"· {nm} · 30주선 위", [r for r in rows if r[3]])
        line(f"· {nm} · 30주선 아래", [r for r in rows if not r[3]])


def _bounce(f, i, quiet):
    """30주선 부근 반등: 최근 3주 안에 30주선 +3% 이내까지 눌렸다가, 이번 주 거래량 늘며 양봉으로 반등 (지난주보다 높게 마감)"""
    o, l, c, ma, vr, st, sl = f["open"].values, f["low"].values, f["close"].values, f["ma30"].values, f["vr"].values, f["stage"].values, f["slope"].values
    if i < 4 or st[i] != 2 or not (sl[i] > 0) or math.isnan(ma[i]):
        return False
    touch = min(l[i - 2:i + 1]) <= ma[i] * 1.03
    held = min(c[i - 2:i + 1]) >= ma[i] * 0.97                     # 종가로 30주선을 크게 깨지 않음
    up = c[i] > o[i] and c[i] > c[i - 1] and ma[i] < c[i] <= ma[i] * 1.08
    vol = vr[i] >= 1.3 and vr[i] > vr[i - 1]
    if not (touch and held and up and vol):
        return False
    if quiet and not (np.nanmean(vr[i - 3:i]) < 1.0):              # 눌리는 동안은 거래량이 줄었어야
        return False
    return True


def _hold_mh(f, j0, e, s0, major):
    """잔고점 돌파 보유: j0주 중간 매수. 초기 손절 · 전고점(major) -3%까지 갔다가 꺾이면(주봉 종가가 전주 저가 아래 & 전고점 아래) 다음 주 시가 매도 ·
       전고점을 종가로 넘으면 일반 보유(4단계까지)로 전환"""
    o, lo, c, stg = f["open"].values, f["low"].values, f["close"].values, f["stage"].values
    risk = e - s0
    if c[j0] < s0:
        return (f.index[j0], f.index[j0], e, s0, -1.0, 0, "손절", s0)
    touched, freed = False, False
    j = j0 + 1
    while j < len(f):
        if lo[j] <= s0:
            px = min(s0, o[j])
            return (f.index[j0], f.index[j], e, px, (px - e) / risk, j - j0, "손절", s0)
        if stg[j] == 4 and j + 1 < len(f):
            px = o[j + 1]
            return (f.index[j0], f.index[j + 1], e, px, (px - e) / risk, j - j0 + 1, "4단계 진입", s0)
        if not freed:
            if c[j] > major:
                freed = True
            elif f["high"].values[j] >= major * 0.97:
                touched = True
            if touched and not freed and c[j] < lo[j - 1] and c[j] < major and j + 1 < len(f):
                px = o[j + 1]
                return (f.index[j0], f.index[j + 1], e, px, (px - e) / risk, j - j0 + 1, "전고점 앞 꺾임", s0)
        j += 1
    return (f.index[j0], None, e, c[-1], (c[-1] - e) / risk, len(f) - 1 - j0, "보유 중", s_orig)


def entry_study(frames, bsig):
    """돌파 이벤트마다: 돌파 100% / 돌파 50%+되돌림 50% / 되돌림 100%, 그리고 10주선·30주선 추매 성적"""
    out = {k: [] for k in ("A", "B", "C", "Cfill", "add10", "add30")}
    for _, r in bsig.iterrows():
        f = frames[r["ticker"]]
        j0 = f.index.get_loc(r["entry_date"])
        res = f["res"].values[j0]
        if math.isnan(res):
            continue
        o, lo, c, ma = f["open"].values, f["low"].values, f["close"].values, f["ma30"].values
        stop = r["stop0"]
        ra = r["ret"]
        # 되돌림 매수: 13주 안에 돌파선 +3%까지 내려오면 그 가격에 (손절은 돌파 매수와 같은 가격)
        P = res * 1.03
        rc, rrc = None, None
        for k in range(j0 + 1, min(j0 + 14, len(f))):
            if lo[k] <= P:
                px = min(o[k], P)
                if px <= stop * 1.01:
                    break
                tr = _hold_from(f, k, px, stop, True, None)
                rc = (tr[3] / px - 1) * 100 - 2 * BT["cost_pct"]; rrc = tr[4]
                break
        out["A"].append((ra, r["R"]))
        out["Cfill"].append(rc is not None)
        out["C"].append((rc if rc is not None else 0.0, rrc if rrc is not None else 0.0))
        out["B"].append((0.5 * ra + 0.5 * (rc or 0.0), 0.5 * r["R"] + 0.5 * (rrc or 0.0)))
        # 추매: 수익 중(+5%)인 종목이 10주선(RS>0·10주선 상승 중인 강한 종목만) 또는 30주선에 닿을 때
        has_ex = pd.notna(r["exit_date"])
        ex = f.index.get_loc(r["exit_date"]) if has_ex else len(f) - 1
        ma10 = f["close"].rolling(10).mean().values
        rs = f["rs"].values
        for key, line, strong in (("add10", ma10, True), ("add30", ma, False)):
            for k in range(j0 + 2, ex):
                ln = line[k - 1]
                if math.isnan(ln) or c[k - 1] <= e_pos(r) * 1.05 or c[k - 1] <= ln * 1.01:
                    continue
                if strong and not (rs[k - 1] > 0 and ma10[k - 1] > ma10[k - 2]):
                    continue
                if lo[k] <= ln * 1.01:
                    px = min(o[k], ln * 1.01)
                    st = ln * 0.95
                    tr = _hold_from(f, k, px, st, True, None)
                    xd = tr[1] if tr[1] is not None else f.index[-1]
                    if has_ex and xd > r["exit_date"]:      # 원래 포지션과 함께 정리
                        xp = r["exit"]; R_ = (xp - px) / (px - st)
                        out[key].append(((xp / px - 1) * 100 - 2 * BT["cost_pct"], R_))
                    else:
                        out[key].append(((tr[3] / px - 1) * 100 - 2 * BT["cost_pct"], tr[4]))
                    break
    return out


EXT_BINS = [(-8, -5), (-5, -3), (-3, 0), (0, 3), (3, 5), (5, 8), (8, 12), (12, 16), (16, 20)]


def ext_study(frames, start, capmap, score_col="score2TPt", min_sc=60):
    """2단계·30주선 상승 중인 종목을 30주선 이격 구간별로 다음 주 시가에 샀다면 (손절: 3주 저점 -1%·30주선 -2% 중 낮은 쪽, 4단계까지 보유)"""
    res = {b: [] for b in EXT_BINS}
    for t, f in frames.items():
        if capmap.get(t) == "소형":
            continue
        st, sl, ext, ma, low3, o = f["stage"].values, f["slope"].values, f["ext"].values, f["ma30"].values, f["low3"].values, f["open"].values
        sc = f[score_col].values
        ok = f.index >= start
        last = {b: -99 for b in EXT_BINS}
        for i in range(30, len(f) - 1):
            if not ok[i] or st[i] != 2 or not (sl[i] > S.CFG["flat_pct"]) or not (sc[i] >= min_sc):
                continue
            for b in EXT_BINS:
                if b[0] <= ext[i] < b[1]:
                    if i - last[b] <= 8:
                        break
                    last[b] = i
                    e = o[i + 1]
                    s0 = min(low3[i] * 0.99, ma[i] * 0.98, e * 0.97)
                    if (e - s0) / e * 100 > 25:
                        break
                    tr = _hold_from(f, i + 1, e, s0, False, None)
                    res[b].append(((tr[3] / e - 1) * 100 - 2 * BT["cost_pct"], tr[4], (e - s0) / e * 100))
                    break
    return res


def _open_near(o, d, days=3):
    """d 주의 시가. 종목마다 주봉 날짜가 하루쯤 어긋날 수 있어 ±days 안에서 가장 가까운 주를 씀"""
    v = o.reindex([d]).iloc[0]
    if pd.notna(v):
        return v
    w = o[(o.index >= d - pd.Timedelta(days=days)) & (o.index <= d + pd.Timedelta(days=days))].dropna()
    return w.iloc[0] if len(w) else np.nan


def etf_timing(dfs, tickers, cal, maxn=1, enter=(2,), exit_=(4,), rank="rs", bench=None):
    """ETF를 와인스테인식으로: 지난주 단계가 enter면 이번 주 시가에 매수(빈자리·RS 순), exit면 매도. 같은 비중"""
    cost = BT["cost_pct"] / 100
    info = {}
    for t in tickers:
        if t not in dfs:
            continue
        f = S.indicators(dfs[t])
        st = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1)
        rs = S.mansfield_series(f["close"], bench) if bench is not None else pd.Series(0.0, index=f.index)
        info[t] = dict(o=f["open"], c=f["close"], st=st, rs=rs)
    cash, pos = 100.0, {}
    curve, trades, wk_in = [], 0, 0
    for d in cal:
        dp = d - pd.Timedelta(days=1)
        prev = {t: (v["st"].asof(dp), v["rs"].asof(dp)) for t, v in info.items()}
        # 매도
        for t in list(pos):
            if prev[t][0] in exit_:
                px = info[t]["o"].asof(d)
                cash += pos.pop(t) * px * (1 - cost); trades += 1
        # 매수
        eq = cash + sum(n * info[t]["c"].asof(d) for t, n in pos.items() if pd.notna(info[t]["c"].asof(d)))
        cands = [t for t in info if t not in pos and prev[t][0] in enter and pd.notna(_open_near(info[t]["o"], d))]
        cands.sort(key=lambda t: -(prev[t][1] if pd.notna(prev[t][1]) else -99))
        for t in cands:
            if len(pos) >= maxn:
                break
            px = _open_near(info[t]["o"], d)
            val = min(eq / maxn, cash / (1 + cost))
            if val <= eq * 0.01:
                break
            pos[t] = val / px; cash -= val * (1 + cost); trades += 1
        mv = sum(n * info[t]["c"].asof(d) for t, n in pos.items())
        curve.append((d, cash + mv))
        wk_in += 1 if pos else 0
    e = pd.Series([x[1] for x in curve], index=[x[0] for x in curve])
    return e, trades, wk_in / max(1, len(cal)) * 100


def earnings_drift_study(earn, start="2009-06-01", frames=None):
    """실적 발표 전 흐름 vs 발표 반응·그 뒤 20거래일 (일봉, S&P500(SPY) 대비 초과 수익).
       발표 전 = 발표일 전날 종가까지 1일·5일 · 반응 = 발표일 전날 종가 → 발표 다음 날 종가(장 전·장 마감 후 발표 모두 포함) · 그 뒤 = 다음 날 → +20거래일"""
    tick = sorted(earn)
    if not tick:
        return
    px = {}
    for k in range(0, len(tick), 150):
        px.update(daily_close(tick[k:k + 150], start))
    spy = daily_close(["SPY"], start).get("SPY")
    if spy is None or not len(px):
        print("  [실적 전후] 일봉을 받지 못함")
        return
    spy.index = pd.DatetimeIndex(spy.index).tz_localize(None)
    rows = []
    for t, dates in earn.items():
        c = px.get(t)
        if c is None or len(c) < 300:
            continue
        c.index = pd.DatetimeIndex(c.index).tz_localize(None)
        sp = spy.reindex(c.index).ffill().values
        cv, ix = c.values, c.index
        for E in sorted(set(pd.DatetimeIndex(dates))):
            pos = ix.searchsorted(E)
            if pos < 6 or pos + 61 >= len(cv) or (ix[pos] - E).days > 4:
                continue
            def r(a, b, v):
                return v[b] / v[a] - 1 if v[a] > 0 else np.nan
            rows.append(dict(t=t, d=E, pre1=r(pos - 2, pos - 1, cv) - r(pos - 2, pos - 1, sp), pre5=r(pos - 6, pos - 1, cv) - r(pos - 6, pos - 1, sp),
                             react=r(pos - 1, pos + 1, cv) - r(pos - 1, pos + 1, sp), post=r(pos + 1, pos + 21, cv) - r(pos + 1, pos + 21, sp),
                             react_raw=r(pos - 1, pos + 1, cv), post60=r(pos + 1, pos + 61, cv) - r(pos + 1, pos + 61, sp),
                             stg=(frames[t]["stage"].asof(ix[pos - 1]) if frames is not None and t in frames else np.nan),
                             slope=(frames[t]["slope"].asof(ix[pos - 1]) if frames is not None and t in frames else np.nan)))
    df = pd.DataFrame(rows).replace([np.inf, -np.inf], np.nan).dropna()
    if df.empty:
        print("  [실적 전후] 사례 없음")
        return
    print(f"  [실적 전후] 실적 발표 {len(df)}건 · {df['t'].nunique()}종목 · {df['d'].min().date()}~{df['d'].max().date()} · 반응 평균(시장 대비) {df['react'].mean() * 100:+.2f}% · 원래 수익 평균 {df['react_raw'].mean() * 100:+.2f}%")
    def line(lab, x):
        if not len(x):
            return
        print(f"  [실적 전후] {lab}: {len(x)}건 · 발표 반응(시장 대비) 평균 {x['react'].mean() * 100:+.2f}% · 중앙값 {x['react'].median() * 100:+.2f}% · "
              f"오른 비율 {(x['react'] > 0).mean() * 100:.0f}% | 그 뒤 20일 평균 {x['post'].mean() * 100:+.2f}% · 오른 비율 {(x['post'] > 0).mean() * 100:.0f}%")
    for col, nm, cuts in (("pre5", "발표 전 5일", (-0.05, -0.02, 0.02, 0.05)), ("pre1", "발표 전날 하루", (-0.02, -0.005, 0.005, 0.02))):
        a, b, c_, d_ = cuts
        for lab, m in ((f"{a * 100:.1f}% 이하 (많이 빠짐)", df[col] <= a), (f"{a * 100:.1f}~{b * 100:.1f}%", (df[col] > a) & (df[col] <= b)),
                       (f"{b * 100:.1f}~{c_ * 100:.1f}% (보통)", (df[col] > b) & (df[col] < c_)), (f"{c_ * 100:.1f}~{d_ * 100:.1f}%", (df[col] >= c_) & (df[col] < d_)),
                       (f"{d_ * 100:.1f}% 이상 (많이 오름)", df[col] >= d_)):
            line(f"{nm} 시장 대비 {lab}", df[m])
    up, dn = (df["pre5"] >= 0.05) & (df["pre1"] >= 0.005), (df["pre5"] <= -0.05) & (df["pre1"] <= -0.005)
    line("5일 +5% 이상 & 전날도 오름", df[up])
    line("5일 -5% 이하 & 전날도 빠짐", df[dn])
    # 발표 반응 크기별 그 뒤 흐름 (실적 뒤 큰 상승이 이어지나 · 발표 다음 날 종가에 샀다고 보고 20일·60일, 시장 대비)
    df2 = df.dropna(subset=["post60"])
    def line2(lab, x):
        if not len(x):
            return
        print(f"  [실적 뒤 흐름] {lab}: {len(x)}건 · 20일 뒤 평균 {x['post'].mean() * 100:+.2f}% (중앙값 {x['post'].median() * 100:+.2f}% · 오른 비율 {(x['post'] > 0).mean() * 100:.0f}%) · "
              f"60일 뒤 평균 {x['post60'].mean() * 100:+.2f}% (중앙값 {x['post60'].median() * 100:+.2f}% · 오른 비율 {(x['post60'] > 0).mean() * 100:.0f}%)")
    rc = df2["react"]
    for lab, m in (("반응 +15% 이상", rc >= 0.15), ("반응 +8~15%", (rc >= 0.08) & (rc < 0.15)), ("반응 +3~8%", (rc >= 0.03) & (rc < 0.08)),
                   ("반응 -3~+3%", rc.abs() < 0.03), ("반응 -3~-8%", (rc <= -0.03) & (rc > -0.08)), ("반응 -8~-15%", (rc <= -0.08) & (rc > -0.15)),
                   ("반응 -15% 이하", rc <= -0.15)):
        line2(lab, df2[m])
    big = rc >= 0.08
    for lab, m in (("반응 +8%+ · 2단계였음", big & (df2["stg"] == 2)), ("반응 +8%+ · 1단계였음", big & (df2["stg"] == 1)),
                   ("반응 +8%+ · 3·4단계였음", big & df2["stg"].isin([3, 4])), ("반응 +8%+ · 30주선 내려가는 중", big & (df2["slope"] < 0)),
                   ("반응 +8%+ · 30주선 오르는 중", big & (df2["slope"] > 0)),
                   ("반응 +8%+ · 2009~2017", big & (df2["d"] < "2018-01-01")), ("반응 +8%+ · 2018~", big & (df2["d"] >= "2018-01-01"))):
        line2(lab, df2[m])
    for per, m in (("2009~2017", df["d"] < "2018-01-01"), ("2018~", df["d"] >= "2018-01-01")):
        line(f"{per} · 5일 +5% 이상 (많이 오름)", df[m & (df["pre5"] >= 0.05)])
        line(f"{per} · 5일 -5% 이하 (많이 빠짐)", df[m & (df["pre5"] <= -0.05)])
        line(f"{per} · 보통 (-2~+2%)", df[m & (df["pre5"].abs() < 0.02)])


def fetch_earnings(tickers):
    """야후에서 과거 실적 발표 날짜 (종목당 최대 60개 ≈ 15년). 실패한 종목은 빠짐"""
    import concurrent.futures as cf
    try:
        import yfinance as yf
    except Exception:
        return {}
    def one(t):
        try:
            d = yf.Ticker(t).get_earnings_dates(limit=60)
            if d is None or len(d) == 0:
                return t, None
            idx = pd.DatetimeIndex(d.index).tz_localize(None).normalize().sort_values()
            return t, idx
        except Exception:
            return t, None
    out = {}
    print(f"실적 발표 날짜 받는 중 ({len(tickers)}종목)...")
    with cf.ThreadPoolExecutor(8) as ex:
        for t, idx in ex.map(one, tickers):
            if idx is not None:
                out[t] = idx
    print(f"  {len(out)}종목 받음")
    return out


def e_pos(r):
    return r["entry"]


def key_res(f, look=52, band=0.05):
    """'여러 번 막힌 가격대': 26주 최고가(res)와, 지난 52주의 고점들(앞뒤 2주보다 높은 주) 중 26주 최고가 -5%~최고가 사이에 든 것을 모아 2개 이상이면 그 중앙값, 아니면 26주 최고가.
       예: DD 2026-12 고점 155.4·153.7·155.4·158.9 → 155.4 (26주 최고가 158.9 대신)"""
    if "res_key" in f:
        return f["res_key"].values
    h = f["high"].values.astype(float)
    n = len(h)
    sw = np.zeros(n, bool)
    for m in range(2, n - 2):
        x = h[m - 2:m + 3]
        if not np.isnan(x).any() and h[m] == x.max():
            sw[m] = True
    res = f["res"].values
    out = res.copy()
    for j in range(look, n):
        mx = res[j]
        if math.isnan(mx):
            continue
        lo = j - look
        idx = [m for m in range(max(lo, 0), j - 2) if sw[m] and mx * (1 - band) <= h[m] <= mx]     # 고점 확인에 앞뒤 2주 필요 → j-3주까지
        vals = [h[m] for m in idx]
        if mx not in vals:
            vals.append(mx)
        if len(vals) >= 2:
            out[j] = float(np.median(vals))
    f["res_key"] = out
    return out


def rt_key_study(frames, cal, ms0, mp, fill, msmall, capmap, mk, n=8):
    """돌파 매수 방식 비교 (풀백 신호는 그대로, 흔들기 n번): 금요일 종가 확인 → 월요일 시가(사용자 방식) /
       돌파선 되돌림 지정가(+3%, 3주, 앱 isRt) / 돌파선을 '여러 번 막힌 가격대'로 · 둘 다"""
    V = []
    for nm, kw in (("금요일 종가 → 월요일 시가 (지금 사용자 방식)", dict(entry_rule="close")),
                   ("돌파선 되돌림 지정가 +3% · 3주 (앱 새 방식)", dict(entry_rule="rt")),
                   ("돌파선 = 여러 번 막힌 가격대 · 종가 → 월요일 시가", dict(entry_rule="close", res_key=True)),
                   ("돌파선 = 여러 번 막힌 가격대 · 되돌림 지정가", dict(entry_rule="rt", res_key=True))):
        try:
            V.append((nm, mk(**kw)))
        except Exception as ex:
            print(f"  [돌파 방식] {nm} 신호 실패: {ex}")
    if not V:
        return []
    rs_rows = []
    try:
        rs_rows = rs_cross_study(frames, cal, ms0, mp, fill, msmall, capmap, V[0][1])
    except Exception as ex:
        print("  [RS 0 돌파] 실패:", ex)
    for nm, sg in V:
        b = sg[sg["kind"].isin(["B12", "B2"]) & (sg["score"] >= ms0)] if "kind" in sg else sg
        t_ = stats_trades(b)
        gp = b["gap_pct"].median() if "gap_pct" in b and len(b) else np.nan
        print(f"  [돌파 방식] {nm} · {ms0}점+ 돌파 거래: {t_.get('n', 0)}건 · 승률 {f_(t_.get('win'))}% · 평균 {f_(t_.get('avgR'))}R · "
              f"평균 수익 {f_(t_.get('ret'))}% · 3R+ {f_(t_.get('big'))}% · 매수가-돌파선 중앙값 {f_(gp)}%")
    rng = np.random.default_rng(67)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    res, rows = {}, []
    for nm, sg in V:
        e_, t_ = run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[돌파 방식] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        r_ = rows[-1]
        cg, md, t0 = [], [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 300:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            sg2 = sg[sg["entry_date"] >= cal2[0]]
            sg2 = sg2.assign(score=np.clip(sg2["score"] + r2.uniform(-3, 3, len(sg2)), 0, 100), rk=r2.random(len(sg2)))
            e2, _ = run_portfolio(sg2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            c_ = stats_curve(e2["equity"]); cg.append(c_.get("cagr", np.nan)); md.append(c_.get("mdd", np.nan))
        res[nm] = (r_, len(t_), cg, md)
    base, bmd = res[V[0][0]][2], res[V[0][0]][3]
    for nm, (r_, nt, cg, md) in res.items():
        win = "" if nm == V[0][0] else (f" · 첫 줄보다 연평균 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
                                        f" · 낙폭 나은 횟수 {sum(1 for a, b in zip(md, bmd) if a > b)}/{min(len(md), len(bmd))}")
        print(f"  [돌파 방식] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · "
              f"2016~ {f_(r_['b'].get('cagr'))}% · 거래 {nt}건 | 흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg) if cg else np.nan)}% · "
              f"낙폭 중앙값 {f_(np.nanmedian(md) if md else np.nan)}%{win}")
    return rows + rs_rows


def rs_cross_study(frames, cal, ms0, mp, fill, msmall, capmap, sg, n=8):
    """돌파 신호를 RS(맨스필드) 상태로 나눔: RS가 0 위로 올라온 지 몇 주째인가 (신호 주 기준, 연속으로 0 위였던 주 수)"""
    def run_pos(t, d):
        f = frames.get(t)
        if f is None:
            return np.nan
        r = f["rs"][f.index <= d].values
        if not len(r) or np.isnan(r[-1]):
            return np.nan
        if r[-1] <= 0:
            return 0.0
        k = 0
        for x in r[::-1]:
            if np.isnan(x) or x <= 0:
                break
            k += 1
        return float(k)
    sg = sg.copy()
    bk = sg["kind"].isin(["B12", "B2"]) if "kind" in sg else pd.Series(False, index=sg.index)
    sg["rs_run"] = [run_pos(t, d) if b else np.nan for t, d, b in zip(sg["ticker"], sg["sig_date"], bk)]
    rr = sg["rs_run"]
    G = [("RS 0 미만", rr == 0), ("RS 0 위로 올라온 지 1~4주 (막 넘음)", (rr >= 1) & (rr <= 4)),
         ("RS 0 위 5~13주", (rr >= 5) & (rr <= 13)), ("RS 0 위 14주+ (이미 오래 강함)", rr >= 14)]
    for hi in (False, True):
        for lab, m in G:
            x = sg[bk & m & ((sg["score"] >= ms0) if hi else True)]
            st = stats_trades(x)
            print(f"  [RS 0 돌파] {'%d점+ ' % ms0 if hi else '모든 '}돌파 · {lab}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R · 3R+ {f_(st.get('big'))}% · 평균 수익 {f_(st.get('ret'))}%")
    for k12, lab in (("B12", "1→2 돌파"), ("B2", "2단계 중간 돌파")):
        for lab2, m in G[1:2] + G[3:4]:
            st = stats_trades(sg[(sg["kind"] == k12) & m])
            print(f"  [RS 0 돌파] {lab} · {lab2}: {st.get('n', 0)}건 · 승률 {f_(st.get('win'))}% · 평균 {f_(st.get('avgR'))}R")
    sc = sg["score"].values
    just = (bk & (rr >= 1) & (rr <= 4)).values
    neg = (bk & (rr == 0)).values
    V = [("지금 (금요일 종가 → 월요일 시가)", sc), ("RS 막 넘은 돌파 +5", sc + np.where(just, 5, 0)),
         ("RS 0 미만 돌파 -10", sc - np.where(neg, 10, 0))]
    rng = np.random.default_rng(71)
    plan = [(int(rng.integers(0, 53)), int(rng.integers(0, 1 << 30))) for _ in range(n)]
    rows, res = [], {}
    for nm, s_ in V:
        g = sg.assign(score=np.clip(s_, 0, 100))
        e_, t_ = run_portfolio(g, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
        rows.append(curve_row(f"[RS 0 돌파] {nm}", f"거래 {len(t_)}건", e_["equity"]))
        cg, t0 = [], time.time()
        for k, seed in plan:
            if time.time() - t0 > 240:
                break
            r2 = np.random.default_rng(seed)
            cal2 = cal[k:]
            g2 = g[g["entry_date"] >= cal2[0]]
            g2 = g2.assign(score=np.clip(g2["score"] + r2.uniform(-3, 3, len(g2)), 0, 100), rk=r2.random(len(g2)))
            e2, _ = run_portfolio(g2, frames, cal2, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap, order="rk")
            cg.append(stats_curve(e2["equity"]).get("cagr", np.nan))
        res[nm] = (rows[-1], cg)
    base = res[V[0][0]][1]
    for nm, (r_, cg) in res.items():
        win = "" if nm == V[0][0] else f" · 지금보다 나은 횟수 {sum(1 for a, b in zip(cg, base) if a > b)}/{min(len(cg), len(base))}"
        print(f"  [RS 0 돌파] {nm}: 한 번 연평균 {f_(r_['c'].get('cagr'))}% · 최대낙폭 {f_(r_['c'].get('mdd'))}% · ~2015 {f_(r_['a'].get('cagr'))}% · "
              f"2016~ {f_(r_['b'].get('cagr'))}% | 흔들기 {len(cg)}번 중앙값 {f_(np.nanmedian(cg) if cg else np.nan)}%{win}")
    return rows


def collect_variant(frames, start, vol_rule, entry_rule, min_score_floor=50, pb_rule="near", pb_bonus=0, small=None, caps=None, score_col="score2",
                    rt_stop=False, b12=0, only12=False, mh=None, block_rebreak=0, be=None, pb_stop="mix", stop_mode="intra", emerg=None,
                    vol_need=None, min_base=0, max_gap=None, ma_exit=None, chand=None, res_key=False):
    """res_key: 돌파선을 26주 최고가 대신 '여러 번 막힌 가격대'(key_res)로 · entry_rule 'rt': 금요일 종가 돌파 확인 뒤 3주 동안 돌파선 +3% 지정가(되돌림 매수, 앱 isRt와 같음)"""
    """vol_need: 돌파 매수한 주 거래량이 이 배수 미만이면 다음 주 시가 매도 · min_base: 기저가 이 주 수 미만인 돌파는 안 삼
       max_gap: 시가가 매수 스톱 가격보다 이 % 넘게 위에서 시작하면 그 돌파는 건너뜀"""
    """mh: 잔고점 돌파 dict(stop='pct'|'low3', bonus=점수 가점, k=최근 몇 주 고점)
       block_rebreak: 돌파 매수가 손절로 끝난 뒤 이 주 수 동안 같은 종목 돌파 재매수 안 함"""
    """rt_stop: 돌파선 되돌림 풀백의 손절을 '돌파선 -3%·3주 저점 -1% 중 낮은 쪽'으로
       b12: 1→2단계 돌파(1단계였거나, 기저 15주+ 뒤 30주선이 막 오르기 시작) 가점 · only12: 그 외 돌파는 안 함"""
    """small: 소형주 전용 규칙 dict(out=빼기, dv=주간 거래대금 하한, atr=ATR×2 손절, vol2=돌파 주 거래량 2배, sec2=업종 2단계만, nopb=풀백 제외)"""
    small = small or {}
    caps = caps or {}
    """pb_rule: 'near'(30주선 근처면 매수) | 'bounce'(근처에서 거래량 늘며 반등한 주 다음 주 시가) |
       'quiet'(bounce + 눌림 동안 거래량 감소) | 'bstop'(bounce 주 고가 +0.5% 위로 올라갈 때 매수) | 'none'(풀백 안 함)"""
    """vol_rule: 'base'(돌파 1.5배) | 'strict'(돌파 2배·풀백은 거래량 감소)
       entry_rule: 'monday'(신호 다음 주 시가) | 'stop'(저항선 +0.5% 매수 스톱) | 'stopvol'(매수 스톱 + 그 주 거래량 2배 미만이면 다음 주 매도)"""
    pct = S.CFG["breakout_stop_pct"]
    rows = []
    for t, f in frames.items():
        sm = small if caps.get(t) == "소형" else {}
        if sm.get("out"):
            continue
        sc, sg = f[score_col].values, f["signal2"].values
        cprev = f["close"].shift(1)
        atr = pd.concat([f["high"] - f["low"], (f["high"] - cprev).abs(), (f["low"] - cprev).abs()], axis=1).max(axis=1).rolling(10).mean().values
        dvol, secst = f["dollar_vol"].values, f["sec_stage"].values
        bl_, extv, blen, upw = f["brk_level"].values, f["ext"].values, f["base_len"].values, f["ma_up_weeks"].values
        lowv = f["low"].values
        last_bk_stop = -999           # 마지막 돌파 손절이 난 주
        last_bk_exit = None
        rk = sm["rk"][t].reindex(f.index).values if sm.get("top") and t in sm["rk"] else None

        def widen(s0, e, i):          # 소형주 ATR 손절: 기존 손절과 '매수가 - ATR×2' 중 낮은 쪽
            if sm.get("atr") and not math.isnan(atr[i]):
                return min(s0, e - 2 * atr[i])
            return s0
        o, h, c, res, vr, bvr = f["open"].values, f["high"].values, f["close"].values, f["res"].values, f["vr"].values, f["brk_vr"].values
        if res_key:
            res = key_res(f)
        st, slope, ma, low3 = f["stage"].values, f["slope"].values, f["ma30"].values, f["low3"].values
        idx_ok = f.index >= start
        last_entry = -99
        for i in range(30, len(f) - 1):
            if not idx_ok[i] or not (sc[i] >= min_score_floor):
                continue
            if sm.get("dv") and not (dvol[i] >= sm["dv"]):
                continue
            if sm.get("top") and not (rk is not None and rk[i] <= sm["top"]):     # 그 주 소형주 중 거래대금 순위 (지난 10주 평균)
                continue
            if sm.get("sec2") and secst[i] != 2:
                continue
            g = sg[i]
            if sm.get("nopb") and g == "풀백":
                g = ""
            if pb_rule != "near":
                if g == "풀백":
                    g = ""
                if pb_rule != "none" and _bounce(f, i, pb_rule == "quiet"):
                    if i - last_entry > 4:
                        e = o[i + 1]
                        s0 = min(min(low3[i] * 0.99, ma[i] * 0.98), e * (1 - BT["min_stop_pct"] / 100))
                        tr = None
                        if pb_rule == "bstop":
                            trig = h[i] * 1.005
                            if h[i + 1] >= trig and o[i + 1] <= trig * 1.03:
                                e = max(o[i + 1], trig)
                                s0 = min(s0, e * (1 - BT["min_stop_pct"] / 100))
                                if (e - s0) / e * 100 <= BT["max_stop_pct"]:
                                    tr = _hold_from(f, i + 1, e, s0, True, None)
                        elif e > s0 > 0 and (e - s0) / e * 100 <= BT["max_stop_pct"]:
                            tr = _hold_from(f, i + 1, e, s0, False, None)
                        if tr:
                            last_entry = i
                            ent, ex, e, px, R, wk, why, s0 = tr
                            rows.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0,
                                             R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why, score=float(sc[i]),
                                             signal="풀백", stage_label=f["stage_label"].iloc[i], dup=False))
            # 풀백: 신호 다음 주 시가 매수
            if g == "풀백":
                if vol_rule == "strict" and not (vr[i] < 1.0):
                    continue
                if i - last_entry <= 4:
                    continue
                e = o[i + 1]
                kind = "MA" if -3 <= extv[i] <= 5 else "RT"          # 30주선 풀백 / 돌파선 되돌림
                if kind == "RT" and rt_stop and not math.isnan(bl_[i]):
                    s0 = min(min(low3[i] * 0.99, bl_[i] * 0.97), e * (1 - BT["min_stop_pct"] / 100))
                elif pb_stop in ("ma2", "ma3", "ma5", "maclose"):
                    pctm = {"ma2": 0.98, "ma3": 0.97, "ma5": 0.95, "maclose": 0.97}[pb_stop]
                    s0 = min(ma[i] * pctm, e * (1 - BT["min_stop_pct"] / 100))
                else:
                    s0 = min(min(low3[i] * 0.99, ma[i] * 0.98), e * (1 - BT["min_stop_pct"] / 100))
                s0 = widen(s0, e, i)
                if not (e > s0 > 0) or (e - s0) / e * 100 > BT["max_stop_pct"]:
                    continue
                tr = _hold_from(f, i + 1, e, s0, False, None, be, stop_mode, pb_stop == "maclose", emerg, ma_exit, chand)
            elif g == "돌파" and entry_rule == "monday":
                if vol_rule == "strict" and not (bvr[i] >= 2.0):
                    continue
                if i - last_entry <= 4:
                    continue
                e = o[i + 1]
                s0 = e * (1 - pct / 100)
                tr = _hold_from(f, i + 1, e, s0, False, None)
            else:
                tr = None
            if tr:
                last_entry = i
                ent, ex, e, px, R, wk, why, s0 = tr
                bon = pb_bonus if (g == "풀백" and pb_bonus and _bounce(f, i, False)) else 0
                rows.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0,
                                 R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why, score=min(100.0, float(sc[i]) + bon),
                                 signal=g, stage_label=f["stage_label"].iloc[i], dup=False, kind=kind if g == "풀백" else "B"))
            # 잔고점 돌파: 30주선 우상향 · 종가가 30주선 위 · 26주 고점(전고점)보다 5% 이상 낮은 최근 k주 고점을 넘을 때 매수 스톱
            if mh and i + 1 - last_entry > 4 and st[i] == 2 and slope[i] > S.CFG["flat_pct"] and c[i] > ma[i]:
                j = i + 1
                k = mh.get("k", 8)
                mhi = h[i - k + 1:i + 1].max()
                major = res[j]
                if not math.isnan(major) and mhi < major * 0.95 and mhi * 0.93 <= c[i] < mhi:
                    trig = mhi * 1.005
                    if h[j] >= trig and o[j] <= mhi * 1.05:
                        e = max(o[j], trig)
                        s0 = e * 0.95 if mh.get("stop") == "pct" else min(low3[i] * 0.99, e * 0.97)
                        if (e - s0) / e * 100 <= 12:
                            tr = _hold_mh(f, j, e, s0, major)
                            last_entry = j
                            ent, ex, e, px, R, wk, why, s0 = tr
                            rows.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0,
                                             R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why,
                                             score=min(100.0, float(sc[i]) + mh.get("bonus", 8)),
                                             signal="돌파", stage_label=f["stage_label"].iloc[i], dup=False, kind="MH", rebreak=False))
                            continue
            # 매수 스톱: 지난주까지 저항선 아래 7% 이내 + 이번 주 고가가 저항선 +0.5%를 넘으면 그 가격에 매수
            if entry_rule in ("stop", "stopvol", "close", "closevol", "rt"):
                j = i + 1
                if j - last_entry <= 4 or not (st[i] in (1, 2)) or not (slope[i] >= -S.CFG["flat_pct"]):
                    continue
                r_ = res[j]
                if math.isnan(r_) or not (r_ * 0.93 <= c[i] < r_):
                    continue
                trig = r_ * 1.005
                cmode = entry_rule in ("close", "closevol", "rt")
                if h[j] < trig or (not cmode and o[j] > r_ * (1 + S.CFG["breakout_chase_pct"] / 100)):
                    continue
                if cmode:     # 금요일 종가가 돌파선 위로 마감한 걸 보고 다음 주 월요일 시가에 매수 (한국에서 사는 방식)
                    if j + 1 >= len(f) or c[j] < trig or (entry_rule == "closevol" and not (vr[j] >= 1.5)):
                        continue
                    is12 = st[i] == 1 or (blen[i] >= 15 and upw[i] <= 8)
                    if (only12 and not is12) or (block_rebreak and (j - last_bk_stop) <= block_rebreak) or (min_base and not (blen[i] >= min_base)):
                        continue
                    if entry_rule == "rt":       # 되돌림 지정가: 돌파선 +3%, 3주 동안 · 손절은 돌파선×1.005×0.95
                        L, kf = r_ * 1.03, None
                        for k in range(j + 1, min(j + 4, len(f))):
                            if lowv[k] <= L:
                                kf = k
                                break
                        if kf is None:
                            continue
                        e = min(o[kf], L)
                        s0 = widen(trig * (1 - pct / 100), e, i)
                        if not (e > s0 > 0) or (e - s0) / e * 100 > BT["max_stop_pct"]:
                            continue
                        tr = _hold_from(f, kf, e, s0, o[kf] > L, vol_need, be, stop_mode, False, emerg, ma_exit, chand)
                        last_entry = kf
                        ent, ex, e, px, R, wk, why, s0 = tr
                        rows.append(dict(ticker=t, sig_date=f.index[j], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0,
                                         R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why,
                                         score=min(100.0, float(sc[i]) + (b12 if is12 else 0)),
                                         signal="돌파", stage_label=f["stage_label"].iloc[i], dup=False, kind="B12" if is12 else "B2",
                                         rebreak=False, gap_pct=(e / trig - 1) * 100))
                        if why == "손절" and ex is not None:
                            last_bk_stop = f.index.get_loc(ex)
                        continue
                    e = o[j + 1]
                    s0 = widen(e * (1 - pct / 100), e, i)
                    if not (e > s0 > 0) or (e - s0) / e * 100 > BT["max_stop_pct"]:
                        continue
                    tr = _hold_from(f, j + 1, e, s0, False, vol_need, be, stop_mode, False, emerg, ma_exit, chand)
                    last_entry = j + 1
                    ent, ex, e, px, R, wk, why, s0 = tr
                    rows.append(dict(ticker=t, sig_date=f.index[j], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0,
                                     R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why,
                                     score=min(100.0, float(sc[i]) + (b12 if is12 else 0)),
                                     signal="돌파", stage_label=f["stage_label"].iloc[i], dup=False, kind="B12" if is12 else "B2",
                                     rebreak=False, gap_pct=(o[j + 1] / trig - 1) * 100))
                    if why == "손절" and ex is not None:
                        last_bk_stop = f.index.get_loc(ex)
                    continue
                is12 = st[i] == 1 or (blen[i] >= 15 and upw[i] <= 8)
                if only12 and not is12:
                    continue
                rebreak = (j - last_bk_stop) <= 13
                if block_rebreak and (j - last_bk_stop) <= block_rebreak:
                    continue
                if min_base and not (blen[i] >= min_base):
                    continue
                if max_gap is not None and o[j] > trig * (1 + max_gap / 100):
                    continue
                e = max(o[j], trig)
                s0 = widen(e * (1 - pct / 100), e, i)
                if (e - s0) / e * 100 > BT["max_stop_pct"]:
                    continue
                tr = _hold_from(f, j, e, s0, True, 2.0 if (entry_rule == "stopvol" or sm.get("vol2")) else vol_need, be, stop_mode, False, emerg, ma_exit, chand)
                gapk = "up" if o[j] >= trig else ("down" if o[j] <= c[i] * 0.98 else "normal")
                last_entry = j
                ent, ex, e, px, R, wk, why, s0 = tr
                rows.append(dict(ticker=t, sig_date=f.index[i], entry_date=ent, exit_date=ex, entry=e, exit=px, stop0=s0,
                                 R=R, ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=wk, why=why,
                                 score=min(100.0, float(sc[i]) + (b12 if is12 else 0)),
                                 signal="돌파", stage_label=f["stage_label"].iloc[i], dup=False, kind="B12" if is12 else "B2", rebreak=rebreak,
                                 gap=gapk, gap_pct=(o[j] / trig - 1) * 100, conf=bool(c[j] >= trig),
                                 nxo=o[j + 1] if j + 1 < len(f) else np.nan, nxd=f.index[j + 1] if j + 1 < len(f) else pd.NaT))
                if why == "손절" and ex is not None:
                    last_bk_stop = f.index.get_loc(ex)
    return pd.DataFrame(rows)


# ---------------- 포트폴리오 ----------------
def _victim(pos, frames, d, mode, new_score):
    """갈아타기: 팔 보유 종목 고르기 (지난주 종가까지의 정보만 사용, 4주 이상 보유한 종목만)"""
    best, best_sc = None, None
    for t, p in pos.items():
        if p.get("add") or (d - p["r"]["entry_date"]).days < 28:
            continue
        f = frames[t]
        i = f.index.searchsorted(d) - 1
        if i < 0:
            continue
        sc = f["score2"].iloc[i]; st = f["stage"].iloc[i]; rs = f["rs"].iloc[i]; rs4 = f["rs4"].iloc[i]; ss = f["sec_stage"].iloc[i]
        sc = -1 if pd.isna(sc) else sc
        if mode == "weak":
            ok = sc < 50 or st == 3 or (pd.notna(rs) and pd.notna(rs4) and rs < 0 and rs < rs4) or ss in (3, 4)
        elif mode == "worst":   # 조건 없이 지금 점수가 가장 낮은 종목
            ok = True
        elif mode == "worst_r":  # 조건 없이 수익률이 가장 낮은 종목 (점수 대신 수익률로 비교)
            ok, sc = True, f["close"].iloc[i] / p["r"]["entry"] - 1
        else:   # "gap": 새 종목보다 25점 이상 낮은 종목
            ok = new_score - sc >= 25
        if ok and (best is None or sc < best_sc):
            best, best_sc = t, sc
    return best


def run_portfolio(sig, frames, cal, min_score, max_pos=None, rotate=None, rot_min=80, fill=None, max_small=None, caps=None, order=None, pause=None,
                  secmap=None, stk_cap=None, max_sector=None):
    """secmap: {종목: 업종} 주면 업종당 1종목만 (max_sector 주면 그 수까지) · stk_cap: 개별주 합계가 계좌의 이 %를 넘지 않게 매수 (넘쳐도 팔지는 않음)
       신호 행에 x1_date·x1(절반 매도 날짜·가격)이 있으면 그 주에 절반을 팔고 나머지는 exit_date·exit에 매도"""
    """pause: (n, k, mode) 손절(R<=0)이 n번 연속이면 mode='stop': k주 동안 신규 매수 쉼 / 'half': k주 동안 위험을 절반으로"""
    """order: 같은 주·같은 점수일 때 이 열이 작은 신호부터 (예: beta)
       추매 행(add=True): 같은 종목을 들고 있을 때만 사고, 종목 수에 세지 않음 · 수량은 위험 절반, 비중 상한 절반
    fill: 남는 돈을 ETF로 채우기. dict(o=시가, c=종가, mkt=시장 단계, frac=채울 비율, half3=3단계면 절반, filt=4단계면 매도, band=리밸런싱 폭%)"""
    mp = max_pos or BT["max_pos"]
    etf_sh, inv_sum = 0.0, 0.0
    etf_tx = 0                                       # ETF 사고판 횟수 (리밸런싱·매수 자금 마련 매도)
    streak, pause_until, n_pause = 0, None, 0        # 연속 손절 수, 쉬는 기간 끝, 쉰 횟수
    cands = sig[(sig["score"] >= min_score)]
    if order:
        cands = cands.sort_values(["entry_date", "score", order], ascending=[True, False, True])
    else:
        cands = cands.sort_values(["entry_date", "score"], ascending=[True, False])
    by_week = {d: g for d, g in cands.groupby("entry_date")}
    cash, equity = 100.0, 100.0
    pos = {}       # ticker -> dict(shares, exit_date, exit, frame)
    curve, trades = [], []
    cost = BT["cost_pct"] / 100
    wcap = min(BT["max_weight"], 100.0 / mp)        # 한 종목 비중 상한: 25%와 1/보유종목수 중 작은 값
    for d in cal:
        eo = None
        if fill is not None:
            eo = fill["o"].asof(d)
            if pd.isna(eo):
                eo = None
        # 0) ETF 맞추기: 지난주 시장 단계를 보고 이번 주 시가에 (차이가 band% 넘을 때만)
        if eo is not None:
            mprev = fill["mkt"][fill["mkt"].index < d]
            ms = mprev.iloc[-1] if len(mprev) else np.nan
            frac = fill["frac"]
            if fill.get("filt", True) and ms == 4:
                frac = 0.0
            elif fill.get("half3") and ms == 3:
                frac = frac / 2
            etf_v = etf_sh * eo
            target = frac * (cash + etf_v)
            if abs(target - etf_v) > equity * fill.get("band", 10) / 100 or (target == 0 and etf_v > 0):
                dv = target - etf_v
                cash -= dv + abs(dv) * cost
                etf_sh = target / eo
                etf_tx += 1
        # 1) 이번 주 시가 매수 (지난주까지의 자금으로), 자리가 꽉 찼으면 갈아타기 규칙 확인
        paused = pause is not None and pause_until is not None and d < pause_until
        if d in by_week and not (paused and pause[2] == "stop"):
            for _, r in by_week[d].iterrows():
                is_add = r.get("add") == True                # 추매가 아닌 행은 NaN일 수 있음 (bool(NaN)은 참)
                key = r["ticker"] + "+" if is_add else r["ticker"]
                if key in pos or (is_add and r["ticker"] not in pos):
                    continue
                nbase = sum(1 for p in pos.values() if not p.get("add"))
                if not is_add and max_small is not None and caps.get(r["ticker"]) == "소형" and sum(caps.get(x) == "소형" for x in pos) >= max_small:
                    continue
                if not is_add and secmap is not None and secmap.get(r["ticker"]) and \
                        sum(1 for x, p_ in pos.items() if not p_.get("add") and secmap.get(x) == secmap.get(r["ticker"])) >= (max_sector or 1):
                    continue
                if not is_add and nbase >= mp:
                    if not rotate or r["score"] < rot_min or not (r["rot_ok"] == True if "rot_ok" in r.index else True):
                        continue
                    v = _victim(pos, frames, d, rotate, r["score"])
                    if v is None:
                        continue
                    px = frames[v]["open"].reindex([d]).iloc[0]
                    if pd.isna(px):
                        continue
                    p = pos.pop(v)
                    cash += p["shares"] * px * (1 - cost)
                    pa = pos.pop(v + "+", None)          # 추매분도 같이 정리
                    if pa:
                        cash += pa["shares"] * px * (1 - cost)
                    rr = p["r"].copy()
                    risk0 = rr["entry"] - rr["stop0"]
                    rr["exit"], rr["exit_date"], rr["why"] = px, d, "갈아타기"
                    rr["R"] = (px - rr["entry"]) / risk0 if risk0 > 0 else 0
                    rr["ret"] = (px / rr["entry"] - 1) * 100 - 2 * BT["cost_pct"]
                    trades.append(rr)
                risk_ps = r["entry"] - r["stop0"]
                if risk_ps <= 0:
                    continue
                k_ = (0.5 if is_add else 1.0) * (0.5 if paused and pause[2] == "half" else 1.0)
                shares = equity * BT["risk_pct"] * k_ / 100 / risk_ps
                liquid = cash + (etf_sh * eo if eo is not None else 0)
                val = min(shares * r["entry"], equity * wcap * k_ / 100, liquid / (1 + 2 * cost))
                if stk_cap is not None:
                    held = 0.0
                    for p_ in pos.values():
                        px_ = frames[p_["r"]["ticker"]]["close"].asof(d - pd.Timedelta(days=1))
                        held += p_["shares"] * (px_ if pd.notna(px_) else p_["r"]["entry"])
                    val = min(val, equity * stk_cap / 100 - held)
                if val < equity * 0.01:
                    continue
                shares = val / r["entry"]
                cash -= val * (1 + cost)
                if cash < 0 and eo is not None:      # 모자라는 돈은 ETF를 팔아서
                    sell = min(-cash / (1 - cost), etf_sh * eo)
                    etf_sh -= sell / eo
                    cash += sell * (1 - cost)
                    etf_tx += 1
                pos[key] = dict(shares=shares, exit_date=r["exit_date"], exit=r["exit"], r=r, add=is_add)
        # 2) 이번 주 청산
        for t in list(pos):
            p = pos[t]
            x1d = p["r"].get("x1_date")
            if not p.get("halved") and isinstance(x1d, pd.Timestamp) and x1d <= d:      # 절반 매도
                half = p["shares"] / 2
                cash += half * p["r"]["x1"] * (1 - cost)
                p["shares"] -= half
                p["halved"] = True
            if p["exit_date"] is not None and p["exit_date"] <= d:
                cash += p["shares"] * p["exit"] * (1 - cost)
                trades.append(p["r"])
                del pos[t]
                if pause is not None and not p.get("add"):
                    streak = streak + 1 if p["r"]["R"] <= 0 else 0
                    if streak >= pause[0]:
                        pause_until, streak, n_pause = d + pd.Timedelta(weeks=pause[1]), 0, n_pause + 1
        # 3) 주말 평가
        mv = 0.0
        for t, p in pos.items():
            cl = frames[p["r"]["ticker"]]["close"]
            px = cl.asof(d)
            mv += p["shares"] * (px if pd.notna(px) else p["r"]["entry"])
        ev = 0.0
        if fill is not None and etf_sh:
            ec = fill["c"].asof(d)
            ev = etf_sh * (ec if pd.notna(ec) else (eo or 0))
        equity = cash + mv + ev
        curve.append((d, equity, len(pos), mv / equity * 100 if equity else 0, ev / equity * 100 if equity else 0))
    eq = pd.DataFrame(curve, columns=["date", "equity", "n", "stk", "etf"]).set_index("date")
    eq.attrs["etf_tx"] = etf_tx
    eq.attrs["n_pause"] = n_pause
    return eq, pd.DataFrame(trades)


def stats_curve(eq):
    e = eq.dropna()
    if len(e) < 10:
        return {}
    yrs = (e.index[-1] - e.index[0]).days / 365.25
    cagr = (e.iloc[-1] / e.iloc[0]) ** (1 / yrs) - 1
    dd = (e / e.cummax() - 1).min()
    wk = e.pct_change().dropna()
    vol = wk.std() * math.sqrt(52)
    return dict(total=(e.iloc[-1] / e.iloc[0] - 1) * 100, cagr=cagr * 100, mdd=dd * 100,
                vol=vol * 100, mar=(cagr / abs(dd)) if dd < 0 else np.nan)


def stats_trades(t):
    if t is None or len(t) == 0:
        return dict(n=0)
    w = t[t["R"] > 0]; l = t[t["R"] <= 0]
    pf = w["R"].sum() / abs(l["R"].sum()) if len(l) and l["R"].sum() != 0 else np.nan
    return dict(n=len(t), win=len(w) / len(t) * 100, avgR=t["R"].mean(), medR=t["R"].median(),
                avgW=w["R"].mean() if len(w) else np.nan, avgL=l["R"].mean() if len(l) else np.nan,
                pf=pf, weeks=t["weeks"].mean(), ret=t["ret"].mean(), big=(t["R"] >= 3).mean() * 100)


# ---------------- 리포트 ----------------
def f_(x, d=1, pct=False):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return "–"
    return f"{x:,.{d}f}{'%' if pct else ''}"


def line_svg(series, w=1000, h=320):
    cols = ["#1d7a4b", "#4f6d84", "#b0741a", "#8e5cc8", "#c0433f", "#2a9db0", "#8a8f8c"]
    df = pd.concat(series.values(), axis=1, keys=series.keys()).dropna()
    if df.empty:
        return ""
    lg = np.log(df)
    lo, hi = lg.min().min(), lg.max().max()
    pad = 44
    xs = np.linspace(pad, w - 10, len(df))
    def y(v): return h - 24 - (v - lo) / (hi - lo) * (h - 40)
    parts = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="자산 곡선 (로그 축)">']
    for k in [1, 2, 5, 10, 20, 50, 100]:
        v = math.log(100 * k)
        if lo <= v <= hi:
            parts.append(f'<line x1="{pad}" x2="{w-10}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="currentColor" opacity=".12"/>'
                         f'<text x="{pad-6}" y="{y(v)+4:.1f}" text-anchor="end" font-size="11" fill="currentColor" opacity=".6">{k}배</text>')
    years = sorted({d.year for d in df.index})
    for yr in years[::max(1, len(years) // 10)]:
        i = np.searchsorted(df.index, pd.Timestamp(f"{yr}-01-01"))
        if i < len(xs):
            parts.append(f'<text x="{xs[i]:.1f}" y="{h-6}" font-size="11" text-anchor="middle" fill="currentColor" opacity=".6">{yr}</text>')
    for n, (k, col) in enumerate(zip(df.columns, cols)):
        pts = " ".join(f"{x:.1f},{y(v):.1f}" for x, v in zip(xs, lg[k]))
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="{2.2 if n==0 else 1.4}"/>')
    parts.append("</svg>")
    leg = " ".join(f'<span style="color:{c}">━ {html.escape(k)}</span>' for k, c in zip(df.columns, cols))
    return "".join(parts) + f'<div class="leg">{leg}</div>'


def write_report(path, args, curves, cstats, tstats, variants, buckets, sigtab, yearly, sig, survivors_note, comp=None, best=None, exit_curves=None, seg=None,
                 improve=None, imp_curves=None, imp_base=None, qqq_entry=None, lev=None):
    e = html.escape
    css = """
    :root{--bg:#f4f6f5;--card:#fff;--fg:#17201c;--mut:#5b6862;--line:#d8dfdb;--g:#1d7a4b;--r:#b13a3a}
    @media(prefers-color-scheme:dark){:root{--bg:#111614;--card:#19211d;--fg:#e4ebe7;--mut:#93a19a;--line:#2a3530;--g:#5fcf93;--r:#ef7f7f}}
    body{background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;margin:0}
    .w{max-width:1050px;margin:0 auto;padding:20px 16px 60px}h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:30px 0 8px}
    .mut{color:var(--mut)}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
    .tw{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px}
    table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
    th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
    th{font-size:12px;color:var(--mut);font-weight:600}td.l,th.l{text-align:left}tr:last-child td{border-bottom:0}
    .pos{color:var(--g)}.neg{color:var(--r)}.leg{font-size:12px;display:flex;gap:16px;flex-wrap:wrap;margin-top:4px}
    .warn{border-left:4px solid var(--r)}b.big{font-size:20px}
    .kp{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}.kp div{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}
    .kp>div>span{display:block;font-size:12px;color:var(--mut)}
    """
    def sgn(x, d=1, pct=True):
        if x is None or (isinstance(x, float) and math.isnan(x)):
            return "–"
        return f'<span class="{"pos" if x > 0 else "neg" if x < 0 else ""}">{f_(x, d, pct)}</span>'
    P = [f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>와인스테인 백테스트</title><style>{css}</style><div class=w>",
         ("<a href='../' style='display:inline-block;margin-bottom:10px;font-weight:700;color:var(--g)'>← 스테이지 앱</a>" if getattr(args, "web", False) else "") +
         f"<h1>와인스테인 백테스트</h1><div class=mut>{e(args.start)} ~ {dt.date.today()} · 점수 {args.min_score}점 이상 · "
         f"신호 {', '.join(BT['signals'])} · 1회 손절 시 계좌 {BT['risk_pct']}% · 최대 {BT['max_pos']}종목 · 비용 편도 {BT['cost_pct']}%</div>"]
    if comp:
        P.append("<h2>장중 자동 매도 vs 금요일 종가 + 비상 손절 (+ 아래 신호 표에 실적 발표·갭 결과)</h2><div class=mut style='margin-bottom:6px'>모두 6종목 · 소형주 제외 · 남는 돈은 QQQ(시장 4단계면 매도) · 돌파 매수 스톱 -5% · 풀백은 30주선 근처 · 4단계까지 보유. 점수만 바꿨어요. "
                 f"아래 나머지 표는 연평균÷최대낙폭이 가장 좋았던 <b>{e(best)}</b> 기준입니다. '75점+ R'이 '65점 미만 R'보다 커야 점수표가 의미 있어요.</div>"
                 "<div class=tw><table><tr><th class=l>조합</th><th>연평균</th><th>최대 낙폭</th><th>거래</th><th>승률</th><th>평균 R</th><th>3R 이상</th><th>평균 보유(주)</th><th>75점+ R</th><th>65점 미만 R</th></tr>")
        for r in comp:
            c_, t_ = r["c"], r["t"]
            P.append(f"<tr><td class=l><b>{e(r['name'])}</b>{' ★' if r['name'] == best else ''}<div class=mut style='font-size:12px;white-space:normal;min-width:220px'>{e(r['desc'])}</div></td>"
                     f"<td>{sgn(c_.get('cagr'))}</td><td>{sgn(c_.get('mdd'))}</td><td>{t_.get('n', 0)}</td><td>{f_(t_.get('win'), 0, True)}</td>"
                     f"<td>{f_(t_.get('avgR'), 2)}</td><td>{f_(t_.get('big'), 0, True)}</td><td>{f_(t_.get('weeks'), 0)}</td>"
                     f"<td>{f_(r.get('hiR'), 2)}</td><td>{f_(r.get('loR'), 2)}</td></tr>")
        P.append("</table></div>")
        if exit_curves:
            P.append("<div class=card style='margin-top:8px'>" + line_svg(exit_curves) + "</div>")
    if qqq_entry:
        P.append("<h2>QQQ 진입 시점 (장기 보유용)</h2><div class=mut style='margin-bottom:6px'>2006년 이후 매주를 '살 돈이 생긴 주'로 보고, 방식별로 3년·5년 뒤 평가액을 "
                 "'바로 한 번에'와 비교했어요. 평균 = 바로 산 경우보다 몇 % 많거나 적었나, 이긴 비율 = 바로 산 경우보다 나았던 시작 주의 비율. "
                 "기다리는 동안 현금 이자는 0으로 계산했어요(기다리는 쪽에 조금 불리). 30주선 매수는 지난주 30주선 가격에 지정가로 산다고 봤어요.</div>"
                 "<div class=tw><table><tr><th class=l>방식</th><th>3년 뒤 평균</th><th>3년 뒤 이긴 비율</th><th>5년 뒤 평균</th><th>5년 뒤 이긴 비율</th>"
                 "<th>5년 뒤 최악</th><th>첫 매수까지 (중앙값, 주)</th><th>5년 안에 다 못 산 비율</th></tr>")
        for r in qqq_entry:
            P.append(f"<tr><td class=l><b>{e(r['name'])}</b></td><td>{sgn(r['rel156'])}</td><td>{f_(r['win156'], 0, True)}</td>"
                     f"<td>{sgn(r['rel260'])}</td><td>{f_(r['win260'], 0, True)}</td><td>{sgn(r['worst260'])}</td>"
                     f"<td>{f_(r['wait'], 0)}</td><td>{f_(r['miss5'], 0, True)}</td></tr>")
        P.append("</table></div>")
    if lev and lev[0]:
        P.append("<h2>레버리지 ETF · 섞기 · 코어-위성</h2><div class=mut style='margin-bottom:6px'>QLD·TQQQ는 2008년을 포함하려고 QQQ 일봉으로 재현했어요"
                 "(하루 수익률 ×2·×3 - 보수 0.95% - 차입 비용, 매일 리밸런싱). 아래 작은 표에서 실제 상품과 재현값을 비교할 수 있어요. 섞기·코어-위성은 4주마다 비중을 다시 맞추고 그 비용은 뺐어요. "
                 "'헬스케어'는 종목 목록에 세부 업종이 없어 GICS 헬스케어 전체(바이오·제약·의료기기·서비스)로 근사했어요.</div>"
                 f"<div class=tw><table><tr><th class=l>방식</th><th>연평균</th><th>최대 낙폭</th><th>연평균/최대낙폭</th><th>2008년</th><th>2022년</th><th>최악의 해</th>"
                 f"<th>~{IMPROVE_SPLIT.year - 1} 연평균</th><th>{IMPROVE_SPLIT.year}~ 연평균</th></tr>")
        for r in lev[0]:
            c_ = r["c"]
            dsc = f"<div class=mut style='font-size:12px;white-space:normal;min-width:200px'>{e(r['desc'])}</div>" if r["desc"] else ""
            P.append(f"<tr><td class=l><b>{e(r['name'])}</b>{dsc}</td>"
                     f"<td>{sgn(c_.get('cagr'))}</td><td>{sgn(c_.get('mdd'))}</td><td>{f_(c_.get('mar'), 2)}</td><td>{sgn(r['y08'])}</td><td>{sgn(r['y22'])}</td><td>{sgn(r['worst'])}</td>"
                     f"<td>{sgn(r['a'].get('cagr'))}</td><td>{sgn(r['b'].get('cagr'))}</td></tr>")
        P.append("</table></div>")
        if lev[1]:
            P.append(f"<div class=tw style='margin-top:8px'><table><tr><th class=l>실제 vs 재현 ({e(lev[1][0]['since'])}~)</th><th>실제 연평균</th><th>재현 연평균</th><th>실제 최대 낙폭</th><th>재현 최대 낙폭</th></tr>")
            for r in lev[1]:
                P.append(f"<tr><td class=l>{e(r['name'])}</td><td>{sgn(r['act'].get('cagr'))}</td><td>{sgn(r['sim'].get('cagr'))}</td><td>{sgn(r['act'].get('mdd'))}</td><td>{sgn(r['sim'].get('mdd'))}</td></tr>")
            P.append("</table></div>")
    if improve:
        P.append(f"<h2>수익률 개선 후보</h2><div class=mut style='margin-bottom:6px'><b>{e(imp_base or best or '')}</b> 규칙(앱 주문 요령 · 6종목 · QQQ 채우기)에 하나씩 바꿔 본 결과. "
                 f"필터는 이 20년 데이터의 신호 표를 보고 고른 것이라, 앞 기간(~{IMPROVE_SPLIT.year - 1})과 뒤 기간({IMPROVE_SPLIT.year}~) 모두에서 '지금'보다 나아야 믿을 만해요. "
                 "반반 조합은 매주 50:50으로 맞춘다고 가정했고 그 리밸런싱 비용은 빠져 있어요.</div>"
                 "<div class=tw><table><tr><th class=l>변형</th><th>연평균</th><th>최대 낙폭</th><th>연평균/최대낙폭</th><th>거래</th><th>승률</th><th>평균 R</th>"
                 f"<th>~{IMPROVE_SPLIT.year - 1} 연평균</th><th>~{IMPROVE_SPLIT.year - 1} 낙폭</th><th>{IMPROVE_SPLIT.year}~ 연평균</th><th>{IMPROVE_SPLIT.year}~ 낙폭</th></tr>")
        for r in improve:
            c_, t_, a_, b_ = r["c"], r["t"], r["a"], r["b"]
            P.append(f"<tr><td class=l><b>{e(r['name'])}</b><div class=mut style='font-size:12px;white-space:normal;min-width:220px'>{e(r['desc'])}</div></td>"
                     f"<td>{sgn(c_.get('cagr'))}</td><td>{sgn(c_.get('mdd'))}</td><td>{f_(c_.get('mar'), 2)}</td>"
                     f"<td>{t_.get('n', '–')}</td><td>{f_(t_.get('win'), 0, True)}</td><td>{f_(t_.get('avgR'), 2)}</td>"
                     f"<td>{sgn(a_.get('cagr'))}</td><td>{sgn(a_.get('mdd'))}</td><td>{sgn(b_.get('cagr'))}</td><td>{sgn(b_.get('mdd'))}</td></tr>")
        P.append("</table></div>")
        if imp_curves:
            P.append("<div class=card style='margin-top:8px'>" + line_svg(imp_curves) + "</div>")
    if seg:
        P.append(f"<h2>대형 · 중형 · 소형 비교</h2><div class=mut style='margin-bottom:6px'>{e(best or '')} 규칙으로 크기별 종목만 따로 돌린 결과. "
                 "대형=S&P500·나스닥100·지수 밖 시총 100억 달러+·해외 대형 ADR, 중형=S&P400·지수 밖 시총 15억~100억 달러·해외 중형 ADR, 소형=러셀2000 (모두 지금 기준). 소형주일수록 생존 편향이 커서 실제보다 좋게 나오는 점을 감안하세요.</div>"
                 "<div class=tw><table><tr><th class=l>구분</th><th>종목 수</th><th>연평균</th><th>최대 낙폭</th><th>거래</th><th>승률</th><th>평균 R</th><th>신호당 평균 R</th><th>신호 3R 이상</th></tr>")
        for r in seg:
            P.append(f"<tr><td class=l><b>{e(r['name'])}</b></td><td>{r['n_t']}</td><td>{sgn(r['c'].get('cagr'))}</td><td>{sgn(r['c'].get('mdd'))}</td>"
                     f"<td>{r['t'].get('n', 0)}</td><td>{f_(r['t'].get('win'), 0, True)}</td><td>{f_(r['t'].get('avgR'), 2)}</td>"
                     f"<td>{f_(r['s'].get('avgR'), 2)}</td><td>{f_(r['s'].get('big'), 0, True)}</td></tr>")
        P.append("</table></div>")
    st = cstats["전략"]; tt = tstats
    P.append("<h2>한눈에</h2><div class=kp>"
             f"<div><span>연평균 수익률</span><b class=big>{sgn(st.get('cagr'))}</b></div>"
             f"<div><span>SPY 연평균</span><b class=big>{sgn(cstats.get('SPY',{}).get('cagr'))}</b></div>"
             f"<div><span>QQQ 연평균</span><b class=big>{sgn(cstats.get('QQQ',{}).get('cagr'))}</b></div>"
             f"<div><span>최대 낙폭</span><b class=big>{sgn(st.get('mdd'))}</b></div>"
             f"<div><span>거래 수 · 승률</span><b class=big>{tt.get('n',0)} · {f_(tt.get('win'),0,True)}</b></div>"
             f"<div><span>평균 손익 (R)</span><b class=big>{f_(tt.get('avgR'),2)}R</b></div></div>")
    P.append(f"<div class='card warn' style='margin-top:10px'>{survivors_note}</div>")
    P.append("<h2>자산 곡선 (시작 100, 로그 축)</h2><div class=card>" + line_svg(curves) + "</div>")
    # 비교표
    P.append("<h2>전략 vs 지수</h2><div class=tw><table><tr><th class=l></th><th>총수익</th><th>연평균</th><th>최대 낙폭</th><th>변동성</th><th>연평균/최대낙폭</th></tr>")
    for k, v in cstats.items():
        P.append(f"<tr><td class=l><b>{e(k)}</b></td><td>{sgn(v.get('total'),0)}</td><td>{sgn(v.get('cagr'))}</td><td>{sgn(v.get('mdd'))}</td>"
                 f"<td>{f_(v.get('vol'),1,True)}</td><td>{f_(v.get('mar'),2)}</td></tr>")
    P.append("</table></div>")
    # 점수 기준별
    P.append("<h2>점수 기준을 바꾸면</h2><div class=mut style='margin-bottom:6px'>같은 규칙에서 매수 점수 기준만 바꿔 다시 돌린 결과</div>"
             "<div class=tw><table><tr><th class=l>매수 기준</th><th>연평균</th><th>최대 낙폭</th><th>거래 수</th><th>승률</th><th>평균 R</th><th>수익 팩터</th></tr>")
    for k, (c_, t_) in variants.items():
        P.append(f"<tr><td class=l>{e(k)}</td><td>{sgn(c_.get('cagr'))}</td><td>{sgn(c_.get('mdd'))}</td><td>{t_.get('n',0)}</td>"
                 f"<td>{f_(t_.get('win'),0,True)}</td><td>{f_(t_.get('avgR'),2)}</td><td>{f_(t_.get('pf'),2)}</td></tr>")
    P.append("</table></div>")
    # 점수 구간별 신호 성과 (자금 제약 없이 모든 신호)
    P.append("<h2>점수가 높을수록 결과가 좋았나</h2><div class=mut style='margin-bottom:6px'>자금·종목 수 제한 없이 모든 신호를 같은 손절 규칙으로 따라갔을 때. "
             "R = 초기 손절폭 대비 손익 (1R = 손절폭만큼 벌었음). 점수가 의미 있다면 아래로 갈수록 평균 R이 커져야 합니다.</div>")
    def ttab(rows, head):
        out = [f"<div class=tw><table><tr><th class=l>{head}</th><th>신호 수</th><th>승률</th><th>평균 R</th><th>중앙값 R</th><th>평균 수익 R</th><th>평균 손실 R</th><th>3R 이상</th><th>평균 보유(주)</th><th>평균 수익률</th></tr>"]
        for k, s in rows:
            out.append(f"<tr><td class=l>{e(k)}</td><td>{s.get('n',0)}</td><td>{f_(s.get('win'),0,True)}</td><td>{sgn(s.get('avgR'),2,False)}</td>"
                       f"<td>{f_(s.get('medR'),2)}</td><td>{f_(s.get('avgW'),2)}</td><td>{f_(s.get('avgL'),2)}</td><td>{f_(s.get('big'),0,True)}</td>"
                       f"<td>{f_(s.get('weeks'),0)}</td><td>{sgn(s.get('ret'),1)}</td></tr>")
        out.append("</table></div>")
        return "".join(out)
    P.append(ttab(buckets, "점수 구간"))
    P.append("<h2>신호 종류별</h2>" + ttab(sigtab, "신호"))
    # 연도별
    P.append("<h2>연도별 수익률</h2><div class=tw><table><tr><th class=l>연도</th>" +
             "".join(f"<th>{e(k)}</th>" for k in yearly.columns) + "</tr>")
    for yr, r in yearly.iterrows():
        P.append(f"<tr><td class=l>{yr}</td>" + "".join(f"<td>{sgn(v)}</td>" for v in r.values) + "</tr>")
    P.append("</table></div>")
    # 최근 거래
    P.append("<h2>최근 신호 30개</h2><div class=tw><table><tr><th class=l>티커</th><th class=l>신호일</th><th class=l>신호</th><th>점수</th><th>진입</th><th>청산</th><th>R</th><th>수익률</th><th class=l>청산 사유</th></tr>")
    for _, r in sig.sort_values("sig_date").tail(30).iloc[::-1].iterrows():
        P.append(f"<tr><td class=l><b>{e(r['ticker'])}</b></td><td class=l>{r['sig_date'].date()}</td><td class=l>{e(r['signal'])}</td><td>{r['score']:.0f}</td>"
                 f"<td>{f_(r['entry'],2)}</td><td>{f_(r['exit'],2)}</td><td>{sgn(r['R'],2,False)}</td><td>{sgn(r['ret'])}</td><td class=l>{e(r['why'])}</td></tr>")
    P.append("</table></div>")
    P.append("<h2>읽는 법과 한계</h2><div class=card><ul>"
             "<li>각 주의 판단은 그 주 금요일까지의 데이터만 쓰고, 매수는 다음 주 시가로 했습니다(미래 정보 미사용).</li>"
             "<li>손절은 주중 저가가 손절가에 닿으면 손절가(갭 하락이면 시가)에 판 것으로 계산했습니다.</li>"
             "<li>차트를 눈으로 보는 판단(패턴 모양, 매물대 두께)은 규칙으로 근사했을 뿐이라 실제 판단과 다를 수 있습니다.</li>"
             "<li>배당은 지수 비교(SPY·QQQ)에만 반영되고 전략 쪽 개별 종목은 수정주가 기준입니다.</li>"
             "<li>과거 결과는 미래 수익을 보장하지 않습니다.</li></ul></div></div>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(P))


# ---------------- 수익률 개선 후보 ----------------
IMPROVE_SPLIT = pd.Timestamp("2016-01-01")   # 앞·뒤 기간을 나눠 필터가 두 기간 모두에서 통하는지 확인
IMPROVE_BASE = "금요일 종가 + 비상 손절 -3%"   # 앱 주문 요령과 같은 규칙. ★는 실행마다 데이터 차이로 바뀔 수 있어 기준은 고정


TECH_COLS = ("minervini", "rs_rank", "mom_rank", "rsi14", "macd_up", "adx14", "golden", "squeeze")


def tech_indicators(frames, cal):
    """유명한 기술적 지표를 주봉으로 (각 주 금요일까지의 값만)"""
    print("기술적 지표 계산 중 (미너비니·RS 순위·RSI·MACD·ADX·볼린저)...")
    for f in frames.values():
        if "rsi14" in f:
            continue
        c, h, l = f["close"], f["high"], f["low"]
        pc = c.shift(1)
        tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
        ma40, ma10 = c.rolling(40).mean(), c.rolling(10).mean()      # 미너비니·볼린저·ATR은 screener.indicators에서 계산
        d = c.diff()
        g, ls = d.clip(lower=0).ewm(alpha=1 / 14).mean(), (-d.clip(upper=0)).ewm(alpha=1 / 14).mean()
        f["rsi14"] = 100 - 100 / (1 + g / ls)
        macd = c.ewm(span=12).mean() - c.ewm(span=26).mean()
        f["macd_up"] = (macd > macd.ewm(span=9).mean()).astype(float)
        up, dn = h.diff(), -l.diff()
        pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=f.index)
        mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=f.index)
        atr14 = tr.ewm(alpha=1 / 14).mean()
        pdi, mdi = 100 * pdm.ewm(alpha=1 / 14).mean() / atr14, 100 * mdm.ewm(alpha=1 / 14).mean() / atr14
        f["adx14"] = (100 * (pdi - mdi).abs() / (pdi + mdi)).ewm(alpha=1 / 14).mean()
        f["golden"] = (ma10 > ma40).astype(float)
    # 전체 종목 대비 순위 (그 주에 데이터가 있는 종목끼리)
    cl = pd.concat({t: f["close"] for t, f in frames.items()}, axis=1)
    r12 = (cl / cl.shift(52) - 1).rank(axis=1, pct=True) * 100
    m121 = (cl.shift(4) / cl.shift(52) - 1).rank(axis=1, pct=True) * 100
    for t, f in frames.items():
        f["rs_rank"], f["mom_rank"] = r12[t].reindex(f.index), m121[t].reindex(f.index)


def tech_masks(tk):
    """(이름, 설명, 통과 여부 배열)"""
    return [
        ("미너비니 트렌드 템플릿", "30·40주선 위 · 30주선>40주선 · 40주선 상승 · 52주 저점 +30% 이상 · 52주 고점 -25% 이내", tk["minervini"] == 1),
        ("오닐 RS 순위 상위 20%", "12개월 수익률이 전체 종목 중 상위 20% (IBD RS 80+와 비슷)", tk["rs_rank"] >= 80),
        ("12-1 모멘텀 상위 30%", "최근 4주를 뺀 12개월 수익률이 상위 30%", tk["mom_rank"] >= 70),
        ("RSI(14주) 50~80", "주봉 RSI가 50 이상 80 이하일 때만 (약세·과열 제외)", (tk["rsi14"] >= 50) & (tk["rsi14"] <= 80)),
        ("MACD 시그널 위", "주봉 MACD(12·26)가 시그널(9) 위일 때만", tk["macd_up"] == 1),
        ("ADX(14주) 25 이상", "추세 강도 ADX가 25 이상일 때만", tk["adx14"] >= 25),
        ("골든크로스", "10주선이 40주선 위 (일봉 50·200일선과 비슷)", tk["golden"] == 1),
        ("볼린저 수축 뒤", "최근 8주 안에 볼린저 밴드 폭이 52주 하위 25%까지 좁아졌던 종목 (VCP와 비슷)", tk["squeeze"] == 1),
        ("미너비니 + RS 상위 20%", "트렌드 템플릿과 RS 순위 상위 20%를 모두 충족", (tk["minervini"] == 1) & (tk["rs_rank"] >= 80)),
    ]


def improve_study(frames, cal, dfs, args, best_run, CV, kw, mp, fill, msmall, capmap, near_earn, secmap=None):
    """지금 최적 규칙(best_run)에서 하나씩 바꿔 본 포트폴리오 결과. 반환: (표 행 목록, 곡선 dict)"""
    sig0, eq0, tr0 = best_run
    ms0 = args.min_score

    def weak_out(df):
        """신호 주(풀백은 매수 주)까지 알 수 있는 정보로 약한 셋업 빼기:
           풀백인데 최근 13주 안 30주선 -3% 이탈 · 30주선이 52주 최저보다 +60% 이상(후반) · 헤드앤숄더 천장 뒤 · 2주 안 실적 발표를 앞둔 풀백"""
        if df.empty:
            return df
        g = lambda col: np.array([frames[t].at[d, col] for t, d in zip(df["ticker"], df["sig_date"])], float)
        mr, rise, hst = g("min_rel13"), g("ma_rise52"), g("hs_top")
        ea = np.array([near_earn(t, d) for t, d in zip(df["ticker"], df["entry_date"])], float)
        pb = (df["signal"] == "풀백").values
        bad = (pb & (mr < 0.97)) | (rise >= S.CFG["late_rise"]) | (hst > 0) | (pb & (ea == 1))
        return df[~bad]

    def run(sg, ms=None, risk=None, mp_=None, order=None):
        old = BT["risk_pct"]
        if risk:
            BT["risk_pct"] = risk
        try:
            return run_portfolio(sg, frames, cal, ms or ms0, max_pos=mp_ or mp, fill=fill, max_small=msmall, caps=capmap, order=order)
        finally:
            BT["risk_pct"] = old

    # 베타: 신호 주까지 52주 주간 수익률로 S&P500 대비
    bench_r = dfs["^GSPC"]["Close"].pct_change()
    for f in frames.values():
        if "beta" not in f:
            r_ = f["close"].pct_change()
            b_ = bench_r.reindex(f.index)
            f["beta"] = r_.rolling(52, min_periods=40).cov(b_) / b_.rolling(52, min_periods=40).var()

    def tag(df, col, date_col="sig_date"):
        return np.array([frames[t].at[d, col] for t, d in zip(df["ticker"], df[date_col])], float) if len(df) else np.array([])

    def add_ons(df):
        """수익 +5% 중인 보유 종목이 10주선에 닿으면 추매 (RS>0·10주선 상승 중). 손절은 10주선 -5%, 원래 포지션이 먼저 끝나면 같이 정리"""
        out = []
        for _, r in df.iterrows():
            f = frames[r["ticker"]]
            j0 = f.index.get_loc(r["entry_date"])
            ex = f.index.get_loc(r["exit_date"]) if pd.notna(r["exit_date"]) else len(f) - 1
            o, lo, c = f["open"].values, f["low"].values, f["close"].values
            ma10 = f["close"].rolling(10).mean().values
            rs = f["rs"].values
            for k in range(j0 + 2, ex):
                ln = ma10[k - 1]
                if math.isnan(ln) or c[k - 1] <= r["entry"] * 1.05 or c[k - 1] <= ln * 1.01:
                    continue
                if not (rs[k - 1] > 0 and ma10[k - 1] > ma10[k - 2]):
                    continue
                if lo[k] <= ln * 1.01:
                    px = min(o[k], ln * 1.01)
                    st = ln * 0.95
                    tr = _hold_from(f, k, px, st, True, None, None, kw.get("stop_mode", "intra"), False, kw.get("emerg"))
                    xd, xp, why = tr[1], tr[3], tr[6]
                    if pd.notna(r["exit_date"]) and (xd is None or xd > r["exit_date"]):
                        xd, xp, why = r["exit_date"], r["exit"], r["why"]
                    out.append(dict(r, sig_date=f.index[k - 1], entry_date=f.index[k], exit_date=xd, entry=px, exit=xp, stop0=st,
                                    R=(xp - px) / (px - st), ret=(xp / px - 1) * 100 - 2 * BT["cost_pct"], why=why, add=True))
                    break
        return pd.concat([df, pd.DataFrame(out)], ignore_index=True) if out else df

    tech_indicators(frames, cal)
    print("수익률 개선 후보 돌리는 중...")
    sig0 = sig0.copy()
    sig0["beta"] = tag(sig0, "beta")
    sig0["mkt_s"] = tag(sig0, "mkt")
    v2 = CV(vol_need=2.0, **kw)
    v15 = CV(vol_need=1.5, **kw)
    b26 = CV(min_base=26, **kw)
    g2 = CV(max_gap=2, **kw)
    allf = weak_out(CV(vol_need=1.5, min_base=26, max_gap=2, **kw))
    q_eq = etf_timing(dfs, ["QQQ"], cal, 1, (1, 2, 3), (4,), bench=dfs["^GSPC"]["Close"])[0] if "QQQ" in dfs else None

    rows, eqs = [], {}
    def add(name, desc, res):
        e_, t_ = res
        s = e_["equity"] if isinstance(e_, pd.DataFrame) else e_
        rows.append(dict(name=name, desc=desc, c=stats_curve(s), t=stats_trades(t_) if t_ is not None else {},
                         a=stats_curve(s[s.index < IMPROVE_SPLIT]), b=stats_curve(s[s.index >= IMPROVE_SPLIT])))
        eqs[name] = s
        print(f"  {name}: 연평균 {f_(rows[-1]['c'].get('cagr'))}% · 최대낙폭 {f_(rows[-1]['c'].get('mdd'))}% · "
              f"앞 {f_(rows[-1]['a'].get('cagr'))}% · 뒤 {f_(rows[-1]['b'].get('cagr'))}%")

    def blend(s1, s2, w=0.5):          # 매주 w : 1-w로 맞춘 조합
        r = w * s1.pct_change() + (1 - w) * s2.reindex(s1.index, method="ffill").pct_change()
        return (1 + r.fillna(0)).cumprod() * 100

    add("지금", f"{ms0}점 이상 · 이 규칙 그대로 (볼린저 수축 가점 +{S.CFG['squeeze_pts']} 포함)", (eq0, tr0))
    for ms in (70, 75, 80, 85):
        if ms != ms0:
            add(f"점수 {ms}점 이상", f"매수 점수 기준만 {ms}점으로", run(sig0, ms=ms))
    add("돌파 거래량 2배 확인", "돌파로 산 주의 거래량이 평소 2배 미만이면 다음 주 시가에 매도", run(v2))
    add("돌파 거래량 1.5배 확인", "같은 규칙, 기준 1.5배", run(v15))
    add("기저 26주 미만 돌파 제외", "6개월 이상 다진 기저를 돌파할 때만 매수", run(b26))
    add("갭 2%+ 돌파 건너뜀", "앱 요령대로 스톱 지정가를 매수가 +2%로: 시가가 그보다 위에서 시작하면 사지 않음", run(g2))
    add("약한 셋업 제외", "30주선 이탈했던 풀백 · 52주 +60% 후반 · 헤드앤숄더 천장 뒤 · 실적 2주 앞 풀백 제외", run(weak_out(sig0)))
    add("필터 모두", "거래량 1.5배 확인 + 기저 26주 + 갭 2% + 약한 셋업 제외", run(allf))
    add("필터 모두 + 위험 1.5%", "위 + 1회 손절 시 계좌 1.5%", run(allf, risk=1.5))
    add("필터 모두 + 8종목", "위 + 동시 최대 8종목 (한 종목 최대 12.5%)", run(allf, mp_=8))
    # 베타
    bt = sig0["beta"]
    add("베타 1.6 이상 제외", "신호 주 52주 베타(S&P500 대비)가 1.6 이상인 종목은 안 삼", run(sig0[~(bt >= 1.6)]))
    add("베타 0.8 미만 제외", "베타가 0.8 미만인 종목은 안 삼", run(sig0[~(bt < 0.8)]))
    add("같은 점수면 저베타 먼저", "같은 주·같은 점수 신호가 겹치면 베타가 낮은 종목부터", run(sig0.assign(beta=bt.fillna(9)), order="beta"))
    # 갈아타기 · 추매 · 매도 · 시장
    def run_rot(mode):
        return run_portfolio(sig0, frames, cal, ms0, max_pos=mp, rotate=mode, rot_min=ms0 + 5, fill=fill, max_small=msmall, caps=capmap)
    add("약한 종목 갈아타기", f"자리가 꽉 찼을 때 {ms0 + 5}점+ 새 신호가 오면, 4주 넘게 든 종목 중 약해진 것(점수 50 미만·3단계·RS 하락·업종 3·4단계)을 팔고 교체", run_rot("weak"))
    add("점수 차 갈아타기", f"{ms0 + 5}점+ 새 신호보다 25점 이상 낮은 보유 종목과 교체", run_rot("gap"))
    add("10주선 추매", "+5% 수익 중 10주선에 닿으면 위험 절반만큼 추매 (손절 10주선 -5%)", run(add_ons(sig0)))
    add("8주 뒤 본전 손절", "매수 8주 뒤 종가가 수익이면 손절가를 매수가로", run(CV(be=8, **kw)))
    add("30주선 종가 -3% 이탈 매도", "4단계를 기다리지 않고, 금요일 종가가 30주선 -3% 아래면 그 종가에 매도", run(CV(ma_exit=3, **kw)))
    # 유명한 기술적 기법 결합 (신호 주 금요일까지의 값으로 거르기)
    tk = {c: tag(sig0, c) for c in TECH_COLS}
    for lab, desc, m in tech_masks(tk):
        add("[결합] " + lab, desc, run(sig0[m]))
    add("[결합] 샹들리에 청산", "4단계를 기다리지 않고, 매수 후 최고 종가 - ATR(10주)×3 아래로 금요일 마감하면 매도", run(CV(chand=3, **kw)))
    # 볼린저 수축 가점 크기 (지금 = screener CFG 값)
    sq = tag(sig0, "sqz_on")
    for alt in (0, 3, 5, 8):
        if alt != S.CFG["squeeze_pts"]:
            add("볼린저 가점 없음" if alt == 0 else f"볼린저 가점 +{alt}", f"볼린저 수축 뒤 신호 가점을 {S.CFG['squeeze_pts']}점 대신 {alt}점으로 (점수만 다시 매긴 근사치)",
                run(sig0.assign(score=np.clip(sig0["score"] + (sq == 1) * (alt - S.CFG["squeeze_pts"]), 0, 100))))
    add("시장 3단계면 신규 매수 보류", "나스닥·S&P 중 나쁜 쪽이 3단계인 주의 신호는 안 삼 (지금은 4단계만 보류)", run(sig0[sig0["mkt_s"] != 3]))
    if q_eq is not None:
        add("QQQ · 4단계 때만 현금", "비교용: QQQ를 들고 시장 4단계 때만 현금", (q_eq, None))
        add("반반: 지금 + QQQ", "자금 50%는 지금 전략, 50%는 QQQ(4단계면 현금)", (blend(eqs["지금"], q_eq), None))
        add("반반: 필터 모두 + QQQ", "자금 50%는 필터 모두, 50%는 QQQ(4단계면 현금)", (blend(eqs["필터 모두"], q_eq), None))
    keep = ["지금", "필터 모두", "반반: 필터 모두 + QQQ", "QQQ · 4단계 때만 현금"]
    curves = {k: eqs[k] / eqs[k].iloc[0] * 100 for k in keep if k in eqs}
    if "QQQ" in dfs:
        c = dfs["QQQ"]["Close"].reindex(cal, method="ffill")
        curves["QQQ"] = c / c.iloc[0] * 100
    # 코어-위성: 위성 후보 (지금 규칙 전체 / 헬스케어만 / 헬스케어 소형 포함 / 바이오 ETF 2단계만)
    secmap = secmap or {}
    sats = {"지금 전략": eq0["equity"]}
    hc = sig0[sig0["ticker"].map(secmap) == "Health Care"]
    if len(hc):
        sats["헬스케어 대·중형"] = run(hc)[0]["equity"]
        hs = CV(**dict(kw, small={}))
        hs = hs[hs["ticker"].map(secmap) == "Health Care"]
        if len(hs):
            sats["헬스케어 소형 포함"] = run_portfolio(hs, frames, cal, ms0, max_pos=mp, fill=fill, caps=capmap)[0]["equity"]
    if "XBI" in dfs:
        xi = dfs["XBI"].index
        print(f"  XBI 주봉 {len(xi)}개 · 기준 달력과 같은 날짜 {len(xi.intersection(cal))}개 · 첫 날짜 {xi[0]}")
        xe, xn, xp = etf_timing(dfs, ["XBI"], cal, 1, (2,), (1, 3, 4), bench=dfs["^GSPC"]["Close"])
        print(f"  XBI 2단계만: 매매 {xn}번 · 보유 기간 {xp:.0f}%")
        sats["바이오 ETF(XBI) 2단계만"] = xe
    lev = lev_study(dfs, cal, args.start, sats)
    sc_ = sig0[sig0["score"] >= 65]
    beta_rows = [(f"[베타] 65점+ 신호 · 베타 {lab}", stats_trades(sc_[(sc_["beta"] >= lo) & (sc_["beta"] < hi)]))
                 for lab, lo, hi in (("0.8 미만", -9, 0.8), ("0.8~1.2", 0.8, 1.2), ("1.2~1.6", 1.2, 1.6), ("1.6 이상", 1.6, 99))]
    sc_t = {c: tag(sc_, c) for c in TECH_COLS}
    for lab, _, m in tech_masks(sc_t):
        beta_rows.append((f"[결합] 65점+ 신호 · {lab} 충족", stats_trades(sc_[m])))
        beta_rows.append((f"[결합] 65점+ 신호 · {lab} 미충족", stats_trades(sc_[~m])))
    return rows, curves, beta_rows, lev


# ---------------- 레버리지 ETF · 섞기 · 코어-위성 ----------------
def daily_close(tickers, start):
    """야후 일봉 종가 (레버리지 재현용). 실패하면 빈 dict"""
    try:
        import yfinance as yf
        d = yf.download(list(tickers), start=start, interval="1d", auto_adjust=True, progress=False, group_by="ticker", threads=True)
        out = {}
        for t in tickers:
            try:
                out[t] = d[t]["Close"].dropna()
            except Exception:
                pass
        return out
    except Exception as ex:
        print("  일봉을 받지 못했어요:", ex)
        return {}


def weekly_of(daily, cal):
    """일봉 → 주봉 달력(cal: 그 주 첫날 표시)의 그 주 마지막 종가"""
    idx = pd.DatetimeIndex(cal) + pd.Timedelta(days=6)
    return pd.Series(daily.reindex(idx, method="ffill").values, index=cal)


def sim_lev(qd, irx, L, fee=0.95):
    """QQQ 일별 수익률 × L - 보수 - (L-1)×단기금리 로 레버리지 ETF 재현 (매일 리밸런싱)"""
    r = qd.pct_change()
    rf = (irx.reindex(r.index).ffill().fillna(0) / 100 / 252) if irx is not None else 0.0
    rl = L * r - fee / 100 / 252 - (L - 1) * rf
    return (1 + rl.fillna(0)).cumprod()


def mix(series, ws, every=4):
    """여러 곡선을 ws 비중으로 섞고 every주마다 비중을 다시 맞춤"""
    R = pd.concat([x.pct_change() for x in series], axis=1).fillna(0).values
    w = np.array(ws, float)
    v, tot = w.copy(), [1.0]
    for k in range(1, len(R)):
        v = v * (1 + R[k])
        if k % every == 0:
            v = v.sum() * w
        tot.append(v.sum())
    return pd.Series(tot, index=series[0].index) * 100


def timed(sw, stage):
    """지난주 QQQ 단계가 4면 그 주는 현금 (수수료 무시)"""
    r = sw.pct_change().fillna(0).values
    st = stage.shift(1).values
    r = np.where(st == 4, 0.0, r)
    return pd.Series(np.cumprod(1 + r), index=sw.index) * 100


def curve_row(name, desc, s):
    s = s.dropna()
    yr = s.resample("YE").last().pct_change() * 100
    return dict(name=name, desc=desc, c=stats_curve(s), a=stats_curve(s[s.index < IMPROVE_SPLIT]), b=stats_curve(s[s.index >= IMPROVE_SPLIT]),
                y08=yr.get(pd.Timestamp("2008-12-31"), np.nan), y22=yr.get(pd.Timestamp("2022-12-31"), np.nan), worst=yr.iloc[1:].min() if len(yr) > 1 else np.nan)


def lev_study(dfs, cal, start, sats):
    """QQQ·QLD·TQQQ 보유, 4단계면 현금, 섞기, 코어-위성. sats: {이름: 위성 곡선}"""
    if "QQQ" not in dfs:
        return [], []
    print("레버리지 ETF·코어-위성 비교 중 (QQQ 일봉으로 QLD·TQQQ 재현)...")
    dd = daily_close(["QQQ", "^IRX"], (pd.Timestamp(start) - pd.Timedelta(days=10)).date().isoformat())
    qw = dfs["QQQ"]["Close"].reindex(cal, method="ffill")
    if "QQQ" in dd:
        q1 = weekly_of(dd["QQQ"], cal)
        lv = {L: weekly_of(sim_lev(dd["QQQ"], dd.get("^IRX"), L), cal) for L in (2, 3)}
        how = "일봉 재현"
    else:                                                    # 일봉이 없으면 주봉으로 근사 (변동성 손실을 덜 반영 → 실제보다 좋게 나옴)
        q1 = qw
        r = qw.pct_change().fillna(0)
        lv = {L: (1 + L * r - 0.0095 / 52).cumprod() for L in (2, 3)}
        how = "주봉 근사(일봉 실패)"
    fq = S.indicators(dfs["QQQ"])
    qst = fq.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).reindex(cal, method="ffill")
    QQQ, QLD, TQQQ = q1 / q1.iloc[0] * 100, lv[2] / lv[2].iloc[0] * 100, lv[3] / lv[3].iloc[0] * 100
    rows = [
        curve_row("QQQ 보유", "나스닥100 그냥 보유", QQQ),
        curve_row("QLD 보유 (2배)", f"{how}: QQQ 하루 수익률 ×2 - 보수 0.95% - 차입 비용", QLD),
        curve_row("TQQQ 보유 (3배)", f"{how}: QQQ 하루 수익률 ×3 - 보수 0.95% - 차입 비용 ×2", TQQQ),
        curve_row("QQQ · 4단계면 현금", "지난주 QQQ가 4단계면 그 주는 현금", timed(QQQ, qst)),
        curve_row("QLD · 4단계면 현금", "", timed(QLD, qst)),
        curve_row("TQQQ · 4단계면 현금", "", timed(TQQQ, qst)),
        curve_row("QQQ 50 + QLD 50", "4주마다 비중 맞춤 (전체 약 1.5배)", mix([QQQ, QLD], [0.5, 0.5])),
        curve_row("QQQ 80 + TQQQ 20", "4주마다 비중 맞춤 (전체 약 1.4배)", mix([QQQ, TQQQ], [0.8, 0.2])),
        curve_row("QQQ 70 + TQQQ 30", "4주마다 비중 맞춤 (전체 약 1.6배)", mix([QQQ, TQQQ], [0.7, 0.3])),
    ]
    core = {"QQQ": QQQ, "QLD": QLD}
    if "SPY" in dfs:
        sw = dfs["SPY"]["Close"].reindex(cal, method="ffill").bfill()
        SPY = sw / sw.iloc[0] * 100
        fs = S.indicators(dfs["SPY"])
        sst = fs.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).reindex(cal, method="ffill")
        QS = mix([QQQ, SPY], [0.5, 0.5])
        rows += [curve_row("SPY 보유", "S&P500 그냥 보유", SPY), curve_row("SPY · 4단계면 현금", "지난주 SPY가 4단계면 그 주는 현금", timed(SPY, sst)),
                 curve_row("QQQ 50 + SPY 50", "4주마다 비중 맞춤", QS)]
        core.update({"SPY": SPY, "QQQ·SPY 반반": QS})
    sats = {nm: (sat.reindex(cal, method="ffill").bfill()) for nm, sat in sats.items()}
    for nm, sat in sats.items():
        rows.append(curve_row(f"위성만: {nm}", "위성 전략 100%", sat / sat.iloc[0] * 100))
    for cn, cs in core.items():
        for nm, sat in sats.items():
            for w in (((0.8, 0.2), (0.7, 0.3)) if cn == "QQQ" else ((0.8, 0.2), (0.7, 0.3), (0.5, 0.5)) if cn in ("SPY", "QQQ·SPY 반반") else ((0.8, 0.2),)):
                rows.append(curve_row(f"코어 {cn} {int(w[0] * 100)} + {nm} {int(w[1] * 100)}", "4주마다 비중 맞춤", mix([cs, sat], list(w))))
    real = []
    if "TQQQ" in dfs and "QLD" in dfs:
        t0 = max(dfs["TQQQ"].index[0], pd.Timestamp(start))
        win = [d for d in cal if d >= t0]
        for nm, act, sim in (("QLD", dfs["QLD"]["Close"], QLD), ("TQQQ", dfs["TQQQ"]["Close"], TQQQ)):
            a = act.reindex(win, method="ffill"); b = sim.reindex(win)
            real.append(dict(name=nm, act=stats_curve(a / a.iloc[0] * 100), sim=stats_curve(b / b.iloc[0] * 100), since=str(t0.date())))
    for r in rows:
        print(f"  [레버리지·코어] {r['name']}: 연평균 {f_(r['c'].get('cagr'))}% · 최대낙폭 {f_(r['c'].get('mdd'))}% · 2008 {f_(r['y08'])}%")
    return rows, real


# ---------------- 횡보장: 박스 아래에서 사고 위에서 팔기 ----------------
def market_side(dfs, cal, t="^GSPC"):
    """주별 시장 횡보 판정 (그 주까지의 데이터만): A = 30주선 10주 변화 ±평평 기준 안 또는 15주 동안 30주선을 3번 이상 넘나듦 / B = 주봉 ADX(14) 20 미만"""
    f = S.indicators(dfs[t])
    flat = S.CFG["flat_pct"]
    a = (f["slope"].abs() <= flat) | (f["crosses"] >= S.CFG["whipsaw"])
    h, l, c = f["high"], f["low"], f["close"]
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    up, dn = h.diff(), -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=f.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=f.index)
    atr = tr.ewm(alpha=1 / 14).mean()
    pdi, mdi = 100 * pdm.ewm(alpha=1 / 14).mean() / atr, 100 * mdm.ewm(alpha=1 / 14).mean() / atr
    adx = (100 * (pdi - mdi).abs() / (pdi + mdi)).ewm(alpha=1 / 14).mean()
    b = adx < 20
    return a.reindex(cal, method="ffill").fillna(False).astype(bool), b.reindex(cal, method="ffill").fillna(False).astype(bool)


def range_signals(frames, start, box=26, lo_zone=0.25, tgt=0.85, min_w=12, max_w=50, max_hold=26):
    """박스권 매매: 30주선이 평평한 종목(1·3단계), 최근 box주 고가·저가로 박스(폭 min_w~max_w%).
       금요일 종가가 박스 아래 lo_zone 구간 안 · 박스 아래 끝은 지킴 · 양봉(반등) → 다음 주 시가 매수.
       손절 = 박스 저점 -3% (장중), 목표 = 박스 아래에서 tgt 지점 (장중 지정가), max_hold주 지나면 종가 매도."""
    rows = []
    flat = S.CFG["flat_pct"]
    for t, f in frames.items():
        o, h, lo, c, sl, dv = (f[k].values for k in ("open", "high", "low", "close", "slope", "dollar_vol"))
        hh = f["high"].rolling(box).max().shift(1).values
        ll = f["low"].rolling(box).min().shift(1).values
        n, i, idx = len(f), box + 1, f.index
        while i < n - 1:
            if idx[i] < start or math.isnan(hh[i]) or math.isnan(sl[i]) or abs(sl[i]) > flat or c[i] < S.CFG["min_price"] \
                    or (dv[i] if not math.isnan(dv[i]) else 0) < S.CFG["min_dollar_vol"]:
                i += 1; continue
            H, L = hh[i], ll[i]
            w = (H / L - 1) * 100
            if not (min_w <= w <= max_w) or not (L <= lo[i]) or not (c[i] <= L + lo_zone * (H - L)) or not (c[i] > o[i]):
                i += 1; continue
            e, s0, T = o[i + 1], L * 0.97, L + tgt * (H - L)
            if not (e > s0 > 0) or e >= T:
                i += 1; continue
            j, px, why = i + 1, None, None
            while j < n:
                if lo[j] <= s0:
                    px, why = min(s0, o[j]), "박스 이탈 손절"; break
                if h[j] >= T:
                    px, why = max(T, o[j]), "박스 위 목표가"; break
                if j - i >= max_hold:
                    px, why = c[j], "기간 만료"; break
                j += 1
            ex = idx[j] if j < n else None
            if px is None:
                px, why = c[-1], "보유 중"
            rows.append(dict(ticker=t, sig_date=idx[i], entry_date=idx[i + 1], exit_date=ex, entry=e, exit=px, stop0=s0,
                             R=(px - e) / (e - s0), ret=(px / e - 1) * 100 - 2 * BT["cost_pct"], weeks=(j - i - 1) if j < n else n - i - 2,
                             why=why, score=100.0 - (c[i] - L) / (H - L) * 20, signal="박스", stage_label="", dup=False, width=w))
            i = j + 1 if j < n else n
    return pd.DataFrame(rows)


def range_study(frames, cal, dfs, start, base_run, ms0, mp, fill, msmall, capmap):
    """횡보장 전환: 시장 횡보(A·B)일 때 와인스테인 신규 매수 대신 박스권 매매. 반환: (곡선 표 행, 거래 통계 행)"""
    sideA, sideB = market_side(dfs, cal)
    sig0, eq0, _ = base_run
    rs = range_signals(frames, start)
    print(f"  박스권 신호 {len(rs)}개 · 시장 횡보 비율 A {sideA[sideA.index >= start].mean() * 100:.0f}% · B {sideB[sideB.index >= start].mean() * 100:.0f}%")
    def on(sd, df):
        return sd.reindex(df["sig_date"], method="ffill").fillna(False).values.astype(bool)
    def run(sg):
        return run_portfolio(sg, frames, cal, ms0, max_pos=mp, fill=fill, max_small=msmall, caps=capmap)
    rows, trows = [], []
    rows.append(curve_row("지금 전략 (항상 와인스테인)", "비교 기준", eq0["equity"]))
    if len(rs):
        e_r, t_r = run(rs)
        rows.append(curve_row("박스권 매매만 (항상)", "박스 아래 25% 구간 반등 매수 · 위 85% 목표 · 박스 -3% 손절", e_r["equity"]))
        for nm, sd in (("A: 30주선 평평·넘나듦", sideA), ("B: ADX 20 미만", sideB)):
            w = sig0[~on(sd, sig0)]
            r_ = rs[on(sd, rs)]
            rows.append(curve_row(f"횡보({nm})면 신규 매수 쉼", "횡보 판정된 주에는 와인스테인 신규 매수 안 함 (보유분은 그대로)", run(w)[0]["equity"]))
            mix_ = pd.concat([w, r_], ignore_index=True)
            mix_["score"] = mix_["score"].clip(lower=ms0)
            rows.append(curve_row(f"횡보({nm})면 박스권 매매로 전환", "추세장 = 와인스테인 · 횡보장 = 박스권 매매 (같은 계좌·같은 종목 수)", run(mix_)[0]["equity"]))
        cl = rs.copy()
        cl["sm"] = cl["ticker"].map(capmap) == "소형"
        a_, b_ = on(sideA, cl), on(sideB, cl)
        for lab, m in [("박스권 매매 · 전체", np.ones(len(cl), bool)), ("· 시장 횡보(A)일 때", a_), ("· 시장 추세(A 아님)일 때", ~a_),
                       ("· 시장 횡보(B: ADX<20)일 때", b_), ("· 시장 추세(B 아님)일 때", ~b_),
                       ("· 대·중형", ~cl["sm"].values), ("· 소형", cl["sm"].values),
                       ("· 박스 폭 12~25%", (cl["width"] < 25).values), ("· 박스 폭 25~50%", (cl["width"] >= 25).values),
                       ("· ~2015", (cl["sig_date"] < IMPROVE_SPLIT).values), ("· 2016~", (cl["sig_date"] >= IMPROVE_SPLIT).values)]:
            st_ = stats_trades(cl[m])
            trows.append(("[박스권] " + lab, st_))
            print(f"  [박스권] {lab}: {st_.get('n', 0)}개 · 승률 {f_(st_.get('win'))}% · 평균 {f_(st_.get('ret'))}% · {f_(st_.get('avgR'), 2)}R")
    for r in rows:
        print(f"  [횡보 전환] {r['name']}: 연평균 {f_(r['c'].get('cagr'))}% · 최대낙폭 {f_(r['c'].get('mdd'))}% · 앞 {f_(r['a'].get('cagr'))}% · 뒤 {f_(r['b'].get('cagr'))}%")
    return rows, trows


# ---------------- QQQ 진입 시점 (장기 보유용) ----------------
def qqq_entry_study(dfs, start, etf="QQQ"):
    """start 이후 매주를 '돈이 생긴 주'로 보고, 진입 방식별로 3년·5년 뒤 평가액을 '바로 한 번에'와 비교.
       각 주의 판단은 그 주까지의 데이터만 사용. 기다리는 동안 현금 이자는 0 (기다리는 쪽에 조금 불리)"""
    if etf not in dfs:
        return []
    f = S.indicators(dfs[etf])
    st = f.apply(lambda r: (S.classify(r) or (None,))[0], axis=1).values
    o, l, c, ma = f["open"].values, f["low"].values, f["close"].values, f["ma30"].values
    n = len(f)
    i0 = int(f.index.searchsorted(pd.Timestamp(start)))

    def buys(i, rule):
        """돈이 생긴 주 i (금요일까지 봄) → [(매수 주, 가격, 비중)]"""
        if i + 1 >= n:
            return []
        if rule == "now":
            return [(i + 1, o[i + 1], 1.0)]
        if rule == "dca":
            return [(i + 1 + 4 * k, o[i + 1 + 4 * k], 1 / 6) for k in range(6) if i + 1 + 4 * k < n]
        if rule in ("ma30", "half"):
            got = []
            for j in range(i + 1, n):
                lim = ma[j - 1]                       # 지난주까지의 30주선에 지정가
                if not np.isnan(lim) and l[j] <= lim:
                    got = [(j, min(o[j], lim), 1.0)]
                    break
            if rule == "half":
                return [(i + 1, o[i + 1], 0.5)] + [(j, p, 0.5) for j, p, _ in got]
            return got
        if rule == "st4":
            for j in range(i, n - 1):
                if st[j] == 4:
                    return [(j + 1, o[j + 1], 1.0)]
            return []
        if rule == "st4end":
            seen = False
            for j in range(i, n - 1):
                if st[j] == 4:
                    seen = True
                elif seen and st[j] in (1, 2):
                    return [(j + 1, o[j + 1], 1.0)]
            return []
        return []

    rules = [("바로 한 번에", "now"), ("6개월 분할 (4주마다 1/6)", "dca"), ("30주선 닿을 때까지 기다림", "ma30"),
             ("절반 바로 + 절반 30주선 닿을 때", "half"), ("4단계가 오면 매수", "st4"), ("4단계 뒤 1·2단계로 돌아서면 매수", "st4end")]
    cache = {r: [buys(i, r) for i in range(i0, n)] for _, r in rules}

    def value(bl, h):
        """h주 종가 기준 평가액 (처음 돈 = 1). 아직 못 산 돈은 현금"""
        v, used = 0.0, 0.0
        for j, p, w in bl:
            if j <= h:
                v += w / p * c[h]
                used += w
        return v + (1 - used)

    rows = []
    for lab, r in rules:
        out = dict(name=lab)
        for H in (156, 260):
            rel, wins, cnt = [], 0, 0
            for k, i in enumerate(range(i0, n)):
                h = i + H
                if h >= n:
                    break
                vr, vn = value(cache[r][k], h), value(cache["now"][k], h)
                rel.append(vr / vn - 1)
                wins += vr > vn * 1.0001
                cnt += 1
            out[f"rel{H}"] = np.mean(rel) * 100 if rel else np.nan
            out[f"worst{H}"] = np.min(rel) * 100 if rel else np.nan
            out[f"win{H}"] = wins / cnt * 100 if cnt else np.nan
        waits = [bl[0][0] - (i0 + k) for k, bl in enumerate(cache[r]) if bl]
        late = [k for k, bl in enumerate(cache[r]) if (i0 + k + 260 < n) and (not bl or bl[-1][0] > i0 + k + 260)]
        tot5 = sum(1 for k in range(len(cache[r])) if i0 + k + 260 < n)
        out["wait"] = float(np.median(waits)) if waits else np.nan
        out["miss5"] = len(late) / tot5 * 100 if tot5 else np.nan
        rows.append(out)
        print(f"  [{etf} 진입] {lab}: 3년 뒤 {f_(out['rel156'])}% · 5년 뒤 {f_(out['rel260'])}% (바로 대비) · 이긴 비율 {f_(out['win260'], 0)}%")
    return rows


# ---------------- 메인 ----------------
def main(argv=None, fetch=None, universe=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2006-01-01")
    ap.add_argument("--min-score", type=int, default=80)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--web", action="store_true", help="앱 안에 넣을 리포트 (앱으로 돌아가는 링크 포함)")
    args = ap.parse_args(argv)
    start = pd.Timestamp(args.start)
    uni = universe or S.load_universe(args.quick)
    uni = {k: v for k, v in uni.items() if v.get("bench") == "us"}
    if not S.ADR_BUY:      # 앱과 같게: 해외 ADR(내 관심 종목 제외)은 매수 대상에서 뺌
        uni = {k: v for k, v in uni.items() if v.get("src") not in ("adr", "adr_mid") or v.get("mine")}
    years = (pd.Timestamp.today() - start).days / 365.25 + 3      # 지표 계산용 3년 더
    need = list(uni) + list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF) + list(S.MARKET) + ["SPY", "QQQ", "QLD", "TQQQ", "^VIX", "HYG", "IEF"]
    print(f"{len(need)}개 종목의 약 {years:.0f}년치 주봉을 받습니다 (처음엔 5~15분 걸릴 수 있어요)")
    dfs = (fetch or (lambda n: S.fetch_weekly(n, years=years)))(need)
    if "^GSPC" not in dfs:
        sys.exit("S&P500 지수 데이터를 받지 못했습니다. 인터넷 연결을 확인하고 다시 실행하세요.")
    frames, market = build_frames(dfs, uni)
    cal = dfs["^GSPC"].index[dfs["^GSPC"].index >= start]
    print("손절 방식별로 돌리는 중... (매수: 돌파 매수 스톱·-5% / 풀백, 4단계까지 보유)")
    EXIT.clear(); EXIT.update(EXITS["E 4단계까지 보유"])
    STOP.clear(); STOP.update(mode="entry", pct=S.CFG["breakout_stop_pct"])
    base_sig = collect_variant(frames, start, "base", "stop")
    if base_sig.empty:
        sys.exit("기간 안에 신호가 하나도 없습니다. --start 날짜나 점수 기준을 확인하세요.")
    def F(etf, frac=1.0, half3=False, filt=True):
        if etf not in dfs:
            return "skip"
        x = dfs[etf]
        return dict(o=x["Open"], c=x["Close"], mkt=market, frac=frac, half3=half3, filt=filt, band=25)   # 앱과 같게: 차이 25% 넘을 때만 QQQ 맞춤
    q = F("QQQ")
    capmap = {t: v.get("cap") for t, v in uni.items()}
    try:
        value_study(frames, dfs, uni, capmap, cal)
    except Exception as ex:
        print("  [가치] 가치투자 비교 실패:", ex)
    try:
        index_long_study()
    except Exception as ex:
        print("  [긴 기간] 지수 비교 실패:", ex)
    try:
        french_study()
    except Exception as ex:
        print("  [100년] 프렌치 데이터 비교 실패:", ex)
    try:
        crash_study(frames, start, capmap, fetch_earnings(sorted(t for t in frames if capmap.get(t) != "소형")))
    except Exception as ex:
        print("  급락 후 분석 실패:", ex)
    try:
        crash2_study(frames, start, capmap)
    except Exception as ex:
        print("  [급락2] 분석 실패:", ex)
    try:
        short4_study(frames, start, capmap)
    except Exception as ex:
        print("  [숏] 분석 실패:", ex)
    try:
        for f in frames.values():
            pattern_flags(f)
        pattern_study(frames, start, capmap)
    except Exception as ex:
        print("  패턴 분석 실패:", ex)
    _weak = {t for t, v in uni.items() if v.get("sector") in S.WEAK_SECTORS}
    def _sec_pen(sg):                                 # 앱과 같게: 소재·에너지 -10점
        if S.CFG.get("weak_sector_pen") and len(sg) and "ticker" in sg:
            sg = sg.assign(score=np.clip(sg["score"].values - np.where(sg["ticker"].isin(_weak), S.CFG["weak_sector_pen"], 0), 0, 100))
        return sg
    CV = lambda **kw: _sec_pen(collect_variant(frames, start, "base", "stop", caps=capmap, **kw))
    ATRV = dict(atr=True)
    OUT = dict(out=True)
    TP = "score2TPt"
    small_t = [t for t in frames if capmap.get(t) == "소형"]
    rk_small = pd.concat({t: frames[t]["dollar_vol"] for t in small_t}, axis=1).rank(axis=1, ascending=False) if small_t else pd.DataFrame()
    base_kw = dict(small=OUT, score_col="score2TPt", b12=10, block_rebreak=13)
    SK = {"cur": {}, "close": dict(stop_mode="close"), **{f"e{x}": dict(stop_mode="close", emerg=x) for x in (3, 5, 8)}}
    sigs = {k: CV(**kw, **base_kw) for k, kw in SK.items()}
    sigs[""] = sigs["cur"]
    sig_inc = CV(score_col="score2TPt")          # 소형주 포함 (신호 분석용)
    bk = sigs["cur"]
    bk = bk[bk["kind"].isin(["B12", "B2"]) & (bk["score"] >= args.min_score)]
    es = entry_study(frames, bk)
    exs = ext_study(frames, start, capmap)
    # 실적 발표 날짜 (야후). 매수 후 2주 안에 실적 발표가 있었는지
    earn = fetch_earnings(sorted(set(sigs["cur"]["ticker"])))
    def near_earn(t, d, days=14):
        ds = earn.get(t)
        if ds is None or len(ds) == 0:
            return np.nan
        k = ds.searchsorted(d)
        return float(k < len(ds) and (ds[k] - d).days <= days)
    try:
        earnings_drift_study(earn, frames=frames)
    except Exception as ex:
        print("  [실적 전후] 실패:", ex)
    GRID = [  # (이름, 최대 보유 종목 수, 남는 돈 채우기, 설명, 신호, 소형주 최대 종목 수)
        ("장중 자동 매도 (지금)", 6, q, "손절가 닿으면 장중 자동 매도", "cur", None),
        ("금요일 종가 판단만", 6, q, "금요일 종가가 손절가 아래면 그 종가에 매도", "close", None),
        ("금요일 종가 + 비상 손절 -3%", 6, q, "금요일 종가 판단 + 손절가보다 3% 아래는 장중 자동 매도", "e3", None),
        ("금요일 종가 + 비상 손절 -5%", 6, q, "비상 손절 손절가 -5%", "e5", None),
        ("금요일 종가 + 비상 손절 -8%", 6, q, "비상 손절 손절가 -8%", "e8", None),
    ]
    comp, runs, combos = [], {}, {}
    for name, mp_, fl, why, sk, msmall in GRID:
        if fl == "skip":
            fl = None
        base_sig = sigs[sk]
        pbs = stats_trades(base_sig[(base_sig["signal"] == "풀백") & (base_sig["score"] >= args.min_score)])
        e_, t_ = run_portfolio(base_sig, frames, cal, args.min_score, max_pos=mp_, fill=fl, max_small=msmall, caps=capmap)
        cs, ts = stats_curve(e_["equity"]), stats_trades(t_)
        smt = stats_trades(t_[t_["ticker"].map(capmap) == "소형"]) if len(t_) else {}
        desc = (f"{why} · 한 종목 최대 {min(BT['max_weight'], 100 / mp_):.0f}% · 평균 보유 {e_['n'].mean():.1f}종목 · "
                f"평균 투자 비중: 종목 {e_['stk'].mean():.0f}% + QQQ {e_['etf'].mean():.0f}%"
                + f" · 실제 거래 중 소형주 {smt.get('n', 0)}건" + (f" (승률 {f_(smt.get('win'), 0)}% · 평균 {f_(smt.get('avgR'))}R)" if smt.get("n") else ""))
        comp.append(dict(name=name, desc=desc, c=cs, t=ts, hiR=stats_trades(base_sig[base_sig["score"] >= 75]).get("avgR"),
                         loR=stats_trades(base_sig[base_sig["score"] < 65]).get("avgR")))
        runs[name] = (base_sig, e_, t_)
        combos[name] = (2, "entry", S.CFG["breakout_stop_pct"], "E 4단계까지 보유", mp_, fl, msmall, sk)
        print(f"  {name}: 연평균 {f_(cs.get('cagr'))}% · 최대낙폭 {f_(cs.get('mdd'))}% · 소형주 거래 {smt.get('n', 0)} {f_(smt.get('avgR'))}R")
    if not runs:
        sys.exit("기간 안에 신호가 하나도 없습니다. --start 날짜나 점수 기준을 확인하세요.")
    best = max(comp, key=lambda r: (r["c"].get("mar") if pd.notna(r["c"].get("mar")) else -99))["name"]   # 연평균/최대낙폭이 가장 좋은 조합
    ver_b, smode_b, pct_b, ex_b, mp_b, fill_b, ms_b, sk_b = combos[best]
    EXIT.clear(); EXIT.update(EXITS[ex_b])
    STOP.clear(); STOP.update(mode=smode_b, pct=pct_b)
    for f in frames.values():
        f["score"], f["signal"] = f[f"score{ver_b}"], f[f"signal{ver_b}"]
    sig, eq, trades = runs[best]
    sig["cap"] = sig["ticker"].map(capmap)
    seg = []
    for cp in ("대형", "중형", "소형"):
        ss = sig[sig["cap"] == cp]
        if ss.empty:
            continue
        e3, t3 = run_portfolio(ss, frames, cal, args.min_score, max_pos=mp_b, fill=fill_b, max_small=ms_b, caps=capmap)
        cl3 = ss[~ss["dup"]]
        seg.append(dict(name=cp, n_t=int(ss["ticker"].nunique()), c=stats_curve(e3["equity"]), t=stats_trades(t3), s=stats_trades(cl3)))
        print(f"  {cp}: 연평균 {f_(seg[-1]['c'].get('cagr'))}% · 최대낙폭 {f_(seg[-1]['c'].get('mdd'))}%")
    ib = IMPROVE_BASE if IMPROVE_BASE in runs else best
    *_, mp_i, fill_i, ms_i, sk_i = combos[ib]
    qqq_entry = qqq_entry_study(dfs, start)
    improve, imp_curves, beta_rows, lev = improve_study(frames, cal, dfs, args, runs[ib], CV, dict(SK[sk_i], **base_kw), mp_i, fill_i, ms_i, capmap, near_earn,
                                                         secmap={t: v.get("sector") for t, v in uni.items()})
    _sec_bk = []
    try:
        capitulation_study(frames, dfs, args.start, capmap)
    except Exception as ex:
        print("  공포 매수 비교 실패:", ex)
    try:
        reversal_refine_study(frames, args.start, capmap, runs[ib], args.min_score)
    except Exception as ex:
        print("  [반전 정밀] 비교 실패:", ex)
    try:
        sector_oversold_study(dfs, start, market)
    except Exception as ex:
        print("  [업종 과매도] 비교 실패:", ex)
    try:
        sleeve_combo_study(dfs, cal, market, runs[ib][1]["equity"])
    except Exception as ex:
        print("  [공포 바구니] 비교 실패:", ex)
    try:
        sector_age_tilt_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap)
    except Exception as ex:
        print("  [순환매 가점] 비교 실패:", ex)
    try:
        macro_study(dfs, cal, market, runs[ib], args.min_score)
    except Exception as ex:
        print("  [공포 지표] 비교 실패:", ex)
    try:
        lev[0].extend(sector_rs_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap, {t: v.get("sector") for t, v in uni.items()}, _sec_bk))
    except Exception as ex:
        print("  업종 RS 순위 비교 실패:", ex)
    try:
        lev[0].extend(climax_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap))
    except Exception as ex:
        print("  과열 매도 비교 실패:", ex)
    try:
        lev[0].extend(ext_exit_study(frames, cal, dfs, runs[ib], args.min_score, ms_i, capmap, {t: v.get("sector") for t, v in uni.items()}))
    except Exception as ex:
        print("  이격 매도 비교 실패:", ex)
    try:
        lev[0].extend(addon_profit_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap))
    except Exception as ex:
        print("  추매·익절 비교 실패:", ex)
    try:
        lev[0].extend(touch10_portfolio_study(frames, cal, start, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap))
    except Exception as ex:
        print("  10주선 포트폴리오 실패:", ex)
    try:
        lev[0].extend(breadth_study(frames, cal, dfs, market, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap))
    except Exception as ex:
        print("  시장 폭 비교 실패:", ex)
    try:
        lev[0].extend(sizing_study(frames, cal, runs[ib], args.min_score, fill_i, ms_i, capmap))
    except Exception as ex:
        print("  비중 비교 실패:", ex)
    try:
        ex_fill = []
        sp = F("SPY")
        if sp != "skip" and fill_i:
            ex_fill.append(("S&P500(SPY)로 채움 · 차이 25%면 맞춤", dict(sp, band=25)))
            qc, scl = dfs["QQQ"]["Close"], dfs["SPY"]["Close"].reindex(dfs["QQQ"].index, method="ffill")
            blend = (1 + pd.concat([qc.pct_change(), scl.pct_change()], axis=1).mean(axis=1).fillna(0)).cumprod() * 100
            ex_fill.append(("QQQ 반 + SPY 반으로 채움 · 차이 25%면 맞춤", dict(fill_i, o=blend.shift(1).bfill(), c=blend, band=25)))
        lev[0].extend(fill_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap, ex_fill))
    except Exception as ex:
        print("  남는 돈 비교 실패:", ex)
    try:
        lev[0].extend(universe_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap,
                                     {t: v.get("src") for t, v in uni.items()}))
    except Exception as ex:
        print("  종목 범위 비교 실패:", ex)
    try:
        rrows, rtrows = range_study(frames, cal, dfs, start, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap)
        lev[0].extend(rrows)
    except Exception as ex:
        print("  횡보 전환 비교 실패:", ex); rtrows = []
    curves = {"전략": eq["equity"]}
    for b in ("SPY", "QQQ"):
        if b in dfs:
            c = dfs[b]["Close"].reindex(cal, method="ffill")
            curves[b] = c / c.iloc[0] * 100
    rets = pd.concat([f["close"].reindex(cal, method="ffill").pct_change() for f in frames.values()], axis=1)
    rets = rets.replace([np.inf, -np.inf], np.nan).where(rets.abs() < 1.0)   # 상장 전후·데이터 오류로 생기는 극단값 제외
    ew = (1 + rets.mean(axis=1, skipna=True).fillna(0)).cumprod() * 100
    curves["동일가중(같은 종목들)"] = ew
    cstats = {k: stats_curve(v) for k, v in curves.items()}
    tstats = stats_trades(trades)
    variants = {}
    for ms in sorted({65, 70, 75, 80, args.min_score}):
        e2, t2 = run_portfolio(sig, frames, cal, ms, max_pos=mp_b, fill=fill_b, max_small=ms_b, caps=capmap)
        variants[f"{ms}점 이상"] = (stats_curve(e2["equity"]), stats_trades(t2))
    clean = sig[~sig["dup"]]
    bins = [(50, 65, "50–64 관찰"), (65, 75, "65–74 조건부"), (75, 80, "75–79"), (80, 90, "80–89 적극"), (90, 101, "90+")]
    buckets = [(lab, stats_trades(clean[(clean["score"] >= a) & (clean["score"] < b)])) for a, b, lab in bins]
    buckets.extend(_sec_bk)
    # 2단계 진행도·기저 길이별 (모든 신호, 지금 점수 50점+)
    allsig = sig_inc
    allsig = allsig[~allsig["dup"]].copy()
    _rt = CV(score_col="score2TPt", rt_stop=True)
    _rt = _rt[(_rt["kind"] == "RT") & (_rt["ticker"].map(capmap) != "소형")]
    buckets.append(("[종류] 돌파선 되돌림 · 돌파선 -3% 손절 (대·중형)", stats_trades(_rt)))
    def at(col):
        return [frames[t][col].asof(d) for t, d in zip(allsig["ticker"], allsig["sig_date"])]
    allsig["upw"], allsig["rise"], allsig["bl"] = at("ma_up_weeks"), at("ma_rise52"), at("base_len")
    allsig["up13"], allsig["mr13"], allsig["ihs"], allsig["hst"] = at("ma_up13"), at("min_rel13"), at("ihs"), at("hs_top")
    allsig["dd"] = at("dd52")
    allsig["x52"], allsig["dump"] = at("crosses52"), at("dump13")
    allsig["evr"] = [frames[t]["vr"].asof(d) for t, d in zip(allsig["ticker"], allsig["entry_date"])]   # 매수한 주 거래량 배수
    cs_ = sigs["cur"].copy()
    cs_["earn"] = [near_earn(t, d) for t, d in zip(cs_["ticker"], cs_["entry_date"])]
    have = cs_["earn"].notna()
    print(f"  실적 날짜 확인된 거래 {int(have.sum())}/{len(cs_)}")
    for lab, m in [(f"[실적] 매수 후 2주 안 실적 발표 있음 (날짜 확인 {int(have.sum())}건 중)", cs_["earn"] == 1), ("[실적] 2주 안 실적 발표 없음", cs_["earn"] == 0),
                   ("[실적] 돌파 · 실적 앞둠", (cs_["earn"] == 1) & (cs_["signal"] == "돌파")), ("[실적] 돌파 · 실적 없음", (cs_["earn"] == 0) & (cs_["signal"] == "돌파")),
                   ("[실적] 풀백 · 실적 앞둠", (cs_["earn"] == 1) & (cs_["signal"] == "풀백")), ("[실적] 풀백 · 실적 없음", (cs_["earn"] == 0) & (cs_["signal"] == "풀백"))]:
        buckets.append((lab, stats_trades(cs_[m])))
    bk2 = cs_[cs_["kind"].isin(["B12", "B2"])]
    for lab, m in [("[갭] 월요일 시가가 매수가 위로 갭 (시가 매수)", bk2["gap"] == "up"), ("[갭] · 그중 매수가보다 3%+ 위 갭", (bk2["gap"] == "up") & (bk2["gap_pct"] >= 3)),
                   ("[갭] 월요일 시가가 지난주 종가보다 2%+ 갭하락 뒤 돌파", bk2["gap"] == "down"), ("[갭] 갭 없이 주중 돌파", bk2["gap"] == "normal")]:
        buckets.append((lab, stats_trades(bk2[m])))
    allsig["sm"] = allsig["ticker"].map(capmap) == "소형"
    try:
        _FR.update(frames)
        _SECMAP.update({t: v.get("sector") for t, v in uni.items()})
        _GOLD.update({t: any(n == "금광" for n, _ in (v.get("themes") or [])) for t, v in uni.items()})
        big_winner_study(allsig, at, capmap, buckets)
    except Exception as ex:
        print("  큰 수익 종목 특징 분석 실패:", ex)
    try:
        kw_i = dict(SK[sk_i], **base_kw)
        lev[0].extend(supply_study(frames, cal, runs[ib], CV(**dict(kw_i, score_col="score2TPtS")), CV(**dict(kw_i, score_col="score2TPtS0")),
                                   args.min_score, mp_i, fill_i, ms_i, capmap, allsig, at, buckets))
    except Exception as ex:
        print("  전고점 매물 분석 실패:", ex)
    try:
        lev[0].extend(pause_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap))
    except Exception as ex:
        print("  연속 손절 비교 실패:", ex)
    try:
        lev[0].extend(pullback_quality_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap, buckets))
    except Exception as ex:
        print("  풀백 품질 비교 실패:", ex)
    try:
        lev[0].extend(pullback_vol_study(frames, cal, runs[ib], args.min_score, mp_i, fill_i, ms_i, capmap, buckets))
    except Exception as ex:
        print("  풀백 거래량 비교 실패:", ex)
    try:
        _kw_rt = dict(SK[sk_i], **base_kw)
        lev[0].extend(rt_key_study(frames, cal, args.min_score, mp_i, fill_i, ms_i, capmap, lambda **kw: _sec_pen(collect_variant(frames, start, "base", kw.pop("entry_rule"), caps=capmap, **dict(_kw_rt, **kw)))))
    except Exception as ex:
        print("  돌파 방식 비교 실패:", ex)
    try:
        vol2_study(allsig, frames, capmap, buckets)
    except Exception as ex:
        print("  2주 거래량 비교 실패:", ex)
    try:
        event_study(allsig, capmap, buckets)
    except Exception as ex:
        print("  이벤트 거래량 분석 실패:", ex)
    try:
        ins = load_insider()
        iw = insider_weekly(ins, {t: f.index for t, f in frames.items()})
        insider_study(frames, start, capmap, iw)
        insider_signal_study(allsig, capmap, buckets, iw)
    except Exception as ex:
        print("  [내부자] 분석 실패:", ex)
    pb, bk = allsig["signal"] == "풀백", allsig["signal"] == "돌파"
    late = (allsig["upw"] >= S.CFG["late_weeks"]) | (allsig["rise"] >= S.CFG["late_rise"])
    def es_row(lab, pairs):
        if not pairs:
            buckets.append((lab, dict(n=0))); return
        a = np.array(pairs, float)
        buckets.append((lab, dict(n=len(a), win=(a[:, 0] > 0).mean() * 100, avgR=a[:, 1].mean(), medR=np.median(a[:, 1]),
                                  avgW=np.nan, avgL=np.nan, pf=np.nan, big=(a[:, 1] >= 3).mean() * 100, weeks=np.nan, ret=a[:, 0].mean())))
        print(f"  {lab}: {len(a)}개 · 평균 {a[:, 0].mean():.1f}% · {a[:, 1].mean():.2f}R")
    # ETF 와인스테인식 비교 (곡선 통계를 표에 넣음: 승률 칸=투자 기간 비율, 평균 R 칸=연평균, 수익률 칸=최대 낙폭)
    bench_s = dfs["^GSPC"]["Close"]
    secs = list(S.SECTOR_ETF.values())
    inds = secs + list(S.INDUSTRY_ETF)
    etf_rows = [("QQQ 그냥 보유", ["QQQ"], 1, (1, 2, 3, 4), ()), ("QQQ · 4단계 때만 현금", ["QQQ"], 1, (1, 2, 3), (4,)),
                ("QQQ · 2단계일 때만 보유", ["QQQ"], 1, (2,), (1, 3, 4)),
                ("SPY(VOO) 그냥 보유", ["SPY"], 1, (1, 2, 3, 4), ()), ("SPY(VOO) · 4단계 때만 현금", ["SPY"], 1, (1, 2, 3), (4,)),
                ("SPY(VOO) · 2단계일 때만 보유", ["SPY"], 1, (2,), (1, 3, 4)),
                ("섹터 ETF 11개 · 2단계 RS 상위 3개 · 4단계 매도", secs, 3, (2,), (4,)),
                ("섹터 ETF 11개 · 2단계 RS 상위 3개 · 3·4단계 매도", secs, 3, (2,), (3, 4)),
                ("섹터+산업 ETF · 2단계 RS 상위 5개 · 4단계 매도", inds, 5, (2,), (4,)),
                ("섹터+산업 ETF · 2단계 RS 상위 5개 · 3·4단계 매도", inds, 5, (2,), (3, 4))]
    for lab, tk, n, en, ex_ in etf_rows:
        e_, ntr, pin = etf_timing(dfs, tk, cal, n, en, ex_, bench=bench_s)
        cst = stats_curve(e_)
        buckets.append(("[ETF] " + lab, dict(n=ntr, win=pin, avgR=cst.get("cagr", np.nan), medR=np.nan, avgW=np.nan, avgL=np.nan, pf=np.nan,
                                             big=np.nan, weeks=np.nan, ret=cst.get("mdd", np.nan))))
        print(f"  [ETF] {lab}: 연평균 {f_(cst.get('cagr'))}% · 최대낙폭 {f_(cst.get('mdd'))}% · 투자 {pin:.0f}%")
    fill = np.mean(es["Cfill"]) * 100 if es["Cfill"] else 0
    es_row("[진입] 돌파 100%", es["A"])
    es_row("[진입] 돌파 50% + 되돌림 50% (못 사면 반은 현금)", es["B"])
    es_row(f"[진입] 되돌림 100% (13주 안 돌파선+3% 되돌림, 체결 {fill:.0f}%·못 사면 0)", es["C"])
    es_row("[진입] 되돌림 100% · 체결된 것만", [p for p, ok in zip(es["C"], es["Cfill"]) if ok])
    es_row("[추매] 10주선 터치 (수익 +5%·RS>0·10주선 상승 중)", es["add10"])
    es_row("[추매] 30주선 터치 (수익 +5%)", es["add30"])
    for b in EXT_BINS:
        pr = exs[b]
        sw = np.mean([x[2] for x in pr]) if pr else 0
        es_row(f"[이격] 30주선 {b[0]:+d}~{b[1]:+d}% (평균 손절폭 {sw:.1f}%)", [(x[0], x[1]) for x in pr])
    for lab, m in [("[진행도] 30주선 상승 20주 이하", allsig["upw"] <= 20), ("[진행도] 21~39주", (allsig["upw"] > 20) & (allsig["upw"] < 40)),
                   ("[진행도] 40주 이상", allsig["upw"] >= 40), ("[진행도] 52주 +60% 이상", allsig["rise"] >= 60),
                   ("[진행도] 후반 아님", ~late), ("[진행도] 후반", late),
                   ("[기저] 15주 미만", allsig["bl"] < 15), ("[기저] 15~25주", (allsig["bl"] >= 15) & (allsig["bl"] < 26)), ("[기저] 26주 이상", allsig["bl"] >= 26),
                   ("[신호] 돌파 · 기저 26주+", (allsig["signal"] == "돌파") & (allsig["bl"] >= 26)), ("[신호] 돌파 · 기저 26주 미만", (allsig["signal"] == "돌파") & (allsig["bl"] < 26)),
                   ("[신호] 풀백 · 후반", (allsig["signal"] == "풀백") & late), ("[신호] 풀백 · 후반 아님", (allsig["signal"] == "풀백") & ~late),
                   ("[추세] 풀백 · 30주선 13주 +3% 미만", pb & (allsig["up13"] < 3)), ("[추세] 풀백 · 30주선 13주 +3% 이상", pb & (allsig["up13"] >= 3)),
                   ("[추세] 풀백 · 최근 13주 30주선 -3% 이탈", pb & (allsig["mr13"] < 0.97)), ("[추세] 풀백 · 이탈 없음", pb & (allsig["mr13"] >= 0.97)),
                   ("[패턴] 돌파 · 역헤드앤숄더", bk & (allsig["ihs"] > 0)), ("[패턴] 돌파 · 그 외", bk & (allsig["ihs"] == 0)),
                   ("[패턴] 헤드앤숄더 천장 뒤 신호", allsig["hst"] > 0), ("[패턴] 천장 패턴 없음", allsig["hst"] == 0)] + [
                   ("[종류] 1→2단계 돌파 (대·중형)", (allsig["kind"] == "B12") & ~allsig["sm"]), ("[종류] 2단계 중간 돌파 (대·중형)", (allsig["kind"] == "B2") & ~allsig["sm"]),
                   ("[재돌파] 첫 돌파 (대·중형)", allsig["kind"].isin(["B12", "B2"]) & ~allsig["rebreak"].fillna(False).astype(bool) & ~allsig["sm"]),
                   ("[재돌파] 손절 뒤 13주 안 재돌파 (대·중형)", allsig["kind"].isin(["B12", "B2"]) & allsig["rebreak"].fillna(False).astype(bool) & ~allsig["sm"]),
                   ("[들락날락] 52주 30주선 이탈 0~1번 (대·중형)", (allsig["x52"] <= 1) & ~allsig["sm"]),
                   ("[들락날락] 2~3번", (allsig["x52"] >= 2) & (allsig["x52"] <= 3) & ~allsig["sm"]),
                   ("[들락날락] 4번 이상", (allsig["x52"] >= 4) & ~allsig["sm"]),
                   ("[급락] 13주 안 거래량 동반 급락 있음 (대·중형)", (allsig["dump"] > 0) & ~allsig["sm"]),
                   ("[급락] 없음", (allsig["dump"] == 0) & ~allsig["sm"])] + [
                   (f"[거래량] 돌파 매수 주 거래량 {lab} (대·중형)", allsig["kind"].isin(["B12", "B2"]) & ~allsig["sm"] & (allsig["evr"] >= lo) & (allsig["evr"] < hi))
                   for lab, lo, hi in (("1배 미만", 0, 1), ("1~1.5배", 1, 1.5), ("1.5~2배", 1.5, 2), ("2~3배", 2, 3), ("3배 이상", 3, 999))] + [
                   ("[종류] 30주선 풀백 (대·중형)", (allsig["kind"] == "MA") & ~allsig["sm"]), ("[종류] 돌파선 되돌림 · 30주선 아래 손절 (대·중형)", (allsig["kind"] == "RT") & ~allsig["sm"])] + [
                   (f"[매물] {nm} · 52주 고점 대비 {lab}", sel & (allsig["dd"] > lo) & (allsig["dd"] <= hi))
                   for nm, sel in (("풀백", pb & ~allsig["sm"]), ("돌파", bk & ~allsig["sm"]), ("소형주 전체", allsig["sm"]), ("대·중형 전체", ~allsig["sm"]))
                   for lab, lo, hi in (("0~-15%", -15, 1), ("-15~-25%", -25, -15), ("-25% 이하", -999, -25))] + [
                   ("[매물] 소형주 중 -25% 이하 비율 → 신호 수만 비교", allsig["sm"] & (allsig["dd"] <= -25)), ("[매물] 대·중형 중 -25% 이하 → 신호 수만 비교", ~allsig["sm"] & (allsig["dd"] <= -25))]:
        buckets.append((lab, stats_trades(allsig[m])))
        print(f"  {lab}: {stats_trades(allsig[m]).get('n', 0)}개 · 평균 {f_(stats_trades(allsig[m]).get('avgR'))}R")
    try:
        for n_, sp in ((10, 5.0), (10, 8.0), (60, 5.0), (60, 8.0), (30, 5.0), (30, 8.0), (40, 5.0)):
            mt = ma_touch_study(frames, start, capmap, n=n_, stop_pct=sp)
            if not len(mt):
                continue
            lg = ~mt["sm"]
            for lab, m in [("대·중형 전체", lg), ("소형", mt["sm"]),
                           ("대·중형 · 그 주 종가가 30주선 아래", lg & mt["u30"]), ("대·중형 · 30주선 위 유지", lg & ~mt["u30"]),
                           ("대·중형 · 2단계", lg & (mt["st"] == 2)), ("대·중형 · 3단계", lg & (mt["st"] == 3)),
                           ("대·중형 · RS 0+", lg & (mt["rs"] >= 0)), ("대·중형 · RS 0 미만", lg & (mt["rs"] < 0)),
                           ("대·중형 · ~2015", lg & (mt["sig_date"] < pd.Timestamp("2016-01-01"))), ("대·중형 · 2016~", lg & (mt["sig_date"] >= pd.Timestamp("2016-01-01")))]:
                st_ = stats_trades(mt[m])
                nm = f"[{n_}주선 터치 · 손절 -{sp:.0f}%] {lab}"
                buckets.append((nm, st_))
                print(f"  {nm}: {st_.get('n', 0)}개 · 승률 {f_(st_.get('win'))}% · 평균 {f_(st_.get('ret'))}% · {f_(st_.get('avgR'), 2)}R · 3R+ {f_(st_.get('big'))}% · {f_(st_.get('weeks'), 0)}주")
    except Exception as ex:
        print("  이평선 터치 분석 실패:", ex)
    rc = reclaim_study(frames, start, capmap)
    if len(rc):
        for mode, nm in (("close", "회복한 주 금요일 종가 매수"), ("intra", "그 주 장중 30주선 돌파 매수")):
            r0 = rc[rc["mode"] == mode]
            sw = r0["stop_pct"].mean() if len(r0) else 0
            for lab, m in [(f"{nm} · 전체 (평균 손절폭 {sw:.1f}%)", r0["k"] > 0),
                           ("· 이탈 1~2주", r0["k"] <= 2), ("· 이탈 3~4주", (r0["k"] >= 3) & (r0["k"] <= 4)), ("· 이탈 5~8주", r0["k"] >= 5),
                           ("· 회복 때 30주선 상승 중", r0["up"]), ("· 회복 때 30주선 평평·하락", ~r0["up"]),
                           ("· RS 0 이상", r0["rs"] >= 0), ("· RS 0 미만", r0["rs"] < 0),
                           ("· 대·중형", ~r0["sm"]), ("· 소형", r0["sm"]),
                           ("· ~2015", r0["sig_date"] < pd.Timestamp("2016-01-01")), ("· 2016~", r0["sig_date"] >= pd.Timestamp("2016-01-01"))]:
                st_ = stats_trades(r0[m])
                buckets.append(("[30주선 회복] " + lab, st_))
                print(f"  [30주선 회복] {nm if lab.startswith('·') else ''}{lab}: {st_.get('n', 0)}개 · 승률 {f_(st_.get('win'))}% · 평균 {f_(st_.get('ret'))}% · {f_(st_.get('avgR'), 2)}R")
    buckets.extend(beta_rows)
    buckets.extend(rtrows)
    sigtab = [(k, stats_trades(clean[clean["signal"] == k])) for k in BT["signals"]]
    yearly = pd.DataFrame({k: v.resample("YE").last().pct_change() * 100 for k, v in curves.items()})
    first = {k: (v.resample("YE").last().iloc[0] / v.iloc[0] - 1) * 100 for k, v in curves.items()}
    yearly.iloc[0] = pd.Series(first)
    yearly.index = yearly.index.year
    note = ("<b>생존 편향 주의:</b> 종목 목록이 '지금' S&P500·나스닥100에 들어 있는 회사들이라, 그사이 망하거나 지수에서 빠진 회사는 빠져 있습니다. "
            "그래서 결과가 실제보다 좋게 나옵니다. '동일가중(같은 종목들)' 줄이 이 편향이 섞인 기준선이니, "
            "전략이 SPY보다 나은지뿐 아니라 이 줄보다 나은지도 함께 보세요.")
    os.makedirs(S.OUT, exist_ok=True)
    day = dt.date.today().isoformat()
    path = os.path.join(S.OUT, f"backtest_{day}.html")
    exit_curves = {r["name"]: runs[r["name"]][1]["equity"] for r in comp}
    if "SPY" in curves:
        exit_curves["SPY"] = curves["SPY"]
    write_report(path, args, curves, cstats, tstats, variants, buckets, sigtab, yearly.round(1), sig, note,
                 comp=comp, best=best, exit_curves=exit_curves, seg=seg, improve=improve, imp_curves=imp_curves, imp_base=ib, qqq_entry=qqq_entry, lev=lev)
    sig.to_csv(os.path.join(S.OUT, f"backtest_signals_{day}.csv"), index=False, encoding="utf-8-sig")
    if len(trades):
        trades.to_csv(os.path.join(S.OUT, f"backtest_trades_{day}.csv"), index=False, encoding="utf-8-sig")
    print(f"\n완료 · 전략 연평균 {f_(cstats['전략'].get('cagr'))}% · SPY {f_(cstats.get('SPY',{}).get('cagr'))}% · 거래 {tstats.get('n',0)}건")
    print("리포트:", path)
    if not args.no_open:
        import webbrowser
        webbrowser.open("file://" + os.path.abspath(path))
    return path, cstats, tstats, sig, trades, eq


if __name__ == "__main__":
    main()
