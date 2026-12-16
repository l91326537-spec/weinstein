# -*- coding: utf-8 -*-
"""
트레이딩뷰 지표(tradingview/weinstein_app.pine) 점검 — run_checks.py가 부름 (인터넷 없이 가짜 주봉으로)
Pine을 여기서 돌릴 수 없어서, Pine을 한 줄씩 옮긴 tradingview/pine_mirror.py를 앱 계산과 주마다 비교:
  단계·라벨 (screener.classify), 돌파선·돌파 주·거래량 배수, 기저 길이, 신호 (signal_v2), 1→2 돌파 (signal_kind),
  RS (mansfield), 매수 계획 (build_site.buy_plan: 돌파선·매수가·손절·상태·풀백 손절), 지수 매도 상태 (build_site.index_exit)
screener나 build_site의 규칙을 바꾸면 이 점검이 실패 → Pine과 pine_mirror.py도 같이 고치기.
"""
import math, os, sys

import fixtures as F

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tradingview"))


def _close(a, b, tol=1e-6):
    if a is None or b is None or (isinstance(b, float) and math.isnan(b)) or (isinstance(a, float) and math.isnan(a)):
        na_a = a is None or (isinstance(a, float) and math.isnan(a))
        na_b = b is None or (isinstance(b, float) and math.isnan(b))
        return na_a and na_b
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def run(check):
    import pandas as pd
    import screener as S
    import build_site as BS
    import pine_mirror as PM

    pine = open(os.path.join(ROOT, "tradingview", "weinstein_app.pine"), encoding="utf-8").read()
    # Pine 입력 기본값 = 앱 CFG (앱 숫자가 바뀌면 Pine 기본값도 바꾸기)
    want = {"maLen": 30, "slopeW": S.CFG["slope_weeks"], "flatPct": S.CFG["flat_pct"], "baseW": S.CFG["base_weeks"],
            "brkRecent": S.CFG["breakout_recent"], "sigChase": S.CFG["breakout_chase_pct"], "stopPct": S.CFG["breakout_stop_pct"]}
    for k, v in want.items():
        m = __import__("re").search(rf"^{k}\s*=\s*input\.\w+\(([\d.]+)", pine, __import__("re").M)
        check(m and float(m.group(1)) == float(v), f"Pine 입력 {k} 기본값 {m.group(1) if m else '없음'} ≠ 앱 {v}")
        check(float(PM.DEFAULTS[k]) == float(v), f"pine_mirror 기본값 {k} {PM.DEFAULTS[k]} ≠ 앱 {v}")

    tickers = ["BRKOUT", "DOWNTR", "MINE1", "QQQ", "SPY"] + [f"T{i:02d}X" for i in range(22)]
    px = F.fetch(tickers + ["^GSPC"])
    bench = px["^GSPC"]["Close"]
    bad, n_weeks, n_sig, n_brk, n_pb = [], 0, 0, 0, 0
    for t in tickers:
        df = px[t]
        f = S.indicators(df)
        rsS = S.mansfield_series(df["Close"], bench)
        mir = PM.run(df, bench)
        for i in range(len(df)):
            r, m = f.iloc[i], mir[i]
            cl = S.classify(r)
            tag = f"{t} {df.index[i].date()}"
            if cl is None:
                if m["st"] is not None:
                    bad.append(f"{tag}: 앱 단계 없음 vs Pine {m['st']}")
                continue
            n_weeks += 1
            s = S.row_dict(r)
            s["stage"], s["stage_label"] = cl
            s["rs"] = None if pd.isna(rsS.iloc[i]) else float(rsS.iloc[i])
            s["rs4"] = None if i < 4 or pd.isna(rsS.iloc[i - 4]) else float(rsS.iloc[i - 4])
            if (m["st"], m["lab"]) != cl:
                bad.append(f"{tag}: 단계 앱 {cl} vs Pine {(m['st'], m['lab'])}")
                continue
            for k_app, k_pine in (("res", "res"), ("brk_level", "brkLevel"), ("brk_vr", "brkVr"), ("base_len", "baseLen"),
                                  ("ma_up_weeks", "maUpWeeks"), ("ma30", "ma"), ("slope", "slope"), ("ext", "ext"), ("vr", "vr"),
                                  ("rs", "rs"), ("rs4", "rs4")):
                if not _close(s.get(k_app), m[k_pine]):
                    bad.append(f"{tag}: {k_app} 앱 {s.get(k_app)} vs Pine {m[k_pine]}")
            if (s.get("brk_week") or None) != m["brkWeek"]:
                bad.append(f"{tag}: 돌파 주 앱 {s.get('brk_week')} vs Pine {m['brkWeek']}")
            sig = S.signal_v2(s)
            msig = "돌파" if m["sigBrk"] else "풀백" if m["sigPb"] else "베이스 대기" if m["sigBase"] else ""
            if sig != msig:
                bad.append(f"{tag}: 신호 앱 '{sig}' vs Pine '{msig}'")
                continue
            if sig:
                n_sig += 1
            if sig == "돌파":
                n_brk += 1
                if (S.signal_kind(s, sig) == "1→2 돌파") != m["is12"]:
                    bad.append(f"{tag}: 1→2 돌파 앱 {S.signal_kind(s, sig)} vs Pine {m['is12']}")
            if sig == "풀백":
                n_pb += 1
            s["signal"] = sig
            plan = BS.buy_plan(s)
            if plan.get("bkStatus", "") != m["bkStatus"]:
                bad.append(f"{tag}: 매수 상태 앱 '{plan.get('bkStatus', '')}' vs Pine '{m['bkStatus']}'")
            for k_app, k_pine in (("bkStop", "bkStop"),):
                if not _close(plan.get(k_app), m[k_pine], 0.006):           # 앱은 소수 둘째 자리 반올림
                    bad.append(f"{tag}: {k_app} 앱 {plan.get(k_app)} vs Pine {m[k_pine]}")
            mbuy = m["bkRt"] if m["alive"] else m["bkBuy"]
            if not _close(plan.get("bkBuy"), mbuy, 0.006):
                bad.append(f"{tag}: bkBuy 앱 {plan.get('bkBuy')} vs Pine {mbuy}")
            if ("pbStop" in plan) != m["pbOn"] or ("pbStop" in plan and not _close(plan["pbStop"], m["pbStop"], 0.006)):
                bad.append(f"{tag}: 풀백 손절 앱 {plan.get('pbStop')} vs Pine {m['pbStop'] if m['pbOn'] else None}")
            # 앱 화면의 '돌파선' (build_site.stock_payload bkLine)
            c, bl, res = s["close"], s.get("brk_level"), s.get("res")
            app_line = bl if (s.get("brk_week") and bl and c >= bl * (1 - S.CFG["breakout_stop_pct"] / 100)) else res if res and c <= res else None
            if not _close(app_line, m["bkLine"]):
                bad.append(f"{tag}: 돌파선 앱 {app_line} vs Pine {m['bkLine']}")
    # 지수 매도 상태: 앞부분만 잘라 build_site.index_exit()가 낸 '매도 상태' = Pine exitOut
    n_exit = 0
    for t in ("QQQ", "SPY", "DOWNTR", "T03X"):
        df = px[t]
        mir = PM.run(df, bench)
        for cut in range(60, len(df), 23):
            e = BS.index_exit(df.iloc[:cut + 1])
            n_exit += 1
            if e["out"] != mir[cut]["exitOut"] or e["now"] != mir[cut]["fail"]:
                bad.append(f"{t} {df.index[cut].date()}: 지수 매도 앱 out={e['out']} now={e['now']} vs Pine {mir[cut]['exitOut']} {mir[cut]['fail']}")
    check(n_brk >= 5 and n_pb >= 20, f"비교한 신호가 너무 적음 (돌파 {n_brk}, 풀백 {n_pb}) → 점검 데이터 확인")
    check(not bad, f"Pine 계산 ≠ 앱 계산 {len(bad)}곳 (tradingview/weinstein_app.pine·pine_mirror.py를 앱에 맞게 고치기):\n" + "\n".join(bad[:15]))
    return f"{len(tickers)}종목 {n_weeks}주 단계·돌파선·신호·매수 계획 일치 (돌파 {n_brk}, 풀백 {n_pb}), 지수 매도 {n_exit}곳"
