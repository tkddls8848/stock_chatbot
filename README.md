# Stock Chatbot

중국·홍콩·미국·한국·일본·유럽·글로벌 시장의 뉴스와 종목 정보를 수집하고, 시장상황 보고서·감성 분석·관심 종목 관리·브리핑을 제공하는 주식 시장 정보 텔레그램 봇입니다.

## 시작하기

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m services.telegram_bot.main
```

`.env`에는 아래 값이 필요합니다.

```env
TELEGRAM_BOT_TOKEN=<BotFather 토큰>
TELEGRAM_CHAT_ID=<알림을 받을 채팅 또는 채널 ID>
CLOUDFLARE_ACCOUNT_ID=<Cloudflare 계정 ID>
CLOUDFLARE_WORKER_AI_API_TOKEN=<Workers AI 실행 권한 토큰>
```

환경 변수로 조정하는 설정과 기본값은 [`.env.example`](.env.example)에서 확인할 수 있습니다.

### LLM은 Cloudflare Workers AI를 사용합니다

봇의 시장상황·감성·리서치·브리핑 분석이 모두 Cloudflare Workers AI(`@cf/qwen/qwen3-30b-a3b-fp8`, `CLOUDFLARE_MODEL`)로 동작합니다. 쇼츠는 같은 계정을 쓰되 원고·이슈 선정을 `@cf/deepseek-ai/deepseek-v4-flash-0731`(`shorts` `config.py` 상수, 생각 단계 끔)로, 배경 그림을 `flux-1-schnell`로 만듭니다([`shorts/README.md`](shorts/README.md)). 로컬 GPU나 별도 추론 서버가 필요 없어서 **1GB 메모리 무료 VM에서도 돌아갑니다.**

- 무료 한도는 **하루 10,000 Neurons**이며 UTC 00시(UTC +9 오전 9시)에 리셋됩니다. 리서치 분석은 입력 깊이를 늘린 뒤(뉴스 16건 × 본문 600자, 후보 24개) 1회에 약 400~600 Neurons로 추정되며, 이전의 얕은 입력(6건 × 240자) 기준 실측치는 약 110 Neurons였습니다.
- 예약 뉴스는 매시간 원문을 모으고 매일 18시(UTC +9, 한국장 마감 뒤·미국장 개장 전)에 **발행할지부터 판정합니다.** 검토 시각은 발행 주기가 아닙니다 — 그 시장이 마지막 발행 뒤 모은 기사가 `NEWS_REPORT_MIN_ARTICLES`(8)에 못 미치면 LLM을 부르지 않고 보류하고, 모델이 직전 보고서 대비 새로울 것이 없다고 판정해도 보류합니다. 마지막 발행 뒤 `NEWS_REPORT_MAX_HELD_HOURS`(48)시간 이상 지나면 판정과 무관하게 발행합니다. 2026-11-22 운영자 지시로 Cloudflare deepseek-v4.1 전환에 따른 단가 6배 상승에 대응해 하루 4회에서 1회로 줄였습니다. 따라서 LLM 호출 수는 기사 수가 아니라 **발행·검토한 시장 수**에 비례합니다.
- 한도가 소진되면 다음 리셋까지 호출을 멈춥니다. 그날 시장상황 보고서와 `/research`는 실패하지만, 브리핑은 지수·헤드라인만 담은 데이터 전용 브리핑으로 자동 전환됩니다.
- 실사용량은 로그에 그대로 남으며 일일 합계는 UTC 00시(한국시간 오전 9시)를 경계로 셉니다. 로그는 파일이 아니라 표준 오류로 나가므로, 서버에서는 `journalctl -u stock-chatbot | grep neurons=`로, 로컬에서는 `python -m services.telegram_bot.main 2> bot.log`처럼 받아 두고 확인합니다.
- 한도를 넘겨 쓰려면 Workers Paid 플랜에서 초과분이 1,000 Neurons당 $0.011입니다.
- API 토큰은 `.env`에만 두고 커밋하지 않습니다. 로그와 예외 메시지에는 토큰이 남지 않습니다.

## 배포

도쿄의 공유 AWS Lightsail 인스턴스 `stock-chatbot-paseo-tokyo`에 **입주 앱**으로 배포합니다. 인스턴스·고정 IP·공인 방화벽·스냅샷·OS 계정은 호스트 저장소(`remote_coding`)가 소유하고, 모든 앱 서비스는 호스트가 정한 `ubuntu` 계정으로 돕니다. 호스트 저장소는 AWS 환경만 만들고, 그 위에 서비스를 심는 일은 이 저장소 `infra/`가 전부 합니다.

```bash
sudo /srv/stock-chatbot/infra/scripts/install-shared-host.sh   # 최초 설치: venv·유닛 전부·백업 cron
sudo /srv/stock-chatbot/infra/scripts/deploy.sh                # 갱신: pull → 설치 → 재시작 → 점검
```

갱신 절차는 `infra/server-ops.md` 3절, 경계와 계약 값은 `infra/host-contract.md`에 있습니다.

- 호스트와의 경계와 계약 값은 [`infra/host-contract.md`](infra/host-contract.md)에 있습니다.
- 설치는 봇을 **기동하지 않습니다.** 같은 토큰으로 두 프로세스가 텔레그램을 폴링하면 양쪽이 번갈아 죽으므로, 전환은 "로컬 정지 → 서버 기동" 순서로 사람이 진행합니다.

## 테스트

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m pytest -q shorts/tests   # 루트 pytest에 안 잡힙니다
```

