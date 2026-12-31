# -*- coding: utf-8 -*-
"""
빠른 자동 점검 (약 1~2분, 인터넷 필요 없음)
긴 백테스트(40~70분)를 돌리기 전에 '코드가 망가졌는지'만 빨리 확인합니다. 전략·점수 규칙은 바꾸지 않습니다.

실행:  python tests/run_checks.py            (전체, 약 1~2분)
       python tests/run_checks.py --fast     (백테스트 끝까지 돌려 보기는 건너뜀, 약 20초)

점검 내용
  1. 문법     : 모든 .py 파일 컴파일, app.js·sw.js 문법(node가 있으면), JSON 파일 읽기
  2. 중복     : 같은 파일 안에 같은 이름의 함수가 두 번 정의됐는지, 30줄 넘게 똑같은 덩어리가 두 번 있는지,
                dict 안에 같은 키가 두 번 있는지 (뒤의 것이 앞의 것을 조용히 덮어씀)
  3. 종목 목록 : universe/*.csv + my_tickers.txt가 제대로 읽히는지
  4. 스크리너 : 가짜 주봉으로 점수 계산 → 점수 0~100, 항목별 상한, 3·4단계 상한 30, 시장 4단계 상한 50,
                손절가 < 현재가, 일부러 만든 1→2단계 돌파는 80점+ 돌파 신호, 하락 종목은 4단계·신호 없음
  5. 미래 보기 : 지표가 그 주까지의 데이터만 쓰는지 (앞부분만 잘라 계산한 값 = 전체로 계산한 값)
  6. 앱 데이터 : build_site로 summary.json·종목 파일을 임시 폴더에 만들고 모양 확인,
                앱(app.js stageW)이 계산한 단계·라벨이 파이썬(screener.classify)과 같은지,
                환율 파일(fx.json) 모양과 앱 차트가 그 데이터로 그려지는지
  7. 백테스트 : backtest.main을 가짜 데이터로 끝까지 실행 → 연구 함수 중 오류로 '실패'한 것이 없는지, 리포트가 생기는지
                oos_study(기간 나눠 검증)도 끝까지 실행 → 규칙 끄기용 점수가 실제 점수와 같은지
"""
import argparse, ast, contextlib, glob, hashlib, io, json, math, os, re, shutil, subprocess, sys, tempfile, time, traceback, warnings

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import fixtures as F           # noqa: E402

F.block_network()               # screener 등을 import하기 전에 인터넷 차단

RESULTS = []                    # (구역, 이름, 통과?, 설명, 초)


class CheckFail(AssertionError):
    pass


def check(cond, msg):
    if not cond:
        raise CheckFail(msg)


def run(section, name, fn):
    t0 = time.time()
    try:
        note = fn() or ""
        ok = True
    except CheckFail as e:
        ok, note = False, str(e)
    except Exception:
        ok, note = False, "오류로 멈춤:\n" + traceback.format_exc(limit=6)
    dt_ = time.time() - t0
    RESULTS.append((section, name, ok, note, dt_))
    mark = "통과" if ok else "실패"
    print(f"[{mark}] {section} · {name} ({dt_:.1f}초)" + (f" — {note}" if note and ok else ""))
    if not ok:
        for line in str(note).splitlines():
            print("        " + line)
    return ok


def py_files():
    return sorted(glob.glob(os.path.join(ROOT, "*.py")) + glob.glob(os.path.join(HERE, "*.py")))


# ---------------- 1. 문법 ----------------
def c_compile():
    bad = []
    for p in py_files():
        try:
            with open(p, encoding="utf-8") as fh:
                compile(fh.read(), p, "exec")
        except SyntaxError as e:
            bad.append(f"{os.path.basename(p)}:{e.lineno} {e.msg}")
    check(not bad, "문법 오류: " + "; ".join(bad))
    return f"{len(py_files())}개 파일"


def c_json():
    files = sorted(glob.glob(os.path.join(ROOT, "docs", "*.json")) + glob.glob(os.path.join(ROOT, "docs", "*.webmanifest")))
    bad = []
    for p in files:
        try:
            with open(p, encoding="utf-8") as fh:
                json.load(fh)
        except Exception as e:
            bad.append(f"{os.path.basename(p)}: {e}")
    check(not bad, "JSON 읽기 실패: " + "; ".join(bad))
    b = json.load(open(os.path.join(ROOT, "docs", "baskets.json"), encoding="utf-8"))
    bs = b.get("baskets") or []
    check(bs and all(x.get("tickers") for x in bs), "baskets.json에 종목이 빈 바구니가 있습니다")
    ids = [x.get("id") for x in bs if "id" in x]
    check(len(ids) == len(set(ids)), "baskets.json에 같은 id가 두 번 있습니다")
    return f"{len(files)}개 파일 · 바구니 {len(bs)}개"


def c_js():
    node = shutil.which("node")
    if not node:
        return "건너뜀 (node 없음)"
    bad = []
    for p in (os.path.join(ROOT, "docs", "app.js"), os.path.join(ROOT, "docs", "sw.js")):
        r = subprocess.run([node, "--check", p], capture_output=True, text=True)
        if r.returncode:
            bad.append(os.path.basename(p) + ": " + (r.stderr.strip().splitlines() or ["?"])[-1])
    check(not bad, "자바스크립트 문법 오류: " + "; ".join(bad))
    return "app.js · sw.js"


