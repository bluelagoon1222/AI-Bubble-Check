# AI 거품 경고등

AI 관련주 약세가 번지는지 경고등 10개로 확인하고, 반도체지수(SOX)가 3주·3개월·12개월 안에 35% 넘게 빠질 확률을 추정하는 페이지예요.

- 사이트: https://bluelagoon1222.github.io/AI-Bubble-Check/
- 갱신: 평일(화~토) 아침 8시쯤(한국 시간) GitHub Actions가 `scripts/update.py`를 실행해 `data/cockpit.json`을 다시 만들어요. 11시 30분에 한 번 더 돌아요.
- 입력: Yahoo Finance 일별 종가, FRED, SEC XBRL(엔비디아), Vast.ai H100 임대료(매일 기록), OpenRouter 주간 토큰, 대만 MOPS 월매출(TSMC, 홍하이).
- 수동 값: `scripts/settings.json` (취약도, 한국 반도체 수출).
- 기록: `scripts/state.json` (GPU 임대료 일일 기록 등). GPU 임대료 경고등은 기록이 90일 쌓여야 판정을 시작해요.

투자 자문이 아니에요. 공개 데이터로 계산한 참고 자료예요.
