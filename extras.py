# -*- coding: utf-8 -*-
"""
앱에 붙이는 참고 정보 (build_site.py가 호출, 매매 규칙에는 안 씀)
- 회사 소개: 야후 영어 소개 첫 문장 (한 번 받으면 계속 씀)
- 실적 발표일: 야후 (다음 발표일)
- SEC 공시: 최근 증자 공시(S-3·S-1·424B), 내부자 장내 매수·매도(Form 4)

GitHub Actions는 매번 새로 시작하므로, 지난번에 배포한 data/extra.json을 공개 사이트에서 받아 이어서 씀
(한 번 받은 소개·Form 4 내용은 다시 받지 않음). 시간 한도를 넘기면 남은 종목은 다음 갱신 때.
"""
import concurrent.futures as cf, datetime as dt, json, re, time
import xml.etree.ElementTree as ET

import screener as S

SITE = "https://l91326537-spec.github.io/weinstein/data/extra.json"
RAISE_FORMS = ("S-1", "S-3", "F-1", "F-3", "424B1", "424B3", "424B4", "424B5", "424B7")   # 424B2(대부분 채권·파생결합)·자동 일괄등록(S-3ASR) 제외
RAISE_MAX_MCAP = 10e9        # 증자 경고는 시총 100억 달러 미만만 (대형주의 424B는 대부분 회사채 발행)
RAISE_DAYS, F4_DAYS = 180, 90


def load_prev():
    try:
        import requests
        r = requests.get(SITE, timeout=20)
        if r.ok:
            return r.json()
    except Exception as e:
        print("  지난 참고 정보를 받지 못함(처음부터):", e)
    return {}


def first_sentence(txt, n=220):
    txt = " ".join((txt or "").split())
    if not txt:
        return ""
    m = re.match(r"(.+?[a-z0-9\)]\.)\s+[A-Z]", txt)        # 'Inc.' 같은 줄임말에서 끊기지 않게 소문자·숫자 뒤 마침표
    s = m.group(1) if m else txt
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + "…"