# ---------------- 2. 중복 ----------------
def c_dup_defs():
    bad = []
    for p in py_files():
        tree = ast.parse(open(p, encoding="utf-8").read())
        seen = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name in seen:
                    bad.append(f"{os.path.basename(p)}: {node.name} ({seen[node.name]}줄, {node.lineno}줄)")
                seen.setdefault(node.name, node.lineno)
    js = open(os.path.join(ROOT, "docs", "app.js"), encoding="utf-8").read()
    seen = {}
    for m in re.finditer(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M):
        ln = js.count("\n", 0, m.start()) + 1
        if m.group(1) in seen:
            bad.append(f"app.js: {m.group(1)} ({seen[m.group(1)]}줄, {ln}줄)")
        seen.setdefault(m.group(1), ln)
    check(not bad, "같은 이름의 함수가 두 번 정의됨 (뒤의 것만 쓰임): " + "; ".join(bad))


def c_dup_blocks(win=30):
    bad = []
    for p in py_files() + [os.path.join(ROOT, "docs", "app.js")]:
        lines = [(i + 1, ln.strip()) for i, ln in enumerate(open(p, encoding="utf-8").read().splitlines())]
        lines = [(i, s) for i, s in lines if s and not s.startswith(("#", "//"))]
        seen, last = {}, -10**9
        for k in range(len(lines) - win + 1):
            h = hashlib.md5("\n".join(s for _, s in lines[k:k + win]).encode()).hexdigest()
            if h in seen and lines[k][0] > last + win:
                bad.append(f"{os.path.basename(p)}: {seen[h]}줄 ≈ {lines[k][0]}줄")
                last = lines[k][0]
            seen.setdefault(h, lines[k][0])
    check(not bad, f"{win}줄 넘게 똑같은 코드 덩어리가 두 번 있음 (복사·붙여넣기 중복 의심): " + "; ".join(bad[:10]))


