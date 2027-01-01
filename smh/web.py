"""Family web page: today's promotions, one category per screen (best value + 9 more), one screen per supermarket, flyers.
Rendered live from data/prices.db (+ data/flyers.json from the last flyer run) on every request. Read-only, stdlib only.
Supermarket logos are downloaded once from each store's own website into data/logos/ and served from /logo/<store>
(FairPrice's site forbids embedding its files elsewhere, and a local copy keeps working if a store moves its files).
Env: WEB_PORT (default 8000 inside the container; 0 = off)."""
from __future__ import annotations

import html
import json
import logging
import re
import threading
import urllib.request
from collections import Counter
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import cards, festive, scrape, vault
from .store import Store

log = logging.getLogger(__name__)
ZH = {"rice": "米", "cooking oil": "食用油", "eggs": "鸡蛋", "chicken": "鸡肉", "pork": "猪肉", "fish fillet": "鱼片", "prawns": "虾",
      "choy sum": "菜心", "tofu": "豆腐", "soy sauce": "酱油", "noodles": "面", "onion": "洋葱", "tomato": "番茄", "milk": "牛奶",
      "garlic": "蒜", "bread": "面包", "potato": "马铃薯", "cabbage": "包菜", "carrot": "红萝卜", "beef": "牛肉", "salmon": "三文鱼",
      "kailan": "芥兰"}
STORE_COLOR = {"FairPrice": "#1d4fa3", "Cold Storage": "#b3261e", "Sheng Siong": "#1f4e9a", "Giant": "#5aa832", "Prime": "#0b7a3b",
               "Hao Mart": "#e06d22", "RedMart": "#e5394b"}
# store -> (online shop, official logo found on the store's own website, 2026-10-08)
STORE_INFO = {
    "FairPrice": ("https://www.fairprice.com.sg/", "https://www.fairprice.com.sg/static/icons/icon-192x192.png"),
    "Cold Storage": ("https://coldstorage.com.sg/",
                     "https://editor-upload-cdn.optimonk.com/userImages/219654/65b0c36e18b80a0024a815bf/CS-newlogo_1791364795977.png"),
    "Sheng Siong": ("https://shengsiong.com.sg/", "https://s3-ap-southeast-1.amazonaws.com/shengsiongcontent/wp-content/uploads/"
                    "2020/06/01112211/SS_logo_eng_plain-e1590981996889.jpg"),
    "Giant": ("https://giant.sg/", "https://giant.sg/media/BNVQZ9EWW73E66HQMR0N5TYF1G.png"),
    "Prime": ("https://www.primesupermarket.com/", "https://www.primesupermarket.com/wp-content/uploads/2026/08/cropped-favicon-192x192.png"),
    "Hao Mart": ("https://www.haomart.com.sg/", "https://www.haomart.com.sg/w-ebase-uploads/2021/06/hao_logo.svg"),
    "RedMart": ("https://redmart.lazada.sg/", "https://img.lazcdn.com/g/icms/images/ims-web/930f1232-e64c-47c2-88df-8e66ea34b294.png"),
}
WORDMARK = {"Cold Storage", "Sheng Siong", "Hao Mart"}   # wide logos that already spell the name: shown alone in the list
WHY_NO_PRICES = {   # stores whose shelf prices the page cannot show, and why (see docs/vault/Scraping Playbook.md)
    "FairPrice": "it asks automatic readers to stay out of its product search, so only its promotions page is read",
    "Sheng Siong": "its online shop sits behind an anti-bot check, which we never get around",
    "Giant": "its online shop moved to the foodpanda app",
    "Prime": "it has no online shop; its weekly flyer is read instead",
    "Hao Mart": "its online shop lists no products, even in a real browser",
}
LOGO_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/svg+xml": "svg", "image/webp": "webp", "image/x-icon": "ico",
              "image/vnd.microsoft.icon": "ico"}
EXT_TYPES = {v: k for k, v in LOGO_TYPES.items()}
SHOW = 3   # cards shown before "Show more": a few clear choices, not a wall (older users overload on long lists)
PER_STAPLE = 10   # products shown per staple: the best-value tag + a 3x3 grid, so one category fits one screen
HOSTS = {"fairprice.com.sg": "FairPrice", "coldstorage.com.sg": "Cold Storage", "shengsiong.com.sg": "Sheng Siong",
         "giant.sg": "Giant", "primesupermarket.com": "Prime", "haomart.com.sg": "Hao Mart", "redmart.lazada.sg": "RedMart",
         "lazada.sg": "RedMart"}


def esc(x) -> str:
    return html.escape(str(x), quote=True)


def safe_url(u: str) -> str:
    """Only http(s) links reach an href (rows come from scraped pages)."""
    return u if urlparse(u or "").scheme in ("http", "https") else "#"


def slug(store: str) -> str:
    return "".join(ch for ch in store.lower() if ch.isalnum())


def logo_file(data_dir: Path, store: str) -> Path | None:
    return next((data_dir / "logos" / f"{slug(store)}.{e}" for e in EXT_TYPES if (data_dir / "logos" / f"{slug(store)}.{e}").exists()), None)


def ensure_logos(data_dir: Path) -> None:
    """Download each store's logo once (best effort; a missing logo falls back to the store's colour square)."""
    (data_dir / "logos").mkdir(parents=True, exist_ok=True)
    for store, (_, url) in STORE_INFO.items():
        if logo_file(data_dir, store):
            continue
        try:
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": scrape.UA}), timeout=30) as r:
                    ctype = r.headers.get_content_type()
                    body = r.read(500_001)
            except Exception as ex:   # noqa: BLE001  e.g. a server missing part of its certificate chain: let the NAS browser try
                log.info("logo for %s: %s, trying the NAS browser", store, ex)
                body, ctype = scrape.browser_file(url)
            if ctype not in LOGO_TYPES or len(body) > 500_000:
                raise ValueError(f"{ctype}, {len(body)} bytes")
            (data_dir / "logos" / f"{slug(store)}.{LOGO_TYPES[ctype]}").write_bytes(body)
            log.info("logo saved: %s", store)
            vault.log_event("🖼", "logo saved", f"{store} · from {url}", store)
        except Exception as ex:   # noqa: BLE001
            log.warning("logo for %s not saved: %s", store, ex)
            vault.log_event("⚠️", "logo not saved", f"{store} · {ex}", store)


LOGO_SLUGS: set[str] = set()   # stores whose logo file exists; set by page() so cards can show the logo without a 404 (ponytail: module global, same value on every request)


def pill(store: str) -> str:
    """Store chip: its logo (when saved) in a white tile, then the name."""
    lg = f'<img class="pill-logo" src="/logo/{slug(store)}" alt="">' if slug(store) in LOGO_SLUGS else ""
    return f'<span class="pill">{lg}{esc(store)}</span>'


def logo_img(data_dir: Path, store: str, cls: str) -> str:
    if logo_file(data_dir, store):
        return f'<img class="{cls}" src="/logo/{slug(store)}" alt="{esc(store)} logo">'
    return f'<span class="{cls} logo-none" style="--store:{STORE_COLOR.get(store, "#555")}" aria-hidden="true">{esc(store[:1])}</span>'


def store_of(url: str) -> str:
    host = urlparse(url).netloc.lower().removeprefix("www.")
    return next((s for h, s in HOSTS.items() if host.endswith(h)), host or "Shop")


MULTI = re.compile(r"(?i)\bany \d|\bbuy \d|\b\d+ for \$")   # "Any 2 at $5": the saving is not in the shelf price


def cheaper(r: dict, usual: dict[str, float]) -> bool | None:
    """Is this price really below the product's own usual price (Store.usual: its 4-week median), by 5% or more?
    None = too new to say, or a multi-buy offer whose saving the shelf price does not show. Most "promotions" are the usual price with a sticker on it (160 of 186 on 2027-01-01)."""
    u = usual.get(r["url"])
    if u is None:
        return None
    return True if r["price"] <= 0.95 * u else None if MULTI.search(r["promo"] or "") else False


def staple_data(st: Store, staple: str, brands: list[str]) -> dict | None:
    """Latest saved rows for one staple -> winner, best per store, one deal, the rest, price change, 8-week low."""
    day = st.db.execute("SELECT MAX(day) d FROM prices WHERE query=?", (staple,)).fetchone()["d"]
    if not day:
        return None
    # each store's own latest run (today or yesterday): the regular checks read Cold Storage only, so after midnight
    # RedMart's rows are still yesterday's until the 08:00 run, and must not vanish from the page
    recent = [dict(r, store=store_of(r["url"])) for r in st.db.execute(
        "SELECT * FROM prices WHERE query=? AND day>=date(?, '-1 day') ORDER BY unit_price IS NULL, unit_price", (staple, day))]
    latest = {}
    for r in recent:
        latest[r["store"]] = max(latest.get(r["store"], ""), r["day"])
    rows = [r for r in recent if r["day"] == latest[r["store"]]]
    # rows saved before the relevance, sponsored and marketplace filters existed (or were fixed) are dropped here too
    rows = [r for r in rows if scrape.relevant(r["name"], staple) and not scrape.SKIP.search(r["name"])
            and not (r["store"] == "RedMart" and scrape.MARKETPLACE.search(r["name"]))]
    if not rows:
        return None
    stores = sorted({r["store"] for r in rows}, key=lambda s: cards.STORE_ORDER.index(s) if s in cards.STORE_ORDER else 99)
    # Unit prices only compare within one unit: the staple's most common one wins first (Drinking Water at $/100ml
    # beat choy sum at $/100g). A store with only other-unit rows still shows, it just cannot win.
    units = Counter(r["unit"] for r in rows if r["unit_price"] is not None)
    own = units.most_common(1)[0][0] if units else None
    # A row in another unit that does not even name the staple is a stray (the water under choy sum, which the
    # best-sellers and store panels list too); eggs priced per egg still say "eggs", so they stay.
    names = [staple] + scrape.ALSO.get(staple, [])
    rows = [r for r in rows if r["unit"] in (own, None) or any(scrape._mentions(r["name"], n) for n in names)]
    stores = [s for s in stores if any(r["store"] == s for r in rows)]
    bests = [cards.best_of([r for r in rows if r["store"] == s and r["unit"] == own]
                           or [r for r in rows if r["store"] == s], brands) for s in stores]
    winner = min(bests, key=lambda r: (r["unit"] != own, r["unit_price"] if r["unit_price"] is not None else 1e9))
    d = date.fromisoformat(day)
    usual = st.usual(staple, d)
    # the one "on offer" card: a price really below the product's usual one first, else the cheapest promotion
    deals = [r for r in rows if (r["promo"] or r["was"]) and r not in bests and cards.near(r, winner)]
    deal = next((r for r in deals if cheaper(r, usual)), deals[0] if deals else None)
    shown = bests + ([deal] if deal else [])
    # the rest, cheapest per unit first; same unit and at most 2x the best (cards.near) so egg white never lists under eggs
    more = [r for r in rows if r not in shown and cards.near(r, winner)][:max(0, PER_STAPLE - len(shown))]
    low = st.low(winner["url"], d)
    return dict(day=day, winner=winner, others=[b for b in bests if b is not winner], deal=deal, more=more, count=len(rows), rows=rows,
                usual=usual, prev=st.previous(staple, d).get(winner["url"]),
                stock=low is not None and winner["unit_price"] is not None and winner["unit_price"] <= low - 0.005, low=low)


