"""Read-only headlines and official releases for instruments in the watchlist."""

import asyncio
import json
import os
import re
import stat
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

import aiohttp

EQN = "https://api.eqn.news/public/v1/news"
PAN = "https://www.panewslab.com/rss.xml?lang=zh&type=NEWS"
BLOCK = "https://api-pro.theblockbeats.info/v1/newsflash"
DAY = 86400

TOPICS = {
    "BTC": r"\b(?:BTC|bitcoin)\b|比特币",
    "HYPE": r"hyperliquid|(?-i:\bHYPE\b)|超液",
    "UNI": r"uniswap|(?-i:(?<![A-Za-z0-9_])UNI(?![A-Za-z0-9_]))",
    "NVDA": r"\b(?:NVDA|NVIDIA)\b|英伟达",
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

    @property
    def headline(self):
        return self.reports[0]

    @property
    def source(self):
        return " · ".join(dict.fromkeys(report.source for report in self.reports))

    @property
    def url(self):
        return self.headline.url


@dataclass
class NewsResult:
    items: list[Story]
    unavailable: list[str]


def report_link(article):
    url = urlsplit(article.url)
    query = tuple(sorted(
        (name, value) for name, value in parse_qsl(url.query, keep_blank_values=True)
        if not name.lower().startswith("utm_") and name not in {"fbclid", "gclid"}
    ))
    return url.netloc.lower(), url.path.rstrip("/"), query


def headline_key(title):
    title = re.sub(r"^(?:数据|分析师|快讯|消息)\s*[:：]\s*", "", title.strip())
    title = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", title.casefold())
    title = title.replace("交易平台", "交易所").replace("bitcoin", "比特币")
    numbers = tuple(re.findall(r"[+−-]?\d+(?:\.\d+)?\s*(?:[%％万亿]|usd|btc|美元|桶)?", title))
    qualifiers = tuple(sorted(set(re.findall(
        r"净流入|净流出|上调|下调|增持|减持|买入|卖出|涨|跌|澄清|否认|修正|更正|确认|"
        r"(?:denies|revises|confirms|inflows?|outflows?)", title
    ))))
    return re.sub(r"[^\w]+", "", title), tuple(n.replace(" ", "") for n in numbers), qualifiers


def group_stories(tagged_reports):
    ordered = sorted(
        tagged_reports, key=lambda pair: (pair[1].pinned, pair[1].timestamp),
        reverse=True,
    )
    groups = []
    links = {}
    for asset, report in ordered:
        identity = report_link(report)
        if identity in links:
            links[identity][1].add(asset)
            continue
        title, numbers, qualifiers = headline_key(report.title)
        match = None
        if title and not (report.date_only or report.pinned):
            for group in groups:
                first = group[0][0]
                if first.pinned or first.date_only:
                    continue
                elapsed = first.timestamp - report.timestamp
                if elapsed > 3 * 3600:
                    break
                other_title, other_numbers, other_qualifiers = group[2]
                if numbers != other_numbers or qualifiers != other_qualifiers:
                    continue
                if title == other_title or (
                    first.source != report.source
                    and min(len(title), len(other_title)) >= 16
                    and SequenceMatcher(None, title, other_title, autojunk=False).ratio() >= 0.88
                ):
                    match = group
                    break
        if match is None:
            match = ([], set(), (title, numbers, qualifiers))
            groups.append(match)
        match[0].append(report)
        match[1].add(asset)
        links[identity] = match
    return [Story(tuple(reports), tuple(sorted(assets))) for reports, assets, _ in groups]


def combine_news(results):
    return NewsResult(
        group_stories(
            (asset, article)
            for asset, result in results.items()
            for story in result.items
            for article in story.reports
        ),
        list(dict.fromkeys(source for result in results.values() for source in result.unavailable)),
    )


@dataclass(frozen=True)
class Source:
    name: str
    ttl: int
    fetch: Callable[[], Awaitable[list[Article]]]
    cache_id: str = ""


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


async def request(s, url, *, secret=False, **kwargs):
    async with s.get(url, allow_redirects=not secret, **kwargs) as response:
        if response.status != 200:
            raise ValueError("资讯端点暂不可用")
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
        db.execute("""create table if not exists news_cache (
            source text primary key, fetched real, items text
        )""")

    def sources(self, session):
        sources = [Source("PANews", 300, lambda: rss(session, "PANews", PAN))]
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

    async def read(self, source, cache_id):
        now = time.time()
        row = self.db.execute(
            "select fetched,items from news_cache where source=?", (cache_id,)
        ).fetchone()
        previous = [Article(**item) for item in json.loads(row["items"])] if row else []
        if row and now - row["fetched"] < source.ttl:
            return previous, False
        if now < self.retry_after.get(cache_id, 0):
            return previous, True
        task = self.inflight.get(cache_id)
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
        ):
            self.retry_after[cache_id] = now + min(source.ttl, 300)
            return previous, True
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
        return items, False

    async def load(self, s, coin):
        sources = self.sources(s)
        result = await asyncio.gather(
            *(self.read(source, source.cache_id or source.name) for source in sources)
        )
        pattern = re.compile(TOPICS[coin], re.I)
        now = time.time()
        items, missing = [], []
        for source, (entries, stale) in zip(sources, result):
            if stale and source.name not in missing:
                missing.append(source.name)
            items.extend(
                a
                for a in entries
                if now - a.timestamp <= 7 * DAY
                and a.timestamp <= now + 300
                and pattern.search(a.title)
            )
        return NewsResult(group_stories((coin, item) for item in items), missing)