def c_dup_keys():
    bad = []
    for p in py_files():
        tree = ast.parse(open(p, encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
                d = sorted({k for k in keys if keys.count(k) > 1}, key=str)
                if d:
                    bad.append(f"{os.path.basename(p)}:{node.lineno} {d}")
    check(not bad, "dict 안에 같은 키가 두 번 (앞의 값이 조용히 무시됨): " + "; ".join(bad))


# ---------------- 3. 종목 목록 ----------------
def c_universe():
    import screener as S
    with contextlib.redirect_stdout(io.StringIO()):
        uni = S.load_universe()
    check(len(uni) > 1000, f"종목 수가 너무 적습니다: {len(uni)}")
    bad = [t for t, v in uni.items() if v.get("bench") not in ("us", "ks", "kq") or not v.get("cap")]
    check(not bad, f"bench·cap이 빈 종목: {bad[:10]}")
    caps = {v["cap"] for v in uni.values()}
    check(caps <= set(S.CAP_ORDER) | {"기타"}, f"모르는 크기 구분: {caps}")
    mine = [t for t, v in uni.items() if v.get("mine")]
    check(mine, "my_tickers.txt 종목이 하나도 없습니다")
    nosec = sum(1 for v in uni.values() if v.get("bench") == "us" and not v.get("sector"))
    return f"{len(uni)}종목 · 내 종목 {len(mine)} · 업종 빈 미국 종목 {nosec}"


# ---------------- 4·5. 스크리너 ----------------
_R = {}


def compute_fixture():
    if "R" not in _R:
        import screener as S
        S._SEC["ok"] = False               # SEC 공시 확인은 인터넷이 필요 → 끔
        with contextlib.redirect_stdout(io.StringIO()):
            _R["R"] = S.compute(fetch=F.fetch, universe=F.universe())
    return _R["R"]


MAXP = dict(market=10, sector=20, stock=25, volume=25, rs=10, risk=10)


def c_screener_rows():
    R = compute_fixture()
    rows = R["rows"]
    check(len(rows) >= 15, f"계산된 종목이 너무 적음: {len(rows)}")
    errs = []
    for r in rows:
        t, sc, st, bd = r["ticker"], r["score"], r["stage"], r["breakdown"]
        if not (isinstance(sc, (int,)) and 0 <= sc <= 100):
            errs.append(f"{t} 점수 {sc}")
        if st not in (1, 2, 3, 4):
            errs.append(f"{t} 단계 {st}")
        if set(bd) != set(MAXP):
            errs.append(f"{t} 점수 항목 {sorted(bd)}")
        for k, mx in MAXP.items():
            if not (0 <= bd.get(k, 0) <= mx):
                errs.append(f"{t} {k} {bd.get(k)} (상한 {mx})")
        if st in (3, 4) and sc > 30:
            errs.append(f"{t} {st}단계인데 {sc}점 (상한 30)")
        if r["signal"] not in ("", "돌파", "풀백", "베이스 대기"):
            errs.append(f"{t} 모르는 신호 {r['signal']}")
        if r["signal"] in ("돌파", "풀백") and not (r["stop"] and r["stop"] < r["close"]):
            errs.append(f"{t} 손절가 {r['stop']} ≥ 종가 {r['close']}")
        for k in ("close", "ma30", "ext", "rs"):
            v = r.get(k)
            if v is not None and isinstance(v, float) and not math.isfinite(v):
                errs.append(f"{t} {k}={v}")
    sc = [r["score"] for r in rows]
    if sc != sorted(sc, reverse=True):
        errs.append("점수 순으로 정렬되지 않음")
    check(not errs, "; ".join(errs[:15]))
    n = {k: sum(1 for r in rows if r["signal"] == k) for k in ("돌파", "풀백")}
    return f"{len(rows)}종목 · 돌파 {n['돌파']} · 풀백 {n['풀백']}"


def c_designed():
    R = compute_fixture()
    by = {r["ticker"]: r for r in R["rows"]}
    check(R["worst"] == 2, f"가짜 지수 마지막 주가 시장 2단계가 아님: {R['worst']}")
    b = by.get("BRKOUT")
    check(b is not None, "BRKOUT이 결과에 없음")
    check(b["stage"] == 2 and b["stage_label"].startswith("1단계→2단계"), f"BRKOUT 단계 {b['stage']} {b['stage_label']} (1→2단계 돌파여야 함)")
    check(b["signal"] == "돌파", f"BRKOUT 신호 '{b['signal']}' (돌파여야 함)")
    check(b["score"] >= 80, f"BRKOUT {b['score']}점 (시장 2단계·거래량 3.5배 1→2단계 돌파는 80점+여야 함) {b['breakdown']} {b['caps']}")
    d = by.get("DOWNTR")
    check(d is not None and d["stage"] == 4 and d["signal"] == "" and d["score"] <= 30,
          f"DOWNTR: {d and (d['stage'], d['signal'], d['score'])} (4단계·신호 없음·30점 이하여야 함)")
    return f"BRKOUT {b['score']}점 돌파 · DOWNTR {d['score']}점 4단계"


def c_score_rules():
    import screener as S
    R = compute_fixture()
    s = dict(next(r for r in R["rows"] if r["ticker"] == "BRKOUT"))
    sig = S.signal_v2(s)
    s2 = S.score_v2(s, 2, 2, 6.0, sig)[0]
    s3 = S.score_v2(s, 3, 2, 6.0, sig)[0]
    s4 = S.score_v2(s, 4, 2, 6.0, sig)[0]
    check(s4 <= 50, f"시장 4단계인데 {s4}점 (상한 50)")
    check(s3 == s2 - 7 - 10, f"시장 3단계: {s3}점, 2단계 {s2}점 → 시장 점수 -7, 3단계 -10이어야 함")
    sec4 = S.score_v2(s, 2, 4, None, sig)[0]
    check(sec4 <= 40, f"업종 4단계인데 {sec4}점 (상한 40)")
    hot = dict(s, ext=25.0)
    check(any("이격 20%" in c for c in S.score_v2(hot, 2, 2, 6.0, "")[2]), "이격 25%인데 '이격 20%+ -10' 감점이 없음")
    pb = dict(s, pbv=1.5)
    a, b_ = S.score_v2(dict(s, pbv=1.0), 2, 2, 6.0, "풀백")[0], S.score_v2(pb, 2, 2, 6.0, "풀백")[0]
    check(a - b_ == S.CFG["pb_heavy_pen"], f"풀백 거래량 1.5배 감점: {a}→{b_} (-{S.CFG['pb_heavy_pen']}이어야 함)")
    st = S.entry_stop(s, "돌파", 100.0)
    check(abs(st - 100 * (1 - S.CFG["breakout_stop_pct"] / 100)) < 1e-9, f"돌파 손절 {st} (매수가 -{S.CFG['breakout_stop_pct']}%여야 함)")
    return f"시장 2·3·4단계 {s2}·{s3}·{s4}점"


def c_lookahead():
    import screener as S
    import numpy as np
    import pandas as pd
    bad = {}
    tickers = ["BRKOUT", "T03X", "T07X", "T13X", "^GSPC"]
    for t in tickers:
        df = F.make_frame(t)
        full = S.indicators(df)
        for k in (260, 380, len(df) - 7):
            part = S.indicators(df.iloc[:k])
            a, b = full.iloc[:k], part
            for col in a.columns:
                x, y = pd.to_numeric(a[col], errors="coerce").values.astype(float), pd.to_numeric(b[col], errors="coerce").values.astype(float)
                same = np.isclose(x, y, rtol=1e-7, atol=1e-9, equal_nan=True)
                if not same.all():
                    i = int(np.argmin(same))
                    bad.setdefault(col, f"{t} {a.index[i].date()}: 전체 {x[i]:.4g} vs 잘라서 {y[i]:.4g}")
    check(not bad, "미래 데이터를 쓰는 지표 (그 주까지만 잘라 계산한 값과 다름): " + "; ".join(f"{k} ({v})" for k, v in bad.items()))
    return f"{len(tickers)}종목 × 3시점 × 지표 전부"


# ---------------- 6. 앱 데이터 ----------------
def c_site():
    import build_site as B
    import screener as S
    S._SEC["ok"] = False
    tmp = tempfile.mkdtemp(prefix="checks_site_")
    old = (B.DATA, B.TDIR, B.load_baskets)
    B.DATA, B.TDIR = tmp, os.path.join(tmp, "t")
    bs = old[2]()
    check(bs, "baskets.json에서 바구니를 못 읽음")
    B.load_baskets = lambda: bs[:4]          # 바구니 4개만 (전부 넣으면 종목이 300개 넘어 느려짐)
    log = io.StringIO()
    try:
        with contextlib.redirect_stdout(log):
            B.main(fetch=F.fetch, universe=F.universe())
    finally:
        B.DATA, B.TDIR, B.load_baskets = old
    out = log.getvalue()
    check("바구니 계산 실패" not in out, "바구니 계산 실패:\n" + "\n".join(l for l in out.splitlines() if "바구니" in l))
    bad_extra = [l for l in out.splitlines() if "참고 정보 만들기 실패" in l]      # 인터넷 차단 때문이 아니라 코드 오류로 멈춘 경우
    check(not bad_extra, "\n".join(bad_extra))
    sm = json.load(open(os.path.join(tmp, "summary.json"), encoding="utf-8"))
    for k in ("market", "worst", "sectors", "candidates", "baskets", "index", "counts", "breadth", "exitSig", "fear"):
        check(k in sm, f"summary.json에 '{k}'가 없음")
    check(sm["baskets"], "바구니가 하나도 계산되지 않음")
    files = {os.path.basename(p)[:-5] for p in glob.glob(os.path.join(tmp, "t", "*.json"))}
    miss = [x["f"] for x in sm["index"] if x["f"] not in files]
    check(not miss, f"index에는 있는데 종목 파일이 없음: {miss[:10]}")
    errs, n_w = [], 0
    for x in sm["index"]:
        td = json.load(open(os.path.join(tmp, "t", x["f"] + ".json"), encoding="utf-8"))
        w = td.get("w") or []
        n_w += 1
        if not w or any(len(row) != 8 for row in w):
            errs.append(f"{x['t']} 주봉 칸 수")
        if any(row[0] >= nx[0] for row, nx in zip(w, w[1:])):
            errs.append(f"{x['t']} 날짜 순서")
        if td.get("bkStatus", "").startswith(("돌파선 되돌림", "돌파함 · 되돌림")) and td.get("bkLine"):
            want = round(td["bkLine"] * 1.005 * (1 - S.CFG["breakout_stop_pct"] / 100), 2)
            got = td.get("bkStop") or 0
            if (abs(got - want) > 0.02) if not td.get("small") else (got > want + 0.02):   # 소형주는 ATR×2까지 더 넓힘
                errs.append(f"{x['t']} 되돌림 손절 {got} (돌파선×1.005×0.95 = {want}이어야 함)")
        if td.get("bkBuy") and td.get("bkStop") and not td["bkStop"] < td["bkBuy"]:
            errs.append(f"{x['t']} 돌파 손절 {td['bkStop']} ≥ 매수가 {td['bkBuy']}")
    for c in sm["candidates"]:
        if not (c.get("signal") or (c.get("score") or 0) >= 65):
            errs.append(f"후보 {c['t']}: 신호도 없고 65점 미만")
    check(not errs, "; ".join(errs[:15]))
    _R["site"] = tmp
    return f"종목 파일 {n_w}개 · 후보 {len(sm['candidates'])} · 바구니 {len(sm['baskets'])}"


def c_fx():
    """환율 화면: build_site가 만든 data/fx.json 모양 + 앱 drawChart가 그 데이터로 거래량·RS 없이 그려지는지"""
    import pandas as pd
    import build_site as B
    tmp = _R.get("site")
    check(tmp, "앱 데이터 만들기가 먼저 통과해야 함")
    sm = json.load(open(os.path.join(tmp, "summary.json"), encoding="utf-8"))
    p = os.path.join(tmp, "fx.json")
    check(os.path.exists(p), "fx.json이 만들어지지 않음 (환율 KRW=X는 가짜 데이터에 있음)")
    fx = json.load(open(p, encoding="utf-8"))
    w = fx.get("w") or []
    check(len(w) >= 52, f"환율 주봉이 너무 짧음 ({len(w)}주)")
    check(all(len(r) == 8 for r in w), "환율 주봉 칸 수가 8이 아님 (종목 파일과 같은 모양이어야 앱 차트가 그림)")
    check(all(a[0] < b[0] for a, b in zip(w, w[1:])), "환율 주봉 날짜 순서")
    check(all(r[3] <= min(r[1], r[4]) <= max(r[1], r[4]) <= r[2] for r in w), "환율 고가·저가가 시가·종가를 감싸지 않음")
    check(sm.get("fx") and abs(fx["close"] - sm["fx"]) < 0.06, f"fx.json 종가 {fx.get('close')} ≠ summary.fx {sm.get('fx')}")
    check(fx.get("date") == w[-1][0] == sm.get("fxDate"), "환율 날짜가 서로 다름")
    check(fx.get("w1") is not None and sm.get("fxW1") == fx["w1"], "1주 변화율이 없거나 summary와 다름")
    check(fx["lo52"] <= fx["close"] <= fx["hi52"], "52주 최고·최저 사이에 현재 환율이 없음")
    want = round((w[-1][4] / w[-2][4] - 1) * 100, 1)
    check(abs(fx["w1"] - want) <= 0.11, f"1주 변화율 {fx['w1']} vs 주봉으로 계산 {want}")
    # 튀는 고가·저가 잘라 내기
    idx = pd.date_range(end="2026-12-14", periods=40, freq="W-MON")
    df = pd.DataFrame({"Open": 1400.0, "High": 1410.0, "Low": 1390.0, "Close": 1405.0, "Volume": 0}, index=idx)
    df.iloc[10, df.columns.get_loc("High")] = 9999.0
    df.iloc[11, df.columns.get_loc("Low")] = 1.0
    out = B.fx_payload(df)["w"]
    check(out[10][2] <= 1405 * 1.04 + 0.01 and out[11][3] >= 1400 * 0.96 - 0.01, f"튀는 값이 안 잘림: {out[10]} {out[11]}")
    # 앱 drawChart로 그려 보기 (node)
    node = shutil.which("node")
    if not node:
        return f"{len(w)}주 · 차트 그리기는 건너뜀 (node 없음)"
    js = open(os.path.join(ROOT, "docs", "app.js"), encoding="utf-8").read()
    parts = []
    for pat, fl in ((r"^const (\$|esc|num|fmt|pct|sgn) = .*$", 0), (r"^const W = .*$", 0), (r"^const isRt = .*$", 0),
                    (r"^const CHART_MIN = .*$", 0), (r"^function chartWin\(td, view\) \{.*?^\}", re.S), (r"^function drawChart\(box, td, view\) \{.*?^\}", re.S)):
        ms = list(re.finditer(pat, js, re.M | fl))
        check(ms, f"app.js에서 '{pat[:24]}'을 못 찾음 (이름이 바뀌었으면 이 점검도 고쳐야 함)")
        parts += [m.group(0) for m in ms]
    prog = "\n".join(parts) + r"""
const td = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const el = { setAttribute() { } }, info = {};
const box = { clientWidth: 360, innerHTML: "", querySelector: () => el, parentElement: { querySelector: () => info } };
const out = [];
for (const n of [26, 52, 156]) { drawChart(box, td, { n, end: null }); out.push([box.innerHTML, info.innerHTML]); }
console.log(JSON.stringify(out));"""
    jsf = os.path.join(tmp, "fxchart.js")
    open(jsf, "w", encoding="utf-8").write(prog)
    r = subprocess.run([node, jsf], input=json.dumps(fx), capture_output=True, text=True)
    check(r.returncode == 0, "환율 차트 그리기 node 오류: " + r.stderr[:600])
    for svg, inf in json.loads(r.stdout):
        check(svg.startswith("<svg") and "<polyline" in svg, "환율 차트에 30주선이 없음")
        check("NaN" not in svg and "Infinity" not in svg, "환율 차트 좌표에 NaN")
        check("맨스필드 RS" not in svg and "RS" not in inf and "거래량" not in inf, "환율 차트에 RS·거래량이 나옴")
        check("종가" in inf, "환율 차트 정보 줄이 비어 있음")
    return f"{len(w)}주 · 현재 {fx['close']} · 1주 {fx['w1']}% · 차트 3가지 기간 그림"


def c_app_parity():
    """앱(app.js stageW)이 휴대폰에서 계산하는 단계·라벨 = 파이썬 screener.classify"""
    node = shutil.which("node")
    if not node:
        return "건너뜀 (node 없음)"
    tmp = _R.get("site")
    check(tmp, "앱 데이터 만들기가 먼저 통과해야 함")
    js = open(os.path.join(ROOT, "docs", "app.js"), encoding="utf-8").read()
    parts = []
    for pat, fl in ((r"^const W = .*$", 0), (r"^const FLAT = .*$", 0), (r"^const sma = .*$", 0), (r"^function stageW\(w\) \{.*?^\}", re.S)):
        m = re.search(pat, js, re.M | fl)
        check(m, f"app.js에서 '{pat[:20]}'을 못 찾음 (이름이 바뀌었으면 이 점검도 고쳐야 함)")
        parts.append(m.group(0))
    cases = []
    sm = json.load(open(os.path.join(tmp, "summary.json"), encoding="utf-8"))
    for x in sm["index"]:
        td = json.load(open(os.path.join(tmp, "t", x["f"] + ".json"), encoding="utf-8"))
        if td.get("stage") and td.get("w"):
            cases.append(dict(t=x["t"], stage=td["stage"], label=td["label"], w=td["w"]))
    prog = "\n".join(parts) + "\nconst cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n" \
        "console.log(JSON.stringify(cases.map(c => { const r = stageW(c.w); return r ? [r.stage, r.label] : null; })));"
    jsf = os.path.join(tmp, "parity.js")
    open(jsf, "w", encoding="utf-8").write(prog)
    r = subprocess.run([node, jsf], input=json.dumps(cases), capture_output=True, text=True)
    check(r.returncode == 0, "node 실행 오류: " + r.stderr[:600])
    got = json.loads(r.stdout)
    bad = [f"{c['t']}: 파이썬 {c['stage']} '{c['label']}' vs 앱 {g}" for c, g in zip(cases, got)
           if not g or g[0] != c["stage"] or g[1] != c["label"]]
    check(not bad, f"{len(bad)}/{len(cases)}종목 다름: " + "; ".join(bad[:8]))
    return f"{len(cases)}종목 단계·라벨 일치"


def c_pine():
    """트레이딩뷰 지표(tradingview/weinstein_app.pine)를 옮긴 pine_mirror.py = 앱 계산"""
    import check_pine
    return check_pine.run(check)


def c_forward():
    """실제 성적 기록 (forward.py): 쌓기만 하는지, 결과 계산이 맞는지, 미래 데이터를 안 쓰는지"""
    import check_forward
    tmp = _R.get("site")
    check(tmp, "앱 데이터 만들기가 먼저 통과해야 함")
    with contextlib.redirect_stdout(io.StringIO()):
        return check_forward.run(json.load(open(os.path.join(tmp, "summary.json"), encoding="utf-8")), check)


# ---------------- 7. 백테스트 ----------------
FAIL_RE = re.compile(r"실패(:| \[[^\]]*\]:| \([^)]*\):)|Traceback")


def c_backtest():
    import screener as S
    S._SEC["ok"] = False
    import backtest as BT
    tmp = tempfile.mkdtemp(prefix="checks_bt_")
    old = S.OUT
    S.OUT = tmp
    log = io.StringIO()
    try:
        with contextlib.redirect_stdout(log), warnings.catch_warnings():
            warnings.simplefilter("ignore")      # 가짜 데이터라 빈 표에서 나는 numpy 경고는 숨김
            BT.main(["--start", "2020-01-01", "--no-open"], fetch=F.fetch, universe=F.universe())
    finally:
        S.OUT = old
    out = log.getvalue()
    open(os.path.join(tmp, "log.txt"), "w", encoding="utf-8").write(out)
    bad = [l.strip() for l in out.splitlines() if FAIL_RE.search(l) and F.OFFLINE not in l]
    check(not bad, f"연구 함수 {len(bad)}개가 오류로 실패 (실제 백테스트에서는 이 표가 조용히 빠짐):\n" + "\n".join(bad[:20])
          + f"\n(전체 출력: {os.path.join(tmp, 'log.txt')})")
    rep = glob.glob(os.path.join(tmp, "backtest_*.html"))
    check(rep, "리포트 HTML이 만들어지지 않음")
    html = open(rep[0], encoding="utf-8").read()
    check(len(html) > 20000, f"리포트가 너무 짧음 ({len(html)}자)")
    check("NaN%" not in html.replace("–", ""), "리포트에 'NaN%'가 보임")
    sig = glob.glob(os.path.join(tmp, "backtest_signals_*.csv"))
    check(sig, "신호 CSV가 없음")
    m = re.search(r"완료 · 전략 연평균 ([-\d.]+)% · SPY ([-\d.]+)% · 거래 (\d+)건", out)
    check(m, "마지막 '완료' 줄이 없음")
    shutil.rmtree(tmp, ignore_errors=True)
    return f"연구 함수 오류 없음 · 거래 {m.group(3)}건 (가짜 데이터라 수익률은 의미 없음)"


def c_oos():
    import screener as S
    S._SEC["ok"] = False
    import oos_study as O
    tmp = tempfile.mkdtemp(prefix="checks_oos_")
    log = io.StringIO()
    with contextlib.redirect_stdout(log), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        r = O.main(["--start", "2018-01-01", "--insample-from", "2020-01-01", "--periods", "2018-01-01,2020-01-01,2022-01-01,2024-01-01",
                    "--shakes", "1", "--out", os.path.join(tmp, "oos.md")], fetch=F.fetch, universe=F.universe())
    check(r["match"] >= 99, f"규칙 끄기용 점수 다시 만들기가 실제 점수와 {r['match']:.1f}%만 일치 (backtest.build_frames의 q_ 열이나 점수 계산이 바뀌었는지 확인)")
    md = open(r["path"], encoding="utf-8").read()
    check("## 4." in md and "## 6." in md and "NaN" not in md, "기간 검증 보고서 모양이 이상함")
    shutil.rmtree(tmp, ignore_errors=True)
    return f"규칙 {len(r['verdicts'])}개 기간별 비교 · 점수 일치 {r['match']:.0f}%"


def c_tree():
    """조건 조합 찾기(tree_study): 가짜 데이터로 끝까지 실행"""
    import screener as S
    S._SEC["ok"] = False
    import tree_study as T
    tmp = tempfile.mkdtemp(prefix="checks_tree_")
    log = io.StringIO()
    with contextlib.redirect_stdout(log), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        r = T.main(["--start", "2018-01-01", "--insample-from", "2020-01-01", "--periods", "2018-01-01,2020-01-01,2022-01-01,2024-01-01",
                    "--floor", "50", "--min-score", "60", "--min-leaf", "10", "--nulls", "3", "--shakes", "1", "--out", os.path.join(tmp, "tree.md")],
                   fetch=F.fetch, universe=F.universe())
    md = open(r["path"], encoding="utf-8").read()
    check(r["n"] > 50 and r["leaves"] >= 2, f"조건표·나무가 너무 작음: 신호 {r['n']}개, 잎 {r['leaves']}개")
    check("## 4." in md and "NaN" not in md and "nan" not in md, "조건 조합 보고서 모양이 이상함")
    shutil.rmtree(tmp, ignore_errors=True)
    return f"신호 {r['n']}개 · 잎 {r['leaves']}개 · 계좌 시험 후보 {r['cands']}개"


def c_pit_members():
    """S&P500 과거 구성 종목 기록 읽기 (pit_backtest.py): 티커 바뀜·다른 회사 기간 처리"""
    import pandas as pd
    import pit_backtest as P
    mem = P.load_members()
    check(len(mem) > 800, f"구성 종목 기록이 너무 적음: {len(mem)}")
    bad = [t for t, iv in mem.items() for a, b in iv if b is not None and not a < b]
    check(not bad, f"편입일이 편출일보다 늦은 구간: {bad[:10]}")
    on = P.members_on(mem, pd.Timestamp("2015-06-01"))
    check(480 <= len(on) <= 520, f"2015-06-01 구성 종목 수 {len(on)} (약 500이어야 함)")
    check(P.member_mask(mem.get("META"), [pd.Timestamp("2015-01-05")])[0], "FB→META 이어 붙이기가 안 됨")
    check(not P.member_mask(mem.get("IR"), [pd.Timestamp("2018-01-01")])[0], "2020년 전 IR(옛 잉가솔랜드)이 지금 IR로 남아 있음")
    check(P.member_mask(mem.get("TT"), [pd.Timestamp("2018-01-01")])[0], "옛 IR이 TT로 옮겨지지 않음")
    check("CCU" not in mem or not any(P.member_mask(mem["CCU"], [pd.Timestamp("2005-01-03")])), "다른 회사 기간(CCU)이 빠지지 않음")
    return f"{len(mem)}종목 · 2015-06-01 구성 종목 {len(on)}"


def c_pit_run():
    """pit_backtest.main을 가짜 데이터로 끝까지 실행 (A~D 네 범위 × 두 규칙)"""
    import pandas as pd
    import screener as S
    S._SEC["ok"] = False
    import pit_backtest as P
    uni = F.universe()
    mem = {t: [(pd.Timestamp("2000-01-01"), None)] for t in list(uni)[:10]}
    mem["OLD1X"] = [(pd.Timestamp("2015-01-01"), pd.Timestamp("2022-06-01"))]
    mem["T05X"] = [(pd.Timestamp("2010-01-01"), pd.Timestamp("2022-01-01"))]
    tmp = tempfile.mkdtemp(prefix="checks_pit_")
    log = io.StringIO()
    with contextlib.redirect_stdout(log), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        r = P.main(["--start", "2020-01-01", "--out", os.path.join(tmp, "pit.md")], fetch=F.fetch, universe=uni, members=mem)
    check(len(r["res"]) == 8, f"결과 줄 수 {len(r['res'])} (8이어야 함)")
    check(all(x["c"] for x in r["res"]), "수익률을 못 낸 범위가 있음")
    md = open(os.path.join(tmp, "pit.md"), encoding="utf-8").read()
    check("| C. 그때 S&P500" in md and "nan" not in md.lower(), "결과 표 모양이 이상함")
    shutil.rmtree(tmp, ignore_errors=True)
    return "A~D 범위 계산됨 (가짜 데이터라 수익률은 의미 없음)"


def c_gap_run():
    """gap_study.main을 가짜 데이터로 끝까지 실행 (갭 구간 표·지정가 기다리기·계좌 비교)"""
    import screener as S
    S._SEC["ok"] = False
    import gap_study as G
    tmp = tempfile.mkdtemp(prefix="checks_gap_")
    log = io.StringIO()
    with contextlib.redirect_stdout(log), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        r = G.main(["--start", "2020-01-01", "--min-score", "60", "--shake", "2", "--out", os.path.join(tmp, "gap.md")],
                   fetch=F.fetch, universe=F.universe())
    check(r["n"] > 0, "금요일 종가 확인 돌파가 하나도 없음")
    check(len(r["P"]) == 8 and all(x["row"]["c"] for x in r["P"]), "계좌 비교 줄이 모자라거나 수익률을 못 냄")
    md = open(os.path.join(tmp, "gap.md"), encoding="utf-8").read()
    check("## 7. 계좌 전체" in md and "nan" not in md.lower(), "결과 표 모양이 이상함")
    shutil.rmtree(tmp, ignore_errors=True)
    return f"돌파 {r['n']}건으로 표 계산됨 (가짜 데이터라 수익률은 의미 없음)"


def c_burst():
    """burst_study.main을 가짜 데이터로 끝까지 실행 (30주선 급등 돌파 표·계좌 비교)"""
    import screener as S
    S._SEC["ok"] = False
    import burst_study as U
    tmp = tempfile.mkdtemp(prefix="checks_burst_")
    log = io.StringIO()
    with contextlib.redirect_stdout(log), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        r = U.main(["--start", "2020-01-01", "--min-score", "60", "--shake", "2", "--out", os.path.join(tmp, "burst.md")],
                   fetch=F.fetch, universe=F.universe())
    check(r["n"] > 0, "30주선 상향 돌파가 하나도 없음")
    check(len(r["P"]) == 8 and all(x["row"]["c"] for x in r["P"]), "계좌 비교 줄이 모자라거나 수익률을 못 냄")
    md = open(os.path.join(tmp, "burst.md"), encoding="utf-8").read()
    check("## 4. 계좌 전체" in md and "nan" not in md.lower(), "결과 표 모양이 이상함")
    shutil.rmtree(tmp, ignore_errors=True)
    return f"상향 돌파 {r['n']}건 · 급등 {r['big']}건 (가짜 데이터라 수익률은 의미 없음)"


def c_small_earn():
    """small_earn_study.main을 가짜 데이터·가짜 SEC 실적으로 끝까지 실행 (그때 소형·실적 조건·계좌 비교)"""
    import numpy as np
    import pandas as pd
    import screener as S
    S._SEC["ok"] = False
    import small_earn_study as SE
    uni = F.universe()
    rng = np.random.default_rng(7)
    facts = {}
    for t in uni:
        eps, rev = [], []
        for e in pd.date_range("2017-03-31", "2026-09-30", freq="QE"):
            s = (e - pd.offsets.QuarterBegin(startingMonth=1)).normalize()
            if s >= e:
                s = s - pd.offsets.QuarterBegin(startingMonth=1)
            filed = (e + pd.Timedelta(days=40)).strftime("%Y-%m-%d")
            v = float(rng.normal(0.5, 0.4))
            eps.append(dict(start=s.strftime("%Y-%m-%d"), end=e.strftime("%Y-%m-%d"), val=v, filed=filed, form="10-Q"))
            rev.append(dict(start=s.strftime("%Y-%m-%d"), end=e.strftime("%Y-%m-%d"), val=abs(v) * 1e8 + 1e7, filed=filed, form="10-Q"))
        facts[t] = {"facts": {"us-gaap": {"EarningsPerShareDiluted": {"units": {"USD/shares": eps}}, "Revenues": {"units": {"USD": rev}}}}}
    tmp = tempfile.mkdtemp(prefix="checks_se_")
    log = io.StringIO()
    with contextlib.redirect_stdout(log), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        r = SE.main(["--start", "2018-01-01", "--insample-from", "2020-01-01", "--earn-from", "2020-01-01", "--min-score", "60",
                     "--periods", "2018-01-01,2020-01-01,2022-01-01,2024-01-01", "--shakes", "1", "--out", os.path.join(tmp, "se.md")],
                    fetch=F.fetch, universe=uni, facts=facts)
    check(r["v1"] == 5 and r["v2"] >= 8, f"계좌 비교 줄이 모자람 (질문 1 {r['v1']}, 질문 2 {r['v2']})")
    check(r["has"] > 0, "가짜 실적이 신호에 하나도 붙지 않음")
    md = open(r["path"], encoding="utf-8").read()
    check("## 4." in md and "nan" not in md.lower(), "결과 표 모양이 이상함")
    shutil.rmtree(tmp, ignore_errors=True)
    return f"신호 {r['n']}개 · 실적 붙은 신호 {r['has']}개 (가짜 데이터라 수익률은 의미 없음)"


# ---------------- 실행 ----------------
def main():
    ap = argparse.ArgumentParser(description="빠른 자동 점검")
    ap.add_argument("--fast", action="store_true", help="백테스트 끝까지 돌려 보기는 건너뜀")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    t0 = time.time()
    run("문법", "파이썬 파일 컴파일", c_compile)
    run("문법", "JSON 파일", c_json)
    run("문법", "자바스크립트 (node --check)", c_js)
    run("중복", "같은 이름 함수 두 번", c_dup_defs)
    run("중복", "똑같은 코드 덩어리", c_dup_blocks)
    run("중복", "dict 같은 키 두 번", c_dup_keys)
    run("종목 목록", "universe + my_tickers 읽기", c_universe)
    run("스크리너", "점수·단계 범위", c_screener_rows)
    run("스크리너", "일부러 만든 돌파·하락 종목", c_designed)
    run("스크리너", "점수 규칙 (상한·감점·손절)", c_score_rules)
    run("스크리너", "미래 데이터 안 씀", c_lookahead)
    if run("앱 데이터", "build_site 결과 모양", c_site):
        run("앱 데이터", "앱 단계 계산 = 파이썬", c_app_parity)
        run("앱 데이터", "환율 파일·차트 (#fx)", c_fx)
        run("실제 성적 기록", "금요일 신호 기록·결과 계산", c_forward)
    run("트레이딩뷰", "Pine 지표 계산 = 앱 계산", c_pine)
    run("백테스트", "S&P500 과거 구성 종목 기록", c_pit_members)
    if not a.fast:
        run("백테스트", "가짜 데이터로 끝까지 실행", c_backtest)
        run("백테스트", "기간 나눠 검증 (oos_study)", c_oos)
        run("백테스트", "조건 조합 찾기 (tree_study)", c_tree)
        run("백테스트", "생존 편향 확인(pit_backtest) 끝까지 실행", c_pit_run)
        run("백테스트", "갭 상승 돌파 연구(gap_study) 끝까지 실행", c_gap_run)
        run("백테스트", "30주선 급등 돌파 연구(burst_study) 끝까지 실행", c_burst)
        run("백테스트", "실적 좋은 소형주 연구(small_earn_study) 끝까지 실행", c_small_earn)
    n_bad = sum(1 for r in RESULTS if not r[2])
    print(f"\n{'모두 통과' if not n_bad else f'{n_bad}개 실패'} · {len(RESULTS)}개 점검 · {time.time() - t0:.0f}초")
    sys.exit(1 if n_bad else 0)


if __name__ == "__main__":
    main()
