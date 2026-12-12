# 와인스테인 스테이지 앱 — 작업 안내

사용자는 한국어로 대화하고, 쉬운 말로 설명받기를 원해요. 숫자는 표로, 결론 먼저.

## 구조
- `screener.py`: 종목 점수(score_v2) 계산. 시장 10 · 업종 20 · 진입 위치 25 · 거래량 25 · RS 10 · 손절 거리 10, 감점(이격 20%+ -10, 30%+ -15, 시장 3단계 -10, 2단계 후반 -8, 소재·에너지 -10 등).
- `build_site.py`: `docs/data/summary.json`, `docs/data/t/{티커}.json` 생성 (GitHub Pages로 배포).
- `docs/app.js`, `docs/index.html`: 앱 화면. 홈 "지금 볼 후보"는 소형주 제외.
- `backtest.py`: 백테스트. 연구 함수마다 `main()` 끝부분에서 try/except로 호출.
- `.github/workflows/main.yml`: 앱 데이터 업데이트 (평일 21:40 UTC + 토요일 03:17 UTC 백업, main에 push하면 즉시).
- `.github/workflows/backtest.yml`: `backtest.py`가 main에 올라오면 자동 백테스트 (약 40~70분). 새 push가 오면 진행 중인 실행이 취소되니, 결과를 볼 때까지 backtest.py를 main에 다시 올리지 않기.
- `docs/baskets.json`: 바구니(나만의 ETF) 26개와 기능 아이디어 목록. `build_site.build_baskets`가 같은 비중 지수를 계산해 `summary.json`의 `baskets`와 `data/t/B{번호}.json`에 씀. 앱에서 만든 바구니는 `app.js`의 `calcBasket`/`stageW`(screener.classify를 옮긴 것, 공개 데이터 194종목으로 단계·라벨 일치 확인)가 같은 방식으로 계산.
- `extras.py`: 회사 소개(야후 영어 첫 문장)·실적 발표일·SEC 증자(S-3·S-1·424B)·내부자 Form 4. `build_site`가 호출해 `data/extra.json`에 씀. 지난번 배포한 extra.json을 공개 사이트에서 받아 이어 씀(시간 한도 8분, 못 본 종목은 다음 갱신). 대상: `docs/desc.json` 종목 + 바구니 + my_tickers + 60점+ 후보. 한국어 소개는 `docs/desc.json`(직접 작성, 새 종목은 추가).
- 앱 화면: `#perf` 내 성적 비교, 일지의 '기록 붙여넣기'(`parseRecords`). `#baskets`·`#basket/p{번호}`(미리 만든)·`#basket/c{id}`(내가 만든), `#check` 주간 점검표, 보유 경고(`holdWarnings`·`buyConflicts`). 관심 종목(돌파선 직접 지정)·내 바구니·현금·VOO 수량은 휴대폰 저장소(`store`)에.

## 작업 방식
- 작업 브랜치 `claude/capabilities-gvts7q`에서 커밋 → main에 올리는 것까지 사용자가 허락함 (`git push origin HEAD:main`).
- GitHub은 `gh api`(REST)만 사용. 백테스트 로그: `gh api repos/l91326537-spec/weinstein/actions/workflows/backtest.yml/runs?per_page=1` → jobs → `actions/jobs/{id}/logs`.
- 앱 데이터는 공개 사이트에서 읽을 수 있음: `https://l91326537-spec.github.io/weinstein/data/summary.json`, `.../data/t/{티커}.json` (필드 `w` = 주봉 [날짜, 시, 고, 저, 종, 거래량, 30주선, RS]).
- 이 컨테이너에서는 야후 주가 서버 접속이 막혀 있음. 실제 데이터 계산은 GitHub Actions에서.
- 규칙 변경 기준: 먼저 조건별 효과(승률·평균 R), 그다음 흔들기 검증(시작 주·점수 ±3 노이즈 8번) 8번 중 6번 이상 나아야 채택.
- 사용자 개인정보(이름, 계좌번호, 금액)는 저장소·커밋에 쓰지 않기. 앤트로픽 주식에 대한 매수·매도 의견은 주지 않기(이해관계).

## 사용자의 투자 규칙
- 80점 이상만 매수. 이격 15% 미만. 한 번 위험 0.5%. 업종당 1종목, 개별 종목 최대 6개.
- 지수(QQQ·VOO) 50% 이상, 현금 20% 유지. 지수는 시장 4단계나 반등 실패 신호 때만 매도.
- 매도는 손절선·4단계·반등 실패 신호만, 금요일 주봉 종가 기준. 점수 하락으로는 팔지 않음. 물타기·추격 매수 금지.
- 돌파 매수: 금요일 종가가 돌파선 위 → 월요일 시가 (한국에서 사는 방식, 백테스트상 장중 매수 스톱과 비슷하거나 약간 나음). 지정가 상한은 돌파선 +2~3%.

## 지금까지 백테스트 결론 (요약)
- 채택: 소재·에너지 -10, 인수합병 공시 거래량 제외, 4단계 지수 현금화.
- 탈락: 이격 매도, 돌파 이격 감점, 실적 성장 가점, 추매, 시간 손절, 강한 업종 가점, 순환매 가점(업종 2단계 26주 이내), 시장 3단계 방어업종 예외, 인버스(PSQ, 현금보다 나쁨), 고정 현금 대신 3단계 절반.
- 참고: 현금 10%마다 연평균 약 -1%p·최대낙폭 약 -4%p. 중간선거 후 1년 S&P 20/20 상승(중간 최대 -15%). 장중 돌파 중 약 절반이 금요일에 밀림(가짜 돌파 0.6R vs 진짜 4.4R).

## 다음에 할 일 (우선순위)
(완료 2026-12: 바구니, 주간 점검표, 보유 경고, 회사 소개, 실적 발표일, SEC 증자 경고·내부자 매수·매도 표시, 기록 붙여넣기(키움 엑셀·CSV·Claude 변환 텍스트), 내 성적 비교(#perf), 백테스트 대량 급락 회복률(`crash2_study`)·4단계 숏(`short4_study`))
1. 기관 보유 변화·유명 투자자 보유(13F).
2. 백테스트: 내부자 클러스터 매수 + 1단계 바닥 가점 검증(과거 Form 4 필요), 한국 주식(코스피200). 실적 발표 직전 매수는 기존 백테스트 '[실적]' 항목 결과 확인.
자세한 아이디어는 `docs/baskets.json`의 `ideas`.

## 보유 종목 손절선 (주봉 종가 기준, 2026-12 기준)
ILMN 189 · BTSG 61 · WDAY 164 · RBRK 105 · PAYX 104 · ACHC 33.8 · CMG 34 · QQQ/VOO는 4단계·반등 실패 신호.
관심: ELAN(28.12 돌파 후 되돌림), SNOW(30주선 약 291 유지), VRSN, SAP, JJSF(소형, 100.22 돌파).