def change(now: float | None, prev: float | None) -> str:
    if now is None or prev is None:
        return '<span class="chg new">NEW</span>' if now is not None else ""
    d = now - prev
    if abs(d) < 0.005:
        return '<span class="chg same">same</span>'
    return f'<span class="chg {"down" if d < 0 else "up"}">{"▼" if d < 0 else "▲"} {cards.money(abs(d))}</span>'


def deal_text(r: dict) -> str:
    """"Save 43% · was $3.30" when the shelf shows a was-price (one clean line), else the shop's own promo wording."""
    if r.get("was") and r.get("price") and r["was"] > r["price"]:
        return f"Save {round(100 * (r['was'] - r['price']) / r['was'])}% · was {cards.money(r['was'])}"
    return r.get("promo") or ""


def photo(r: dict, cls: str, em: str) -> str:
    """Product photo from the shop's own image server (no referrer: the page lives on the LAN); the staple emoji if none."""
    if (r.get("image") or "").startswith("https://"):
        return (f'<img class="{cls}" src="{esc(r["image"])}" alt="" loading="lazy" referrerpolicy="no-referrer" '
                f'onerror="this.replaceWith(Object.assign(document.createElement(\'span\'),{{className:\'{cls} emoji\',textContent:\'{em}\'}}))">')
    return f'<span class="{cls} emoji" aria-hidden="true">{em}</span>'


def cell(r: dict, label: str, brands: list[str], em: str) -> str:
    """One product card, all of it one big link: photo | store, name, big price, deal chip + per-100g."""
    dl = deal_text(r)
    pct = round(100 * (r["was"] - r["price"]) / r["was"]) if r.get("was") and r.get("price") and r["was"] > r["price"] else 0
    return (f'<a class="cell" data-p data-store="{esc(r["store"])}" href="{esc(safe_url(r["url"]))}" target="_blank" rel="noopener" '
            f'style="--store:{STORE_COLOR.get(r["store"], "#555")}">'
            + (f'<span class="burst" aria-hidden="true">-{pct}%</span>' if pct else "")
            + f'{photo(r, "cell-img", em)}<span class="cell-body">'
            f'<span class="cell-top">{pill(r["store"])}<span class="cell-label">{esc(label)}</span></span>'
            f'<span class="cell-name">{"★ " if cards.is_brand(r, brands) else ""}{esc(r["name"])}</span>'
            f'<span class="cell-price">{cards.money(r["price"])}</span>'
            f'<span class="cell-meta">' + (f'<b>{esc(dl)}</b>' if dl else "") + f'<i>{esc(cards.unit(r))}</i></span></span></a>')


def grid_html(cells: list[str], cls: str = "grid", show: int = SHOW) -> str:
    """The first `show` cards, the rest folded under one big 'Show N more' button (native <details>: works without script)."""
    out = f'<div class="{cls}">{"".join(cells[:show])}</div>'
    if len(cells) > show:
        out += (f'<details class="more"><summary data-p>Show {len(cells) - show} more</summary>'
                f'<div class="{cls}">{"".join(cells[show:])}</div></details>')
    return out


def logo_img_slug(store: str, cls: str) -> str:
    return f'<img class="{cls}" src="/logo/{slug(store)}" alt="{esc(store)} logo">' if slug(store) in LOGO_SLUGS else ""


def tag_html(w: dict, d: dict, brands: list[str], em: str, kicker: str = "Best value") -> str:
    dl = deal_text(w)
    url = esc(safe_url(w["url"]))
    return (f'<div class="tag" data-p style="--store:{STORE_COLOR.get(w["store"], "#555")}">'
            f'<a class="tag-link" href="{url}" target="_blank" rel="noopener"><span class="hole" aria-hidden="true"></span>'
            f'{photo(w, "tag-img", em)}'
            f'<span class="tag-kicker">{esc(kicker)}{" · ★ trusted brand" if cards.is_brand(w, brands) else ""}</span>'
            f'<span class="tag-name">{esc(w["name"])}</span>'
            f'<span class="tag-price" data-count="{w["price"]:.2f}">{cards.money(w["price"])}</span>'
            f'<span class="tag-unit">{esc(cards.unit(w))} {change(w.get("unit_price"), d.get("prev"))}</span>'
            + (f'<span class="tag-deal">🏷 {esc(dl)}</span>' if dl else "")
            + f'<span class="btn">Open at {esc(w["store"])} <span aria-hidden="true">→</span></span></a>'
            f'{logo_img_slug(w["store"], "tag-logo")}'
            '<button type="button" class="why" data-how="best" aria-label="How is this price chosen?">i</button></div>')


def nav_buttons(prev: tuple[str, str] | None, nxt: tuple[str, str] | None) -> str:
    """Big ‹ previous / next › category buttons: (panel id, label)."""
    out = f'<a class="step" href="#{prev[0]}">‹ {esc(prev[1])}</a>' if prev else '<span></span>'
    return out + (f'<a class="step" href="#{nxt[0]}">{esc(nxt[1])} ›</a>' if nxt else '<span></span>')


def panel(pid: str, em: str, title: str, zh: str, sub: str, body: str, steps: str, extra_cls: str = "", logo: str = "", style: str = "") -> str:
    return (f'<section class="panel {extra_cls}" id="{pid}" aria-label="{esc(title)}"{style}><header class="ph">'
            + (logo or f'<span class="stamp" aria-hidden="true">{em}</span>') + '<div class="ph-t">'
            f'<h2>{esc(title)}<span class="zh">{esc(zh)}</span></h2>'
            f'<div class="ph-sub">{sub}</div></div><nav class="steps">{steps}</nav></header>{body}</section>')


def staple_panel(pid: str, staple: str, d: dict | None, brands: list[str], steps: str, em: str = "", festive: str = "") -> str:
    """One category screen; `festive` (e.g. "🪔 For Deepavali, Sun 08 Nov") heads the subtitle of a seasonal item."""
    em, zh = em or cards.EMOJI.get(staple, "🛒"), ZH.get(staple, "")
    head = f'<b>{esc(festive)}</b> · ' if festive else ""
    if not d:
        return panel(pid, em, staple.title(), zh, head + "No prices yet. Seasonal items are searched at the next refresh.",
                     '<p class="empty">No prices today. We\'ll try again at the next refresh.</p>', steps)
    w = d["winner"]
    items = [(o, "best here") for o in d["others"]] + ([(d["deal"], "on offer")] if d["deal"] else [])
    items += [(r, f"#{n}") for n, r in enumerate(d["more"], len(items) + 2)]
    grid = grid_html([cell(r, label, brands, em) for r, label in items], "grid one")
    sub = head + (f'Compared <button type="button" class="num" data-how="compared" data-count="{d["count"]}">{d["count"]}</button> products'
                  f' · cheapest per 100g / 100ml / piece first <span class="asof">· prices from {date.fromisoformat(d["day"]):%a %d %b}</span>')
    if d["stock"]:
        sub += f' <button type="button" class="stock" data-how="stock">💰 Stock up: cheapest in 8 weeks (was {cards.money(d["low"])}{esc(w["unit"])})</button>'
    return panel(pid, em, staple.title(), zh, sub, f'<div class="shelf">{tag_html(w, d, brands, em)}<div>{grid}</div></div>', steps, "panel-scroll")


