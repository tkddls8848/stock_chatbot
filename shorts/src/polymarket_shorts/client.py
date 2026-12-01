"""수집된 공개 웹 API만 읽고, 선정 이슈에 한해 상세·뉴스를 조회한다. 추적 주제의 지난 확률만 원 출처에서 받는다(`PriceHistory`)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import html
import json
import logging
import math
import re
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlparse
from xml.etree import ElementTree

import requests

logger = logging.getLogger(__name__)
PAGE_SIZE, MAX_PAGES, MAX_DETAILS, MAX_NEWS_ITEMS = 100, 100, 5, 3
# 일일 기록(`watch.record_ledger`)이 오래 지켜볼 판의 개별 질문 가격을 읽는 상한. 제작 상세 예산과 따로 센다.
MAX_LEDGER_DETAILS = 30
# 우리가 모은 시장 뉴스(공개 웹 `/api/search`)를 읽는 기간과 쪽수 상한. 검색은 한 쪽 20건이고
# 사흘치가 실측 200건 안팎이다(2026-10-08: 이틀 152건). 상한을 넘으면 최신 쪽만 쓴다.
MARKET_NEWS_DAYS, MAX_MARKET_NEWS_PAGES = 3, 20


# 추적 주제의 지난 확률을 원 출처에서 받는 주소와 기간. 둘 다 키 없는 공개 읽기 API다.
GAMMA_URL, CLOB_URL, HISTORY_DAYS = "https://gamma-api.polymarket.com/", "https://clob.polymarket.com/", 30
# 한 이벤트에서 이력을 받는 개별 질문 수 상한(질문마다 한 번 호출한다).
MAX_HISTORY_MARKETS = 10


class SourceError(RuntimeError):
    pass


class GenerationChanged(SourceError):
    """읽던 수집분이 교체되어 스냅숏부터 다시 읽어야 한다."""


@dataclass(frozen=True)
class Snapshot:
    summary: dict[str, Any]
    events: tuple[dict[str, Any], ...]
    trending: dict[str, Any]

    @property
    def generation_id(self) -> str:
        return str(self.summary["generation_id"])


class PolymarketWebClient:
    def __init__(self, base_url: str, *, timeout: float = 20, session: Any | None = None):
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self.session = session or requests.Session()
        self.requests = {"summary": 0, "pages": 0, "trending": 0, "details": 0, "ledger_details": 0,
                         "news": 0, "market_news": 0}

    def _get(self, path: str) -> dict[str, Any]:
        url = urljoin(self.base_url, path.lstrip("/"))
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise SourceError(f"웹 API를 읽지 못했습니다: {url}") from exc
        if not isinstance(payload, dict):
            raise SourceError("웹 API 응답이 JSON 객체가 아닙니다")
        return payload

    def _summary(self) -> dict[str, Any]:
        self.requests["summary"] += 1
        result = self._get("api/forecast/summary")
        state = (result.get("freshness") or {}).get("state")
        if not result.get("generation_id") or state not in {"normal", "warming_up"}:
            raise SourceError(f"대시보드 데이터가 최신 상태가 아닙니다: {state}")
        try:
            stamp = datetime.fromisoformat(result["generated_at"])
            if stamp.tzinfo is None:
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceError("수집 기준 시각이 없습니다") from exc
        return result

    def snapshot(self) -> Snapshot:
        summary = self._summary()
        generation = str(summary["generation_id"])
        events, seen, total = [], set(), None
        for page in range(1, MAX_PAGES + 1):
            self.requests["pages"] += 1
            payload = self._get("api/forecast/events?" + urlencode({
                "status": "ok", "sort": "volume24hr", "order": "desc",
                "page_size": PAGE_SIZE, "page": page,
            }))
            if str(payload.get("generation_id")) != generation:
                raise GenerationChanged("목록 조회 중 generation이 바뀌었습니다")
            count = payload.get("total")
            if type(count) is not int or count < 0 or (total is not None and total != count):
                raise SourceError("이벤트 총수가 잘못됐거나 변경됐습니다")
            total = count
            page_count = max(1, math.ceil(total / PAGE_SIZE))
            if page_count > MAX_PAGES:
                raise SourceError(f"전체 목록이 조회 예산 {MAX_PAGES}페이지를 넘습니다")
            rows = payload.get("events")
            expected = min(PAGE_SIZE, max(0, total - (page - 1) * PAGE_SIZE))
            if not isinstance(rows, list) or len(rows) != expected:
                raise SourceError("목록 페이지가 누락됐습니다")
            for event in rows:
                if not isinstance(event, dict):
                    raise SourceError("잘못된 이벤트 행입니다")
                identity = str(event.get("id") or "")
                if str(event.get("generation_id")) != generation:
                    raise GenerationChanged("이벤트 목록 행의 generation이 바뀌었습니다")
                if not identity or identity in seen or event.get("data_status") != "ok":
                    raise SourceError("이벤트가 중복됐거나 상태가 다릅니다")
                seen.add(identity)
                events.append(event)
            if page == page_count:
                break
        self.requests["trending"] += 1
        try:
            trending = self._get("api/forecast/trending")
        except SourceError:
            trending = {}
        if str(trending.get("generation_id")) != generation or trending.get("state") != "ok":
            trending = {}
        return Snapshot(summary, tuple(events), trending)

    def detail(self, event_id: str, generation_id: str, *, ledger: bool = False) -> dict[str, Any]:
        key, budget = ("ledger_details", MAX_LEDGER_DETAILS) if ledger else ("details", MAX_DETAILS)
        if self.requests[key] >= budget:
            raise SourceError("상세 조회 예산을 넘었습니다")
        self.requests[key] += 1
        result = self._get("api/forecast/events/" + quote(event_id, safe=""))
        if str(result.get("generation_id")) != generation_id:
            raise GenerationChanged("상세 조회 중 generation이 바뀌었습니다")
        if str(result.get("id")) != event_id:
            raise SourceError("상세 조회 중 이벤트 ID가 바뀌었습니다")
        return result

    def confirm(self, generation_id: str) -> None:
        if str(self._summary()["generation_id"]) != generation_id:
            raise GenerationChanged("원고 생성 전에 generation이 바뀌었습니다")

    def market_news(self) -> list[dict[str, Any]]:
        """봇이 모아 공개 웹에 구운 시장 뉴스(보고서가 근거로 고른 기사)를 최근 며칠치 읽는다.

        보고서·일일 요약은 빼고 기사만 남긴다. 이 자료는 원고를 시의에 맞추는 보조 재료라
        읽지 못하면 빈 목록으로 제작을 잇는다 — 대시보드 자료처럼 제작을 멈출 이유가 아니다.
        """
        result: list[dict[str, Any]] = []
        try:
            for page in range(1, MAX_MARKET_NEWS_PAGES + 1):
                self.requests["market_news"] += 1
                payload = self._get("api/search?" + urlencode({"days": MARKET_NEWS_DAYS, "page": page}))
                rows = payload.get("results")
                if not isinstance(rows, list):
                    raise SourceError("뉴스 검색 응답에 results가 없습니다")
                result.extend(row for row in rows if isinstance(row, dict) and row.get("kind") == "news"
                              and isinstance(row.get("title"), str) and row["title"].strip())
                if page >= int(payload.get("page_count") or 0):
                    break
        except (SourceError, TypeError, ValueError) as exc:
            logger.warning("수집 시장 뉴스 읽기 미완료(%d건까지): %s", len(result), exc)
        return result

    def report_page(self, page: int) -> dict[str, Any]:
        """공개 웹 뉴스 검색에서 시장상황 보고서가 걸리는 한 쪽(롱폼 분석)."""
        return self._get("api/search?" + urlencode({"q": "시장상황 보고서", "days": 8, "page": page}))

    def market_sentiment(self) -> dict[str, Any]:
        return self._get("api/market")

    def news(self, title: str, *, reference: str) -> list[dict[str, str]]:
        """RSS 제목만 확인한다. 본문을 읽었다고 주장하지 않는다."""
        if self.requests["news"] >= MAX_DETAILS:
            raise SourceError("뉴스 조회 예산을 넘었습니다")
        self.requests["news"] += 1
        query = re.sub(r"[?\"<>]", " ", title).strip()[:180] + " when:7d"
        url = "https://news.google.com/rss/search?" + urlencode({
            "q": query, "hl": "en-US", "gl": "US", "ceid": "US:en",
        })
        try:
            response = self.session.get(url, timeout=min(self.timeout, 10))
            response.raise_for_status()
            if len(response.content) > 512_000:
                raise ValueError("RSS가 너무 큽니다")
            root = ElementTree.fromstring(response.content)
            as_of = datetime.fromisoformat(reference)
            result, seen = [], set()
            for item in root.findall("./channel/item"):
                headline = html.unescape(item.findtext("title", "")).strip()
                link = item.findtext("link", "").strip()
                try:
                    published = parsedate_to_datetime(item.findtext("pubDate", ""))
                    if published.tzinfo is None or not as_of - timedelta(days=7) <= published <= as_of:
                        continue
                except (TypeError, ValueError, OverflowError):
                    continue
                if (not headline or len(headline) > 300 or headline.casefold() in seen
                        or urlparse(link).scheme != "https"):
                    continue
                seen.add(headline.casefold())
                result.append({"id": f"news:{len(result) + 1}", "title": headline,
                               "url": link, "publisher": item.findtext("source", ""),
                               "published_at": published.isoformat()})
                if len(result) == MAX_NEWS_ITEMS:
                    break
            return result
        except (requests.RequestException, ElementTree.ParseError, ValueError) as exc:
            logger.warning("관련 뉴스 검색 미완료: %s", type(exc).__name__)
            return []


class PriceHistory:
    """추적 주제가 정해진 날, 개별 질문의 지난 `HISTORY_DAYS`일 일별 '예' 확률을 원 출처에서 한 번 받는다.

    쇼츠의 다른 자료는 전부 공개 웹을 거치지만 웹은 지난 확률을 남기지 않는다. 일일 기록만 기다리면 새 주제의
    추이선을 한 달 뒤에야 그릴 수 있어 이 자리만 원 출처를 직접 읽는다(운영자 결정 2026-11-09). Gamma에서 질문의
    가격 토큰을 찾고 CLOB 가격 이력에서 하루 한 점을 받는다. 같은 한국 날짜의 점이 여럿이면 마지막 점을 쓴다.
    """

    def __init__(self, *, timeout: float = 20, session: Any | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.requests = 0

    def _get(self, url: str) -> Any:
        self.requests += 1
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            raise SourceError(f"가격 이력을 읽지 못했습니다: {url.split('?')[0]}") from exc

    def daily(self, market_ids: list[str], *, until: datetime) -> dict[str, dict[str, float]]:
        """{개별 질문 ID: {YYYY-MM-DD: 예 확률}}. 토큰을 찾지 못한 질문은 빠진다."""
        market_ids = market_ids[:MAX_HISTORY_MARKETS]
        if not market_ids:
            return {}
        rows = self._get(urljoin(GAMMA_URL, "markets?" + urlencode(
            [("id", value) for value in market_ids] + [("limit", len(market_ids))])))
        tokens = {}
        for row in rows if isinstance(rows, list) else []:
            try:
                tokens[str(row["id"])] = str(json.loads(row["clobTokenIds"])[0])
            except (KeyError, TypeError, ValueError, IndexError):
                continue
        # CLOB는 startTs와 endTs를 함께 주면 하루 간격에서도 "기간이 너무 길다"며 거부한다(2026-11-10 실측).
        # 시작만 주고 끝은 받은 뒤 자른다.
        start, end = int((until - timedelta(days=HISTORY_DAYS + 1)).timestamp()), until.timestamp()
        zone = until.tzinfo
        result: dict[str, dict[str, float]] = {}
        for market_id in market_ids:
            if market_id not in tokens:
                continue
            payload = self._get(urljoin(CLOB_URL, "prices-history?" + urlencode({
                "market": tokens[market_id], "startTs": start, "fidelity": 1440})))
            points: dict[str, float] = {}
            for point in (payload.get("history") if isinstance(payload, dict) else None) or []:
                try:
                    stamp, price = int(point["t"]), float(point["p"])
                except (KeyError, TypeError, ValueError):
                    continue
                if stamp <= end and 0 <= price <= 1:
                    points[datetime.fromtimestamp(stamp, zone).date().isoformat()] = price
            result[market_id] = points
        return result
