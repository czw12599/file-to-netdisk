"""磁力链接解析器：把「番号 / 关键词」解析成 magnet 链接。

数据源可替换
------------
默认数据源是无极磁力（ØMagnet），通过环境变量 MAGNET_SEARCH_BASE 配置，
其 URL 中用 ``{query}`` 作为关键词占位符::

    MAGNET_SEARCH_BASE=https://0cili.eu/search?q={query}

解析分两步（无极磁力的搜索结果页本身不含 magnet）：

1. 抓搜索结果页：若页面直接含 magnet 就用第一个；
2. 否则解析结果列表（详情页链接 + 文件大小），**挑文件最大的那条**，
   打开它的详情页取 magnet（大小解析不到时退回第一条）。
   只看搜索结果第一页。

以后想换数据源（其他站点、多个站点聚合、自建索引服务等），
只需替换 ``_search_first_magnet()`` 的实现，对外接口保持不变。
"""

import re
import urllib.parse

import httpx

from . import config

# 匹配 magnet:?xt=urn:btih:<hash> 及其后的 &dn= / &tr= 等参数
MAGNET_RE = re.compile(r"magnet:\?xt=urn:btih:[A-Za-z0-9]{32,40}[^\"'\s<>]*")

# 详情页链接候选：无极磁力的 /!xxxx，或路径里带 detail / info / torrent 的同站链接
DETAIL_HREF_RE = re.compile(
    r"""href=["'](/![A-Za-z0-9]+|/[^"']*(?:detail|info|torrent)[^"']*)["']""",
    re.IGNORECASE,
)

# 搜索结果行与文件大小（无极磁力结果页每行含详情链接和如 6.2GB 的大小）
ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
SIZE_RE = re.compile(r"([\d.]+)\s*(TB|GB|MB|KB|B)\b", re.IGNORECASE)
_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}


def _parse_size(row_html: str) -> int:
    """从一行结果 HTML 里解析文件大小（字节数）；解析不到返回 0。"""
    m = SIZE_RE.search(row_html)
    if not m:
        return 0
    try:
        return int(float(m.group(1)) * _SIZE_UNITS[m.group(2).upper()])
    except ValueError:
        return 0


def _rank_detail_urls(html: str, base_url: str) -> list[str]:
    """从搜索结果页提取详情页链接，按文件大小从大到小排序。

    大小解析不到的结果排在后面；完全没有行结构时退回按出现顺序取链接。
    """
    ranked: list[tuple[int, int, str]] = []  # (大小, 出现顺序, 链接)
    seen: set[str] = set()
    for order, row in enumerate(ROW_RE.findall(html)):
        hrefs = DETAIL_HREF_RE.findall(row)
        if not hrefs:
            continue
        url = urllib.parse.urljoin(base_url, hrefs[0])
        if url in seen:
            continue
        seen.add(url)
        ranked.append((_parse_size(row), order, url))
    if not ranked:
        for order, href in enumerate(DETAIL_HREF_RE.findall(html)):
            url = urllib.parse.urljoin(base_url, href)
            if url not in seen:
                seen.add(url)
                ranked.append((0, order, url))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [url for _size, _order, url in ranked]

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class ResolverError(Exception):
    """解析失败（未配置数据源 / 无结果 / 网络错误等）。"""


def magnet_display_name(magnet: str) -> str:
    """从 magnet 链接的 dn 参数里取出文件名（可能为空）。"""
    query = urllib.parse.urlparse(magnet).query
    params = urllib.parse.parse_qs(query)
    return params.get("dn", [""])[0]


async def resolve_to_magnet(text: str) -> str:
    """把用户输入解析为 magnet 链接。

    - 以 ``magnet:?`` 开头：校验后直接使用；
    - 否则视为番号 / 关键词，走搜索数据源取第一条结果。
    """
    text = (text or "").strip()
    if not text:
        raise ResolverError("输入为空，请输入番号、关键词或磁力链接")
    if text.lower().startswith("magnet:?"):
        if "xt=urn:btih:" not in text.lower():
            raise ResolverError("磁力链接不完整：缺少 xt=urn:btih 参数")
        return text
    return await _search_first_magnet(text)


def _extract_magnet(html: str) -> str | None:
    match = MAGNET_RE.search(html)
    if not match:
        return None
    # 页面里的 & 经常被转义成 &amp;，还原一下
    return match.group(0).replace("&amp;", "&")


async def _search_first_magnet(keyword: str) -> str:
    base = config.MAGNET_SEARCH_BASE
    if not base:
        raise ResolverError(
            "磁力搜索数据源已禁用（MAGNET_SEARCH_BASE 为空）："
            "请恢复数据源配置，或直接粘贴 magnet:? 开头的磁力链接"
        )
    url = base.replace("{query}", urllib.parse.quote(keyword))
    try:
        async with httpx.AsyncClient(
            timeout=20,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            html = resp.text

            # 第一步：搜索结果页直接含 magnet
            magnet = _extract_magnet(html)
            if magnet:
                return magnet

            # 第二步：进详情页找（无极磁力 ØMagnet 的结果页只有详情链接），
            # 按文件大小从大到小试，最多试前 3 条
            candidates = _rank_detail_urls(html, str(resp.url))[:3]
            for detail_url in candidates:
                try:
                    dresp = await client.get(detail_url)
                    dresp.raise_for_status()
                except httpx.HTTPError:
                    continue
                magnet = _extract_magnet(dresp.text)
                if magnet:
                    return magnet
    except httpx.HTTPError as exc:
        raise ResolverError(f"搜索数据源请求失败：{exc}") from exc

    raise ResolverError(
        "未解析到磁力链接：搜索无结果，或数据源页面结构已变化"
        "（无极磁力域名会轮换，失效时到 https://cili.st/ 查最新域名后改 MAGNET_SEARCH_BASE）"
    )