def promo_panel(staples: list[str], datas: dict, cfg: dict, new_urls: set[str], steps: str) -> str:
    """Every current promotion on the staples that is in the same ballpark as the best value (no egg white under eggs),
    grouped under one heading per staple; inside a group the ones really cheaper than the product's usual price first,
    then new ones (first seen today), then the biggest saving."""
    seen, groups, n_new, n_real, stores, top = set(), [], 0, 0, set(), 0   # top = biggest saving, in percent
    for s_ in staples:
        d, items = datas.get(s_), []
        for r in (d["rows"] if d else []):
            if (r["promo"] or r["was"]) and r["url"] not in seen and cards.near(r, d["winner"]):
                seen.add(r["url"])
                saving = (r["was"] - r["price"]) / r["was"] if r["was"] else 0
                real = cheaper(r, d["usual"])   # True / False / None (too new to say)
                label = " · ".join(x for x in ("🆕 new today" if r["url"] in new_urls else "",
                                               {True: "cheaper than usual", False: "usual price"}.get(real, "")) if x)
                items.append((not real, r["url"] not in new_urls, -saving, r, label))
                top = max(top, round(100 * saving))
        if items:
            items.sort(key=lambda t: t[:3])
            groups.append((s_, items))
            n_new += sum(1 for t in items if not t[1])
            n_real += sum(1 for t in items if not t[0])
            stores |= {t[3]["store"] for t in items}
    total = sum(len(i) for _, i in groups)
    order = sorted(stores, key=lambda x: cards.STORE_ORDER.index(x) if x in cards.STORE_ORDER else 99)
    sub = (f"{total} promotions on your staples" + (f" at {', '.join(order)}" if order else "") + (f" · 🆕 {n_new} new today" if n_new else "")
           + f" · {n_real} really cheaper than usual, shown first")
    em = lambda s_: cards.EMOJI.get(s_, "🛒")   # noqa: E731
    cells = "".join(
        f'<h3 class="grp" data-p>{em(s_)} {esc(s_.title())}<small>{len(items)} on offer</small></h3>'
        + grid_html([cell(r, label, cfg["brands"].get(s_, []), em(s_)) for *_, r, label in items], "grid")
        for s_, items in groups)
    stat = lambda key, n, label, suf="": (   # noqa: E731  a headline number: counts up, click to see how it is made
        f'<button type="button" class="stat" data-p data-how="{key}"><b data-count="{n}">{n}{suf}</b><span>{label}</span></button>')
    stats = (f'<div class="stats">{stat("promos", total, "on offer")}{stat("new", n_new, "new today")}'
             f'{stat("top", top, "biggest saving", "%")}{stat("stores", len(order), "supermarkets")}</div>') if cells else ""
    body = (f'{stats}<div class="shelf shelf-store"><div>{cells}</div></div>' if cells
            else '<p class="empty">No promotions on your staples right now. New ones show here within a few hours.</p>')
    return panel("promo", "🏷", "Promotions", "促销", sub, body, steps, "panel-scroll")


def sold_text(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}K" if n >= 1e3 else str(n)


def most_bought_panel(items: list[str], datas: dict, cfg: dict, steps: str) -> str:
    """RedMart's best sellers among the family's items: its search cards show how many have been sold."""
    best, seen = [], set()
    for s_ in items:
        d = datas.get(s_)
        for r in (d["rows"] if d else []):
            if r["store"] == "RedMart" and r.get("sold") and r["url"] not in seen:
                seen.add(r["url"])
                best.append((r["sold"], s_, r))
    best.sort(key=lambda t: -t[0])
    cells = [cell(r, f"🔥 {sold_text(n)} sold", cfg["brands"].get(s_, []), cards.EMOJI.get(s_, "🛒")) for n, s_, r in best[:10]]
    body = (f'<div class="shelf shelf-store"><div>{grid_html(cells)}</div></div>' if cells
            else '<p class="empty">No sales counts yet: RedMart is read once a day, in the morning.</p>')
    return panel("top", "🔥", "Most bought", "最畅销", "RedMart's best sellers among your items · how many each has sold on RedMart",
                 body, steps)


def load_flyers(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("sections", {})
    except Exception:   # noqa: BLE001  no flyer run yet, or a half-written file
        return {}


def flyers_saved(path: Path) -> datetime | None:
    try:
        return datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["saved"])
    except Exception:   # noqa: BLE001
        return None


def flyer_card(it: dict, src: str = "") -> str:
    r = it.get("row") or {}
    price = f'<b>{cards.money(r["price"])}</b>' if r.get("price") is not None else ""
    return (f'<a class="flyer" data-p href="{esc(safe_url(it.get("url", "")))}" target="_blank" rel="noopener" '
            f'data-store="{esc(it.get("store", src))}" style="--store:{STORE_COLOR.get(it.get("store"), "#555")}">{pill(it.get("store", src))}'
            f'<span class="flyer-title">{esc(it.get("title", "")[:90])}</span>'
            f'<span class="flyer-detail">{price} {esc(it.get("detail") or "")}</span></a>')


def store_panel(pid: str, store: str, staples: list[str], datas: dict, cfg: dict, flyer_items: list[dict],
                steps: str, data_dir: Path) -> str:
    """One supermarket's top items: its best-value pack for every staple (🏆 = cheapest of all the stores),
    or, for stores whose site we cannot read prices from, the items in its flyer."""
    cells = []
    for s in staples:
        d = datas.get(s)
        mine = [r for r in (d["rows"] if d else []) if r["store"] == store]
        if mine:
            b = cards.best_of(mine, cfg["brands"].get(s, []))
            label = f"🏆 {s}" if b is d["winner"] else s   # the subtitle explains 🏆
            cells.append(cell(b, label, cfg["brands"].get(s, []), cards.EMOJI.get(s, "🛒")))
    if cells:
        got = max((r["day"] for s in staples for r in (datas.get(s) or {"rows": []})["rows"] if r["store"] == store), default="")
        what = (f"From {esc(store)}'s promotions page only, not its whole shop" if store in WHY_NO_PRICES
                else f"Best value at {esc(store)} for each staple")
        sub = (f"{what} · 🏆 = cheapest of all the stores"
               + (f' <span class="asof">· read {date.fromisoformat(got):%a %d %b}</span>' if got else ""))
        body = f'<div class="shelf shelf-store"><div>{grid_html(cells)}</div></div>'
        extra = ""
    else:
        why = WHY_NO_PRICES.get(store, "no prices were read today")
        shop = STORE_INFO.get(store, ("#", ""))[0]
        sub = f"No shelf prices here: {esc(why)}." + (" Below: deals from its flyer and promotion pages." if flyer_items else "")
        body = (f'<div class="flyer-grid">{"".join(flyer_card(it) for it in flyer_items[:24])}</div>' if flyer_items
                else '<p class="empty">No flyer deals read for this store this week.</p>')
        body += f'<p data-p><a class="shop" href="{esc(safe_url(shop))}" target="_blank" rel="noopener">Visit {esc(store)} online →</a></p>'
        extra = "panel-scroll"
    return panel(pid, "", store, "", sub, body, steps, extra, logo=logo_img(data_dir, store, "ph-logo"),
                 style=f' style="--store:{STORE_COLOR.get(store, "#555")}"')


def flyers_panel(sections: dict, steps: str, saved: datetime | None = None) -> str:
    out = [flyer_card(it, src) for src, items in sections.items() for it in ([i for i in items if i.get("staple")][:8] or items[:4])]
    body = f'<div class="flyer-grid">{"".join(out)}</div>' if out else '<p class="empty">No flyer promos read yet today.</p>'
    return panel("flyers", "📰", "This week's flyers", "本周传单", "Promotions from FairPrice, Sheng Siong, Giant and singpromos"
                 + (f' <span class="asof">· read {saved:%a %d %b %H:%M}</span>' if saved else ""),
                 body, steps, "panel-scroll")


def page(data_dir: Path) -> str:
    st = Store(data_dir)
    LOGO_SLUGS.clear()
    LOGO_SLUGS.update(slug(x) for x in STORE_INFO if logo_file(data_dir, x))
    try:
        cfg = st.config()
        today = datetime.now(cards.TZ).date()
        new_urls = st.new_promo_urls(today)
        last = st.db.execute("SELECT MAX(day) d FROM prices").fetchone()["d"]
        staples = cfg["staples"]
        fests = festive.active(today)   # seasonal categories, on about six weeks before each festival
        fitems = [(f, t) for f in fests for t in f["items"] if t not in staples]
        datas = {s: staple_data(st, s, cfg["brands"].get(s, [])) for s in staples + [t for _, t in fitems]}
        sections = load_flyers(data_dir / "flyers.json")
        flyer_by_store = {}
        for items in sections.values():
            for it in items:
                flyer_by_store.setdefault(it.get("store") or "", []).append(it)
        present = {r["store"] for d in datas.values() if d for r in d["rows"]} | {k for k in flyer_by_store if k}
        stores = sorted(set(cards.STORE_ORDER) | present, key=lambda x: (cards.STORE_ORDER.index(x) if x in cards.STORE_ORDER else 99, x))
        store_ids = {x: "st-" + slug(x) for x in stores}
        order = [("promo", "🏷", "Promotions"), ("top", "🔥", "Most bought")] \
            + [(f"f{k}", f["emoji"], t.title()) for k, (f, t) in enumerate(fitems)] \
            + [(f"s{i}", cards.EMOJI.get(s, "🛒"), s.title()) for i, s in enumerate(staples)] \
            + [(store_ids[x], cards.STORE_EMOJI.get(x, "🏬"), x) for x in stores] + [("flyers", "📰", "Flyers")]

        def steps(k):
            return nav_buttons((order[k - 1][0], order[k - 1][2]) if k > 0 else None,
                               (order[k + 1][0], order[k + 1][2]) if k + 1 < len(order) else None)

        every = staples + [t for _, t in fitems]
        panels, side, fside = [promo_panel(every, datas, cfg, new_urls, steps(0)), most_bought_panel(every, datas, cfg, steps(1))], [], {}
        for k, (f, t) in enumerate(fitems):
            label = f'{f["emoji"]} For {f["name"]}, {f["day"]:%a %d %b}'
            panels.append(staple_panel(f"f{k}", t, datas[t], cfg["brands"].get(t, []), steps(k + 2), em=f["emoji"], festive=label))
            fside.setdefault((f["name"], f["emoji"], f["day"]), []).append((f"f{k}", t))
        for i, s in enumerate(staples):
            d = datas[s]
            panels.append(staple_panel(f"s{i}", s, d, cfg["brands"].get(s, []), steps(len(fitems) + i + 2)))
            side.append((f"s{i}", cards.EMOJI.get(s, "🛒"), s.title(), " 💰" if d and d["stock"] else ""))
        for k, x in enumerate(stores, len(fitems) + len(staples) + 2):
            panels.append(store_panel(store_ids[x], x, staples, datas, cfg, flyer_by_store.get(x, []), steps(k), data_dir))
        panels.append(flyers_panel(sections, steps(len(order) - 1), flyers_saved(data_dir / "flyers.json")))
    finally:
        st.db.close()
    tile = lambda pid, em, label, sub="", cls="": (   # noqa: E731  one aisle sign in the ribbon
        f'<a href="#{pid}" class="aisle {cls}"><span class="a-em" aria-hidden="true">{em}</span><span class="a-l">{esc(label)}'
        + (f'<small>{esc(sub)}</small>' if sub else "") + '</span></a>')
    aisles = (tile("promo", "🏷", "Deals", cls="hot") + tile("top", "🔥", "Top sellers", cls="hot")
              + "".join(tile(pid, em, t.title(), name, "fest") for (name, em, _), items in fside.items() for pid, t in items)
              + "".join(tile(pid, em, t, "stock up" if badge else "") for pid, em, t, badge in side)
              + tile("flyers", "📰", "Flyers"))
    shops = "".join(
        f'<a href="#{store_ids[x]}" class="shop-tile" title="{esc(x)}" style="--store:{STORE_COLOR.get(x, "#555")}">'
        f'{logo_img(data_dir, x, "s-logo")}<span>{esc(x)}</span></a>' for x in stores)
    now = datetime.now(cards.TZ)
    checked = date.fromisoformat(last) if last else None
    fresh = f"Prices checked {checked.strftime('%a %d %b')}" if checked else "No prices yet"
    if not checked or (now.date() - checked).days > 1:   # the 08:00 run missed a day: say so instead of looking current
        fresh = f'<span class="stale">⚠ {fresh} · may be old</span>'
    daily = _last_daily(data_dir)
    if daily and daily.date() == now.date():
        fresh = f'<span class="ok">✓ Updated today {daily:%H:%M}</span>'
    elif now.hour >= 10:   # the 08:00 update (with its retries) should be done by now
        fresh = (f'<span class="stale">⚠ Not updated today yet · last update {daily:%a %d %b %H:%M}</span>' if daily
                 else f'<span class="stale">⚠ Not updated today yet</span>')
    when = lambda t: f"{t:%a %d %b, %H:%M}" if t else "not yet"   # noqa: E731
    sets = ("<li>" + (f"Prices checked {checked:%a %d %b}" if checked else "No prices yet") + "</li>"
            f"<li>Daily update: {when(daily)}</li><li>Flyers read: {when(flyers_saved(data_dir / 'flyers.json'))}</li>")
    at = (daily if daily.tzinfo else daily.replace(tzinfo=cards.TZ)).isoformat() if daily else ""
    return render(fresh=fresh, at=esc(at), sets=sets, aisles=aisles, shops=shops, panels="".join(panels), first="promo",
                  updated=esc(now.strftime("%d %b %Y, %H:%M")), logos=json.dumps(sorted(LOGO_SLUGS)))