`shorts/`는 자기 `pyproject.toml`과 venv를 쓰는 별개 패키지라 루트 `pytest`가
수집하지 않습니다. 쇼츠를 고쳤으면 위 줄을 함께 돌립니다 — 빼먹으면 조용히
썩습니다. 한글 폰트가 없는 기기에서는 렌더 테스트가 건너뛰어집니다
(`apt-get install fonts-noto-cjk`). GitHub Actions(`.github/workflows/ci.yml`)가 main 푸시와 PR마다 둘 다 돌립니다.

실제 Cloudflare 계정을 호출하는 스모크 테스트는 기본 실행에서 제외되며, 자격증명과 무료 할당량을 소비합니다.

```powershell
$env:RUN_CLOUDFLARE_SMOKE='1'
python -m pytest -q -m cloudflare_smoke
```

Polymarket 읽기 스모크도 같은 방식으로 제외되어 있습니다. Gamma
`/events/keyset`이 이 출구 IP에서 읽히는지, 커서가 실제로 전진하는지를 봅니다.
인증과 LLM을 쓰지 않아 Neurons를 소비하지 않지만, 운영 서버는 출구 IP가 달라
로컬에서 열린다고 서버에서 열리는 것이 아닙니다. 새 인스턴스에서 한 번 돌립니다.

```bash
RUN_POLYMARKET_SMOKE=1 python -m pytest -q -m polymarket_smoke
```

폴리마켓 현재 대시보드는 봇과 별개인 systemd one-shot이 4시간마다 굽고, 공개
웹이 그 산출물을 내보냅니다. 설치·상태·장애 절차는 `infra/server-ops.md` 8절에
있습니다. compact manifest 크기는 다음으로 잽니다.

```powershell
.\venv\Scripts\python.exe services\web\tests\polymarket_manifest_size_probe.py
```

## 주요 기능

- 중국·홍콩·미국·한국·일본·유럽·글로벌 시장 뉴스 수집과 시장상황 보고서(매일 18시 UTC +9, 한국장 마감 뒤·미국장 개장 전에 발행 판정)
- 시장별 뉴스 감성 차트 — 하루 세 번(07:40·13:40·19:40 UTC+9) 예약 갱신해 웹에 게시. 최근 30일의 누적 논조선(날마다 전 시장 평균 대비 논조를 시장별 하루 변동폭으로 나눠 쌓은 선)을 그린다
- 관심 종목 뉴스·감성 요약
- 뉴스 기반 시장 리서치 — 매일 예약 실행, 결과는 웹에 게시하고 관심종목에 자동 적용
- 개장 전·마감 브리핑
- 중국·홍콩·한국·미국 종목 DB
- 공개 웹(nunchi.live) — 집단 예측 컨센서스 대시보드·시장 감성·리서치. Google 로그인 계정마다 개인 자산·관심종목을 따로 둔다
- 쇼츠 — 매일 20:00(UTC+9) 그날의 컨센서스로 세로 영상을 만들어 YouTube에 올린다(한국어)

## 텔레그램 명령

| 명령 | 설명 |
|---|---|
| `/start`, `/help` | 사용 안내와 메뉴 표시 |
| `/market` | 시장 감성 지금 갱신(웹 차트 다시 굽기) |
| `/system watchlist` | 관심 종목 공유 파일 상태(편집은 웹 `/portfolio`) |
| `/shorts` | 쇼츠 상태·`run`·`preview`·`edit 내용`·`done`(검수 완료 후 업로드)·`upload` |
| `/research show\|set\|clear\|run` | 리서치 주제 보기·바꾸기·비우기, 지금 실행 |
| `/web` | 웹 산출물 갱신 상태 |
| `/briefing morning\|evening` | 브리핑 생성 |
| `/stockdb build` | 종목 DB 갱신 |
| `/system [features\|prefilter]` | 시스템 상태, 기능 카탈로그, 뉴스 사전선별 섀도 비교 |

