# -*- coding: utf-8 -*-
"""
weinstein_app.pine을 한 줄씩 파이썬으로 옮긴 것 (트레이딩뷰를 여기서 돌릴 수 없어서 대신 비교용으로 씀).
screener.py를 import하지 않고 Pine처럼 '한 주씩' 계산한다 → tests/check_pine.py가 이 결과를 앱 계산(screener·build_site)과 비교.
Pine 코드를 고치면 이 파일도 똑같이 고칠 것.
"""
import math

NA = None

DEFAULTS = dict(maLen=30, slopeW=10, flatPct=0.8, baseW=26, brkRecent=3, volMin=1.5, extMax=15.0, sigChase=7.0,
                stopPct=5.0, chasePct=2.5, rtPct=3.0)


def _na(x):
    return x is None or (isinstance(x, float) and math.isnan(x))


def _num(x):
    return None if _na(x) else float(x)


def run(df, bench_close=None, **kw):
    """df: Open/High/Low/Close/Volume 주봉. bench_close: 같은 날짜의 S&P500 종가(Series) 또는 None.
    반환: 주마다 dict 목록 (Pine 변수 이름 그대로)"""
    P = dict(DEFAULTS, **kw)
    O = [_num(x) for x in df["Open"]]
    H = [_num(x) for x in df["High"]]
    L = [_num(x) for x in df["Low"]]
    C = [_num(x) for x in df["Close"]]
    V = [_num(x) for x in df["Volume"]]
    if bench_close is not None:
        b = bench_close.reindex(df.index, method="ffill")
        B = [_num(x) for x in b]
    else:
        B = [None] * len(C)
    n = len(C)
    S = {k: [None] * n for k in ("ma", "slope", "above", "res", "vr", "brk", "ext", "st", "blRaw", "ratio", "rs",
                                 "sigBrk", "sigPb", "low", "ma_", "close")}

    def hist(name, i, k):
        j = i - k
        return S[name][j] if 0 <= j < n else None

    def sma(arr, i, length):
        if i - length + 1 < 0:
            return None
        xs = arr[i - length + 1:i + 1]
        return None if any(_na(x) for x in xs) else sum(xs) / length

    def highest(arr, i, length):
        if i - length + 1 < 0:
            return None
        xs = arr[i - length + 1:i + 1]
        return None if any(_na(x) for x in xs) else max(xs)

    def lowest(arr, i, length):
        if i - length + 1 < 0:
            return None
        xs = arr[i - length + 1:i + 1]
        return None if any(_na(x) for x in xs) else min(xs)

    def max_back(name, i, length):
        m = None
        for k in range(length):
            x = hist(name, i, k)
            if not _na(x):
                m = x if m is None else max(m, x)
        return m

    def min_back(name, i, length, min_cnt):
        m, cnt = None, 0
        for k in range(length):
            x = hist(name, i, k)
            if not _na(x):
                cnt += 1
                m = x if m is None else min(m, x)
        return m if cnt >= min_cnt else None

    def div(a, b):
        return None if _na(a) or _na(b) or b == 0 else a / b

    def base_ok(i, nn):
        hh, ll = highest(H, i, nn), lowest(L, i, nn)
        ma, mp = S["ma"][i], hist("ma", i, nn - 1)
        mr = None if _na(ma) or _na(mp) else ma / mp - 1
        return hh is not None and ll is not None and ll > 0 and hh / ll <= 1.40 and mr is not None and abs(mr) <= 0.10

    out = []
    runAbove = maUpWeeks = 0
    inPos, posStop, exitOut = False, None, False
    for i in range(n):
        c = C[i]
        S["close"][i] = c
        ma = sma(C, i, P["maLen"])
        S["ma"][i] = ma
        mp = hist("ma", i, P["slopeW"])
        slope = None if _na(ma) or _na(mp) else (ma / mp - 1) * 100
        S["slope"][i] = slope
        m26 = hist("ma", i, 26)
        prior0 = None if _na(ma) or _na(m26) else (ma / m26 - 1) * 100
        maPeak = max_back("ma", i, 100)
        above = (not _na(ma)) and c > ma
        S["above"][i] = above
        # crosses = math.sum(|above - above[1]|, 15)
        if i >= 14:
            crosses = sum(abs(int(bool(S["above"][j])) - int(bool(S["above"][j - 1]) if j - 1 >= 0 else 0)) for j in range(i - 14, i + 1))
        else:
            crosses = None
        res = highest(H, i - 1, P["baseW"]) if i >= 1 else None
        S["res"][i] = res
        vavg = sma(V, i - 1, 10) if i >= 1 else None
        vr = V[i] / vavg if (not _na(vavg) and vavg > 0 and not _na(V[i])) else (None if (not _na(vavg) and vavg > 0) else 0.0)
        S["vr"][i] = vr
        cprev = C[i - 1] if i >= 1 else None
        brk = (not _na(res)) and c > res and (cprev is not None and cprev <= res)
        S["brk"][i] = brk
        brkWeek = brkLevel = brkVr = None
        for k in range(1, P["brkRecent"] + 1):
            if brkWeek is None and hist("brk", i, k - 1):
                brkWeek, brkLevel, brkVr = k, hist("res", i, k - 1), hist("vr", i, k - 1)
        runAbove = runAbove + 1 if above else 0
        maUpWeeks = maUpWeeks + 1 if (not _na(slope) and slope > P["flatPct"]) else 0
        minMa52 = min_back("ma", i, 52, 20)
        rise52 = None if _na(ma) or _na(minMa52) else (ma / minMa52 - 1) * 100
        m13 = hist("ma", i, 13)
        up13 = None if _na(ma) or _na(m13) else (ma / m13 - 1) * 100
        ext = None if _na(ma) else (c / ma - 1) * 100
        S["ext"][i] = ext
        late = maUpWeeks >= 40 or (rise52 is not None and rise52 >= 60)
        blRaw = 0
        for nn in (78, 52, 39, 26, 20, 15, 10):
            if base_ok(i, nn):
                blRaw = nn
                break
        S["blRaw"][i] = blRaw
        baseLen = max_back("blRaw", i, 36)
        brkOn = brkWeek is not None
        nearBelow = (not above) and (not _na(ma)) and c >= ma * 0.97
        prior = 0.0 if _na(prior0) else prior0
        bottom = (maPeak is not None and not _na(ma) and ma < maPeak * 0.85) or prior < -3
        st, lab = None, ""
        fl = P["flatPct"]
        if not _na(ma) and not _na(slope):
            if (crosses or 0) >= 3 and abs(slope) < 2 * fl:
                st = 1 if bottom else 3
            elif slope > fl and (above or nearBelow):
                st = 2
            elif slope < -fl and not above:
                st = 4
            else:
                st = 1 if bottom else 3
            lab = f"{st}단계"
            if st == 1 and brkOn and above and slope >= -fl:
                st, lab = 2, "1단계→2단계 돌파"
            elif st == 1 and res is not None and c >= res * 0.95:
                lab = "1단계 후반 (저항 근접)"
            elif st == 2 and ext >= 20:
                lab = "2단계 (과열)"
            elif st == 2 and late:
                lab = "2단계 후반"
            elif st == 2 and up13 is not None and up13 < 1 and not brkOn:
                lab = "2단계? (30주선 평평)"
            elif st == 2 and brkOn:
                lab = "2단계 돌파"
            elif st == 2 and not above:
                lab = "2단계 (30주선 시험)"
            elif st == 2 and min(runAbove, 30) <= 12:
                lab = "2단계 초기"
            elif st == 3 and above:
                lab = "3단계 가능성 (30주선 평평)"
        S["st"][i] = st
        # RS
        ratio = div(c, B[i])
        S["ratio"][i] = ratio
        rma = sma(S["ratio"], i, 52)
        rs = None if _na(ratio) or _na(rma) else (ratio / rma - 1) * 100
        S["rs"][i] = rs
        rs4 = hist("rs", i, 4)
        # 신호
        sigBrk = st == 2 and brkOn and (brkVr or 0) >= P["volMin"] and c <= brkLevel * (1 + P["sigChase"] / 100) and ext <= P["extMax"]
        sigPb = (not sigBrk) and st == 2 and slope > 0 and ((-3 <= ext <= 5) or (brkLevel is not None and abs(c / brkLevel - 1) <= 0.03 and ext <= 12))
        sigBase = (not sigBrk) and (not sigPb) and st == 1 and res is not None and c >= res * 0.95 and rs is not None and rs4 is not None and rs > rs4
        S["sigBrk"][i], S["sigPb"][i] = sigBrk, sigPb
        is12 = lab == "1단계→2단계 돌파" or ((baseLen or 0) >= 15 and (99 if maUpWeeks == 0 else maUpWeeks) <= 8)
        # 매수 계획
        alive = brkOn and c >= brkLevel * (1 - P["stopPct"] / 100)
        bkLine = bkBuy = bkChase = bkRt = bkStop = None
        bkStatus = ""
        if alive:
            bkLine, bkRt = brkLevel, brkLevel * (1 + P["rtPct"] / 100)
            bkStop = brkLevel * 1.005 * (1 - P["stopPct"] / 100)
            bkStatus = "돌파선 되돌림 · 매수 구간" if c <= bkRt else "돌파함 · 되돌림 기다림"
        elif res is not None and c <= res:
            bkLine, bkBuy, bkChase = res, res * 1.005, res * (1 + P["chasePct"] / 100)
            bkStop = bkBuy * (1 - P["stopPct"] / 100)
            bkStatus = "돌파 대기"
        pbOn = st in (1, 2) and not _na(ma)
        low3 = lowest(L, i, 3)
        if sigPb:
            pbStop = min(min(low3 * 0.99, ma * 0.98), c * 0.97)
        else:
            pbStop = None if _na(ma) else min(ma * 0.98, ma * 1.05 * 0.97)
        newBrk = sigBrk and (brkWeek == 1 or not (hist("sigBrk", i, 1) or False))
        newPb = sigPb and not (hist("sigPb", i, 1) or False)
        exitStop = exitSt4 = False
        if inPos:
            if c < posStop:
                exitStop, inPos = True, False
            elif st == 4:
                exitSt4, inPos = True, False
        if not inPos and not exitStop and not exitSt4:
            if newBrk:
                inPos, posStop = True, brkLevel * 1.005 * (1 - P["stopPct"] / 100)
            elif newPb:
                inPos, posStop = True, pbStop
        # 지수 매도 신호
        ma1 = hist("ma", i, 1)
        fail = (slope is not None and slope <= fl and cprev is not None and ma1 is not None and cprev < ma1
                and ma is not None and H[i] >= ma * 0.99 and c < ma and c < O[i])
        below = ma is not None and c < ma
        exitStart = exitBack = False
        if st == 4 or fail:
            exitStart, exitOut = not exitOut, True
        elif not below:
            exitBack, exitOut = exitOut, False
        out.append(dict(st=st, lab=lab, ma=ma, slope=slope, ext=ext, res=res, brkWeek=brkWeek, brkLevel=brkLevel, brkVr=brkVr,
                        vr=vr, baseLen=baseLen, maUpWeeks=maUpWeeks, rs=rs, rs4=rs4, sigBrk=sigBrk, sigPb=sigPb, sigBase=sigBase,
                        is12=is12, alive=alive, bkLine=bkLine, bkBuy=bkBuy, bkChase=bkChase, bkRt=bkRt, bkStop=bkStop,
                        bkStatus=bkStatus, pbOn=pbOn, pbStop=pbStop, newBrk=newBrk, newPb=newPb, inPos=inPos, posStop=posStop,
                        exitStop=exitStop, exitSt4=exitSt4, fail=fail, exitOut=exitOut, exitStart=exitStart, exitBack=exitBack))
    return out
