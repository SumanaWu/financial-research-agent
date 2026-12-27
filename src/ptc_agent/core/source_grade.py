"""How far a source can be trusted to be one: official, the issuer's own
words, a publisher, a reprint or a post. Decided by where it is published, by
the program; what it says is not looked at here.

Two pages are two sources only when two publishers stand behind them. A
portal that carries a wire story adds a page, not a source."""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

#: Registries, regulators, exchanges and statistics offices, beside .gov.
_OFFICIAL = frozenset({
    "stlouisfed.org", "europa.eu", "bankofengland.co.uk", "ecb.int", "boj.or.jp", "imf.org", "worldbank.org", "oecd.org", "bis.org",
    "hkexnews.hk", "hkex.com.hk", "cninfo.com.cn", "sse.com.cn", "szse.cn", "bse.cn", "pbc.gov.cn", "jpx.co.jp", "edinet-fsa.go.jp",
    "londonstockexchange.com", "nasdaqtrader.com", "treasurydirect.gov", "finra.org",
})
_OFFICIAL_SUFFIX = re.compile(r"(?:^|\.)(?:gov|mil|int|gov\.[a-z]{2}|go\.(?:jp|kr)|gouv\.fr|gc\.ca|admin\.ch|bund\.de)$")
#: A company's announcement, as it wrote it.
_WIRES = frozenset({"businesswire.com", "prnewswire.com", "globenewswire.com", "newsfilecorp.com", "accesswire.com", "prnasia.com", "acnnewswire.com",
                    "q4web.com", "q4cdn.com"})  # the last two host companies' investor pages
_ISSUER_HOST = re.compile(r"^(?:investors?|ir|newsroom|press)\.")
_ISSUER_PATH = re.compile(r"/(?:investors?|investor-relations|press-releases?|newsroom)/", re.I)
_REPRINTS = frozenset({
    "yahoo.com", "msn.com", "news.google.com", "google.com", "aol.com", "investing.com", "marketscreener.com", "tradingview.com", "stockanalysis.com", "finviz.com",
    "sina.com.cn", "sohu.com", "163.com", "qq.com", "toutiao.com", "eastmoney.com", "10jqka.com.cn", "xueqiu.com", "futunn.com", "moomoo.com", "webull.com",
})
_POSTS = frozenset({"x.com", "twitter.com", "reddit.com", "stocktwits.com", "weibo.com", "facebook.com", "youtube.com", "tiktok.com", "quora.com", "zhihu.com", "medium.com", "substack.com"})
_TWO_LABELS = re.compile(r"\.(?:co|com|net|org|gov|ac|or|ne|go|edu)\.[a-z]{2}$")

OFFICIAL, ISSUER, PRESS, REPRINT, POST = "official", "issuer", "press", "reprint", "post"


def publisher(url: str) -> str:
    """The registered domain of a page, "" for what is not one."""
    host = (urlsplit(url).hostname or "").lower() if "://" in url else ""
    labels = host.split(".")
    if len(labels) < 2:
        return ""
    return ".".join(labels[-3:] if _TWO_LABELS.search(host) and len(labels) > 2 else labels[-2:])


def kind(url: str) -> str:
    """What stands behind the page."""
    parts, domain = urlsplit(url), publisher(url)
    host = (parts.hostname or "").lower()
    if domain in _OFFICIAL or _OFFICIAL_SUFFIX.search(host):
        return OFFICIAL
    if domain in _WIRES:
        return ISSUER
    if domain in _POSTS:
        return POST
    if domain in _REPRINTS or host in _REPRINTS:
        return REPRINT
    return ISSUER if _ISSUER_HOST.match(host) or _ISSUER_PATH.search(parts.path) else PRESS


def grade(sources: Iterable[str]) -> str | None:
    """``official`` (a registry, a regulator or the issuer itself said it),
    ``independent`` (two publishers or more), ``single``, or None when no page
    is named, as for a figure that rests on a data file."""
    pages = [s for s in sources if publisher(s)]
    if not pages:
        return None
    kinds = {kind(p) for p in pages}
    if kinds & {OFFICIAL, ISSUER}:
        return "official"
    return "independent" if len({publisher(p) for p in pages if kind(p) == PRESS}) >= 2 else "single"
