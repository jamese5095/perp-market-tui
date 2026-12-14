"""Read-only headlines and official releases for instruments in the watchlist."""

import asyncio
import json
import os
import re
import stat
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

import aiohttp

from .event_matching import headline_signature, is_progress, same_event

EQN = "https://api.eqn.news/public/v1/news"
PAN = "https://www.panewslab.com/rss.xml?lang=zh&type=NEWS"
BLOCK = "https://api-pro.theblockbeats.info/v1/newsflash"
TECHFLOW = "https://www.techflowpost.com/rss/v2/feed.xml?lang=zh-CN&type=all&topic=ai-stock&tag=all"
DAY = 86400

TOPICS = {
    "BTC": r"\b(?:BTC|bitcoin)\b|比特币",
    "HYPE": r"hyperliquid|(?-i:\bHYPE\b)|超液",
    "UNI": r"uniswap|(?-i:(?<![A-Za-z0-9_])UNI(?![A-Za-z0-9_]))",
    "NVDA": r"(?<![A-Za-z0-9_])(?:NVDA|NVIDIA)(?![A-Za-z0-9_])|英[伟偉][达達]",
    "CRCL": r"\b(?:CRCL|USDC)\b|circle internet|circle.{0,25}稳定币",
    "XAU": r"\bXAU(?:USD)?\b|\bgold (?:price|prices|ETF|futures)\b|黄金|金价",
    "CL": r"\bWTI\b|\bcrude(?: oil)?\b|\boil (?:price|prices|inventory|stocks)\b|\bOPEC\b|原油|油价",
    "ETH": r"\b(?:ETH|ethereum)\b|以太坊",
    "SOL": r"\b(?:SOL|solana)\b",
}

@dataclass(frozen=True)
class Article:
    title: str
    source: str
    url: str
    timestamp: float
    date_only: str = ""
    pinned: bool = False

    def display_time(self):
        return self.date_only or datetime.fromtimestamp(self.timestamp).strftime(
            "%m-%d %H:%M"
        )


@dataclass(frozen=True)
class Story:
    reports: tuple[Article, ...]
    assets: tuple[str, ...]
    is_update: bool = False

    @property
    def headline(self):
        return self.reports[0]

    @property
    def source(self):
        return " · ".join(dict.fromkeys(report.source for report in self.reports))

    @property
    def source_count(self):
        return len({report.source for report in self.reports})

    @property
    def url(self):
        return self.headline.url


@dataclass
class NewsResult:
    items: list[Story]
    unavailable: list[str]
    errors: list[str] = field(default_factory=list)


def report_link(article):
    url = urlsplit(article.url)
    query = tuple(sorted(
        (name, value) for name, value in parse_qsl(url.query, keep_blank_values=True)
        if not name.lower().startswith("utm_") and name not in {"fbclid", "gclid"}
    ))
    return url.netloc.lower(), url.path.rstrip("/"), query


def group_stories(tagged_reports):
    ordered = sorted(tagged_reports, key=lambda pair: (pair[1].pinned, pair[1].timestamp), reverse=True)
    groups = []
    links = {}
    for asset, report in ordered:
        identity = report_link(report)
        # A URL normally identifies a report. A materially rewritten headline
        # at the same URL can describe a later version of the event.
        normalized = headline_signature(report.title)
        duplicates = links.setdefault(identity, {})
        version = (normalized.text, tuple((q.value, q.unit) for q in normalized.quantities))
        if version in duplicates:
            duplicates[version][1].add(asset)
            continue
        match = None
        if normalized.text and not (report.date_only or report.pinned):
            for group in groups:
                first = group[0][0]
                if first.pinned or first.date_only:
                    continue
                elapsed = first.timestamp - report.timestamp
                if elapsed > 24 * 3600:
                    break
                # Keep market-specific reports separate unless the headline
                # itself matches, e.g. when it names more than one watched asset.
                if asset not in group[1] and normalized.text != group[2].text:
                    continue
                same_day = datetime.fromtimestamp(first.timestamp).date() == datetime.fromtimestamp(report.timestamp).date()
                if same_event(
                    normalized, group[2], different_source=first.source != report.source,
                    elapsed=elapsed, same_day=same_day,
                ):
                    match = group
                    break
        if match is None:
            match = ([], set(), normalized)
            groups.append(match)
        match[0].append(report)
        match[1].add(asset)
        duplicates[version] = match

    stories = []
    for i, (reports, assets, signature) in enumerate(groups):
        lead = reports[0]
        earliest = min(a.timestamp for a in reports)
        update = False
        if not lead.pinned and not lead.date_only:
            for previous, previous_assets, previous_signature in groups[i + 1:]:
                latest_previous = previous[0].timestamp
                if earliest - latest_previous > 24 * 3600:
                    break
                if latest_previous <= earliest and assets & previous_assets and is_progress(signature, previous_signature):
                    update = True
                    break
        stories.append(Story(tuple(reports), tuple(sorted(assets)), update))
    return stories


