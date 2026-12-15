# -*- coding: utf-8 -*-
"""
생존 편향 확인 백테스트 (point-in-time: '그때' S&P500에 들어 있던 종목으로)

지금 백테스트(backtest.py)는 '지금' 지수에 들어 있는 회사들만 과거에 적용합니다. 그사이 망하거나 지수에서 빠진
회사가 빠져 있어서 결과가 좋게 나올 수 있어요(생존 편향). 이 스크립트는 매매 규칙·점수는 그대로 두고 종목 범위만 바꿔
같은 데이터로 네 가지를 나란히 돌립니다.

  A. 지금 범위 전체         : backtest.py와 같은 종목 (지금 S&P500·나스닥100·S&P400·러셀2000·나스닥 대형 등)
  B. 지금 S&P500만          : 지금(2026) S&P500 종목을 과거 전체에 적용 → 생존 편향 있음
  C. 그때 S&P500 (PIT)      : 신호가 난 주에 S&P500에 들어 있던 종목만 매수 (빠진 뒤에도 들고 있던 건 규칙대로 매도)
  D. A + 빠진 S&P500 종목   : 지금 범위에, 과거 S&P500에서 빠진 종목을 '들어 있던 기간만' 더함
  B와 C의 차이가 S&P500 안에서의 생존 편향 크기입니다.

구성 종목 기록: universe/sp500_history.csv (https://github.com/fja05680/sp500, 1996년~, 무료 공개)
  - 원본 마지막 날 뒤로는 universe/sp500.csv(매달 갱신)와 비교해 들고 남을 갱신일 기준으로 맞춤
  - 티커가 바뀐 회사(FB→META 등)는 지금 야후 티커로 이어 붙임(RENAME), 다른 회사가 같은 티커를 쓰는 기간은 뺌(DROP)
  - 야후는 상장 폐지된 종목의 주가를 대부분 주지 않아서, 인수·파산으로 사라진 옛 구성 종목은 계산에서 빠집니다
    (리포트의 '주가 있는 비율'이 이 빈칸 크기)

실행: python pit_backtest.py                        (2006년부터, 80점 이상)
      python pit_backtest.py --start 2010-01-01
      python pit_backtest.py --update-members       (구성 종목 기록을 원본에서 새로 받기, 인터넷 필요)
"""
import argparse, io, os, re, sys

import numpy as np
import pandas as pd

import screener as S
import backtest as B

HERE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(S.UNI_DIR, "sp500_history.csv")
SRC_URL = "https://raw.githubusercontent.com/fja05680/sp500/master/S%26P%20500%20Historical%20Components%20%26%20Changes%20(Updated).csv"
OUT_MD = os.path.join(HERE, "docs", "backtest", "pit_result.md")

# 티커가 바뀐 같은 회사: 그때 티커 → 지금 야후 티커 (야후는 바뀐 티커 아래에 옛 주가를 이어서 둠)
RENAME = {
    "FB": "META", "ANTM": "ELV", "ABC": "COR", "PKI": "RVTY", "RE": "EG", "FLT": "CPAY", "CDAY": "DAY", "FI": "FISV",
    "JEC": "J", "TMK": "GL", "HRS": "LHX", "BHGE": "BKR", "CTL": "LUMN", "MYL": "VTRS", "LB": "BBWI", "COG": "CTRA",
    "WLTW": "WTW", "VIAC": "PSKY", "PARA": "PSKY", "BLL": "BALL", "NLOK": "GEN", "SYMC": "GEN", "MMC": "MRSH",
    "BK": "BNY", "BBT": "TFC", "UTX": "RTX", "DISCA": "WBD", "DWDP": "DD", "GPS": "GAP", "HFC": "DINO", "SATS": "ECHO",
    "BGEN": "BIIB", "KORS": "CPRI",
}
# (그때 티커, 이 날짜 전까지) → 지금 야후 티커 · None이면 그 기간은 뺌 (지금 같은 티커의 야후 주가가 다른 회사 것)
RENAME_UNTIL = {
    ("IR", "2020-03-03"): "TT",      # 옛 잉가솔랜드는 지금 TT, 지금 IR은 2017년 상장한 다른 회사(가드너 덴버)
    ("TT", "2008-06-07"): None,      # 2008년까지의 TT(트레인)는 지금 TT(옛 잉가솔랜드)와 다른 회사
    ("CCU", "2008-08-01"): None,     # 옛 클리어 채널 · 지금 CCU는 칠레 맥주 회사 ADR
    ("MI", "2011-07-07"): None,      # 옛 마셜앤일슬리 · 지금 MI는 다른 회사
    ("EP", "2012-05-26"): None,      # 옛 엘파소 · 지금 EP는 엠파이어 페트롤리엄
    ("LIFE", "2014-01-25"): None,    # 옛 라이프 테크놀로지스 · 지금 LIFE는 다른 회사
}
MIN_DV_WEEK = 10e6     # 옛 구성 종목인데 들어 있던 동안 주간 거래대금 중앙값이 이보다 작으면 다른 회사 주가로 보고 뺌


