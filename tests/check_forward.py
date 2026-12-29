# -*- coding: utf-8 -*-
"""
실제 성적 기록(forward.py) 점검 — run_checks.py가 부름 (인터넷 없이 가짜 주봉으로)
  - 주봉 확정 전이면 기록 안 함, 같은 주를 두 번 기록하지 않음 (쌓기만)
  - 4단계 진입(매도 신호)은 지난 기록 주 2·3단계 → 이번 주 4단계일 때만
  - 결과: 1·4·12·26주 수익 = 가격으로 직접 계산한 값, SPY 대비 = 수익 − SPY 수익
  - 규칙대로 샀다면: 다음 주 시가 매수, 금요일 종가 < 손절가면 다음 주 시가 매도
  - 미래 데이터: '오늘' 이후 주봉은 쓰지 않음 (오늘이 7월이면 26주 뒤 수익은 비어 있어야 함)
"""
import copy, csv, datetime as dt, json, os, tempfile

import fixtures as F


def _rows(p):
    with open(p, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def run(sm, check):
    import forward as FW
    root = tempfile.mkdtemp(prefix="checks_fwd_")
    os.makedirs(os.path.join(root, "docs"))
    P = FW.paths(root)
    W1, W2 = "2026-06-01", "2026-06-08"
    px = F.fetch([c["t"] for c in sm["candidates"]] + [x["t"] for x in sm["index"]] + ["SPY"])

    def at(t, wk):
        df = px[t]
        i = FW.week_pos(df, wk)
        return df, i

    def fake(wk, complete=True, four=None):
        s = copy.deepcopy(sm)
        s.update(lastBar=wk, weekComplete=complete, updated=wk + "T22:00+00:00")
        for c in s["candidates"]:             # 가짜 데이터의 그 주 종가에 맞춤 (손절가는 -7%)
            df, i = at(c["t"], wk)
            c["close"] = round(float(df["Close"].iloc[i]), 2)
            c["stop"] = c["pbStop"] = round(c["close"] * 0.93, 2)
            c.update(ext=5.0, bkStatus="돌파함 · 매수 가능", bkBuy=round(c["close"] * 1.005, 2), bkMax=round(c["close"] * 1.03, 2),
                     bkStop=round(c["close"] * 0.95, 2))
        for x in s["index"]:
            if x.get("k") == "stock":
                x["st"] = 2
        if four:
            for x in s["index"]:
                if x["t"] == four:
                    x["st"] = 4
        return s

    now1 = dt.datetime(2026, 6, 6, 3, tzinfo=dt.timezone.utc)
    check(FW.record(fake(W1, complete=False), root, now1) is None and not os.path.exists(P["sig"]), "주봉 확정 전인데 기록함")
    r1 = FW.record(fake(W1), root, now1)
    check(r1, "첫 주 기록이 안 됨")
    check(FW.record(fake(W1), root, now1) is None, "같은 주를 두 번 기록함")
    stock = next(x["t"] for x in sm["index"] if x.get("k") == "stock")
    now2 = dt.datetime(2026, 6, 13, 3, tzinfo=dt.timezone.utc)
    FW.record(fake(W2, four=stock), root, now2)
    sig = _rows(P["sig"])
    check(len(sig) == 2 * len(sm["candidates"]) + 1, f"신호 줄 수 {len(sig)} (후보 {len(sm['candidates'])}×2 + 4단계 진입 1이어야 함)")
    s4 = [s for s in sig if s["type"] == "4단계 진입"]
    check(len(s4) == 1 and s4[0]["ticker"] == stock and s4[0]["week"] == W2, f"4단계 진입 기록이 이상함: {s4}")
    check(all(s["buy_ok"] == "0" for s in sig if s["type"] == "후보" and (s["signal"] not in ("돌파", "풀백") or float(s["score"]) < 80 or s["cap"] == "소형")),
          "규칙상 매수 대상이 아닌데 buy_ok=1")

    # 오늘이 7월 1일이면 그 뒤 주봉(가짜 데이터에는 11월까지 있음)은 쓰면 안 됨
    FW.update(root, fetch=F.fetch, now=dt.datetime(2026, 7, 1, 12, tzinfo=dt.timezone.utc))
    out = _rows(P["out"])
    check(len(out) == len(sig), "결과 줄 수가 신호 줄 수와 다름")
    check(all(o["r26"] == "" and o["r12"] == "" for o in out), "7월 1일인데 12·26주 뒤 수익이 채워짐 (미래 데이터 사용)")
    check(all(o["done"] != "1" for o in out if o["type"] == "후보"), "26주가 안 지났는데 끝난 것으로 표시됨")

    FW.update(root, fetch=F.fetch, now=dt.datetime(2026, 12, 5, 12, tzinfo=dt.timezone.utc))
    out = _rows(P["out"])
    spy, bi = at("SPY", W1)
    bad, n_tr = [], 0
    for o in out:
        if o["type"] != "후보" or o["week"] != W1:
            continue
        df, i = at(o["ticker"], W1)
        c = df["Close"].values
        for h in (1, 4, 12, 26):
            r = (c[i + h] / c[i] - 1) * 100
            b = (spy["Close"].values[bi + h] / spy["Close"].values[bi] - 1) * 100
            if abs(float(o[f"r{h}"]) - r) > 0.02 or abs(float(o[f"x{h}"]) - (r - b)) > 0.02:
                bad.append(f"{o['ticker']} {h}주: {o[f'r{h}']}/{o[f'x{h}']} vs {r:.2f}/{r - b:.2f}")
        if o["buy_ok"] == "1" and o["entry"]:
            n_tr += 1
            op, lo = df["Open"].values, df["Low"].values
            if o["signal"] == "돌파":         # 추격 한도(+3%) 지정가: 처음으로 저가가 한도 이하인 주, 시가가 더 낮으면 시가
                lim = c[i] * 1.03
                k = next(j for j in range(i + 1, i + 14) if lo[j] <= lim)
                e = min(op[k], lim)
            else:
                k, e = i + 1, op[i + 1]
            stop = float(o["stop"])
            if abs(float(o["entry"]) - e) > 0.03 or o["entry_date"] != str(df.index[k].date()):
                bad.append(f"{o['ticker']} 매수 {o['entry_date']} {o['entry']} ({df.index[k].date()} {e:.2f}이어야 함)")
            if o["why"] == "손절(종가)":
                j = next(j for j in range(k, len(df)) if df["Close"].values[j] < stop)
                want = (df["Open"].values[j + 1] - e) / (e - stop)
                if abs(float(o["R"]) - want) > 0.02 or o["exit_date"] != str(df.index[j + 1].date()):
                    bad.append(f"{o['ticker']} 손절 R {o['R']} {o['exit_date']} (금요일 종가 손절 → 다음 주 시가 {want:.2f}R이어야 함)")
    check(not bad, "; ".join(bad[:8]))
    for p in (P["md"], P["app"]):
        check(os.path.exists(p), f"{os.path.basename(p)}가 안 만들어짐")
    S = json.load(open(P["app"], encoding="utf-8"))
    check(S["weeks"] == 2 and S["groups"], f"forward.json 요약이 이상함: weeks {S.get('weeks')}")
    # 끝난 줄은 다시 계산하지 않음 (가격을 못 받아도 그대로)
    done = sum(1 for o in out if o["done"] == "1")
    FW.update(root, fetch=lambda t, s=None: {}, now=dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc))
    out2 = _rows(P["out"])
    check(sum(1 for o in out2 if o["done"] == "1") == done and [o["r4"] for o in out2] == [o["r4"] for o in out],
          "가격을 못 받은 날 기존 결과가 지워짐")
    return f"후보 {len(sm['candidates'])}개 × 2주 기록 · 규칙상 매수 {n_tr}건 R 확인 · 끝난 결과 {done}줄"