def combine_news(results):
    return NewsResult(
        group_stories(
            (asset, article)
            for asset, result in results.items()
            for story in result.items
            for article in story.reports
        ),
        list(dict.fromkeys(source for result in results.values() for source in result.unavailable)),
        list(dict.fromkeys(error for result in results.values() for error in result.errors)),
    )


@dataclass(frozen=True)
class Source:
    name: str
    ttl: int
    fetch: Callable[[], Awaitable[list[Article]]]
    cache_id: str = ""
    coins: tuple[str, ...] | None = None


def read_api_key(variable):
    path = Path(
        os.environ.get(
            "MARKET_KEYS_FILE",
            Path(__file__).resolve().parents[3] / "work/private/market-api-keys.env",
        )
    )
    key = os.environ.get(variable, "").strip()
    if key:
        return key
    try:
        with path.open(encoding="utf-8-sig") as config:
            if stat.S_IMODE(os.fstat(config.fileno()).st_mode) & 0o077:
                return ""
            for line in config:
                name, sep, value = line.strip().partition("=")
                if sep and name == variable:
                    return value.strip().strip("\"'")
    except (OSError, UnicodeError):
        pass
    return ""


def read_blockbeats_key():
    return read_api_key("BLOCKBEATS_API_KEY")


def safe_url(value):
    if not value or len(value) > 2048 or any(ord(c) <= 32 for c in value):
        return ""
    try:
        url = urlsplit(value)
        return (
            value
            if url.scheme == "https"
            and url.hostname
            and not url.username
            and not url.password
            else ""
        )
    except ValueError:
        return ""


def clean(value):
    return " ".join(unescape(value or "").split())


class NewsHTTPError(ValueError):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


def issue_description(error):
    if status := getattr(error, "status", None):
        return f"HTTP {status}"
    if isinstance(error, TimeoutError):
        return "请求超时"
    if isinstance(error, (aiohttp.ClientConnectionError, OSError)):
        return "连接失败"
    return "响应异常"


async def request(s, url, *, secret=False, **kwargs):
    async with s.get(url, allow_redirects=not secret, **kwargs) as response:
        if response.status != 200:
            raise NewsHTTPError(response.status)
        chunks = bytearray()
        async for chunk in response.content.iter_chunked(64 * 1024):
            chunks.extend(chunk)
            if len(chunks) > 2 * 1024 * 1024:
                raise ValueError("资讯响应过大")
        return bytes(chunks)