# ---------------- 구성 종목 기록 ----------------
def update_members(path=HIST, text=None):
    """원본(날짜별 구성 종목 목록)을 받아 '티커, 편입일, 편출일' 구간으로 줄여 저장 (2003년 이후 걸치는 구간만)"""
    if text is None:
        import requests
        r = requests.get(SRC_URL, timeout=60)
        r.raise_for_status()
        text = r.text
    h = pd.read_csv(io.StringIO(text))
    h["date"] = pd.to_datetime(h["date"])
    h = h.sort_values("date")
    rows, open_, prev = [], {}, set()
    for d, tks in zip(h["date"], h["tickers"]):
        cur = {t.strip() for t in str(tks).split(",") if t.strip()}
        for t in cur - prev:
            open_[t] = d
        for t in prev - cur:
            rows.append((t, open_.pop(t), d))
        prev = cur
    rows += [(t, s, pd.NaT) for t, s in open_.items()]
    df = pd.DataFrame(rows, columns=["ticker", "start", "end"])
    df = df[df["end"].isna() | (df["end"] >= "2003-01-01")].sort_values(["ticker", "start"])
    last = h["date"].max().date()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# S&P500 구성 종목 기록 (그날 쓰던 티커, 편입일, 편출일 · 빈칸 = 원본 마지막 날까지 구성 종목)\n")
        fh.write(f"# 출처: https://github.com/fja05680/sp500 'S&P 500 Historical Components & Changes (Updated).csv' · 원본 마지막 날 {last}\n")
        df.assign(start=df["start"].dt.date, end=df["end"].dt.date).to_csv(fh, index=False)
    print(f"구성 종목 기록 저장: {len(df)}구간 · 원본 마지막 날 {last}")
    return path


def _src_last(path):
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.startswith("#"):
                break
            m = re.search(r"마지막 날 (\d{4}-\d{2}-\d{2})", line)
            if m:
                return pd.Timestamp(m.group(1))
    return None


def _refresh_date():
    """universe/sp500.csv를 마지막으로 받은 날 (universe/log.txt 첫 줄 '갱신 YYYY-MM-DD')"""
    try:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", open(os.path.join(S.UNI_DIR, "log.txt"), encoding="utf-8").readline())
        return pd.Timestamp(m.group(1)) if m else None
    except OSError:
        return None


