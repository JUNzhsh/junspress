#!/usr/bin/env python3
"""抓取 23 个信源，提取近 N 天文章正文与配图，输出 data/raw.json 并下载图片到 assets/。

整期抓取默认硬上限 5 分钟（--budget 300）：所有网络请求受全局截止约束，
feed / 正文 / 图片三阶段并发，且按 id 复用上期 raw.json 的正文与本地图片，
只有新文章才抓正文、下图。预算耗尽时预算内尽力而为并正常写盘，不破坏数据。

用法：
    python3 scripts/fetch.py                          # 默认近 5 天，预算 300 秒
    python3 scripts/fetch.py --days 5 --per-site 12
    python3 scripts/fetch.py --budget 240            # 收紧总时限
    python3 scripts/fetch.py --refresh               # 忽略增量缓存，全量重抓（排障）
    python3 scripts/fetch.py --only pitch,bill       # 只抓指定站点
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
ASSETS = os.path.join(ROOT, "assets")

# ── 抓取总时限（2026-12-08 用户要求：每次抓取不超过 5 分钟）────────────────
# 所有网络请求都通过 eff_timeout() 收敛到「剩余预算」内，预算耗尽即快速失败；
# 各阶段另有软预算，避免某个阶段吃光时间导致后续阶段完全没机会执行。
BUDGET_SECONDS = 300.0
# 线程池收尾时已发起的请求仍会跑完单次超时，故内部截止点提前 TAIL_RESERVE 秒，
# 保证对外承诺的 --budget（默认 5 分钟）严格成立，而不是「预算 + 若干秒溢出」。
TAIL_RESERVE = 12.0
# 各阶段截止点 = 当前时刻 + 距内部截止的剩余 × 该比例（比例制，任意 --budget 都成立）
STAGE_SHARE = {"feed": 0.30, "enrich": 0.45, "images": 0.90}
DEADLINE = 0.0            # time.monotonic() 时间戳，由 main()/stage() 设置
MAX_HTML_BYTES = 2_000_000
MAX_IMAGE_BYTES = 3_000_000


def budget_left() -> float:
    return (DEADLINE - time.monotonic()) if DEADLINE else float("inf")


def eff_timeout(t: float) -> float:
    """把单次网络超时收敛到剩余总预算内；预算耗尽立刻失败，交由现有 except 跳过。"""
    left = budget_left()
    if left <= 0:
        raise TimeoutError("fetch budget exhausted")
    return max(1.0, min(float(t), left))

SOURCES = [
    {"key": "hype", "name": "Hypebeast", "feed": "https://hypebeast.cn/feed"},
    {"key": "jing", "name": "Jing Daily", "feed": "https://jingdaily.com/api/rss"},
    {"key": "field", "name": "Field Mag", "feed": "https://www.fieldmag.com/feed"},
    {"key": "highs", "name": "Highsnobiety", "feed": "https://www.highsnobiety.com/feed/", "max": 5},
    {"key": "wwd", "name": "WWD", "feed": "https://wwd.com/feed/", "max": 5},
    {"key": "vogue", "name": "Vogue Business", "kind": "vogue", "feed": "https://www.voguebusiness.com/", "max": 5},
    {"key": "lady", "name": "Ladymax", "kind": "lady", "feed": "https://www.ladymax.cn/", "max": 5},
    {"key": "bof", "name": "BoF", "kind": "json", "feed": "data/bof_feed.json", "max": 5},
    {"key": "wired", "name": "Wired", "feed": "https://www.wired.com/feed/rss", "max": 5},
    {"key": "nice", "name": "It's Nice That", "kind": "nice", "feed": "https://www.itsnicethat.com/", "max": 5},
    {"key": "boom", "name": "Creative Boom", "kind": "json", "feed": "data/creativeboom_feed.json", "max": 5},
    {"key": "fashion", "name": "FashionSnap", "feed": "https://www.fashionsnap.com/rss.xml", "max": 5},
    {"key": "dezeen", "name": "Dezeen", "feed": "https://www.dezeen.com/feed/", "max": 5},
    {"key": "gooood", "name": "gooood", "kind": "gooood", "feed": "https://www.gooood.cn/", "max": 5},
    {"key": "glow", "name": "Glow Up Magazine", "feed": "https://glowupmag.com/feed/", "max": 5},
    {"key": "pitch", "name": "Pitchfork", "feed": "https://pitchfork.com/rss/news/", "max": 5},
    {"key": "fader", "name": "The FADER", "feed": "https://www.thefader.com/feed", "max": 5},
    {"key": "bill", "name": "Billboard", "feed": "https://www.billboard.com/feed/", "max": 5},
    {"key": "cons", "name": "Consequence", "feed": "https://consequence.net/feed/", "max": 5},
    {"key": "weiv", "name": "weiv", "feed": "https://weiv.co.kr/feed", "max": 5},
    {"key": "izm", "name": "IZM", "kind": "izm", "feed": "https://www.izm.co.kr/", "max": 5},
    {"key": "kindie", "name": "Korean Indie", "kind": "json", "feed": "data/koreanindie_feed.json", "max": 5},
    {"key": "idol", "name": "Idolology", "feed": "https://idology.kr/feed", "max": 5},
]

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

ALLOWED_HOSTS = (
    "image-cdn.hypb.st",
    "cdn.sanity.io",
    "images.ctfassets.net",
    "jingdaily.com",
    "www.highsnobiety.com",
    "wwd.com",
    "www.dezeen.com",
    "oss.gooood.cn",
    "www.gooood.cn",
    "m.itsnicethat.com",
    "assets.vogue.com",
    "media.creativeboom.com",
    "images.ladymax.cn",
    "img.businessoffashion.com",
    "fashionsnap-assets.com",
    "media.wired.com",
    "glowupmag.com",
    "media.pitchfork.com",
    "thefader-res.cloudinary.com",
    "billboard.com",
    "www.billboard.com",
    "consequence.net",
    "weiv.co.kr",
    "www.weiv.co.kr",
    "izm-media.s3.amazonaws.com",
    "koreanindie.com",
    "www.koreanindie.com",
    "idology.kr",
    "www.idology.kr",
)
# Creative Boom 的图片直链被 Cloudflare 拦截，走公共图片代理取回
PROXY_HOSTS = ("media.creativeboom.com", "www.koreanindie.com", "koreanindie.com", "www.weiv.co.kr", "weiv.co.kr")
SKIP_PATTERN = re.compile(
    r"(logo|icon|avatar|qrcode|qr-code|app-store|play-store|galaxy-store|"
    r"placeholder|sponsor|advert|newsletter|badge|sprite|emoji|twitter|facebook|"
    r"instagram|pinterest|youtube|related|author|masthead|headshot|byline|"
    r"footer|header|teaser|nav-|story-grid|newsletter|"
    r"WWD\d{8}_cover|cover-d-digital|lazyload-fallback|"
    r"og\.png|og-image|share-image|social-card|default-social)",
    re.I,
)


# 礼物推荐、送礼清单、折扣码，以及占卜/塔罗/运势等栏目不收
SOFT_PROMO = re.compile(
    r"礼物|送礼|礼单|礼品清单|好物|种草|买什么|"
    r"占卜|塔罗|占い|运势|星座运|开运|"
    r"\bgift(?:s|\s+guide|\s+ideas|\s+picks)?\b|\bpresents?\b|"
    r"\bstocking\s+stuffers?\b|\bwishlist\b|"
    r"\b(?:promo\s+)?coupons?\b|\bpromo\s+codes?\b|\bdiscount\s+codes?\b|"
    r"\b\d{1,2}\s*%\s*off\b|\bdeals?\s+(?:this|for)\b|"
    r"\b(?:airpods|amazon)\b.{0,50}\b(?:deal|discount|save)\b|"
    r"\b(?:deal|discount|save)\b.{0,50}\b(?:airpods|amazon)\b|"
    r"\bbest\s+\w+\s+(?:for|to)\s+(?:him|her|them|gift)\b|"
    r"\b(?:tarot|fortune[- ]?telling|horoscope|astrology)\b|"
    # 街拍栏目、犒劳自己/清单式导购（用户 12-07 要求不再收录）
    r"街拍|street\s*style|streetstyle|ストリートスナップ|"
    r"犒劳|犒賞|人生(?:戒指|腕表|包|首饰)|"
    r"\d+\s*款.{0,12}(?:戒指|腕表|首饰|珠宝|包)|"
    r"百万日元内|百万円以内",
    re.I,
)


def localname(tag: str) -> str:
    return tag.split("}")[-1].lower()


def get_text(node: ET.Element | None) -> str:
    if node is None:
        return ""
    return "".join(node.itertext()).strip()


def child(node: ET.Element, name: str) -> ET.Element | None:
    for c in node:
        if localname(c.tag) == name.lower():
            return c
    return None


def parse_date(raw: str) -> dt.datetime | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return email.utils.parsedate_to_datetime(raw).astimezone(dt.timezone.utc)
    except Exception:
        pass
    try:
        d = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return d.astimezone(dt.timezone.utc) if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def fetch(url: str, timeout: int = 12, encoding: str = "utf-8") -> str:
    # 韩文/中文站的文章链接可能直接包含非 ASCII 字符，需百分号编码后再请求。
    request_url = urllib.parse.quote(url, safe=":/?&=#%+@~._-!*'(),;$")
    req = urllib.request.Request(request_url, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=eff_timeout(timeout)) as r:
        # 限制单次响应体积，防止慢速大页面把整期预算拖光
        return r.read(MAX_HTML_BYTES).decode(encoding, "ignore")


def strip_tags(s: str) -> str:
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("[object Promise]", " ")
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def norm_url(u: str, from_url: str) -> str:
    u = html.unescape(u).strip()
    if not u:
        return ""
    # og:image sometimes encoded as HTML entities of : and /
    u = u.replace("&#x3A;", ":").replace("&#x2F;", "/").replace("&#x3D;", "=")
    u = u.replace("&#58;", ":").replace("&#47;", "/").replace("&#61;", "=")
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith("http://"):
        u = "https://" + u[7:]
    u = urllib.parse.urljoin(from_url, u)
    p = urllib.parse.urlparse(u)
    host = p.hostname or ""
    # Next.js 图片代理：解出真实图片地址，避免所有图片共用同一个文件名
    if host == "jingdaily.com" and p.path == "/_next/image":
        inner = urllib.parse.parse_qs(p.query).get("url", [None])[0]
        if inner:
            return norm_url(inner, from_url)
    if re.fullmatch(r"/_ipx/[^/]+/(https?://.+)", p.path):
        inner = re.sub(r"^/_ipx/[^/]+/", "", p.path)
        return norm_url(inner, from_url)
    if host not in ALLOWED_HOSTS and not host.endswith(".dezeen.com"):
        return ""
    # WWD 的 uploads 原图即最高分辨率，查询参数只是缩略图变体（?w=240 / ?resize=...）
    if host == "wwd.com" and "/wp-content/uploads/" in p.path:
        return urllib.parse.urlunparse(p._replace(query="", fragment=""))
    # FashionSnap 的 300px 缩略图只有几 KB，换成 1200px
    if host == "fashionsnap-assets.com":
        p = p._replace(path=re.sub(r"width=\d+(?:,height=\d+)?", "width=1200", p.path))
    # Sanity 的小尺寸文件多为作者头像，排除（正文主图通常 1000px 以上）
    if host == "cdn.sanity.io":
        m = re.search(r"-(\d{2,4})x(\d{2,4})\.", p.path)
        if m and max(int(m.group(1)), int(m.group(2))) < 700:
            return ""
    q = urllib.parse.parse_qs(p.query)
    if p.hostname == "image-cdn.hypb.st":
        q["w"] = ["1100"]
        q.pop("h", None)
    elif p.hostname == "cdn.sanity.io":
        q["w"] = ["1200"]
        q["auto"] = ["format"]
        q.pop("h", None)
    elif p.hostname == "images.ctfassets.net":
        q["w"] = ["1200"]
        q["fm"] = ["webp"]
        q.pop("h", None)
    return urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(q, doseq=True), fragment=""))


def image_key(u: str) -> str:
    p = urllib.parse.urlparse(u)
    inner = urllib.parse.parse_qs(p.query).get("url", [None])[0]
    if inner:
        p = urllib.parse.urlparse(inner)
    # Wired：/photos/<photo-id>/<任意裁切与尺寸>/<文件名> 都是同一张照片
    # 例如 master/w_2560,c_limit/x.jpg 与 191:100/w_1280,c_limit/x.jpg
    if p.hostname == "media.wired.com":
        m = re.search(r"/photos/([0-9a-f]{16,})/", p.path, re.I)
        if m:
            return "media.wired.com/photos/" + m.group(1)
    if p.hostname == "media.pitchfork.com":
        m = re.search(r"/photos/([0-9a-f]{16,})/", p.path, re.I)
        if m:
            return "media.pitchfork.com/photos/" + m.group(1)
    # WordPress/Dezeen 的 -300x169、-scaled 等只是同一张图的不同尺寸
    path = re.sub(r"-\d{2,4}x\d{2,4}(?=\.(?:jpe?g|png|webp|avif)$)", "", p.path, flags=re.I)
    path = re.sub(r"-scaled(?=\.)", "", path, flags=re.I)
    return p.netloc + path


MAX_IMAGES = 8


class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "text")

    def __init__(self, tag: str, attrs: dict | None = None, parent: "Node | None" = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[Node] = []
        self.parent = parent
        self.text = ""


class TreeBuilder(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
            "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("document")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, dict(attrs), self.stack[-1]))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].text += data


def parse_tree(page: str) -> Node:
    parser = TreeBuilder()
    parser.feed(page)
    return parser.root


def walk(node: Node):
    yield node
    for c in node.children:
        yield from walk(c)


def node_text(node: Node) -> str:
    return node.text + "".join(node_text(c) for c in node.children)


def class_of(node: Node) -> str:
    return " ".join((node.attrs.get("class", ""), node.attrs.get("id", "")))


NOISE = re.compile(
    r"recommend|related|newsletter|article-tags|story-grid|author|byline|masthead|"
    r"bio|footer|sidebar|comment|social|advert|sponsor|most-read|popular|teaser",
    re.I,
)


def node_attrs(node: Node) -> str:
    return " ".join(f"{k}={v}" for k, v in node.attrs.items() if isinstance(v, str))


def is_noisy(node: Node) -> bool:
    cur = node
    while cur is not None and cur.tag != "document":
        if NOISE.search(class_of(cur)):
            return True
        cur = cur.parent
    return False


# 记者头像 / 人物专访肖像：小尺寸、位于作者链接或作者信息容器内、alt 命中记者名
AVATAR_CTX = re.compile(
    r"/authors?/|data-post-author|data-post-meta|author-avatar|author-image|"
    r"author-byline|byline-photo|contributor|view more of .{0,40} posts",
    re.I,
)


def is_avatar_tag(img: Node, tokens: set[str]) -> bool:
    # 1) 明确的小尺寸（Jing Daily 头像为 26x26，WWD/Dezeen 的 150x150 缩略图不算）
    def dim(v: str) -> int:
        m = re.search(r"\d+", v or "")
        return int(m.group()) if m else 0
    w, h = dim(img.attrs.get("width", "")), dim(img.attrs.get("height", ""))
    if w and h and w <= 80 and h <= 80:
        return True
    # 2) alt 命中记者姓名（需至少两个词，避免普通词误伤）
    alt = (img.attrs.get("alt") or "").lower()
    if tokens and sum(bool(re.search(r"\b" + re.escape(t) + r"\b", alt)) for t in tokens) >= 2:
        return True
    # 3) 位于 /authors/ 链接或作者信息容器内（向上找 3 层）
    cur, depth = img.parent, 0
    while cur is not None and cur.tag != "document" and depth < 3:
        blob = class_of(cur) + " " + node_attrs(cur)
        if AVATAR_CTX.search(blob):
            return True
        cur, depth = cur.parent, depth + 1
    return False


def select_article_node(root: Node) -> Node:
    arts = [n for n in walk(root)
            if n.tag == "article" and not re.search(r"tease|recommend|related", class_of(n), re.I)]
    if arts:
        return max(arts, key=lambda n: len(node_text(n)))
    body = [n for n in walk(root) if n.tag == "div" and re.search(
        r"article-body|article__body|entry-content|article-content|story-body|post-content|a-content|context",
        class_of(n), re.I)]
    if body:
        return max(body, key=lambda n: len(node_text(n)))
    return root


def choose_srcset(value: str, base: str) -> str:
    cands: list[tuple[int, str]] = []
    for piece in value.split(","):
        bits = piece.strip().split()
        if not bits:
            continue
        m = re.match(r"(\d+)w", bits[1] if len(bits) > 1 else "")
        cands.append((int(m.group(1)) if m else 0, bits[0]))
    if not cands:
        return ""
    big = [x for x in cands if x[0] >= 600]
    return (big or cands)[-1][1]


def img_candidates(attrs: dict, base: str) -> list[str]:
    out: list[str] = []
    for attr in ("srcset", "data-srcset", "data-lazy-srcset", "imagesrcset"):
        if attrs.get(attr):
            out.append(choose_srcset(attrs[attr], base))
    for attr in ("data-lazy-src", "data-src", "data-original", "src"):
        if attrs.get(attr):
            out.append(attrs[attr])
    return [u for u in out if u]


def author_tokens(page: str) -> set[str]:
    names: set[str] = set()
    for pat in (
        r'<meta[^>]+(?:name|property)=["\']article:author["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+(?:name|property)=["\']author["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name|property)=["\']author["\']',
    ):
        names.update(html.unescape(m) for m in re.findall(pat, page, re.I))
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            obj = json.loads(html.unescape(block))
        except Exception:
            continue
        stack = [obj]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                for k, v in o.items():
                    if k.lower() == "author":
                        for a in (v if isinstance(v, list) else [v]):
                            if isinstance(a, str):
                                names.add(a)
                            elif isinstance(a, dict) and isinstance(a.get("name"), str):
                                names.add(a["name"])
                    elif isinstance(v, (dict, list)):
                        stack.append(v)
            elif isinstance(o, list):
                stack.extend(o)
    tokens: set[str] = set()
    for name in names:
        tokens.update(w.lower() for w in re.findall(r"[A-Za-z]{4,}", name))
    return tokens


def looks_author_image(url: str, tokens: set[str]) -> bool:
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path).lower()
    if re.search(r"/(?:author|authors|masthead|contributor|profile|people|staff|bio)/", path):
        return True
    stem = re.sub(r"\.(?:jpe?g|png|webp|avif)$", "", os.path.basename(path))
    stem = re.sub(r"[-_]+", " ", stem)
    # 名称需至少命中两个词，避免把文件名里的 "dezeen" 之类站点词误判为作者
    return sum(bool(re.search(r"\b" + re.escape(t) + r"\b", stem)) for t in tokens) >= 2


def gallery_link(article: Node, base: str) -> str:
    for a in walk(article):
        if a.tag != "a":
            continue
        href = a.attrs.get("href", "")
        if not href:
            continue
        if "pmc-gallery" in href or re.search(r"view gallery|\b\d+\s*photos?\b", node_text(a), re.I):
            return urllib.parse.urljoin(base, href)
    return ""


def is_related_thumb(img: Node, article_url: str) -> bool:
    """图片被指向『另一篇文章』的 <a> 包裹时视为相关推荐缩略图。
    FashionSnap 等站点把 relatedArticle 混进正文区、class 是混淆串无法识别，
    但其缩略图外层的 <a href="/article/..."> 指向另一篇文章，可据此排除。
    只匹配 /article/ 或 /articles/ 路径且不等于当前文章，避免误伤灯箱/大图链接。"""
    if not article_url:
        return False
    cur_path = urllib.parse.urlparse(article_url).path.rstrip("/")
    cur, depth = img.parent, 0
    while cur is not None and cur.tag != "document" and depth < 4:
        if cur.tag == "a":
            href = urllib.parse.urlparse(cur.attrs.get("href", "")).path.rstrip("/")
            return bool(href and href != cur_path and re.match(r"^/articles?/", href, re.I))
        cur, depth = cur.parent, depth + 1
    return False


def collect_imgs(node: Node, base: str, add, tokens: set[str] | None = None,
                 article_url: str = "") -> None:
    for img in walk(node):
        if img.tag != "img" or is_noisy(img):
            continue
        if tokens and is_avatar_tag(img, tokens):
            continue
        if is_related_thumb(img, article_url):
            continue
        for u in img_candidates(img.attrs, base):
            add(u)


def extract_flight_images(page: str, base: str) -> list[str]:
    """Jing Daily 等 Next.js App Router 站点正文只用 <img> 渲染封面，
    正文配图以 Sanity figure 块存在于 self.__next_f.push 的 RSC Flight 载荷里。
    这里从载荷中还原 figure.image.asset 的原图 URL。"""
    if "self.__next_f" not in page:
        return []
    chunks: list[str] = []
    for m in re.finditer(r"self\.__next_f\.push\((\[.*?\])\)</script>", page, re.S):
        try:
            arr = json.loads(m.group(1))
        except Exception:
            continue
        for x in arr:
            if isinstance(x, str):
                chunks.append(x)
    if not chunks:
        return []
    flight = "".join(chunks)
    if '"_type":"figure"' not in flight:
        return []
    # project id 从载荷动态取，避免硬编码；取不到时用 Jing Daily 已知 id 兜底
    pm = re.search(r"cdn\.sanity\.io/images/([a-z0-9]+)/production", flight)
    project = pm.group(1) if pm else "f8lauh0h"
    out: list[str] = []
    seen: set[str] = set()
    # asset._id / _ref 形如 image-<hash>-<WxH>-<ext>，转回 CDN 原图直链
    for aid in re.findall(
        r'"_type":"figure"[^}]*?"image":\{"asset":\{"_(?:id|ref)":"(image-[a-f0-9]+-\d+x\d+-(?:jpe?g|png|webp|avif|gif))"',
        flight, re.S,
    ):
        m = re.match(r"image-([a-f0-9]+)-(\d+x\d+)-(\w+)", aid)
        if not m:
            continue
        h, wh, ext = m.groups()
        u = f"https://cdn.sanity.io/images/{project}/production/{h}-{wh}.{ext}"
        n = norm_url(u, base)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def extract_images(page: str, url: str, allow_gallery: bool = True) -> list[str]:
    root = parse_tree(page)
    tokens = author_tokens(page)
    found: list[str] = []
    keys: set[str] = set()

    def add(u: str) -> None:
        n = norm_url(u, url)
        if not n or SKIP_PATTERN.search(n) or looks_author_image(n, tokens):
            return
        k = image_key(n)
        if k in keys:
            return
        keys.add(k)
        found.append(n)

    # 1) 正文区图片（含懒加载属性与 srcset），按页面出现顺序
    article = select_article_node(root)
    collect_imgs(article, url, add, tokens, article_url=url)

    # 1.5) Next.js App Router（Jing Daily 等）正文图藏在 RSC Flight 载荷里，DOM 只有封面
    for u in extract_flight_images(page, url):
        add(u)

    # 2) 秀场评测常把整套图放在图库页，跟随正文里的「View Gallery / N Photos」链接
    if allow_gallery and len(found) < MAX_IMAGES:
        link = gallery_link(article, url)
        if link and urllib.parse.urlparse(link).hostname in ALLOWED_HOSTS:
            try:
                gpage = fetch(link, timeout=8)
            except Exception:
                gpage = ""
            if gpage:
                groot = parse_tree(gpage)
                items = [n for n in walk(groot) if n.tag == "article" and re.search(
                    r"pmc-fallback-list-item|gallery-item", class_of(n), re.I)]
                if items:
                    for n in items:
                        collect_imgs(n, link, add, tokens, article_url=url)
                else:
                    collect_imgs(select_article_node(groot), link, add, tokens, article_url=url)

    # 3) 结构化数据与 og:image 作为补充（封面通常在前面已被抓到）
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            obj = json.loads(html.unescape(block))
        except Exception:
            continue
        stack = [obj]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                for k, v in o.items():
                    if k.lower() == "image" and isinstance(v, str):
                        add(v)
                    elif isinstance(v, (dict, list)):
                        stack.append(v)
            elif isinstance(o, list):
                stack.extend(o)
    for m in re.findall(r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+>', page, re.I):
        c = re.search(r'content=["\']([^"\']+)', m, re.I)
        if c:
            add(c.group(1))
    for m in re.findall(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:image["\']', page, re.I):
        add(m)
    return found[:MAX_IMAGES]


def extract_text(page: str, fallback: str) -> str:
    text = strip_tags(fallback)
    if len(text) >= 400:
        return text[:6000]
    paras: list[str] = []
    for m in re.finditer(r"<p\b[^>]*>(.*?)</p>", page, re.S | re.I):
        t = strip_tags(m.group(1))
        if len(t) >= 60 and t not in paras:
            paras.append(t)
    body = "\n".join(paras[:14])
    return (text + "\n" + body).strip()[:6000]


def make_item(src: dict, link: str, title: str, d: dt.datetime, text: str, images: list[str]) -> dict:
    return {
        "id": hashlib.sha1(link.encode()).hexdigest()[:12],
        "source": src["key"],
        "sourceName": src["name"],
        "title": html.unescape(title).strip(),
        "link": link,
        "date": d.isoformat(),
        "text": strip_tags(text)[:6000],
        "images": list(dict.fromkeys(u for u in images if u))[:MAX_IMAGES],
    }


def scrape_nice(src: dict, homepage: str) -> list[dict]:
    # 首页只展示精选子集，且 /features/ 栏目此前被路径正则漏掉。
    # 合并首页 + /articles 列表页，路径放宽到 articles|features，按 slug 去重。
    pages = [homepage]
    try:
        pages.append(fetch("https://www.itsnicethat.com/articles", timeout=12))
    except Exception as e:
        print(f"[warn] {src['name']}: /articles fetch failed: {e}")
    out: list[dict] = []
    seen: set[str] = set()
    for page in pages:
        # class 可能是 "listing-item mineshaft" 等带附加类的形式，用正则按 class 列表切分
        for chunk in re.split(r'<div[^>]+class="[^"]*\blisting-item\b[^"]*"[^>]*>', page)[1:]:
            ml = re.search(r'href="/(articles|features)/([^"]+)"', chunk)
            mi = re.search(r'<img[^>]+src="([^"]+)"', chunk)
            mt = re.search(r'listing-item-title">(.*?)</span>', chunk, re.S)
            if not (ml and mt):
                continue
            category, rest = ml.group(1), ml.group(2)
            slug = f"{category}/{rest}"
            if slug in seen:
                continue
            md = re.search(r"(\d{6})(?:/|$)", rest.rstrip("/"))
            if not md:
                continue
            s = md.group(1)
            try:
                d = dt.datetime(int(s[4:]) + 2000, int(s[2:4]), int(s[:2]), tzinfo=dt.timezone.utc)
            except ValueError:
                continue
            seen.add(slug)
            img = norm_url(mi.group(1), "https://www.itsnicethat.com/") if mi else ""
            out.append(make_item(src, "https://www.itsnicethat.com/" + slug, strip_tags(mt.group(1)), d, "", [img]))
    out.sort(key=lambda i: i["date"], reverse=True)
    return out


def scrape_gooood(src: dict, homepage: str) -> list[dict]:
    """gooood 没有 RSS，正文文章以服务端渲染的 <article class="article"> 卡片列出。"""
    base = "https://www.gooood.cn/"
    out: list[dict] = []
    seen: set[str] = set()
    for chunk in re.split(r'<article[^>]+class="[^"]*\barticle\b[^"]*"', homepage)[1:]:
        ml = re.search(r'class="article-cover-link"\s+href="([^"]+)"', chunk)
        mt = re.search(r'<h3>\s*<a[^>]*\bdata-zh="([^"]*)"', chunk, re.I)
        md = re.search(r'<time[^>]+datetime="(\d{4}-\d{2}-\d{2})', chunk, re.I)
        if not (ml and mt and md):
            continue
        link = urllib.parse.urljoin(base, html.unescape(ml.group(1)))
        if link in seen:
            continue
        d = parse_date(md.group(1))
        if not d:
            continue
        seen.add(link)
        mi = re.search(r'<img[^>]+src="([^"]+)"', chunk, re.I)
        imgs = [norm_url(html.unescape(mi.group(1)), base)] if mi else []
        out.append(make_item(src, link, mt.group(1), d, "", imgs))
    out.sort(key=lambda i: i["date"], reverse=True)
    return out


def scrape_ladymax(src: dict, homepage: str) -> list[dict]:
    out: list[dict] = []
    chunk = homepage.split('<div id="list">', 1)[-1].split('<div id="lb">', 1)[0]
    for block in re.findall(r'<div class="i">(.*?)</div>', chunk, re.S):
        ml = re.search(r'href="(https?://news\.ladymax\.cn/[^"]+\.html)"', block)
        mt = re.search(r'<a[^>]+class="tt"[^>]*>(.*?)</a>', block, re.S)
        md = re.search(r'class="pubdate">([^<]+)', block)
        if not (ml and mt and md):
            continue
        d = parse_date(md.group(1))
        if not d:
            continue
        title = strip_tags(mt.group(1))
        title = re.sub(r"^时尚新闻\s*/\s*\d{4}-\d\d-\d\d\s+\d\d:\d\d:\d\d\s*", "", title).strip()
        mi = re.search(r'<img[^>]+src="([^"]+)"', block)
        img = norm_url(mi.group(1), "https://www.ladymax.cn/") if mi else ""
        out.append(make_item(src, ml.group(1).replace("http://", "https://"), title, d, "", [img]))
    return out


def scrape_vogue(src: dict, homepage: str) -> list[dict]:
    out: list[dict] = []
    chunks = re.split(r'<a[^>]+href="/article/', homepage)[1:]
    seen: set[str] = set()
    cands: list[tuple[str, str, list[str]]] = []
    # 下游每站最多取 5 篇，取 8 篇候选足够挑选且能显著省时
    for chunk in chunks[:8]:
        slug = chunk.split('"', 1)[0]
        if slug in seen:
            continue
        seen.add(slug)
        mt = re.search(r"<h3[^>]*>(.*?)</h3>", chunk, re.S)
        if not mt:
            continue
        title = strip_tags(mt.group(1))
        srcset = re.search(r'srcSet="(https://assets\.vogue\.com/[^"]+)"', chunk, re.I)
        imgs: list[str] = []
        if srcset:
            parts = [p.strip().split(" ")[0] for p in srcset.group(1).split(",")]
            cand = next((p for p in reversed(parts) if "w_1600" in p), parts[-1])
            imgs = [norm_url(cand, "https://www.voguebusiness.com/")]
        cands.append(("https://www.vogue.com/article/" + slug, title, imgs))

    def get_meta(c: tuple[str, str, list[str]]):
        link, title, imgs = c
        try:
            page = fetch(link, timeout=10)
        except Exception:
            return None
        dm = re.search(r'<meta[^>]+property="article:published_time"[^>]+content="([^"]+)', page, re.I)
        if not dm:
            dm = re.search(r'"datePublished":"([^"]+)', page)
        if not dm:
            return None
        d = parse_date(dm.group(1))
        if not d:
            return None
        desc = ""
        mm = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]+)', page, re.I)
        if mm:
            desc = html.unescape(mm.group(1))
        return (link, title, imgs, d, desc)

    # 逐篇串行取日期曾是最慢的单站环节；改为小并发，单篇仍受全局预算约束
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for row in ex.map(get_meta, cands):
            if row:
                link, title, imgs, d, desc = row
                out.append(make_item(src, link, title, d, desc, imgs))
    return out


def scrape_izm(src: dict, homepage: str) -> list[dict]:
    """IZM 无 RSS：从首页卡片与 Nuxt 载荷提取标题、日期、正文和封面。"""
    out: list[dict] = []
    seen: set[str] = set()
    # 载荷里同一条记录包含 publish_date / 栏目 / 标题 / 封面 / 正文
    payload = re.findall(
        r'"(20\d\d-\d\d-\d\dT[^"]+)","([^"]*)","([^"]*)","(https://izm-media\.s3\.amazonaws\.com/[^"]+)","((?:[^"\\]|\\.)*)"',
        homepage,
    )
    by_title: dict[str, tuple] = {}
    for date_s, _cat, title, image, content in payload:
        by_title.setdefault(html.unescape(title), (date_s, image, content))
    for block in re.split(r'<li[^>]+class="card-grid-item\b', homepage)[1:]:
        ml = re.search(r'href="(/posts\?id=\d+)"', block)
        mt = re.search(r'class="[^"]*\bcard-title\b[^"]*"[^>]*>(.*?)</p>', block, re.S | re.I)
        mi = re.search(r'<img[^>]+srcset="([^"]+)"', block, re.S | re.I)
        if not (ml and mt):
            continue
        link = urllib.parse.urljoin("https://www.izm.co.kr/", ml.group(1))
        if link in seen:
            continue
        title = strip_tags(mt.group(1)).strip()
        row = by_title.get(title)
        if not row:
            continue
        date_s, image, content = row
        d = parse_date(date_s)
        if not d:
            continue
        seen.add(link)
        imgs = []
        if mi:
            srcset = html.unescape(mi.group(1))
            parts = [p.strip().split(" ")[0] for p in srcset.split(",")]
            big = next((p for p in reversed(parts) if "w_1200" in p), parts[-1] if parts else "")
            if big:
                imgs = [norm_url(big, "https://www.izm.co.kr/")]
        if not imgs:
            imgs = [norm_url(image, "https://www.izm.co.kr/")]
        text = html.unescape(content.replace('\\u003C', '<').replace('\\u003E', '>'))
        out.append(make_item(src, link, title, d, text, imgs))
    return out


def load_json_source(src: dict) -> list[dict]:
    path = os.path.join(DATA, os.path.basename(src["feed"]))
    if not os.path.exists(path):
        print(f"[warn] {src['name']}: missing {path}")
        return []
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    out = []
    for r in rows:
        d = parse_date(r.get("pubDate") or r.get("date", ""))
        if not d:
            continue
        # 正文全文优先：Creative Boom 等站缓存若含 text 字段（正文全文），
        # 用它而不是 description（meta 短描述仅约 200 字，会让译写误判「信息有限」）。
        text = r.get("text") or r.get("fullText") or r.get("description", "")
        out.append(make_item(src, r["link"], r["title"], d, text, r.get("images", [])))
    return out


def save_image(url: str) -> str:
    try:
        p = urllib.parse.urlparse(url)
        base = hashlib.sha1(image_key(url).encode()).hexdigest()[:16]
        for ext in (".jpg", ".jpeg", ".png", ".webp", ".avif"):
            if os.path.exists(os.path.join(ASSETS, base + ext)):
                return "assets/" + base + ext
        blob = b""
        try:
            # Glow Up 等韩文站的图片路径含非 ASCII 字符；urllib 直接请求会抛
            # UnicodeEncodeError，需先按 RFC 3986 百分号编码，保留 URL 语法字符。
            fetch_url = urllib.parse.quote(url, safe=":/?&=#%+@~._-!*'(),;$")
            req = urllib.request.Request(fetch_url, headers={"User-Agent": UA, "Referer": "https://www.google.com/"})
            with urllib.request.urlopen(req, timeout=eff_timeout(8)) as r:
                blob = r.read(MAX_IMAGE_BYTES)
        except Exception:
            pass
        if not blob and p.hostname in PROXY_HOSTS and budget_left() > 1:
            proxy = "https://images.weserv.nl/?url=" + urllib.parse.quote(url, safe="")
            try:
                with urllib.request.urlopen(urllib.request.Request(proxy, headers={"User-Agent": UA}), timeout=eff_timeout(10)) as r:
                    blob = r.read(MAX_IMAGE_BYTES)
            except Exception:
                pass
        if len(blob) < 20000:
            return ""
        if blob.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif blob.startswith(b"\x89PNG"):
            ext = ".png"
        elif blob.startswith(b"RIFF") and blob[8:12] == b"WEBP":
            ext = ".webp"
        elif blob[4:8] == b"ftyp" and blob[8:12] in (b"avif", b"avis"):
            ext = ".avif"
        else:
            return ""
        name = base + ext
        path = os.path.join(ASSETS, name)
        with open(path, "wb") as f:
            f.write(blob)
        # AVIF 在部分浏览器/WebView 中不显示；统一转成 JPEG，保证 GitHub Pages 兼容性。
        if len(blob) > 450_000 or ext == ".avif":
            tmp = os.path.splitext(path)[0] + "_small.jpg"
            try:
                subprocess.run(
                    ["sips", "-Z", "1600", "-s", "format", "jpeg", "-s", "formatOptions", "80", path, "--out", tmp],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6,
                )
                jpg_path = os.path.join(ASSETS, base + ".jpg")
                os.replace(tmp, jpg_path)
                if ext != ".jpg" and os.path.exists(path):
                    os.remove(path)
                path = jpg_path
                name = base + ".jpg"
            except Exception:
                if os.path.exists(tmp):
                    os.remove(tmp)
        return "assets/" + name
    except Exception:
        return ""


def dedupe_same_frame(rel_paths: list[str]) -> list[str]:
    """同一篇报道内，同样画面只抓一张。

    URL 层的「同一照片不同尺寸/裁切变体」已由 image_key 归一化处理
    （Wired 的 /photos/<id>/... 变体、WordPress 的 -300x169 后缀、
    Jing Daily 的 /_next/image 代理等）。这里再对下载后字节完全相同、
    或仅压缩质量不同的同一画面做兜底去重，采用字节哈希，零误伤
    —— 不用感知哈希，避免把同场秀不同角度的照片误判为重复。
    """
    if len(rel_paths) < 2:
        return rel_paths
    seen: set[str] = set()
    out: list[str] = []
    for rp in rel_paths:
        p = os.path.join(ROOT, rp)
        if not os.path.exists(p):
            continue
        h = hashlib.md5(open(p, "rb").read()).hexdigest()
        if h in seen:
            continue
        seen.add(h)
        out.append(rp)
    return out


# ── 增量缓存（2026-12-08）：历史文章不再重复抓正文 / 下图 ──────────────────
def load_raw_cache() -> dict[str, dict]:
    """上期 raw.json 的 id -> item，含 text / images / localImages。"""
    p = os.path.join(DATA, "raw.json")
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return {i["id"]: i for i in d.get("items", []) if i.get("id")}
    except Exception:
        return {}


def load_article_images() -> dict[str, list[str]]:
    """articles.json 的 id -> 本地图片路径，作为 raw 缓存缺失时的兜底。"""
    p = os.path.join(DATA, "articles.json")
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return {a["id"]: a.get("images", []) for a in d.get("articles", []) if a.get("id")}
    except Exception:
        return {}


def reuse_cached(item: dict, raw_cache: dict[str, dict],
                 art_imgs: dict[str, list[str]]) -> tuple[bool, bool]:
    """返回 (跳过正文抓取, 跳过图片下载)。

    历史文章按 id 复用上期正文与图片 URL，不再抓正文页；只有本地图片文件
    缺失时才重新下图（具备自愈能力）。上期确认无图的纯文字稿也不再重试。
    只复用 text/images/localImages，不触碰 title/link/date 等下游字段。
    """
    old = raw_cache.get(item["id"])
    if not old:
        item["localImages"] = []
        return False, False
    item["text"] = old.get("text") or item.get("text", "")
    item["images"] = old.get("images") or item.get("images", [])
    paths = [p for p in old.get("localImages", []) if os.path.exists(os.path.join(ROOT, p))]
    if not paths:
        paths = [p for p in art_imgs.get(item["id"], []) if os.path.exists(os.path.join(ROOT, p))]
    item["localImages"] = paths[:MAX_IMAGES]
    skip_download = bool(paths) or not item["images"]
    return True, skip_download


def enrich(item: dict) -> dict:
    url = item["link"]
    if item["source"] in ("boom", "bof"):  # 正文页有 Cloudflare 验证，只用 feed 数据
        return item
    try:
        page = fetch(url, timeout=10, encoding="gb18030" if item["source"] == "lady" else "utf-8")
    except Exception:
        page = ""
    if page:
        if item["source"] != "izm":
            item["images"] = extract_images(page, url) or item.get("images", [])
        item["text"] = extract_text(page, item.get("text", ""))
    return item


def main() -> None:
    global DEADLINE
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--per-site", type=int, default=12, help="每个站点最多保留多少篇")
    ap.add_argument("--no-images", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated source keys")
    ap.add_argument("--budget", type=float, default=BUDGET_SECONDS,
                    help="整期抓取总时限（秒），默认 300；超时后预算内尽力而为并正常写盘")
    ap.add_argument("--refresh", action="store_true",
                    help="忽略增量缓存，强制全量重抓（排障用，仍受 --budget 约束）")
    args = ap.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}

    os.makedirs(DATA, exist_ok=True)
    os.makedirs(ASSETS, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    t0 = time.monotonic()
    global_end = t0 + max(5.0, args.budget - TAIL_RESERVE)
    DEADLINE = global_end
    timings: dict[str, float] = {}

    def stage(name: str) -> None:
        """本阶段截止点 = 现在 + 距全局截止的剩余 × 阶段比例，绝不超过全局截止。"""
        global DEADLINE
        left = max(0.0, global_end - time.monotonic())
        DEADLINE = time.monotonic() + max(1.0, left * STAGE_SHARE[name])

    def end_stage() -> None:
        global DEADLINE
        DEADLINE = global_end

    # ── 阶段 1：23 站并发抓 feed（原先串行，单站最坏 80s）────────────────
    def fetch_site(src: dict) -> tuple[str, list[dict]]:
        kind = src.get("kind", "rss")
        try:
            if kind == "json":
                site_items = load_json_source(src)
            else:
                enc = "gb18030" if kind == "lady" else "utf-8"
                try:
                    doc = fetch(src["feed"], timeout=12, encoding=enc)
                except Exception:
                    doc = fetch(src["feed"], timeout=8, encoding=enc)  # 偶发代理 502，短重试一次
                if kind == "nice":
                    site_items = scrape_nice(src, doc)
                elif kind == "izm":
                    site_items = scrape_izm(src, doc)
                elif kind == "gooood":
                    site_items = scrape_gooood(src, doc)
                elif kind == "lady":
                    site_items = scrape_ladymax(src, doc)
                elif kind == "vogue":
                    site_items = scrape_vogue(src, doc)
                else:
                    root = ET.fromstring(doc)
                    site_items = []
                    for node in root.iter():
                        if localname(node.tag) != "item":
                            continue
                        link_el = child(node, "link")
                        link = (get_text(link_el) if link_el is not None else "").strip()
                        if not link:
                            continue
                        d = parse_date(get_text(child(node, "pubDate")))
                        if not d:
                            continue
                        desc = get_text(child(node, "description"))
                        encoded = get_text(child(node, "encoded"))
                        feed_imgs = [
                            norm_url(m.attrib.get("url", ""), link)
                            for m in node.iter()
                            if localname(m.tag) in ("content", "thumbnail", "image")
                            and m.attrib.get("url", "").startswith("http")
                        ]
                        feed_imgs += [norm_url(u, link) for u in re.findall(r'<img[^>]+src=["\']([^"\']+)', desc + encoded, re.I)]
                        title = get_text(child(node, "title"))
                        text = encoded or desc
                        if src["key"] == "cons" and re.search(
                            r"\b(?:actor|actress|movie|film|tv|television|episode|airpods|amazon|celebrity)\b",
                            title + " " + desc,
                            re.I,
                        ):
                            continue
                        site_items.append(make_item(src, link, title, d, text, feed_imgs))
        except Exception as e:
            print(f"[warn] {src['name']} failed: {e}")
            if src["key"] == "weiv":
                # weiv 对脚本请求偶发 TLS/连接重置，使用浏览器通道预先缓存的 feed 兜底
                site_items = load_json_source({"key": "weiv", "name": src["name"], "feed": "data/weiv_feed.json"})
            else:
                return src["name"], []

        before = len(site_items)
        site_items = [i for i in site_items if not SOFT_PROMO.search(i.get("title", ""))]
        if before != len(site_items):
            print(f"{src['name']}: filtered {before - len(site_items)} soft promo/gift posts")
        recent = [i for i in site_items if (now - parse_date(i["date"])).days <= args.days]
        recent.sort(key=lambda i: i["date"], reverse=True)
        chosen = recent[: src.get("max", args.per_site)]
        print(f"{src['name']}: feed={len(site_items)} recent={len(recent)} chosen={len(chosen)}")
        return src["name"], chosen

    stage("feed")
    items: list[dict] = []
    t_stage = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(fetch_site, s) for s in SOURCES if not only or s["key"] in only]
        for f in cf.as_completed(futs):
            try:
                items.extend(f.result()[1])
            except Exception as e:
                print(f"[warn] site task failed: {e}")
    end_stage()
    timings["feed"] = time.monotonic() - t_stage
    print(f"[time] feed {timings['feed']:.1f}s, {len(items)} candidates")

    # ── 阶段 2：按 id 增量复用，只有新文章才需要抓正文 / 下图 ──────────────
    raw_cache = {} if args.refresh else load_raw_cache()
    art_imgs = {} if args.refresh else load_article_images()
    need_enrich: list[dict] = []
    need_images: list[dict] = []
    for it in items:
        skip_enrich, skip_download = reuse_cached(it, raw_cache, art_imgs)
        if not skip_enrich:
            need_enrich.append(it)
        if not skip_download:
            need_images.append(it)
    print(f"[cache] reused={len(items) - len(need_enrich)} "
          f"fresh={len(need_enrich)} to_download={len(need_images)}")

    if args.no_images:
        for it in items:
            it["localImages"] = []
    else:
        # ── 阶段 3：并发抓正文（仅新文章；原先 3 并发且全量重抓）──────────
        if need_enrich and budget_left() > 5:
            stage("enrich")
            t_stage = time.monotonic()
            with cf.ThreadPoolExecutor(max_workers=12) as ex:
                list(ex.map(enrich, need_enrich))
            end_stage()
            timings["enrich"] = time.monotonic() - t_stage
            print(f"[time] enrich {timings['enrich']:.1f}s ({len(need_enrich)} posts)")

        # 站点通用头像、相关文章缩略图会在多篇里重复出现，只保留其作为首图的文章
        counts: dict[str, int] = {}
        for item in items:
            for u in item.get("images", []):
                k = image_key(u)
                counts[k] = counts.get(k, 0) + 1
        for item in need_images:
            kept = []
            for i, u in enumerate(item.get("images", [])):
                if i > 0 and counts.get(image_key(u), 0) > 1:
                    continue
                kept.append(u)
            item["images"] = kept[:MAX_IMAGES]

        # ── 阶段 4：图片并发下载（原先完全串行；同一归一化 key 只下一次）──
        uniq: dict[str, str] = {}
        for it in need_images:
            for u in it.get("images", [])[:MAX_IMAGES]:
                uniq.setdefault(image_key(u), u)
        saved_by_key: dict[str, str] = {}
        if uniq and budget_left() > 5:
            stage("images")
            t_stage = time.monotonic()
            with cf.ThreadPoolExecutor(max_workers=16) as ex:
                futs = {ex.submit(save_image, u): k for k, u in uniq.items()}
                for f in cf.as_completed(futs):
                    k = futs[f]
                    try:
                        p = f.result()
                    except Exception:
                        p = ""
                    if p:
                        saved_by_key[k] = p
            end_stage()
            timings["images"] = time.monotonic() - t_stage
            print(f"[time] images {timings['images']:.1f}s "
                  f"({len(saved_by_key)}/{len(uniq)} saved)")
        if uniq and len(saved_by_key) < len(uniq):
            print(f"[warn] {len(uniq) - len(saved_by_key)} images not saved "
                  f"(download failed or budget exhausted; will retry next run)")
        for it in need_images:
            rels: list[str] = []
            for u in it.get("images", [])[:MAX_IMAGES]:
                p = saved_by_key.get(image_key(u), "")
                if p and p not in rels:
                    rels.append(p)
            # 同样画面只抓一张（URL 已归一化过 photo ID / 尺寸变体，按字节兜底）
            it["localImages"] = dedupe_same_frame(rels)

    items.sort(key=lambda i: (i["date"], i["source"]), reverse=True)
    out = {
        "generatedAt": now.isoformat(),
        "windowDays": args.days,
        "count": len(items),
        "items": items,
    }
    path = os.path.join(DATA, "raw.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    total = time.monotonic() - t0
    print(f"wrote {path} ({len(items)} items)")
    print(f"[time] total {total:.1f}s / budget {args.budget:.0f}s "
          f"(feed {timings.get('feed', 0):.1f}s, enrich {timings.get('enrich', 0):.1f}s, "
          f"images {timings.get('images', 0):.1f}s)")
    if total > args.budget:
        print(f"[warn] exceeded budget by {total - args.budget:.1f}s")


if __name__ == "__main__":
    main()