def render(**v: str) -> str:
    """Fill the @@name@@ slots of TEMPLATE in one pass (the CSS/JS keep plain braces; inserted text is never re-scanned)."""
    return re.sub(r"@@(\w+)@@", lambda m: v[m[1]], TEMPLATE)


def _last_daily(data_dir: Path) -> datetime | None:
    try:
        return datetime.fromisoformat(json.loads((data_dir / "last_daily.json").read_text())["at"])
    except Exception:   # noqa: BLE001  no successful daily update yet
        return None


class Handler(BaseHTTPRequestHandler):
    data_dir = Path("data")
    seen: dict[str, float] = {}   # visitor ip -> last logged visit (vault gets one line per device per 30 min)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):   # noqa: N802
        path = self.path.split("?")[0]
        if path.startswith("/logo/"):
            store = next((x for x in STORE_INFO if slug(x) == path[6:]), None)   # only known names: no path tricks
            f = logo_file(self.data_dir, store) if store else None
            if not f:
                self.send_error(404)
                return
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", EXT_TYPES[f.suffix[1:]])
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Security-Policy", "script-src 'none'")   # an SVG logo can never run code here
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path not in ("/", "/index.html"):
            self.send_error(404)
            return
        ip, now = self.client_address[0], datetime.now().timestamp()
        if now - Handler.seen.get(ip, 0) > 1800:
            Handler.seen[ip] = now
            vault.log_event("👀", "page opened", f"from {ip}")
        try:
            self._send(200, page(self.data_dir).encode(), "text/html; charset=utf-8")
        except Exception:   # noqa: BLE001
            log.exception("web page failed")
            self._send(500, "<h1>Sorry, the price page is resting. Try again in a minute.</h1>".encode(), "text/html; charset=utf-8")

    def log_message(self, fmt, *args):   # keep the container log quiet
        pass