def load_members(path=HIST, current=None, refresh=None):
    """야후 티커 → [(편입일, 편출일)] (편출일 None = 지금도 구성 종목). 티커 바뀜·다른 회사 기간·원본 이후 변경을 반영"""
    df = pd.read_csv(path, comment="#", parse_dates=["start", "end"])
    out = {}
    for t, s, e in zip(df["ticker"], df["start"], df["end"]):
        e = None if pd.isna(e) else e
        pieces = [(t, s, e)]
        for (old, until), new in RENAME_UNTIL.items():
            if old != t:
                continue
            u = pd.Timestamp(until)
            nxt = []
            for tk, a, b in pieces:
                if a < u:
                    if new:
                        nxt.append((new, a, min(b, u) if b is not None else u))
                    if b is None or b > u:
                        nxt.append((tk, u, b))
                else:
                    nxt.append((tk, a, b))
            pieces = nxt
        for tk, a, b in pieces:
            y = RENAME.get(tk, tk).replace(".", "-")
            out.setdefault(y, []).append((a, b))
    # 원본 마지막 날 뒤 변경: 지금 목록(universe/sp500.csv)과 비교해 갱신일에 들고 남
    last = _src_last(path)
    if current is None:
        p = os.path.join(S.UNI_DIR, "sp500.csv")
        current = set(pd.read_csv(p)["ticker"].astype(str)) if os.path.exists(p) else None
    refresh = refresh if refresh is not None else _refresh_date()
    if current and last is not None and refresh is not None and refresh > last:
        for y, iv in out.items():
            if y not in current:
                out[y] = [(a, refresh if b is None else b) for a, b in iv]
        for y in current:
            if not any(b is None for _, b in out.get(y, [])):
                out.setdefault(y, []).append((refresh, None))
    for y, iv in out.items():                           # 겹치는 구간 합치기 (같은 회사의 옛·새 티커 등)
        iv = sorted(iv, key=lambda x: x[0])
        m = [list(iv[0])]
        for a, b in iv[1:]:
            pb = m[-1][1]
            if pb is None or a <= pb:
                m[-1][1] = None if (pb is None or b is None) else max(pb, b)
            else:
                m.append([a, b])
        out[y] = [tuple(x) for x in m]
    return out


def member_mask(intervals, dates):
    """dates 각 날짜에 구성 종목이었는지 (편입일 포함, 편출일 제외)"""
    d = pd.DatetimeIndex(dates)
    ok = np.zeros(len(d), bool)
    for a, b in intervals or []:
        ok |= (d >= a) & ((d < b) if b is not None else True)
    return ok


def members_on(mem, d):
    return {t for t, iv in mem.items() if member_mask(iv, [d])[0]}


# ---------------- 비교 ----------------
def _sector_lookup():
    p = os.path.join(S.UNI_DIR, "industry.csv")
    if not os.path.exists(p):
        return {}
    idf = pd.read_csv(p)
    if "nsector" not in idf.columns:
        return {}
    out = {}
    for t, ns in zip(idf["ticker"].astype(str), idf["nsector"]):
        if isinstance(ns, str) and ns:
            sec = S.NASDAQ_SECTOR.get(ns, ns if ns in S.SECTOR_ETF else None)
            if sec:
                out[t] = sec
    return out


def _sanity(dfs, mem, keep):
    """옛 구성 종목의 야후 주가가 다른 회사 것으로 보이면 뺌: 들어 있던 동안 주간 거래대금 중앙값이 너무 작음"""
    bad = []
    for t in keep:
        x = dfs.get(t)
        if x is None:
            continue
        m = member_mask(mem.get(t), x.index)
        if not m.any():
            continue
        dv = (x["Close"] * x["Volume"])[m]
        if dv.notna().sum() >= 4 and dv.median() < MIN_DV_WEEK:
            bad.append(t)
    return bad


def _ew_curve(frames, tickers, cal, mem=None):
    """매주 그 종목들을 똑같이 나눠 들었을 때 (mem 주면 그 주 구성 종목만)"""
    if not tickers:
        return pd.Series(dtype=float)
    cl = pd.concat({t: frames[t]["close"].reindex(cal, method="ffill") for t in tickers}, axis=1)
    r = cl.pct_change()
    r = r.replace([np.inf, -np.inf], np.nan).where(r.abs() < 1.0)
    if mem is not None:
        prev = pd.DatetimeIndex(cal).shift(-1, freq="7D")       # 그 주를 시작할 때 구성 종목
        mk = pd.DataFrame({t: member_mask(mem.get(t), prev) for t in tickers}, index=cal)
        r = r.where(mk)
    return (1 + r.mean(axis=1, skipna=True).fillna(0)).cumprod() * 100