def nasdaq_desc(t):
    """나스닥 회사 소개 (야후가 소개를 안 줄 때)"""
    import requests
    r = requests.get(f"https://api.nasdaq.com/api/company/{t.replace('-', '.')}/company-profile",
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json"}, timeout=15)
    r.raise_for_status()
    d = (r.json() or {}).get("data") or {}
    return first_sentence(((d.get("CompanyDescription") or {}).get("value")) or "")


def yahoo_info(tickers, desc, earn, budget, earn_set=None):
    """영어 소개(없는 종목만)·다음 실적 발표일(earn_set 종목만, None이면 전부)"""
    try:
        import yfinance as yf
    except Exception:
        return
    t0 = time.time()

    errs = {}

    def one(t):
        if time.time() - t0 > budget:
            return t, None, None, True
        d = e = None
        tk = yf.Ticker(t)
        if t not in desc:
            try:
                d = first_sentence((tk.info or {}).get("longBusinessSummary"))
            except Exception as ex:
                errs.setdefault("info", repr(ex)[:160])
            if not d:
                try:
                    d = nasdaq_desc(t)
                except Exception as ex:
                    errs.setdefault("nasdaq", repr(ex)[:160])
        if earn_set is not None and t not in earn_set:
            return t, d, e, False
        try:                                     # 다음 실적 발표일: calendar → 안 되면 earnings_dates
            cal = tk.calendar
            ed = cal.get("Earnings Date") if isinstance(cal, dict) else None
            if ed:
                ed = ed if isinstance(ed, (list, tuple)) else [ed]
                e = min(str(x)[:10] for x in ed)
            else:
                df = tk.get_earnings_dates(limit=4)
                if df is not None and len(df):
                    fut = [str(x)[:10] for x in df.index if str(x)[:10] >= dt.date.today().isoformat()]
                    e = min(fut) if fut else None
        except Exception as ex:
            errs.setdefault("cal", repr(ex)[:160])
        return t, d, e, False

    done = skipped = 0
    with cf.ThreadPoolExecutor(3) as ex:
        for t, d, e, late in ex.map(one, tickers):
            if late:
                skipped += 1
                continue
            done += 1
            if d:                                   # 빈 소개는 저장하지 않음 (다음에 다시 시도)
                desc[t] = d
            if e:
                earn[t] = e
    print(f"  야후 소개·실적일: {done}종목 확인, 시간 한도로 {skipped}종목은 다음에 · 오류 예: {errs or '없음'}")


def _f4_parse(xml):
    """Form 4 한 건 → (이름, 직책, 매수 금액, 매도 금액) · 장내 매수(P)·매도(S)만"""
    root = ET.fromstring(xml)
    g = lambda el, p: (el.findtext(p) or "").strip() if el is not None else ""
    ow = root.find("reportingOwner")
    name = g(ow, "reportingOwnerId/rptOwnerName")
    rel = ow.find("reportingOwnerRelationship") if ow is not None else None
    title = g(rel, "officerTitle") or ("Director" if g(rel, "isDirector") in ("1", "true") else "") or ("10% owner" if g(rel, "isTenPercentOwner") in ("1", "true") else "")
    buy = sell = 0.0
    for tr in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = g(tr, "transactionCoding/transactionCode")
        try:
            sh = float(g(tr, "transactionAmounts/transactionShares/value") or 0)
            px = float(g(tr, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        if code == "P":
            buy += sh * px
        elif code == "S":
            sell += sh * px
    return name, title, round(buy), round(sell)


def sec_info(tickers, prev_f4, budget, mcap=None):
    """종목별 최근 증자 공시와 내부자 매수·매도 (Form 4는 접수번호별로 저장해 다시 받지 않음)"""
    t0 = time.time()
    try:
        if S._SEC["cik"] is None:
            d = S._sec_json("https://www.sec.gov/files/company_tickers.json")
            S._SEC["cik"] = {v["ticker"].upper().replace(".", "-"): int(v["cik_str"]) for v in d.values()}
    except Exception as e:
        print("  SEC 종목 목록을 받지 못함 → SEC 정보 건너뜀:", e)
        return {}, prev_f4, set()
    today = dt.date.today()
    out, f4 = {}, {}
    n_new = late = 0
    for t in tickers:
        if time.time() - t0 > budget:
            late += 1
            continue
        cik = S._SEC["cik"].get(t.upper())
        if not cik:
            continue
        try:
            sub = S._sec_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")["filings"]["recent"]
        except Exception:
            continue
        raise_, ins = [], []
        for fm, fd, acc, doc in zip(sub.get("form", []), sub.get("filingDate", []), sub.get("accessionNumber", []), sub.get("primaryDocument", [])):
            age = (today - dt.date.fromisoformat(fd)).days
            if age > max(RAISE_DAYS, F4_DAYS):
                break                                   # 최신순이라 오래된 건 그만
            if fm in RAISE_FORMS and age <= RAISE_DAYS and ((mcap or {}).get(t) or 0) < RAISE_MAX_MCAP:
                raise_.append([fd, fm])
            elif fm == "4" and age <= F4_DAYS:
                r = prev_f4.get(acc)
                if r is None and time.time() - t0 < budget:
                    try:
                        import requests
                        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc.split('/')[-1]}"
                        x = requests.get(url, headers={"User-Agent": S.SEC_UA}, timeout=20)
                        time.sleep(0.12)
                        r = list(_f4_parse(x.content)) if x.ok else None
                        n_new += 1
                    except Exception:
                        r = None
                if r is not None:
                    f4[acc] = r
                    if r[2] or r[3]:
                        ins.append([fd] + r)
        o = {}
        if raise_:
            o["raise"] = raise_[:5]
        if ins:
            buyers = {x[1] for x in ins if x[3] > 0}
            o["ins"] = dict(buyN=len(buyers), buy=sum(x[3] for x in ins), sell=sum(x[4] for x in ins), last=ins[:6])
        if o:
            out[t] = o
    print(f"  SEC: {len(tickers) - late}종목 확인 (Form 4 새로 {n_new}건), 시간 한도로 {late}종목은 다음에")
    checked = set(tickers[:len(tickers) - late]) if late else set(tickers)
    return out, f4, checked


def build(desc_tickers, focus, budget=480, mcap=None):
    """desc_tickers: 영어 소개를 붙일 전체 종목, focus: 실적일·SEC를 볼 종목(보유·관심·바구니·후보)"""
    t0 = time.time()
    prev = load_prev()
    desc = {k: v for k, v in (prev.get("desc") or {}).items() if v}
    earn = {}
    # 소개 없는 종목을 앞에 (조금씩 채움), 실적일은 focus 종목만
    # 실적일은 focus 종목 중 모르는 것·지났거나 14일 안에 다가온 것만 다시 확인 (나머지는 지난 값 사용) → 남는 시간에 소개를 더 채움
    soon = (dt.date.today() + dt.timedelta(days=14)).isoformat()
    pe = prev.get("earn") or {}
    earn_set = {t for t in focus if not (pe.get(t) and pe[t] > soon)}
    fs = set(focus)
    need = [t for t in focus if t in earn_set or t not in desc] + [t for t in desc_tickers if t not in desc and t not in fs][:2000]
    yahoo_info(need, desc, earn, budget * 0.45, earn_set)
    sec, f4, checked = sec_info(focus, prev.get("f4") or {}, max(60, budget - (time.time() - t0)), mcap)
    big = {t for t, m in (mcap or {}).items() if (m or 0) >= RAISE_MAX_MCAP}
    sec.update({t: ({k: x for k, x in v.items() if k != "raise"} if t in big else v) for t, v in (prev.get("sec") or {}).items() if t not in checked and t in set(focus)})   # 이번에 못 본 종목은 지난 값
    earn = {**(prev.get("earn") or {}), **earn}
    earn = {t: d for t, d in earn.items() if d >= dt.date.today().isoformat()}
    print(f"  참고 정보 완료: 소개 {len(desc)} · 실적일 {len(earn)} · SEC {len(sec)} ({time.time() - t0:.0f}초)")
    return dict(updated=dt.date.today().isoformat(), desc=desc, earn=earn, sec=sec, f4=f4)