## 종목 DB

`/stockdb build`는 AkShare에서 중국·홍콩 종목을, FinanceDataReader와 Nasdaq Trader에서 각각 한국·미국 전체 상장종목을 수집합니다.

종목 DB는 `storage/bot/instruments/stock_db.json`에 캐시됩니다. 외부 식별자 매핑 API는 사용하지 않습니다.

> **중국·홍콩 갱신은 현재 도쿄 서버에서 실패합니다(2026-09-22 실측).** AkShare의
> A주 목록·홍콩 시세가 중국 본토 IP로 나가는데, 그 경로가 China Telecom 국제
> 백본 안쪽에서 끊깁니다. 한 시장이 실패하면 이전 캐시를 그대로 이어받으므로
> (`_preserve_markets`) 봇은 계속 돌지만, **A주·홍콩 목록은 사실상 동결**되어
> 신규 상장·개명·상장폐지가 반영되지 않습니다. 한국·미국은 정상입니다.
> 거래소 공식 목록(상해 `query.sse.com.cn`, 심천·홍콩 엑셀)은 같은 서버에서
> 열리므로 대체가 가능합니다.

## 데이터와 접근 제어

- 실행 중 데이터는 전부 공유 저장소 `storage/`(`STORAGE_DIR`, Git 제외)에 둡니다. 봇 상태·캐시는 `storage/bot/<기능키>/`, 공개 웹 산출물은 `storage/public/`, 웹 계정별 자산·관심종목은 `storage/users/<계정키>/`, 쇼츠 산출물은 `storage/shorts/`입니다. 옛 `data/`는 없습니다(배치 규칙은 `code_guide.md`).
- `ALLOWED_CHAT_IDS`에 쉼표로 구분한 채팅 ID를 설정해야 하며, 여기 적힌 채팅에서만 명령을 처리합니다. 비워 두거나 유효한 ID가 하나도 없으면 봇이 기동하지 않습니다 — 개인 운영용이라 빈 값을 전체 허용으로 해석하지 않습니다.
- 뉴스·시세 제공처가 일시적으로 실패해도 다른 기능은 계속 동작하며, 다음 주기에 다시 수집합니다.

## 프로젝트 구조

최상위를 프로세스 경계로 나눕니다. `telegram_bot`·`web`은 서로를 import하지 않고, 둘 사이에 놓인 공용 패키지도 없습니다 — 설정·시각·저장·LLM을 각자 자기 `core/`·`llm/`에 갖습니다. `shorts`는 아예 import하지 않고 공개 웹 API만 HTTP로 읽습니다.

각 도메인이 자기 코드·테스트·계획서를 자기 폴더 안에 담고, 인프라 코드는 전부 `infra/`에 모읍니다. 최상위에 `tests/`·`docs/`·`deploy/`를 따로 두지 않습니다.

```text
tests/            저장소 자체의 검사(에이전트 포인터 동기화)
services/telegram_bot/     텔레그램 봇 — 명령 처리, 뉴스, 종목 DB, 관심 종목
                  + docs/ tests/
services/web/              읽기 전용 공개 웹 (8788) + docs/ tests/
  polymarket/     폴리마켓 화면을 먹이는 순회·줄글·트렌드 one-shot (봇과 무관)
shorts/           쇼츠 영상 자동 생성. 자기 pyproject·venv를 가진 별개 패키지
                  + src/ docs/ tests/
infra/            인프라 코드 — systemd/, scripts/, Caddyfile, host-contract.md, server-ops.md
storage/          공유 저장소 — bot/ public/ users/ portfolio/ shorts/ (Git 제외)
```

저장소 루트가 import root입니다. 진입점은 모두 루트에서 `-m`으로 부릅니다.

> 텔레그램 봇 폴더는 `telegram`으로 지을 수 없습니다. `python-telegram-bot`이 제공하는 최상위 모듈 이름이 `telegram`이라, import root에 같은 이름을 두면 `from telegram import Update`가 전부 이 폴더를 집습니다.

| 프로세스 | 명령 |
|---|---|
| 텔레그램 봇 | `python -m services.telegram_bot.main` |
| 공개 웹 8788 | `python -m services.web.server` |
| 폴리마켓 순회 one-shot | `python -m services.web.polymarket.refresh` |
| 폴리마켓 줄글 one-shot | `python -m services.web.polymarket.sector_brief` |
| 폴리마켓 트렌드 one-shot | `python -m services.web.polymarket.trending` |
| 쇼츠(별개 venv, `shorts/`에서) | `python -m polymarket_shorts.cli` |