def coverage(mem, dfs, cal, years=(2006, 2010, 2015, 2020, 2025)):
    """그 해 평균: 구성 종목 수, 그중 야후 주가가 있는 종목 수"""
    rows = []
    for y in years:
        ds = [d for d in cal if d.year == y][::4]
        if not ds:
            continue
        n_all, n_has = [], []
        for d in ds:
            on = members_on(mem, d)
            n_all.append(len(on))
            n_has.append(sum(1 for t in on if t in dfs and pd.notna(dfs[t]["Close"].asof(d))))
        rows.append(dict(year=y, members=float(np.mean(n_all)), with_price=float(np.mean(n_has))))
    return rows


def main(argv=None, fetch=None, universe=None, members=None):
    ap = argparse.ArgumentParser(description="생존 편향 확인 (그때 S&P500 구성 종목으로 백테스트)")
    ap.add_argument("--start", default="2006-01-01")
    ap.add_argument("--min-score", type=int, default=80)
    ap.add_argument("--update-members", action="store_true", help="구성 종목 기록을 원본에서 새로 받아 저장만 함")
    ap.add_argument("--out", default=OUT_MD, help="결과 표(마크다운) 저장 위치")
    args = ap.parse_args(argv)
    if args.update_members:
        update_members()
        return None
    start = pd.Timestamp(args.start)
    mem = members if members is not None else load_members()

    uni = universe or S.load_universe()
    uni = {k: v for k, v in uni.items() if v.get("bench") == "us"}
    if not S.ADR_BUY:      # backtest.py와 같게
        uni = {k: v for k, v in uni.items() if v.get("src") not in ("adr", "adr_mid") or v.get("mine")}
    cur_sp = {t for t, v in uni.items() if v.get("src") == "sp500"}
    cur_sp |= {t for t in members_on(mem, pd.Timestamp.today().normalize()) if t in uni}
    secs = _sector_lookup()
    hist = {t for t, iv in mem.items() if any(b is None or b > start - pd.Timedelta(days=30) for _, b in iv)}   # 기간 안에 구성 종목이었던 적 있음
    past = sorted(hist - set(uni))                     # 지금 범위에 없는 옛 구성 종목 → 따로 받음
    uni_all = dict(uni)
    for t in past:
        uni_all[t] = {"name": t, "sector": secs.get(t), "bench": "us", "cap": "대형", "src": "sp500_past"}

    years = (pd.Timestamp.today() - start).days / 365.25 + 3
    need = list(uni_all) + list(S.SECTOR_ETF.values()) + list(S.INDUSTRY_ETF) + list(S.MARKET) + ["SPY", "QQQ"]
    print(f"{len(need)}개 종목 주봉 받기 (지금 범위 {len(uni)} + 옛 S&P500 구성 종목 {len(past)})")
    dfs = (fetch or (lambda n: S.fetch_weekly(n, years=years)))(need)
    if "^GSPC" not in dfs:
        sys.exit("S&P500 지수 데이터를 받지 못했습니다.")
    former = sorted((hist - cur_sp) & set(dfs))         # 그사이 S&P500에서 빠진 종목 중 주가 있는 것 (지금 범위에 있는 것 포함)
    bad = _sanity(dfs, mem, former)
    mem = {t: ([] if t in bad else iv) for t, iv in mem.items()}
    for t in bad:
        if t not in uni:
            dfs.pop(t, None)
    former = [t for t in former if t not in bad]
    got_past = [t for t in past if t in dfs]
    no_sec = [t for t in got_past if not uni_all[t].get("sector")]
    print(f"옛 구성 종목 {len(past)}개 중 주가 받음 {len(got_past)} · 빠진 종목 전체(지금 범위 포함) {len(former)} · "
          f"다른 회사 주가로 보여 뺌 {len(bad)} {bad[:20]} · 업종 모름 {len(no_sec)} {no_sec[:30]}")
    uni_all = {t: v for t, v in uni_all.items() if t in uni or t in got_past}

    frames, market = B.build_frames(dfs, uni_all)
    cal = dfs["^GSPC"].index[dfs["^GSPC"].index >= start]
    B.EXIT.clear(); B.EXIT.update(B.EXITS["E 4단계까지 보유"])
    B.STOP.clear(); B.STOP.update(mode="entry", pct=S.CFG["breakout_stop_pct"])
    for f in frames.values():
        f["score"], f["signal"] = f["score2"], f["signal2"]
    secmap = {t: v.get("sector") for t, v in uni_all.items()}
    weak = {t for t, s in secmap.items() if s in S.WEAK_SECTORS}
    q = dict(o=dfs["QQQ"]["Open"], c=dfs["QQQ"]["Close"], mkt=market, frac=1.0, half3=False, filt=True, band=25) if "QQQ" in dfs else None

    def sec_pen(sg):                       # backtest.py와 같게: 소재·에너지 -10점
        if S.CFG.get("weak_sector_pen") and len(sg) and "ticker" in sg:
            sg = sg.assign(score=np.clip(sg["score"].values - np.where(sg["ticker"].isin(weak), S.CFG["weak_sector_pen"], 0), 0, 100))
        return sg

    base_kw = dict(small=dict(out=True), score_col="score2TPt", b12=10, block_rebreak=13)
    RULES = [("금요일 종가 + 비상 손절 -3% (앱 규칙)", dict(stop_mode="close", emerg=3)), ("장중 자동 매도", {})]
    cap_a = {t: v.get("cap") for t, v in uni.items()}
    sp_all = sorted((cur_sp | hist) & set(frames))
    sp_cur = sorted(cur_sp & set(frames))
    a_set = sorted(t for t in uni if t in frames)

    def collect(tks, caps, kw):
        fr = {t: frames[t] for t in tks}
        return sec_pen(B.collect_variant(fr, start, "base", "stop", caps=caps, **base_kw, **kw))

    def pit(sg):
        if sg.empty:
            return sg
        keep = np.array([member_mask(mem.get(t), [d])[0] for t, d in zip(sg["ticker"], sg["sig_date"])], bool)
        return sg[keep]

    res = []
    for rname, kw in RULES:
        sig_a = collect(a_set, cap_a, kw)
        sig_b = collect(sp_cur, {t: "대형" for t in sp_cur}, kw)
        sig_pit = pit(collect(sp_all, {t: "대형" for t in sp_all}, kw))
        a_big = {t for t in a_set if cap_a.get(t) != "소형"}
        sig_d = pd.concat([sig_a, sig_pit[~sig_pit["ticker"].isin(a_big)]], ignore_index=True) if len(sig_pit) else sig_a
        for key, nm, sg in (("A", "지금 범위 전체 (지금 백테스트)", sig_a), ("B", "지금 S&P500만 (생존 편향 있음)", sig_b),
                            ("C", "그때 S&P500 (당시 구성 종목)", sig_pit), ("D", "지금 범위 + 빠진 S&P500 종목", sig_d)):
            if sg.empty:
                res.append(dict(rule=rname, key=key, name=nm, c={}, t={}, n_sig=0, n_tk=0, past_tr=0))
                continue
            eq, tr = B.run_portfolio(sg, frames, cal, args.min_score, max_pos=6, fill=q, caps={})
            pt = int(tr["ticker"].isin(set(former)).sum()) if len(tr) else 0
            res.append(dict(rule=rname, key=key, name=nm, c=B.stats_curve(eq["equity"]), t=B.stats_trades(tr),
                            n_sig=int((sg["score"] >= args.min_score).sum()), n_tk=int(sg["ticker"].nunique()), past_tr=pt))
            r = res[-1]
            print(f"  [{rname}] {key} {nm}: 연평균 {B.f_(r['c'].get('cagr'))}% · 최대낙폭 {B.f_(r['c'].get('mdd'))}% · "
                  f"거래 {r['t'].get('n', 0)} (옛 구성 종목 {pt}) · 평균 {B.f_(r['t'].get('avgR'))}R")
    bench = {}
    for b in ("SPY", "QQQ"):
        if b in dfs:
            c = dfs[b]["Close"].reindex(cal, method="ffill")
            bench[b] = B.stats_curve(c / c.iloc[0] * 100)
    ew = {"지금 S&P500 종목 똑같이 나눠 들기": B.stats_curve(_ew_curve(frames, sp_cur, cal)),
          "그때 S&P500 종목 똑같이 나눠 들기 (주가 있는 종목)": B.stats_curve(_ew_curve(frames, sp_all, cal, mem))}
    cov = coverage(mem, dfs, cal)
    md = report(args, res, bench, ew, cov, dict(past=len(past), got=len(got_past), former=len(former), bad=bad, no_sec=no_sec, cal=cal))
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        open(args.out, "w", encoding="utf-8").write(md)
        print("결과 저장:", args.out)
    print(md)
    return dict(res=res, bench=bench, ew=ew, cov=cov)