def start(data_dir: Path, port: int) -> ThreadingHTTPServer:
    Handler.data_dir = data_dir
    threading.Thread(target=ensure_logos, args=(data_dir,), daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("web page on :%d", port)
    return srv


def save_flyers(data_dir: Path, sections: dict) -> None:
    tmp = data_dir / "flyers.json.tmp"
    tmp.write_text(json.dumps({"saved": datetime.now(cards.TZ).isoformat(), "sections": sections}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(data_dir / "flyers.json")


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Today's Best Buys · 今日好价</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>🛒</text></svg>">
<script>
/* theme before first paint: saved choice, else the OS; 'm' = motion allowed */
(function(){var t,r=document.documentElement;try{t=localStorage.getItem('smh-theme')}catch(e){}
if(t!=='light'&&t!=='dark')t=matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';
r.dataset.theme=t;r.classList.add('js');if(!matchMedia('(prefers-reduced-motion: reduce)').matches)r.classList.add('m')})();
</script>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Unbounded:wght@500;700;900&family=DM+Mono:wght@400;500&family=Instrument+Sans:wght@500;600;700&family=Noto+Sans+SC:wght@700;900&display=swap" rel="stylesheet">
<style>
/* Revamp 2026-10-25, "the weekly flyer": colour-blocked tiles on a fresh-produce palette, wide display type against receipt-mono labels.
   Green = cheaper / good for the shopper, red = dearer / bad, lime and yellow = look here. */
:root{--bg:#eef3e6;--surface:#fff;--ink:#0b1b12;--muted:#55665a;--lime:#c8f35a;--forest:#0c3a23;--hero:var(--lime);--hero-ink:#0b1b12;--sun:#ffe14d;--sun-ink:#2b2100;
  --good:#0d8a45;--good-bg:#d4f5de;--bad:#d1301c;--bad-bg:#fcdad3;--chip:#e3ebd8;--line:#d3dcc7;--shadow:rgba(12,40,22,.35);--band:#0c3a23;--band-ink:#e9ffc2;
  --glow1:#c8f35a;--glow2:#69d6a0;--glow-o:.55;
  --display:'Unbounded','Arial Black',system-ui,sans-serif;--mono:'DM Mono',ui-monospace,Consolas,monospace;--body:'Instrument Sans',system-ui,sans-serif;--zh:'Noto Sans SC',sans-serif;
  --gut:clamp(1rem,4vw,3.5rem);color-scheme:light}
[data-theme=dark]{--bg:#050c08;--surface:#101d15;--ink:#ecf6e4;--muted:#93aa9b;--hero:#0f3020;--hero-ink:#d9ff7a;--sun:#ffd83a;--sun-ink:#2b2100;
  --good:#63e393;--good-bg:#10351f;--bad:#ff7d6d;--bad-bg:#40191467;--chip:#17281d;--line:#223629;--shadow:rgba(0,0,0,.7);--band:#000;--band-ink:#d9ff7a;
  --glow1:#2c7a2a;--glow2:#0d6b52;--glow-o:.4;color-scheme:dark}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;color:var(--ink);font:500 1.15rem/1.5 var(--body);background:var(--bg);transition:background-color .3s,color .3s;overflow-x:hidden}
a{color:inherit} button{font:inherit;color:inherit}
a:focus-visible,button:focus-visible,input:focus-visible,summary:focus-visible{outline:4px solid var(--sun);outline-offset:3px}
.glow{position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:0}
.glow i{position:absolute;border-radius:50%;filter:blur(100px);opacity:var(--glow-o);width:50vmax;height:50vmax}
.glow i:nth-child(1){background:var(--glow1);right:-10vmax;top:-18vmax}
.glow i:nth-child(2){background:var(--glow2);left:-16vmax;top:40vh}
.m .glow i{animation:drift 30s ease-in-out infinite alternate}
.m .glow i:nth-child(2){animation-duration:41s;animation-delay:-12s}
@keyframes drift{to{transform:translate(-9vmax,10vmax) scale(1.15)}}
.top,.shops,.rail,main,footer{position:relative;z-index:1}
/* top band */
.top{background:var(--band);color:var(--band-ink);display:flex;align-items:center;gap:1rem;padding:.7rem var(--gut)}
.brand{font:900 1.15rem/1 var(--display);letter-spacing:-.03em;text-transform:uppercase;display:flex;align-items:center;gap:.7rem;min-width:0}
.brand i{font-style:normal;display:grid;place-items:center;width:42px;height:42px;background:var(--lime);color:var(--ink);border-radius:12px;transform:rotate(-8deg);font-size:1.3rem;flex:none;transition:transform .4s cubic-bezier(.3,1.7,.5,1)}
.brand:hover i{transform:rotate(8deg) scale(1.1)}
.brand b{font:700 .62em var(--zh);opacity:.7;letter-spacing:.1em;margin-left:.2rem}
.top-r{margin-left:auto;display:flex;align-items:center;gap:.7rem;min-width:0}
.fresh{font:400 .85rem var(--mono);white-space:nowrap;text-transform:uppercase;letter-spacing:.03em}
.ok,.stale{display:inline-flex;gap:.4rem;padding:.35rem .8rem;border-radius:999px;font-weight:500}
.ok{background:var(--lime);color:var(--ink)} .stale{background:#ff6b57;color:#1b0500}
.ago{opacity:.75}
.sets{position:relative}
.sets summary,.theme{list-style:none;cursor:pointer;width:44px;height:44px;border-radius:50%;display:grid;place-items:center;background:#ffffff1f;border:0;color:inherit;font-size:1.3rem;transition:background .2s,transform .5s cubic-bezier(.3,1.6,.5,1)}
.sets summary::-webkit-details-marker{display:none}
.sets summary:hover,.theme:hover{background:var(--lime);color:var(--ink);transform:rotate(30deg)}
.sets ul{position:absolute;right:0;top:calc(100% + .7rem);margin:0;padding:1rem 1.2rem;list-style:none;width:max-content;max-width:86vw;background:var(--surface);color:var(--ink);
  border-radius:20px;box-shadow:0 24px 50px -16px var(--shadow);display:grid;gap:.5rem;z-index:40;font-size:1rem}
.sets h4{margin:0;font:500 .72rem var(--mono);letter-spacing:.18em;text-transform:uppercase;color:var(--muted)}
.sets li{font:400 .9rem var(--mono)}
.theme svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round;grid-area:1/1;transition:opacity .25s,transform .45s}
.theme .moon{opacity:0;transform:rotate(-70deg) scale(.4)}
[data-theme=dark] .theme .moon{opacity:1;transform:none} [data-theme=dark] .theme .sun{opacity:0;transform:rotate(70deg) scale(.4)}
/* shop wall: store logos are the first thing you see */
.shops{display:flex;gap:.8rem;overflow-x:auto;padding:1rem var(--gut) .4rem;scrollbar-width:none;align-items:stretch}
.shops::-webkit-scrollbar,.aisles::-webkit-scrollbar{display:none}
.shops-h,.aisles-h{flex:none;writing-mode:vertical-rl;transform:rotate(180deg);font:500 .72rem var(--mono);letter-spacing:.22em;text-transform:uppercase;color:var(--muted);align-self:center}
.shop-tile{flex:1 0 118px;max-width:190px;text-decoration:none;display:flex;flex-direction:column;align-items:center;gap:.4rem;padding:.7rem .6rem .6rem;border-radius:22px;background:var(--surface);
  position:relative;overflow:hidden;transition:transform .3s cubic-bezier(.3,1.5,.5,1),box-shadow .3s}
.shop-tile::after{content:"";position:absolute;left:0;right:0;bottom:0;height:6px;background:var(--store);transform:scaleX(.3);transform-origin:left;transition:transform .35s}
.shop-tile:hover{transform:translateY(-4px) rotate(-1.5deg);box-shadow:0 16px 28px -16px var(--shadow)} .shop-tile:hover::after,.shop-tile[aria-current]::after{transform:scaleX(1)}
.shop-tile[aria-current]{box-shadow:0 0 0 3px var(--ink)}
.shop-tile span{font:500 .78rem var(--mono);text-transform:uppercase;letter-spacing:.04em;text-align:center;line-height:1.2}
.s-logo{width:100%;height:52px;object-fit:contain;background:#fff;border-radius:14px;padding:5px}
.s-logo.logo-none{height:52px;display:grid;font:900 1.6rem var(--display);border-radius:14px}
/* aisle ribbon */
.rail{position:sticky;top:0;z-index:20;padding:.5rem 0;background:linear-gradient(var(--bg) 70%,transparent)}
.aisles{display:flex;gap:.5rem;overflow-x:auto;padding:.2rem var(--gut);scrollbar-width:none;scroll-snap-type:x proximity;align-items:center;
  -webkit-mask-image:linear-gradient(90deg,transparent,#000 var(--gut),#000 calc(100% - var(--gut)),transparent);mask-image:linear-gradient(90deg,transparent,#000 var(--gut),#000 calc(100% - var(--gut)),transparent)}
.aisle{flex:none;scroll-snap-align:center;display:flex;align-items:center;gap:.55rem;padding:.45rem 1.1rem .45rem .6rem;min-height:56px;border-radius:18px;text-decoration:none;
  background:var(--surface);font-weight:700;white-space:nowrap;transition:transform .25s cubic-bezier(.3,1.5,.5,1),background .2s,color .2s}
.a-em{font-size:1.6rem;line-height:1;display:grid;place-items:center;width:38px;height:38px;border-radius:12px;background:var(--chip);transition:transform .35s cubic-bezier(.3,1.8,.5,1)}
.a-l{display:flex;flex-direction:column;line-height:1.1} .a-l small{font:400 .68rem var(--mono);text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin-top:.15rem}
.aisle:hover{transform:translateY(-3px)} .aisle:hover .a-em{transform:rotate(-14deg) scale(1.2)}
.aisle.hot{background:var(--forest);color:#e9ffc2} [data-theme=dark] .aisle.hot{background:#1d4a2c}
.aisle.hot small,.aisle[aria-current] small{color:inherit;opacity:.7} .aisle.hot .a-em{background:#ffffff22}
.aisle.fest{background:var(--bad-bg);color:var(--bad)}
.aisle[aria-current]{background:var(--lime);color:var(--ink);box-shadow:0 8px 20px -10px var(--shadow)} [data-theme=dark] .aisle[aria-current]{background:var(--lime);color:#0b1b12}
.aisle[aria-current] .a-em{background:#0b1b1218}
/* change chips: green = cheaper for you, red = dearer */
.chg{font:500 .85rem var(--mono);padding:.12rem .6rem;border-radius:999px;white-space:nowrap}
.chg.down{background:var(--good-bg);color:var(--good)} .chg.up{background:var(--bad-bg);color:var(--bad)}
.chg.same{background:var(--chip);color:var(--muted)} .chg.new{background:var(--sun);color:var(--sun-ink)}
.m .chg.down,.m .chg.up{animation:nudge .9s .6s cubic-bezier(.3,1.6,.5,1) backwards}
@keyframes nudge{from{opacity:0;transform:translateY(-10px) scale(.7)}}
/* panels: a full-bleed hero, then the bento */
.panel{display:flex;flex-direction:column;gap:1.1rem;padding-bottom:2rem;min-width:0;scroll-margin-top:80px}
.js .panel[hidden]{display:none}
.panel>:not(.ph){margin-inline:var(--gut)}
.ph{background:var(--hero);color:var(--hero-ink);display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:end;gap:clamp(.8rem,2.5vw,2rem);
  padding:clamp(1.2rem,3vw,2.4rem) var(--gut) clamp(1.1rem,2.4vw,1.8rem);border-radius:0 0 clamp(26px,5vw,64px) clamp(26px,5vw,64px);position:relative;overflow:hidden}
[id^=st-] .ph{background:var(--store);color:#fff}
.ph::after{content:"";position:absolute;right:-6%;top:-40%;width:44%;aspect-ratio:1;border-radius:50%;background:currentColor;opacity:.07;pointer-events:none}
.stamp{width:clamp(76px,10vw,140px);aspect-ratio:1;display:grid;place-items:center;font-size:clamp(2.6rem,5.5vw,4.8rem);background:var(--sun);border-radius:34%;transform:rotate(-8deg);box-shadow:0 14px 30px -14px #0006}
.m .stamp{animation:drop .9s cubic-bezier(.3,1.5,.5,1) backwards}
@keyframes drop{from{opacity:0;transform:translateY(-60px) rotate(-50deg) scale(.4)}}
.ph-t{min-width:0;overflow:hidden;padding-bottom:.25rem}
.ph h2{margin:0;font:900 clamp(2.1rem,6.4vw,6rem)/.98 var(--display);letter-spacing:-.045em;text-transform:uppercase;overflow-wrap:anywhere;
  background:linear-gradient(100deg,transparent 0 40%,#fff 48% 52%,transparent 60%) 130% 0/250% 100% no-repeat,linear-gradient(currentColor,currentColor);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;color:inherit}
[id^=st-] .ph h2{background-image:linear-gradient(100deg,transparent 0 40%,var(--sun) 48% 52%,transparent 60%),linear-gradient(#fff,#fff)}
.m .ph h2{animation:lift .75s .1s cubic-bezier(.2,.9,.2,1) backwards,shine 8s 1.4s ease-in-out infinite}
@keyframes lift{from{transform:translateY(105%)}}
@keyframes shine{0%{background-position:130% 0}20%,100%{background-position:-30% 0}}
.zh{display:block;font:900 clamp(.9rem,1.7vw,1.5rem) var(--zh);-webkit-text-fill-color:currentColor;letter-spacing:.3em;opacity:.7;margin-top:.45rem}
.ph-sub{font:400 .95rem/1.5 var(--mono);margin-top:.5rem;opacity:.9;max-width:62ch}
.ph-sub b{font-weight:500}
.asof{white-space:nowrap;opacity:.85}
.num,.stock{border:0;padding:0;cursor:help;font:inherit;font-weight:500;color:inherit;background:none;border-bottom:2px dotted currentColor}
.stock{background:var(--good-bg);color:var(--good);padding:.1rem .7rem;border-radius:999px;border:0;margin-left:.4rem}
.steps{display:flex;flex-direction:column;gap:.5rem;align-self:end}
.step{text-decoration:none;font:500 .9rem var(--mono);text-transform:uppercase;letter-spacing:.04em;padding:.55rem 1rem;min-height:46px;display:flex;align-items:center;justify-content:center;border-radius:999px;
  border:2px solid currentColor;white-space:nowrap;transition:transform .2s cubic-bezier(.3,1.6,.5,1),background .2s,color .2s}
.step:hover{background:var(--ink);color:var(--bg);border-color:var(--ink);transform:translateX(-4px) scale(1.04)}
.steps span{display:none}
/* headline numbers */
.stats{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:1rem}
.stat{cursor:help;text-align:left;border:0;border-radius:30px;padding:1.1rem 1.3rem 1rem;display:flex;flex-direction:column;gap:.2rem;justify-content:space-between;min-height:150px;position:relative;overflow:hidden;
  background:var(--surface);transition:transform .3s cubic-bezier(.3,1.5,.5,1),box-shadow .3s}
.stat:nth-child(1){grid-column:span 2;background:var(--forest);color:#e9ffc2} [data-theme=dark] .stat:nth-child(1){background:#173d27}
.stat:nth-child(3){grid-column:span 2;background:var(--lime);color:#0b1b12}
.stat:nth-child(2),.stat:nth-child(4){grid-column:span 1}
.stat b{font:900 clamp(2.6rem,6.2vw,5.6rem)/.95 var(--display);letter-spacing:-.05em;font-variant-numeric:tabular-nums}
.stat:nth-child(2) b{color:var(--good)}
.stat span{font:500 .8rem var(--mono);text-transform:uppercase;letter-spacing:.1em;opacity:.8}
.stat::after{content:"?";position:absolute;right:1rem;top:.9rem;width:1.5rem;height:1.5rem;border-radius:50%;background:#00000018;font:700 .85rem/1.5rem var(--body);text-align:center}
.stat:hover{transform:translateY(-5px) rotate(-.8deg);box-shadow:0 24px 36px -22px var(--shadow)}
.how{position:fixed;z-index:60;width:min(350px,calc(100vw - 24px));padding:1rem 1.2rem;border-radius:20px;background:var(--ink);color:var(--bg);font-size:1rem;line-height:1.45;box-shadow:0 24px 50px -14px var(--shadow)}
.how[hidden]{display:none}
.m .how{animation:pop .25s cubic-bezier(.2,.9,.3,1.3)}
@keyframes pop{from{opacity:0;transform:translateY(8px) scale(.94)}}
/* search + store chips */
.tools{display:flex;flex-wrap:wrap;gap:.7rem;align-items:center}
.find{flex:1 1 240px;max-width:380px;min-height:52px;padding:.5rem 1.1rem .5rem 3rem;border-radius:18px;border:0;background:var(--surface) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23889' stroke-width='2.4' stroke-linecap='round'%3E%3Ccircle cx='11' cy='11' r='7'/%3E%3Cpath d='m20 20-4-4'/%3E%3C/svg%3E") 1rem 50%/22px no-repeat;color:var(--ink);font-size:1.05rem;transition:box-shadow .2s}
.find:focus{box-shadow:0 0 0 3px var(--ink)}
.chips{display:flex;flex-wrap:wrap;gap:.5rem}
.chip{display:inline-flex;align-items:center;gap:.5rem;min-height:48px;padding:.25rem .95rem .25rem .3rem;border-radius:16px;border:0;background:var(--surface);cursor:pointer;font:500 .85rem var(--mono);text-transform:uppercase;transition:transform .2s cubic-bezier(.3,1.6,.5,1),background .2s,color .2s}
.chip:hover{transform:translateY(-3px)}
.chip[aria-pressed=true]{background:var(--ink);color:var(--bg)}
.chip img,.chip i{width:34px;height:34px;border-radius:11px;background:#fff;object-fit:contain;padding:3px;flex:none}
.chip i{display:grid;place-items:center;font:700 1rem var(--display);font-style:normal;color:#0b1b12}
.nomatch{color:var(--muted);margin:.2rem 0;font-family:var(--mono)}
/* shelf: the best-value tile + product tiles */
.shelf{display:grid;grid-template-columns:minmax(300px,5fr) 7fr;gap:1.2rem;align-items:start}
.tag{position:sticky;top:5.4rem;display:flex;flex-direction:column;padding:1.2rem;background:var(--store);color:#fff;border-radius:34px;transform:rotate(-1.2deg);
  transition:transform .4s cubic-bezier(.3,1.5,.5,1),box-shadow .3s;box-shadow:0 30px 44px -28px var(--store)}
.tag:hover{transform:rotate(0) translateY(-4px)}
.hole{display:none}
.tag-link{display:flex;flex-direction:column;gap:.45rem;text-decoration:none}
.tag-link>*{flex:none}
.tag-img{width:100%;height:clamp(110px,20vh,210px);object-fit:contain;background:#fff;border-radius:24px;padding:.6rem;transition:transform .45s cubic-bezier(.3,1.4,.5,1)}
.tag-link:hover .tag-img{transform:scale(1.04) rotate(1.5deg)}
.emoji{display:grid;place-items:center;background:radial-gradient(circle,#fff 0,#e9efdd 85%);font-size:3.2rem;color:#000}
[data-theme=dark] .emoji{background:radial-gradient(circle,#2a3f31 0,#13211a 85%)}
.tag-img.emoji{font-size:5rem}
.tag-logo{position:absolute;right:1.2rem;top:1.2rem;height:46px;max-width:104px;object-fit:contain;background:#fff;border-radius:14px;padding:.3rem .5rem;z-index:1}
.why{position:absolute;right:1.2rem;top:calc(1.2rem + clamp(110px,20vh,210px) - 40px);width:32px;height:32px;border-radius:50%;border:0;background:#000a;color:#fff;font:700 1rem var(--mono);cursor:help;z-index:2}
.tag-kicker{font:500 .78rem var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--sun);margin-top:.5rem}
.tag-name{font-size:1.15rem;font-weight:700;line-height:1.25;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.tag-price{font:900 clamp(3.6rem,7.4vw,6.6rem)/1 var(--display);letter-spacing:-.07em;font-variant-numeric:tabular-nums;margin:.1rem 0 -.1rem -.04em}
.tag-unit{font:400 .92rem var(--mono);display:flex;flex-wrap:wrap;gap:.5rem;align-items:center}
.tag .chg{border:0} .tag .chg.same,.tag .chg.new{background:#ffffff30;color:#fff}
.tag-deal{align-self:flex-start;background:var(--sun);color:var(--sun-ink);font-weight:700;padding:.3rem .9rem;border-radius:12px;transform:rotate(-2deg);margin-top:.2rem}
.btn{margin-top:.5rem;text-align:center;font-weight:700;font-size:1.1rem;padding:.85rem;border-radius:20px;background:var(--lime);color:#0b1b12;transition:transform .25s cubic-bezier(.3,1.6,.5,1)}
.btn span{display:inline-block;transition:transform .25s}
.tag-link:hover .btn{transform:scale(1.03)} .tag-link:hover .btn span{transform:translateX(8px)}
/* product tiles: photo on top, big price, a store-colour bar that fills on hover */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(235px,1fr));gap:1rem;grid-auto-flow:dense}
.cell{position:relative;overflow:hidden;display:flex;flex-direction:column;text-decoration:none;background:var(--surface);border-radius:28px;
  transition:transform .35s cubic-bezier(.3,1.5,.5,1),box-shadow .3s,opacity .22s}
.cell::after{content:"";position:absolute;left:0;right:0;bottom:0;height:9px;background:var(--store);transform:scaleX(.16);transform-origin:left;transition:transform .5s cubic-bezier(.3,.9,.3,1)}
.cell:hover{transform:translateY(-6px) rotate(-.7deg);box-shadow:0 26px 34px -22px var(--shadow)}
.cell:hover::after{transform:scaleX(1)}
.cell-img{width:100%;height:150px;flex:none;object-fit:contain;background:#fff;padding:.7rem;transition:transform .5s cubic-bezier(.3,1.4,.5,1)}
.cell:hover .cell-img{transform:scale(1.07)}
.cell-img.emoji{font-size:3.4rem;overflow:hidden;padding:0}
.cell-body{display:flex;flex-direction:column;gap:.3rem;min-width:0;padding:.85rem 1.1rem 1.4rem}
.cell-top{display:flex;gap:.5rem;align-items:center;white-space:nowrap;overflow:hidden}
.pill{display:inline-flex;align-items:center;gap:.35rem;background:var(--store);color:#fff;font:500 .72rem var(--mono);text-transform:uppercase;letter-spacing:.04em;padding:.14rem .7rem .14rem .16rem;border-radius:999px;white-space:nowrap}
.pill:not(:has(img)){padding-left:.7rem}
.pill-logo{height:20px;width:28px;object-fit:contain;background:#fff;border-radius:999px;padding:1px 3px}
.cell-label{font:400 .72rem var(--mono);color:var(--muted);text-transform:uppercase}
.cell-name{font-weight:700;font-size:1.02rem;line-height:1.25;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-height:2.5em}
.cell-price{font:900 2rem/1 var(--display);letter-spacing:-.06em;margin-top:.15rem}
.cell-meta{display:flex;flex-wrap:wrap;gap:.2rem .6rem;align-items:center;font:400 .8rem var(--mono);color:var(--muted)}
.cell-meta i{font-style:normal}
.cell-meta b{font-weight:500;background:var(--good-bg);color:var(--good);padding:.08rem .6rem;border-radius:999px}
.burst{position:absolute;right:.6rem;top:.6rem;z-index:2;width:70px;height:70px;display:grid;place-items:center;background:var(--sun);color:var(--sun-ink);
  font:900 1rem/1 var(--display);letter-spacing:-.04em;transform:rotate(12deg);transition:transform .5s cubic-bezier(.3,1.9,.5,1);
  clip-path:polygon(50.0% 0.0%,59.1% 10.0%,71.7% 5.0%,75.6% 17.9%,89.1% 18.8%,86.9% 32.2%,98.7% 38.9%,91.0% 50.0%,98.7% 61.1%,86.9% 67.8%,89.1% 81.2%,75.6% 82.1%,71.7% 95.0%,59.1% 90.0%,50.0% 100.0%,40.9% 90.0%,28.3% 95.0%,24.4% 82.1%,10.9% 81.2%,13.1% 67.8%,1.3% 61.1%,9.0% 50.0%,1.3% 38.9%,13.1% 32.2%,10.9% 18.8%,24.4% 17.9%,28.3% 5.0%,40.9% 10.0%)}
.cell:hover .burst{transform:rotate(-10deg) scale(1.2)}
@media (min-width:900px){
  .grid .cell:nth-child(5n+1){grid-column:span 2;flex-direction:row}
  .grid .cell:nth-child(5n+1) .cell-img{width:46%;height:auto;min-height:210px}
  .grid .cell:nth-child(5n+1) .cell-body{justify-content:center;flex:1}
  .grid .cell:nth-child(5n+1) .cell-price{font-size:2.8rem}
}
.cell.gone,.flyer.gone{opacity:0;transform:scale(.92)}
.more{margin-top:1rem}
.more summary{cursor:pointer;list-style:none;text-align:center;font:700 1rem var(--display);text-transform:uppercase;letter-spacing:-.02em;padding:1rem;min-height:58px;border-radius:22px;
  background:var(--ink);color:var(--bg);transition:transform .25s cubic-bezier(.3,1.6,.5,1),background .2s,color .2s}
.more summary:hover{background:var(--lime);color:#0b1b12;transform:scale(1.02)}
.more summary::-webkit-details-marker{display:none}
.more summary::after{content:" ↓"} .more[open] summary::after{content:" ↑"}
.more[open] summary{margin-bottom:1rem}
.grp{grid-column:1/-1;margin:1.6rem 0 .8rem;font:900 clamp(1.4rem,3vw,2.2rem)/1 var(--display);letter-spacing:-.04em;text-transform:uppercase;display:flex;align-items:center;gap:1rem}
.grp::after{content:"";flex:1;height:6px;border-radius:6px;background:repeating-linear-gradient(90deg,var(--ink) 0 14px,transparent 14px 24px);opacity:.15}
.grp small{font:400 .8rem var(--mono);color:var(--good);background:var(--good-bg);padding:.2rem .7rem;border-radius:999px;order:2;text-transform:none;letter-spacing:0}
.grp:first-child{margin-top:.4rem}
.shelf.shelf-store{grid-template-columns:minmax(0,1fr)}
.ph-logo{height:clamp(64px,9vw,120px);width:auto;max-width:min(260px,40vw);object-fit:contain;background:#fff;border-radius:26px;padding:.6rem 1rem;flex:none;box-shadow:0 14px 30px -14px #0007;transform:rotate(-3deg)}
.ph-logo.logo-none{display:grid;place-items:center;width:clamp(76px,10vw,140px);font:900 3rem var(--display);background:var(--sun);color:var(--sun-ink)}
.logo-none{display:inline-grid;place-items:center;background:var(--store);color:#fff;font-weight:700;border-radius:14px}
.shop{display:inline-block;margin-top:.6rem;font:700 1rem var(--display);text-transform:uppercase;text-decoration:none;padding:.9rem 1.5rem;border-radius:20px;background:var(--ink);color:var(--bg);transition:transform .25s cubic-bezier(.3,1.6,.5,1)}
.shop:hover{transform:translateY(-3px) rotate(-1deg)}
/* flyers: colour-blocked tickets */
.flyer-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:1rem}
.flyer{position:relative;overflow:hidden;display:grid;gap:.5rem;align-content:start;text-decoration:none;background:var(--surface);padding:1.1rem 1.2rem 1.4rem;border-radius:28px;
  transition:transform .35s cubic-bezier(.3,1.5,.5,1),box-shadow .3s,opacity .22s}
.flyer::after{content:"";position:absolute;left:0;right:0;bottom:0;height:9px;background:var(--store);transform:scaleX(.16);transform-origin:left;transition:transform .5s}
.flyer:hover{transform:translateY(-6px) rotate(.7deg);box-shadow:0 26px 34px -22px var(--shadow)} .flyer:hover::after{transform:scaleX(1)}
.flyer .pill{justify-self:start}
.flyer-title{font-weight:700} .flyer-detail{color:var(--muted);font-size:.95rem} .flyer-detail b{font:900 1.8rem var(--display);letter-spacing:-.06em;color:var(--ink)}
.empty{color:var(--muted);font-family:var(--mono)}
footer{color:var(--muted);font:400 .8rem/1.6 var(--mono);padding:1.5rem var(--gut) 1.5rem;text-transform:uppercase;letter-spacing:.04em}
footer a{color:var(--good)}
/* tile entrance: the motion kit's scroll-tied reveal (data-p). Not on the best-value tile while it is sticky (desktop):
   a sticky tile taller than a short window could never finish entering and would stay faded */
@media (min-width:900px){.tag[data-p]{animation:none}}
@media (max-width:1180px){.shelf{grid-template-columns:minmax(260px,1fr) 1.4fr}}
@media (max-width:899px){
  .top{flex-wrap:wrap;padding:.6rem var(--gut)} .brand{font-size:.95rem} .top-r{margin-left:0;width:100%;justify-content:space-between}
  .fresh{white-space:normal;font-size:.75rem}
  .shops{padding-top:.8rem} .shop-tile{flex-basis:96px} .shops-h,.aisles-h{display:none}
  .aisle{min-height:52px;padding-right:.9rem}
  .ph{grid-template-columns:minmax(0,1fr);border-radius:0 0 34px 34px;align-items:center}
  .steps{grid-column:1/-1;flex-direction:row} .step{flex:1}
  .stamp{width:60px;font-size:2rem} .ph-logo{height:56px;max-width:60%}
  .shelf{grid-template-columns:1fr} .tag{position:relative;top:0}
  .stats{grid-template-columns:repeat(2,minmax(0,1fr))} .stat:nth-child(n){grid-column:span 1;min-height:130px} .stat:nth-child(1),.stat:nth-child(3){grid-column:span 2}
  .grid{grid-template-columns:1fr}
  .cell{flex-direction:row;align-items:stretch} .cell-img{width:112px;height:auto;min-height:130px}
  .cell-body{padding:.8rem 1rem 1.2rem;flex:1;justify-content:center}
  .grid .cell:nth-child(n){grid-column:auto;flex-direction:row} .grid .cell:nth-child(n) .cell-img{width:112px;min-height:130px} .grid .cell:nth-child(n) .cell-price{font-size:2rem}
  .burst{width:52px;height:52px;font-size:.8rem;right:auto;left:.3rem;top:.3rem} .cell-label{display:none} .ph h2{font-size:clamp(1.9rem,8.6vw,3rem)}
  .find{max-width:none}
}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important;scroll-behavior:auto!important}.ph h2{background:none;-webkit-text-fill-color:currentColor}}
/* motion kit start */
/* motion kit: the portfolio site's motion for every other site. Source of truth:
   "NAS and Infra/motion-kit/motion.css". Copy it into the app unchanged and link it
   after the app's own stylesheet. Pure CSS: a browser without these features, or a
   visitor who asked for reduced motion, gets the plain page with everything visible.

   1. Page change (navbar click to another page): the old page lifts away and the new
      one rises in. The top bar stays still. Needs normal <a href> links, same origin.
   2. Scroll: blocks rise, grow and fade in as they enter the viewport, tied to the
      scroll position (same feel as --in on the portfolio).

   Mark blocks with data-p (cards, sections, table wrappers; the attribute's value
   is ignored, so do not reuse data-p for app data). Mark the top bar with
   data-mk-nav when it is not the first <header>/<nav> child of <body>. One page must
   never have two elements with the same view-transition-name, or the page change
   is skipped. For a tab switch done in JS on one page, wrap the DOM change:
   document.startViewTransition ? document.startViewTransition(change) : change()  */

@view-transition { navigation: auto; }

/* Desktop only: a view-transition-name makes the bar a stacking context, and on
   phones a bar often holds a position:fixed dock or drawer that would then be
   painted under the page and could not be tapped (seen on three sites, 2026-12-06). */
@media (min-width: 1100px) {
  body > :is(header, nav):first-child, [data-mk-nav] { view-transition-name: mk-nav; }
}

@media (prefers-reduced-motion: no-preference) {
  html { scroll-behavior: smooth; }

  ::view-transition-old(root) { animation: mk-out 0.22s ease-in both; }
  ::view-transition-new(root) { animation: mk-in 0.6s cubic-bezier(0.22, 1, 0.36, 1) both; }

  @supports (animation-timeline: view()) {
    [data-p] {
      animation: mk-rise linear both;
      animation-timeline: view();
      /* ends when the block is fully in view, so the last block of a page can finish */
      animation-range: entry 0% entry 100%;
    }
  }
}

@media (prefers-reduced-motion: reduce) {
  ::view-transition-group(*), ::view-transition-old(*), ::view-transition-new(*) { animation: none !important; }
}

@keyframes mk-out { to { opacity: 0; transform: translateY(-18px) scale(0.985); } }
@keyframes mk-in { from { opacity: 0; transform: translateY(36px) scale(0.985); } }
/* translate/scale, not transform: a block's own hover transform keeps working */
@keyframes mk-rise { from { opacity: 0; translate: 0 60px; scale: 0.94; } }
/* motion kit end */
</style></head>
<body>
<div class="glow" aria-hidden="true"><i></i><i></i></div>
<header class="top" data-mk-nav>
  <div class="brand"><i aria-hidden="true">🛒</i><span>Today's Best Buys<b>今日好价</b></span></div>
  <div class="top-r">
    <span class="fresh" data-at="@@at@@">@@fresh@@<span class="ago"></span></span>
    <details class="sets"><summary aria-label="When was each data set refreshed?" title="When was each data set refreshed?">⟳</summary>
      <ul><h4>Last refreshed</h4>@@sets@@</ul></details>
    <button type="button" class="theme" id="theme-toggle" aria-label="Switch theme">
      <svg class="sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>
      <svg class="moon" viewBox="0 0 24 24"><path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5z"/></svg></button>
  </div>
</header>
<nav class="shops" aria-label="Supermarkets"><span class="shops-h">Shops</span>@@shops@@</nav>
<div class="rail"><nav class="aisles" aria-label="Aisles"><span class="aisles-h">Aisles</span>@@aisles@@</nav></div>
<main>@@panels@@</main>
<footer>Online prices; the shelf price can differ by a few cents · page opened @@updated@@ · new prices every morning at 08:00</footer>
<div class="how" id="how" role="note" hidden></div>
<script>
(function(){
var reduce=matchMedia('(prefers-reduced-motion: reduce)').matches, root=document.documentElement;
var LOGOS=@@logos@@, first='@@first@@';
/* what each headline number means; every sentence is what smh/web.py, cards.py and store.py do */
var HOW={
  promos:'Products on a promotion right now: the shop shows a was-price or its own promo wording. Only items in the same ballpark as the best value for that item (same unit, at most 2x its price per 100g), each product counted once. "Cheaper than usual" means the price is at least 5% below what this same product usually cost in the last 4 weeks (its middle price); those come first. "Usual price" means the promotion price is what it has cost all along. No label: the product is too new to say, or the offer is for buying several.',
  'new':'Promotions first seen today. The app saves the day it first sees each promotion; this counts the ones saved with today\'s date.',
  top:'The biggest cut among these promotions: (was-price minus price now) divided by the was-price. Only items that show a was-price count.',
  stores:'How many supermarkets have at least one of these promotions.',
  compared:'Products read from the stores for this item in their latest run (today or yesterday), after dropping products that are not really this item, for example egg white under eggs, and other sellers that show up inside RedMart\'s results.',
  best:'Best value: each store\'s best pick (a trusted brand first, when it has one) is ranked by price per 100g / 100ml / piece, and the cheapest wins. The big number is the pack price. The arrow compares the unit price with the previous saved price for this product.',
  stock:'Stock up: the unit price is lower than any price this product had in the 8 weeks before the latest run.'};
/* 1. relative "ago" next to the update chip */
var fresh=document.querySelector('.fresh'), at=fresh&&fresh.dataset.at?new Date(fresh.dataset.at):null;
function ago(){var el=fresh&&fresh.querySelector('.ago'); if(!el||!at||isNaN(at))return;
  var s=Math.max(0,Math.round((Date.now()-at)/1000)), m=Math.round(s/60), h=Math.round(m/60);
  el.textContent=' · '+(s<90?'just now':m<90?m+' min ago':h<36?h+' h ago':Math.round(h/24)+' days ago');}
ago(); setInterval(ago,30000);
/* 2. theme switch: flips html[data-theme], remembers the choice, follows the OS until you choose */
var tb=document.getElementById('theme-toggle');
function paint(){tb.setAttribute('aria-label',root.dataset.theme==='dark'?'Switch to light mode':'Switch to dark mode')}
tb.addEventListener('click',function(){var t=root.dataset.theme==='dark'?'light':'dark';root.dataset.theme=t;try{localStorage.setItem('smh-theme',t)}catch(e){}paint()});
matchMedia('(prefers-color-scheme: dark)').addEventListener('change',function(e){var s=null;try{s=localStorage.getItem('smh-theme')}catch(x){}
  if(!s){root.dataset.theme=e.matches?'dark':'light';paint()}});
paint();
/* 3. counters: numbers count up from 0 when a screen opens */
function count(el){
  var to=parseFloat(el.dataset.count); if(isNaN(to))return;
  var full=el.dataset.full||(el.dataset.full=el.textContent), m=full.match(/[\d,]*\.?\d+/); if(!m)return;
  var head=full.slice(0,m.index), tail=full.slice(m.index+m[0].length), dec=(el.dataset.count.split('.')[1]||'').length;
  cancelAnimationFrame(el._raf); if(reduce){el.textContent=full;return}
  var t0=performance.now(), dur=1000;
  (function step(now){var k=Math.min(1,(now-t0)/dur), v=to*(1-Math.pow(1-k,3));
    el.textContent=k<1?head+v.toLocaleString('en-US',{minimumFractionDigits:dec,maximumFractionDigits:dec})+tail:full;
    if(k<1)el._raf=requestAnimationFrame(step)})(t0);
}
/* 4. (tile entrance is CSS only now: the motion kit's data-p reveal) */
/* 5. one category per screen: the URL hash picks the panel (#s0, #top, #flyers); arrow keys step through them */
var panels=[].slice.call(document.querySelectorAll('.panel')), links=[].slice.call(document.querySelectorAll('.aisle,.shop-tile')), rib=document.querySelector('.aisles');
function show(){
  var id=location.hash.slice(1); if(!document.getElementById(id)||!panels.some(function(p){return p.id===id})) id=first;
  var cur=null; panels.forEach(function(p){p.hidden=p.id!==id; if(!p.hidden)cur=p});
  links.forEach(function(a){if(a.getAttribute('href')==='#'+id){a.setAttribute('aria-current','page');
      if(a.classList.contains('aisle'))rib.scrollTo({left:a.offsetLeft-rib.clientWidth/2+a.offsetWidth/2,behavior:reduce?'auto':'smooth'});
    }else a.removeAttribute('aria-current')});
  window.scrollTo({top:0,behavior:'instant'}); closeHow();
  tools(cur); [].forEach.call(cur.querySelectorAll('[data-count]'),count);
}
/* 6. search box + store chips on screens with cards; filtered cards fade and shrink out, then leave the layout */
var STORE_TXT=function(s){return s.toLowerCase().replace(/[^a-z0-9]/g,'')};
function tools(p){
  if(p._tools)return;
  var items=[].slice.call(p.querySelectorAll('.cell,.flyer')); if(items.length<4)return;
  var stores=[]; items.forEach(function(c){var s=c.dataset.store; if(s&&stores.indexOf(s)<0)stores.push(s)});
  var bar=document.createElement('div'); bar.className='tools'; p._tools=bar;
  var q=document.createElement('input'); q.type='search'; q.className='find'; q.placeholder='Find an item or shop'; q.setAttribute('aria-label','Find an item or shop');
  var msg=document.createElement('p'); msg.className='nomatch'; msg.hidden=true; msg.setAttribute('role','status');
  var chips=document.createElement('div'); chips.className='chips'; chips.setAttribute('role','group'); chips.setAttribute('aria-label','Filter by supermarket');
  var pick='';
  if(stores.length>1){[''].concat(stores).forEach(function(s){
    var b=document.createElement('button'); b.type='button'; b.className='chip'; b.setAttribute('aria-pressed',s===''?'true':'false'); b.dataset.s=s;
    var has=s&&LOGOS.indexOf(STORE_TXT(s))>=0, ic;
    if(has){ic=document.createElement('img');ic.alt='';ic.src='/logo/'+STORE_TXT(s)}else{ic=document.createElement('i');ic.textContent=s?s.charAt(0):'*'}
    b.append(ic,s||'All shops'); chips.appendChild(b);
  });}
  bar.append(q,chips,msg); p.querySelector('.ph').after(bar);
  function apply(){
    var term=q.value.trim().toLowerCase(), n=0;
    p.querySelectorAll('details.more').forEach(function(d){ if(term||pick){ if(d._was===undefined)d._was=d.open; d.open=true; } else if(d._was!==undefined){ d.open=d._was; d._was=undefined } });
    items.forEach(function(c){
      var ok=(!pick||c.dataset.store===pick)&&(!term||c.textContent.toLowerCase().indexOf(term)>=0); if(ok)n++;
      hide(c,!ok);
    });
    [].forEach.call(p.querySelectorAll('.grp'),function(g){var any=false,e=g.nextElementSibling;
      while(e&&!e.classList.contains('grp')){if(e.querySelector('.cell:not(.gone)'))any=true;e=e.nextElementSibling}
      g.style.display=any||(!term&&!pick)?'':'none'});
    msg.hidden=n>0; msg.textContent=n?'':'Nothing matches that. Clear the search or pick "All shops".';
  }
  function hide(c,off){
    clearTimeout(c._t);
    if(reduce){c.classList.toggle('gone',off);c.hidden=off;return}
    if(off){if(c.hidden)return;c.classList.add('gone');c._t=setTimeout(function(){c.hidden=true},230)}
    else{if(c.hidden){c.hidden=false;void c.offsetWidth}c.classList.remove('gone')}
  }
  q.addEventListener('input',apply);
  chips.addEventListener('click',function(e){var b=e.target.closest('.chip'); if(!b)return; pick=b.dataset.s;
    [].forEach.call(chips.children,function(x){x.setAttribute('aria-pressed',x===b?'true':'false')}); apply()});
}
/* 7. click a number to see how it is made */
var note=document.getElementById('how'), noteFor=null;
function closeHow(){note.hidden=true; if(noteFor){noteFor.setAttribute('aria-expanded','false');noteFor=null}}
document.addEventListener('click',function(e){
  var h=e.target.closest('[data-how]');
  if(!h){if(!e.target.closest('#how'))closeHow();return}
  e.preventDefault(); var same=noteFor===h; closeHow(); if(same||!HOW[h.dataset.how])return;
  note.textContent=HOW[h.dataset.how]; note.hidden=false; noteFor=h; h.setAttribute('aria-expanded','true');
  var r=h.getBoundingClientRect(), w=note.offsetWidth, x=Math.max(12,Math.min(innerWidth-w-12,r.left)), y=r.bottom+8;
  if(y+note.offsetHeight>innerHeight-8)y=Math.max(8,r.top-note.offsetHeight-8);
  note.style.left=x+'px'; note.style.top=y+'px';
});
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeHow()});
[].forEach.call(document.querySelectorAll('[data-how]'),function(h){h.setAttribute('aria-expanded','false');h.setAttribute('aria-describedby','how')});
/* 8. start, and arrow keys step between screens */
window.addEventListener('hashchange',function(){if(!reduce&&document.startViewTransition)document.startViewTransition(show);else show()}); show();
window.addEventListener('load',function(){if(!location.hash)return;window.scrollTo({top:0,behavior:'instant'})});
document.addEventListener('keydown',function(e){
  if(e.key!=='ArrowLeft'&&e.key!=='ArrowRight'||e.target.closest('input,textarea'))return;
  var cur=panels.filter(function(p){return !p.hidden})[0], s=cur&&cur.querySelectorAll('.step');
  var a=[].slice.call(s||[]).filter(function(x){return e.key==='ArrowLeft'?x.textContent.trim().charAt(0)==='‹':x.textContent.trim().slice(-1)==='›'})[0];
  if(a)location.hash=a.getAttribute('href');
});
})();
</script>
</body></html>
"""
