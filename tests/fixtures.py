# -*- coding: utf-8 -*-
"""
자동 점검용 가짜 데이터 (인터넷 없이 돌아감)
- 가짜 주봉: 티커 이름으로 시드를 정해 매번 똑같이 만들어짐 (베이스 → 상승 → 천장 → 하락을 반복)
- 일부러 모양을 정한 종목: BRKOUT(마지막 주 1→2단계 돌파), DOWNTR(4단계 하락)
- 인터넷 차단: requests·yfinance를 가짜 모듈로 바꿔 접속하려 하면 OfflineError가 나게 함
"""
import sys, types, zlib

import numpy as np
import pandas as pd

OFFLINE = "[offline-check]"      # 인터넷 차단 때문에 난 실패는 이 표시가 붙음 → 점검에서 무시


class OfflineError(Exception):
    def __init__(self, *a, **k):
        super().__init__(f"{OFFLINE} 점검 중에는 인터넷에 접속하지 않습니다")


def _blocked(*a, **k):
    raise OfflineError()


class _FakeObj:
    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        raise OfflineError()


def _fake_module(name):
    m = types.ModuleType(name)

    def __getattr__(attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        if attr.endswith(("Error", "Exception", "Timeout")):
            return OfflineError
        if attr[:1].isupper():          # requests.Session(), yf.Ticker() 같은 클래스: 만들 수는 있고, 쓰려 하면 오류
            return lambda *a, **k: _FakeObj()
        if attr in ("exceptions", "adapters", "utils"):
            return _fake_module(f"{name}.{attr}")
        return _blocked
    m.__getattr__ = __getattr__
    return m


def block_network():
    """requests·yfinance를 접속 불가 가짜로 바꿈 (screener·backtest·extras를 import하기 전에 불러야 확실함)"""
    sys.modules["requests"] = _fake_module("requests")
    sys.modules["yfinance"] = _fake_module("yfinance")
    import urllib.request
    urllib.request.urlopen = _blocked


# ---------------- 가짜 주봉 ----------------
END = pd.Timestamp("2026-11-30")        # 고정된 마지막 주 (월요일) → 날짜가 바뀌어도 결과가 같음
N_WEEKS = 520                           # 약 10년


def _seed(t):
    return zlib.crc32(t.encode("utf-8"))


def _cycle_returns(rng, n, up=0.013, down=-0.012, lens=None):
    """베이스 → 상승 → 천장 → 하락을 반복하는 주간 수익률과 '상승 시작 주' 표시"""
    lens = lens or dict(base=(18, 40), adv=(20, 55), top=(8, 18), dec=(12, 30))
    drift = {"base": 0.0, "adv": up, "top": 0.0, "dec": down}
    vol = {"base": 0.022, "adv": 0.03, "top": 0.03, "dec": 0.035}
    r, start = np.zeros(n), np.zeros(n, bool)
    i, phase = 0, ["base", "adv", "top", "dec"][int(rng.integers(0, 4))]
    order = ["base", "adv", "top", "dec"]
    while i < n:
        L = int(rng.integers(*lens[phase]))
        j = min(n, i + L)
        r[i:j] = drift[phase] + rng.normal(0, vol[phase], j - i)
        if phase == "adv":
            start[i:min(j, i + 2)] = True
        i, phase = j, order[(order.index(phase) + 1) % 4]
    return r, start


def _ohlcv(rng, close, vol_mult, base_vol=2e6):
    n = len(close)
    prev = np.concatenate([[close[0]], close[:-1]])
    op = prev * (1 + rng.normal(0, 0.006, n))
    hi = np.maximum(op, close) * (1 + np.abs(rng.normal(0, 0.012, n)))
    lo = np.minimum(op, close) * (1 - np.abs(rng.normal(0, 0.012, n)))
    v = base_vol * vol_mult * np.exp(rng.normal(0, 0.25, n))
    return op, hi, lo, v


def make_frame(t, n=N_WEEKS, end=END):
    rng = np.random.default_rng(_seed(t))
    idx = pd.date_range(end=end, periods=n, freq="W-MON")
    if t.startswith("^") or t in ("SPY", "QQQ", "VOO", "QLD", "TQQQ", "IEF", "HYG"):
        # 지수: 대체로 상승, 중간에 약세장 두 번 (시장 3·4단계도 거치게), 마지막 1년은 상승 (시장 2단계)
        r = 0.003 + rng.normal(0, 0.018, n)
        r[n - 330:n - 280] -= 0.013
        r[n - 170:n - 140] -= 0.01
        r[n - 52:] = 0.004 + rng.normal(0, 0.012, 52)
        st = np.zeros(n, bool)
        p0 = 3000.0 if t.startswith("^") else 200.0
    elif "=" in t:
        r, st = rng.normal(0, 0.01, n), np.zeros(n, bool)
        p0 = 1300.0
    else:
        r, st = _cycle_returns(rng, n)
        p0 = float(rng.uniform(20, 120))
    if t == "^VIX":
        close = 15 + 10 * np.abs(np.sin(np.arange(n) / 9.0)) + rng.normal(0, 1, n)
    else:
        close = p0 * np.cumprod(1 + r)
    vm = np.where(st, 3.2, 1.0)
    if t == "BRKOUT":
        close, vm = _shape_breakout(rng, close, vm)
    elif t == "DOWNTR":
        close, vm = _shape_downtrend(rng, close, vm)
    op, hi, lo, v = _ohlcv(rng, close, vm)
    if t == "BRKOUT":                 # 베이스 주간 고가를 베이스 상단 +0.5% 밑으로 눌러 둠 → 마지막 주만 돌파
        top = close[-5] * 1.005
        hi[-45:-1] = np.maximum(np.minimum(hi[-45:-1], top), np.maximum(op[-45:-1], close[-45:-1]))
        op[-1] = min(op[-1], top)
    return pd.DataFrame({"Open": op, "High": hi, "Low": lo, "Close": close, "Volume": v}, index=idx)


def _shape_breakout(rng, close, vm):
    """끝에서 100주: 천장권 횡보 30주 → 하락(약 -35%) 25주 → 평평한 베이스 44주 → 마지막 주 거래량 3.5배 돌파"""
    c = close.copy()
    n = len(c)
    k0 = n - 100
    p = c[k0]
    seg = []
    for _ in range(30):
        p *= 1 + rng.normal(0.0, 0.015); seg.append(p)
    for _ in range(25):
        p *= 1 - 0.017 + rng.normal(0, 0.01); seg.append(p)
    lvl = p
    for _ in range(44):
        seg.append(lvl * (1 + rng.uniform(-0.04, 0.03)))
    c[k0:n - 1] = seg
    c[n - 5] = lvl * 1.035              # 베이스 상단 (최근 26주 안에 둠)
    c[-1] = lvl * 1.035 * 1.05           # 베이스 상단 +5% 종가로 돌파
    vm = vm.copy()
    vm[k0:] = 1.0
    vm[-1] = 3.5
    return c, vm


def _shape_downtrend(rng, close, vm):
    """끝에서 70주: 꾸준히 하락 (주당 -1.2%)"""
    c = close.copy()
    n = len(c)
    k0 = n - 70
    p = c[k0]
    for i in range(k0, n):
        p *= 1 - 0.012 + rng.normal(0, 0.012)
        c[i] = p
    vm = vm.copy()
    vm[k0:] = 1.0
    return c, vm


def fetch(tickers, years=None):
    """screener.fetch_weekly 대신 쓰는 가짜 다운로드"""
    return {t: make_frame(t) for t in dict.fromkeys(tickers)}


# ---------------- 가짜 종목 목록 (load_universe 결과와 같은 모양) ----------------
SECTORS = ["Information Technology", "Health Care", "Industrials", "Financials", "Consumer Discretionary",
           "Communication Services", "Consumer Staples", "Utilities", "Energy", "Materials", "Real Estate"]


def universe(n_random=22):
    uni = {}

    def add(t, sector, cap="대형", src="sp500", mine=False, mcap=5e10):
        uni[t] = dict(name=f"{t} Inc", sector=sector, bench="us", cap=cap, src=src, mcap=mcap, industry="",
                      themes=[], **({"mine": True} if mine else {}))
    add("BRKOUT", "Information Technology")
    add("DOWNTR", "Health Care")
    for i in range(n_random):
        cap = "소형" if i % 7 == 6 else "중형" if i % 3 == 2 else "대형"
        add(f"T{i:02d}X", SECTORS[i % len(SECTORS)], cap=cap, src="r2000" if cap == "소형" else "sp500",
            mcap=1e9 if cap == "소형" else 5e10)
    add("MINE1", "Industrials", mine=True)
    return uni