def report(args, res, bench, ew, cov, info):
    f_ = B.f_
    cal = info["cal"]
    L = [f"# 생존 편향 확인: 그때 S&P500 구성 종목으로 백테스트", "",
         f"기간 {cal[0].date()} ~ {cal[-1].date()} · {args.min_score}점 이상 매수 · 최대 6종목 · 남는 돈 QQQ · 매매 규칙은 backtest.py와 같음", ""]
    for rname in dict.fromkeys(r["rule"] for r in res):
        L += [f"## {rname}", "", "| 종목 범위 | 연평균 | 최대 낙폭 | 거래 | 승률 | 평균 R | 옛 구성 종목 거래 |", "|---|---|---|---|---|---|---|"]
        for r in (x for x in res if x["rule"] == rname):
            c, t = r["c"], r["t"]
            L.append(f"| {r['key']}. {r['name']} | {f_(c.get('cagr'))}% | {f_(c.get('mdd'))}% | {t.get('n', 0)} | {f_(t.get('win'), 0)}% | "
                     f"{f_(t.get('avgR'))} | {r['past_tr']} |")
        L.append("")
    L += ["## 비교 기준", "", "| 기준 | 연평균 | 최대 낙폭 |", "|---|---|---|"]
    for k, c in list(bench.items()) + list(ew.items()):
        L.append(f"| {k} | {f_(c.get('cagr'))}% | {f_(c.get('mdd'))}% |")
    L += ["", "## 데이터 빈칸", "", "| 해 | 그때 S&P500 구성 종목(평균) | 그중 야후 주가 있음 | 비율 |", "|---|---|---|---|"]
    for r in cov:
        L.append(f"| {r['year']} | {r['members']:.0f} | {r['with_price']:.0f} | {100 * r['with_price'] / max(r['members'], 1):.0f}% |")
    L += ["", f"- 옛 구성 종목(지금 범위에 없는 것) {info['past']}개 중 야후 주가를 받은 것 {info['got']}개. 나머지는 인수·합병·파산으로 상장 폐지돼 무료 주가가 없음.",
          f"- 기간 중 S&P500에서 빠진 종목 가운데 주가가 있어 C에 들어간 것 {info['former']}개 (지금 S&P400·러셀2000 등에 있는 종목 포함).",
          f"- 다른 회사 주가로 보여 뺀 것 {len(info['bad'])}개: {', '.join(info['bad']) or '없음'}",
          f"- 업종을 몰라 업종 점수를 중립으로 둔 옛 종목 {len(info['no_sec'])}개: {', '.join(info['no_sec'][:40]) or '없음'}",
          "- 나스닥100·S&P400·러셀2000은 믿을 만한 무료 과거 구성 종목 기록이 없어 C는 S&P500만으로 계산."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    main()