async def rss(s, source, url):
    xml = ET.fromstring(await request(s, url))
    out = []
    for item in xml.findall("./channel/item"):
        title, url = clean(item.findtext("title")), safe_url(item.findtext("link"))
        try:
            stamp = parsedate_to_datetime(item.findtext("pubDate"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
        if title and url:
            out.append(Article(title, source, url, stamp.timestamp()))
    return out


async def equation_news(session, channel):
    payload = json.loads(await request(
        session, EQN, params={"channel": channel, "limit": 50},
    ))
    articles = []
    for row in payload["items"]:
        try:
            title = clean(row.get("zh") or row.get("en"))
            url = safe_url(row.get("url"))
            stamp = datetime.fromisoformat(row["time"])
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if title and url and stamp.tzinfo is not None:
            articles.append(Article(title, "方程式", url, stamp.timestamp()))
    return articles


async def blockbeats(s, key):
    payload = json.loads(
        await request(
            s,
            BLOCK,
            secret=True,
            headers={"api-key": key},
            params={"lang": "cn", "size": 50},
        )
    )
    if payload.get("status") != 0:
        raise ValueError("律动接口暂不可用")
    items = []
    for row in payload["data"]["data"]:
        title, url = clean(row["title"]), safe_url(row["link"])
        stamp = datetime.fromisoformat(row["create_time"]).replace(
            tzinfo=ZoneInfo("Asia/Shanghai")
        )
        if title and url:
            items.append(Article(title, "律动", url, stamp.timestamp()))
    return items


class NewsService:
    def __init__(self, db):
        self.db = db
        self.inflight = {}
        self.retry_after = {}
        self.last_error = {}
        db.execute("""create table if not exists news_cache (
            source text primary key, fetched real, items text
        )""")

    def sources(self, session):
        sources = [
            Source("PANews", 300, lambda: rss(session, "PANews", PAN)),
            Source("深潮", 300, lambda: rss(session, "深潮", TECHFLOW), coins=("NVDA",)),
        ]
        sources.extend(
            Source(
                "方程式", 300, lambda ch=channel: equation_news(session, ch),
                cache_id="EQN " + channel,
            )
            for channel in ("main", "tradfi")
        )
        if key := read_blockbeats_key():
            sources.append(Source("律动", 900, lambda: blockbeats(session, key)))
        return sources

    async def read(self, source, cache_id, *, force=False):
        now = time.time()
        row = self.db.execute(
            "select fetched,items from news_cache where source=?", (cache_id,)
        ).fetchone()
        previous = [Article(**item) for item in json.loads(row["items"])] if row else []
        task = self.inflight.get(cache_id)
        if task is None:
            last_error = self.last_error.get(cache_id)
            if now < self.retry_after.get(cache_id, 0) and (not force or last_error == "HTTP 429"):
                return previous, last_error or "等待重试"
            if not force and row and now - row["fetched"] < source.ttl:
                return previous, None
        if task is None:
            task = self.inflight[cache_id] = asyncio.create_task(source.fetch())
        try:
            items = await task
        except (
            aiohttp.ClientError,
            TimeoutError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            ET.ParseError,
            OSError,
        ) as error:
            self.retry_after[cache_id] = now + min(source.ttl, 300)
            reason = self.last_error[cache_id] = issue_description(error)
            return previous, reason
        finally:
            if self.inflight.get(cache_id) is task:
                self.inflight.pop(cache_id)
        with self.db:
            self.db.execute(
                "insert or replace into news_cache values(?,?,?)",
                (
                    cache_id,
                    time.time(),
                    json.dumps([asdict(item) for item in items], ensure_ascii=False),
                ),
            )
        self.retry_after.pop(cache_id, None)
        self.last_error.pop(cache_id, None)
        return items, None

    async def load(self, s, coin, *, force=False):
        sources = [source for source in self.sources(s) if source.coins is None or coin in source.coins]
        result = await asyncio.gather(
            *(self.read(source, source.cache_id or source.name, force=force) for source in sources)
        )
        pattern = re.compile(TOPICS[coin], re.I)
        now = time.time()
        items, missing, errors = [], [], []
        for source, (entries, issue) in zip(sources, result):
            if issue:
                if source.name not in missing:
                    missing.append(source.name)
                errors.append(f"{source.cache_id or source.name} {issue}")
            items.extend(
                a
                for a in entries
                if now - a.timestamp <= 7 * DAY
                and a.timestamp <= now + 300
                and pattern.search(a.title)
            )
        return NewsResult(group_stories((coin, item) for item in items), missing, errors)
