"""The smallest checks that fail if the logic breaks: unit price maths, parsing (Jina and browser), refresh, the web page."""
from datetime import date, datetime

from smh import cards, scrape, serve
from smh.store import Store

MD = """[Save $0.30 ![Image](https://x/a.jpg) $7.80 $8.10 FairPrice Thailand Rice - Fragrant White 5kg](https://www.fairprice.com.sg/product/rice-1)
[![Image](https://x/b.jpg) $17.95 FairPrice Jasmine Rice 10kg](https://www.fairprice.com.sg/product/rice-2)
[![Image](https://x/c.jpg) $6.00 +$0.10 deposit [BCRS] Farm Fresh Milk 2L](https://www.fairprice.com.sg/product/milk-1)
[![Image](https://x/d.jpg) $2.52 Chinese Flowering Cabbage Seeds 1 S](https://www.fairprice.com.sg/product/seed-1)
[Any 2 At $11.90 ![Image](https://x/e.jpg) $7.35 Ad CP Frozen Ready Meal 350g](https://www.fairprice.com.sg/product/ad-1)
[5% off $3.70 $3.90 Farm Choice Singapore Fresh Eggs 12s 660g](https://coldstorage.com.sg/product/farm-choice-eggs)
[$7.95 Farm Choice Farm Fresh Eggs 30s 1650g](https://coldstorage.com.sg/product/farm-choice-30)
"""


def test_per_unit():
    assert scrape.per_unit("Milo 24 x 200ml", 24) == (0.5, "/100ml")
    assert scrape.per_unit("Rice 5kg", 10) == (0.2, "/100g")
    assert scrape.per_unit("Eggs 10s", 5) == (0.5, "each")
    assert scrape.per_unit("Something", 5) == (None, "")
    u, lbl = scrape.per_unit("Farm Choice Eggs 12s 660g", 3.30)
    assert (round(u, 2), lbl) == (0.5, "/100g")   # weight beats count
    assert round(scrape.per_unit("Seng Choon 60 G Farm Fresh Eggs 10s", 3.88)[0], 2) == 0.65   # 60 G is one egg: x10
    assert round(scrape.per_unit("Chew Eggs 55g (10 per pack)", 4.0)[0], 2) == 0.73
    # 2027-01-01: fresh fruit and egg trays that only say how many pieces had "no pack size" and could not be compared
    assert scrape.per_unit("Pasar Fresh Eggs 30 per pack", 6.0) == (0.2, "each")
    assert scrape.per_unit("Freshstory Hong Mei Ren Mandarin Orange 8 to 12 per pack", 9.6) == (1.2, "each")   # the smaller count
    assert scrape.per_unit("Honey Murcott Mandarins 5PCS", 5.0) == (1.0, "each")
    assert scrape.per_unit("New Moon Abalone (4 - 5pcs) 425g", 42.5)[1] == "/100g"   # a weight still beats the count


def test_parse():
    rows = scrape.parse(MD)
    assert [r["name"][:20] for r in rows] == ["FairPrice Thailand R", "FairPrice Jasmine Ri", "[BCRS] Farm Fresh Mi",
                                              "Farm Choice Singapor", "Farm Choice Farm Fre"]   # seeds + Ad skipped
    assert rows[0]["price"] == 7.80 and rows[0]["was"] == 8.10 and rows[0]["promo"] == "Save $0.30" and rows[0]["store"] == "FairPrice"
    assert rows[2]["price"] == 6.00 and rows[2]["was"] is None and round(rows[2]["unit_price"], 2) == 0.30
    cs = rows[3]
    assert cs["store"] == "Cold Storage" and cs["price"] == 3.70 and cs["was"] == 3.90 and cs["promo"] == "5% off"
    assert rows[4]["promo"] == "" and rows[4]["was"] is None


def test_search_merges_stores(monkeypatch):
    monkeypatch.setattr(scrape, "_quiet_until", {})
    monkeypatch.setattr(scrape, "STATE", None)
    monkeypatch.setattr(scrape, "fetch", lambda url, line, sleep, route: MD)
    monkeypatch.setattr(scrape, "relevant", lambda name, q: True)   # merging only; relevance has its own test
    monkeypatch.setattr(scrape, "ONCE_A_DAY", {"FairPrice"})
    two = {"FairPrice": ("https://example.test/fp?q={}", scrape.FP_LINE, "browser"),
           "Cold Storage": ("https://example.test/cs?q={}", scrape.CS_LINE, "jina")}
    rows = scrape.search("eggs", stores=two, sleep=lambda s: None)
    assert {r["store"] for r in rows} == {"FairPrice", "Cold Storage"} and len(rows) == 5   # each parser keeps its own store's lines
    assert [r["unit_price"] is None for r in rows] == sorted(r["unit_price"] is None for r in rows)   # sized first
    quick = scrape.search("eggs", stores=two, sleep=lambda s: None, full=False)
    assert {r["store"] for r in quick} == {"Cold Storage"}   # FairPrice (browser) only in the daily full refresh


def test_browser_lines():
    """What the NAS browser sees on each store -> the same Markdown the Jina parsers read."""
    fp = scrape._md_line("https://www.fairprice.com.sg/product/x",
                         "Save $1.46\n$10.49\n$11.95\nWoodland Egg White\n500 ML\n•Halal\n2.8\n(4)\n\nAdd to cart", "https://m/i.jpg")
    r = scrape.parse_fairprice(fp)[0]
    assert (r["price"], r["was"], r["promo"], r["image"], r["unit"]) == (10.49, 11.95, "Save $1.46", "https://m/i.jpg", "/100ml")
    cs = (scrape._md_line("https://coldstorage.com.sg/product/y", "", "https://c/i.jpg") + "\n"
          + scrape._md_line("https://coldstorage.com.sg/product/y", "5% OFF\n$3.70\n$3.90\n\nFarm Choice Eggs 12s 660g", ""))
    r = scrape.parse_coldstorage(cs)[0]
    assert (r["price"], r["was"], r["promo"], r["image"]) == (3.70, 3.90, "5% off", "https://c/i.jpg")


def test_store_history(tmp_path):
    st = Store(tmp_path)
    rows = scrape.parse(MD)
    st.save(date(2026, 10, 1), "rice", [dict(r, unit_price=r["unit_price"] + 0.02) for r in rows])   # last week dearer
    st.save(date(2026, 10, 8), "rice", rows)
    prev = st.previous("rice", date(2026, 10, 8))
    assert round(prev[rows[0]["url"]], 3) == round(rows[0]["unit_price"] + 0.02, 3)
    assert st.low(rows[0]["url"], date(2026, 10, 8)) > rows[0]["unit_price"]
    assert cards.best_of(rows, ["Jasmine"])["url"].endswith("rice-2") and cards.best_of(rows, [])["url"] == rows[0]["url"]


def test_refresh_marks_new_promos(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(scrape, "search", lambda q, full=True: [r for r in scrape.parse(MD) if "Rice" in r["name"]])
    app = serve.App()
    app.store.save_config({"staples": ["rice"], "brands": {}})
    assert app.refresh(full=False, sleep=lambda s: None)["rice"] == 2   # (+ any festive items in season)
    today = datetime.now(serve.vault.TZ).date()
    assert app.store.new_promo_urls(today) == {"https://www.fairprice.com.sg/product/rice-1"}   # 🆕 today
    app.refresh(full=False, sleep=lambda s: None)
    assert app.store.promo_seen("https://www.fairprice.com.sg/product/rice-1", "Save $0.30", today)   # still first seen today


FP_PROMO = ("[Save $2.75 ![Image 6: Seara](https://x/a.jpg) $8.95$11.70 ![Image 7: campaign label](https://x/b.jpg)"
            "Seara Frozen Chicken - Legs (Boneless) 2kg•Halal 4.4(715) Add to cart](https://www.fairprice.com.sg/product/seara-13176928)\n")
SS_RSS = """<?xml version="1.0"?><rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title>Monthly Promotion 02 Oct 2026 – 15 Oct 2026</title><link>https://corporate.shengsiong.com.sg/p/1</link>
<pubDate>Thu, 01 Oct 2026 14:01:17 +0000</pubDate><content:encoded><![CDATA[<img src="https://cdn.example/SSAD26-scaled.jpg">]]></content:encoded></item>
<item><title>CHAS Card Discounts</title><link>https://corporate.shengsiong.com.sg/p/2</link><pubDate>Wed, 09 Sep 2026 14:47:46 +0000</pubDate>
<content:encoded><![CDATA[<img src="https://cdn.example/chas.jpg">]]></content:encoded></item></channel></rss>"""
SP_MD = ("[FairPrice 50% Off New Zealand Natural Ice Cream for Members Till 14 Oct 2026](https://singpromos.com/dining-restaurants-food/fairprice-50-off-306001/)\n"
         "[McDonald’s S’pore Spicy Chicken McNuggets Return from 8 Oct 2026](https://singpromos.com/dining-restaurants-food/mcd-306002/)\n")


def test_flyer_sources(monkeypatch, tmp_path):
    from smh import flyers
    rows = scrape.parse_fairprice(FP_PROMO)
    assert rows[0]["name"] == "Seara Frozen Chicken - Legs (Boneless) 2kg | Halal" and rows[0]["was"] == 11.70 and rows[0]["unit"] == "/100g"
    monkeypatch.setattr(flyers, "_get", lambda url, timeout=90: SS_RSS.encode() if "feed" in url else SP_MD.encode())
    from datetime import timezone
    ss = flyers.shengsiong_flyers(now=datetime(2026, 10, 8, tzinfo=timezone.utc))
    assert [f["image"] for f in ss] == ["https://cdn.example/SSAD26-scaled.jpg"]   # the CHAS post is too old / not a promo
    sp = flyers.singpromos(["ice cream", "rice"], sleep=lambda s: None)
    assert len(sp) == 1 and sp[0]["store"] == "FairPrice" and sp[0]["staple"] == "ice cream"   # McDonald's out; same url once
    assert flyers._match("FairPrice Prices You'll Love", ["rice"]) == "" and flyers._match("Thai Rice 5kg", ["rice"]) == "rice"
    # 2027-01-01: the Sheng Siong feed has answered with an anti-bot page since 2026-10-09 and was still asked at every full
    # refresh (6 times a day). A blocked source is asked once a day.
    monkeypatch.setattr(scrape, "_blocked_until", {})
    monkeypatch.setattr(scrape, "STATE", None)
    asked = []
    monkeypatch.setattr(flyers, "_get", lambda url, timeout=90: asked.append(url) or b"<html>Request unsuccessful. Incapsula incident</html>")
    assert flyers.shengsiong_flyers() == [] and flyers.shengsiong_flyers() == [] and len(asked) == 1


def test_claude_parse():
    from smh import claude
    assert claude.parse_result('{"type":"result","subtype":"success","is_error":false,"result":"{\\"items\\":[]}"}') == {"items": []}
    try:
        claude.parse_result('{"type":"result","subtype":"success","is_error":false,"result":"You have hit your weekly limit"}')
        assert False
    except claude.ClaudeFailure as ex:
        assert "limit" in str(ex)


def test_a_claude_call_has_only_the_tools_it_names(tmp_path):
    """No allow rule and no deny-list: with --allowedTools Read the flyer reader could open any file (2027-01-01)."""
    from types import SimpleNamespace
    from smh import claude
    seen = []

    def runner(cmd, **kw):
        seen.append((cmd, kw["cwd"]))
        return SimpleNamespace(stdout='{"type":"result","subtype":"success","is_error":false,"structured_output":{}}', stderr="", returncode=0)
    claude.ask("p", {}, tmp_path / "flyer", allowed="Read", runner=runner)
    claude.ask("p", {}, tmp_path, runner=runner)
    (reader, cwd), (plain, _) = seen
    assert reader[reader.index("--tools") + 1] == "Read" and cwd == str(tmp_path / "flyer")
    assert plain[plain.index("--tools") + 1] == ""
    assert not {"--allowedTools", "--add-dir"} & set(reader + plain)


def test_schedule():
    assert serve.next_run("mon 08:00", datetime(2026, 10, 8, 9, 0)) == datetime(2026, 10, 12, 8, 0)   # Thu -> next Mon
    assert serve.next_run("thu 10:00", datetime(2026, 10, 8, 9, 0)) == datetime(2026, 10, 8, 10, 0)   # later today
    assert serve.next_run("daily 08:00", datetime(2026, 10, 8, 9, 0)) == datetime(2026, 10, 9, 8, 0)   # tomorrow
    assert serve.next_run("daily 08:00", datetime(2026, 10, 8, 7, 0)) == datetime(2026, 10, 8, 8, 0)   # today


def test_web_page(tmp_path):
    from smh import web
    st = Store(tmp_path)
    st.save_config({"staples": ["eggs", "tofu"], "brands": {}})
    rows = [dict(r, name=r["name"] + ' <script>"') for r in scrape.parse(MD) if "Eggs" in r["name"]]
    rows.append(dict(rows[0], url="javascript:alert(1)", unit_price=99.0))
    st.save(date(2026, 10, 8), "eggs", rows)
    st.db.close()
    page = web.page(tmp_path)
    assert "Farm Choice" in page and "Open at Cold Storage" in page   # winner card links to its store
    assert '<script>"' not in page and "&lt;script&gt;" in page and "javascript:" not in page        # scraped text escaped, only http(s) hrefs
    assert "No prices today" in page                                   # tofu has no rows
    assert 'id="st-coldstorage"' in page and "🏆 eggs" in page                # per-supermarket screen
    assert all(f'id="st-{web.slug(x)}"' in page for x in cards.STORE_ORDER)     # every supermarket listed, data or not
    assert "anti-bot check" in page and 'id="promo"' in page and "Save 5%" in page.split('id="promo"')[1].split("</section>")[0]
    eggs = page.split('id="s0"')[1].split('id="s1"')[0]
    assert 1 < eggs.count('class="cell"') + 1 <= web.PER_STAPLE                    # winner + more cards, capped
    assert "Prices checked Thu 08 Oct" in page            # the data date, not today
    assert "smh-theme" in page   # theme chosen before first paint


def test_product_photo():
    md = ("[![Image 6: Eggs 10s](https://coldstorage.com.sg/_next/image?url=x&w=640)](https://coldstorage.com.sg/product/eggs-1)\n"
          "[$3.75 Chew's Eggs 10s 600g](https://coldstorage.com.sg/product/eggs-1)\n")
    assert scrape.parse_coldstorage(md)[0]["image"] == "https://coldstorage.com.sg/_next/image?url=x&w=640"
    assert scrape.parse(MD)[0]["image"].startswith("https://x/")   # FairPrice inline image


def test_relevant():
    assert not scrape.relevant("Farm Choice Farm Fresh Eggs 10s 550g", "chicken")   # a different staple
    assert not scrape.relevant("China Loose Garlic 500g", "onion")
    assert scrape.relevant("Simply Finest Baby Cai Xin 300g", "choy sum")           # synonym, names no other item
    assert scrape.relevant("Blush Cocktail Truss Tomatoes 250g", "tomato")          # plural
    assert scrape.relevant("Kampong Chicken Eggs 10s", "eggs")                     # names both: kept
    assert scrape.SKIP.search("AdSupreme Basmati 1kg") and not scrape.SKIP.search("Adzuki Beans 500g")   # sponsored, not "Ad…" words
    # 2026-11-07 page: a "+1" badge in front hid the ad, and these won or ranked as best value
    assert scrape.SKIP.search("+1 AdThe Little Rice Company Wholegrain Brown Rice - Low Gi 5kg")
    assert not scrape.SKIP.search("+1 FairPrice Vegetable Oil 5L | Halal")
    assert not scrape.relevant("Aatas Cat Charcoal Tofu Cat Litter 6L", "tofu")
    assert not scrape.relevant("POOJA GHEE 300ML (SRI MAHALAKSHMI POOJA GHEE) PRAYER GHEE", "ghee")
    assert not scrape.relevant("ALTN Plant-Based Fish Fillets 400g", "fish fillet")
    assert not scrape.relevant("Swanson Pork Bone Broth 500ml", "pork")
    assert not scrape.relevant("Lee Kum Kee Fried Cod Fillet Sauce 50g", "fish fillet")
    assert scrape.relevant("Lee Kum Kee Light Soy Sauce 500ml", "soy sauce")       # the staple's own word
    assert scrape.relevant("Fortune Pasar Tau Kwa 3 x 150g | Halal", "tofu")        # synonym winner stays
    assert scrape.relevant("FairPrice Snacks - Muruku (Fine) 330g | Halal", "murukku")   # shop's spelling stays
    # 2027-01-01 page: each of these won its item or was a store's pick
    assert not scrape.relevant("Sing Long Sambal Chilli Prawn 230g", "prawns")
    assert not scrape.relevant("Myojo Chicken Abalone Tanmen Instant Noodles 5 x 80g", "abalone")
    assert not scrape.relevant("Hosen Mandarin Oranges in Syrup 312g | Halal", "mandarin orange")
    assert not scrape.relevant("Sing Long Pineapple Paste 1kg", "pineapple tart")
    assert not scrape.relevant("Mix Pineapple Tart Buttery Redman 500G", "pineapple tart")
    assert not scrape.relevant("Milo Chocolate Malt Milk UHT Packet Drink 24 x 200ml (CTN)", "milk")
    assert not scrape.relevant("RedMart Sio Peck Chye Malaysia 220G", "choy sum")             # xiao bai cai, another vegetable
    assert not scrape.relevant("SG Farmer's Market Xiao Bai Cai Singapore 200g", "choy sum")
    assert scrape.relevant("RedMart Chye Sim Malaysia 220G", "choy sum") and scrape.relevant("Simply Finest Cai Xin Hua 300g", "choy sum")
    assert scrape.relevant("Koka Ezy Cook Plain Noodles 375g | Halal", "noodles") and scrape.relevant("Rendang Paste 200g", "rendang paste")
    assert not scrape.relevant("Soy Sauce Chicken Noodles 80g", "soy sauce")       # every such word is checked, not only the first
    assert not scrape.relevant("Seafood King Sea Prawn Head + Shell 1KG Block - Ideal for Stock & Soup", "prawns")
    assert not scrape.relevant("Shuanghui King of Kings 252g bagged premium ham sausage", "waxed sausage")
    assert scrape.relevant("Delyco CNY Snack - Sunflower Pineapple Tart 350 G", "pineapple tart")   # "snack" is not on the list: it is one
    assert scrape.relevant("Noya Rolled Pineapple Tarts 380g", "pineapple tart") and scrape.relevant("Fragrance Honey Bak Kwa Hamper 1 KG", "bak kwa")


def test_the_winner_is_priced_in_the_staples_own_unit(tmp_path):
    """2026-11-07: Drinking Water ($/100ml) won choy sum ($/100g): unit prices in different units were compared."""
    from smh import web
    st = Store(tmp_path)
    row = lambda name, url, up, unit: dict(store="RedMart", name=name, price=1.0, was=None, promo="", url=url,  # noqa: E731
                                           unit_price=up, unit=unit, image="", sold=None)
    st.save(date(2026, 11, 7), "choy sum", [
        row("RedMart Pure Drinking Water (12 x 1.5L) - Case", "https://www.lazada.sg/products/w", 0.036, "/100ml"),
        row("RedMart Chye Sim Malaysia 220G", "https://www.lazada.sg/products/c1", 0.50, "/100g"),
        row("China Baby Chye Sim 200g", "https://www.lazada.sg/products/c2", 0.675, "/100g")])
    d = web.staple_data(st, "choy sum", [])
    assert d["winner"]["name"] == "RedMart Chye Sim Malaysia 220G"
    assert all("Water" not in r["name"] for r in d["rows"])   # nor listed (best sellers, store panel)
    st.save(date(2026, 11, 7), "eggs", [
        row("Pasar Fresh Eggs 550g", "https://www.lazada.sg/products/e1", 0.52, "/100g"),
        row("Seng Choon Eggs 600g", "https://www.lazada.sg/products/e2", 0.55, "/100g"),
        row("Dasoon Fresh Eggs 10S", "https://www.lazada.sg/products/e3", 0.31, "/each")])
    d = web.staple_data(st, "eggs", [])
    assert d["winner"]["name"] == "Pasar Fresh Eggs 550g"                    # $/each never beats $/100g
    assert any(r["name"] == "Dasoon Fresh Eggs 10S" for r in d["rows"])      # but eggs by count stay listed


def test_each_store_keeps_its_latest_run(tmp_path):
    from smh import web
    st = Store(tmp_path)
    rows = scrape.parse(MD)
    fp = [r for r in rows if r["store"] == "FairPrice" and "Rice" in r["name"]]
    cs = [dict(r, name="Cold Storage Jasmine Rice 5kg", url="https://coldstorage.com.sg/product/rice-9") for r in rows[:1]]
    st.save(date(2026, 10, 8), "rice", fp + cs)          # 08:00 full run: both stores
    st.save(date(2026, 10, 9), "rice", cs)               # 02:57 quick run next day: Cold Storage only
    d = web.staple_data(st, "rice", [])
    assert {r["store"] for r in d["rows"]} == {"FairPrice", "Cold Storage"}   # FairPrice did not vanish
    assert all(r["day"] == "2026-10-09" for r in d["rows"] if r["store"] == "Cold Storage")


def test_festive_windows():
    from smh import festive
    assert [f["name"] for f in festive.active(date(2026, 10, 9))] == ["Deepavali"]          # 30 days before 8 Nov
    assert festive.active(date(2026, 11, 12)) == []                                        # between Deepavali and Christmas
    assert [f["name"] for f in festive.active(date(2026, 12, 26))] == ["Christmas", "Chinese New Year"]   # handover day
    assert festive.terms(date(2027, 3, 1)) == ["dates", "ketupat", "rendang paste", "kuih"]
    assert all(n in festive.ITEMS for n, _ in festive.DATES)


def test_redmart_cards():
    """RedMart (Lazada) search cards in the NAS browser: name above the price, sold counts and reviews are noise."""
    md = scrape._md_line("https://www.lazada.sg/products/pdp-i301088929.html",
                         "RedMart 15 Eggs 15 X 60G\n$4.65\n9% Off\n2.0M sold\n(40258)\nSingapore", "https://img/e.jpg")
    r = scrape.parse_redmart(md)[0]
    assert (r["store"], r["name"], r["price"], r["promo"], r["unit"]) == ("RedMart", "RedMart 15 Eggs 15 X 60G", 4.65, "9% Off", "/100g")
    nophoto = scrape._md_line("https://www.lazada.sg/products/pdp-i2.html", "Naturel Canola Oil 2L\n$ 7.48\n$10.08\n26% Off", "")
    assert [(x["price"], x["was"]) for x in scrape.parse_redmart(nophoto)] == [(7.48, 10.08)]
    fp = scrape.parse_fairprice("[Save $0.30 $7.80 $8.10 Thai Rice 5kg](https://www.fairprice.com.sg/product/r)")
    assert (fp[0]["price"], fp[0]["promo"]) == (7.80, "Save $0.30")   # the saving is not the price
    # 2027-01-01: RedMart's results also list Lazada marketplace sellers ("Coin save $…", shipped from abroad): 138 of 785
    # rows that day, and several won. The coin amount was also read as a was-price, so each counted as a promotion.
    coin = scrape._md_line("https://www.lazada.sg/products/pdp-i3.html", "Tomato | 3KG\nCoin save $0.48\n$9.50\n11 sold", "")
    abroad = scrape._md_line("https://www.lazada.sg/products/pdp-i4.html", "Authentic Cantonese Sausage 500g\n$6.96\n38% Off\nChina", "")
    assert scrape.parse_redmart(coin) == [] and scrape.parse_redmart(abroad) == []
    assert scrape.parse_fairprice(coin, scrape.RM_LINE)[0]["was"] is None          # an amount below the price is not a was-price
    flash = scrape._md_line("https://www.lazada.sg/products/pdp-i5.html",
                            "Golden Sakura Whole Chicken 1.3KG\nLazFlash,only 15h left\n$7.90\n1.2K sold\nSingapore", "")
    assert [x["name"] for x in scrape.parse_redmart(flash)] == ["Golden Sakura Whole Chicken 1.3KG"]   # the sale badge is not the name
    own = scrape._md_line("https://www.lazada.sg/products/pdp-i6.html", "Red Beauty Mandarin Orange China 3kg\n$18.00\nSingapore", "")
    assert len(scrape.parse_redmart(own)) == 1                                     # a country inside the name is fine


def test_prime_flyer_url(monkeypatch, tmp_path):
    from smh import flyers
    page = ('<img src="https://www.primesupermarket.com/wp-content/uploads/2026/10/20261002_ST_JP_1C_Path-307x1024.jpg">'
            '<img src="https://www.primesupermarket.com/wp-content/uploads/2026/09/20260925_ST_JP_1C_Path.jpg">'
            '<img src="https://www.primesupermarket.com/wp-content/uploads/2026/10/20261002_ZB_JP_1C_Path.jpg">')
    monkeypatch.setattr(flyers, "_get", lambda url, timeout=90: page.encode())
    monkeypatch.setattr(flyers.claude, "available", lambda: True)
    seen = {}
    monkeypatch.setattr(flyers, "read_flyer", lambda store, f, staples, d: seen.update(f) or [])
    flyers.prime(["rice"], tmp_path)
    assert seen["image"] == "https://www.primesupermarket.com/wp-content/uploads/2026/10/20261002_ST_JP_1C_Path.jpg"   # newest, English, full size


def test_daily_update_catch_up_and_retry(monkeypatch, tmp_path):
    from datetime import timedelta
    tz = serve.vault.TZ
    t = lambda d, h, m=0: datetime(2026, 10, d, h, m, tzinfo=tz)
    assert serve.due("daily 08:00", t(9, 7), t(8, 8, 3)) is False        # yesterday's 08:03 run covers until today 08:00
    assert serve.due("daily 08:00", t(9, 9), t(8, 8, 3)) is True         # 09:00 today, no run since 08:00 -> catch up now
    assert serve.due("daily 08:00", t(9, 9), t(9, 8, 2)) is False
    assert serve.due("daily 08:00", t(9, 9), None) is True               # never ran
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app, calls = serve.App(), []

    def flaky(full=True):            # first try finds nothing (internet down), second works
        calls.append(full)
        if len(calls) == 2:
            serve.mark_daily(tmp_path, 14, 14)
    monkeypatch.setattr(app, "refresh", flaky)
    monkeypatch.setattr(serve, "_wait", lambda app_, s: (_ for _ in ()).throw(StopIteration) if s > 60 else None)
    try:
        serve.scheduler(app, "daily 08:00", tries=3, retry_s=1)
    except StopIteration:            # stops at the long wait for tomorrow's run
        pass
    assert calls == [True, True] and serve.last_daily(tmp_path) is not None


def test_regular_checks_and_health(monkeypatch, tmp_path):
    tz = serve.vault.TZ
    t = lambda h, m=0: datetime(2026, 10, 9, h, m, tzinfo=tz)
    assert serve.full_due(t(11), t(8), 3) and not serve.full_due(t(10), t(8), 3)    # every 3 h ...
    assert not serve.full_due(t(23), t(8), 3) and not serve.full_due(t(6), None, 3)  # ... daytime only
    # 2027-01-01: a check at 07:55 ran the whole full refresh and the 08:00 daily update repeated it straight after, every day
    assert not serve.full_due(t(8, 30), None, 3) and serve.full_due(t(9), None, 3)   # the morning belongs to the 08:00 update
    import urllib.request

    class Ok:
        status = 200
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=15: Ok())
    assert serve.health_problem(tmp_path, 8000, t(9)) == ""                         # before 10:00: not yet a problem
    assert "no daily price update" in serve.health_problem(tmp_path, 8000, t(11))   # NAS Doctor would alert
    serve.mark_daily(tmp_path, 18, 18)
    assert serve.health_problem(tmp_path, 8000, datetime.now(tz).replace(hour=11)) == ""
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=15: (_ for _ in ()).throw(OSError("down")))
    assert "web page not answering" in serve.health_problem(tmp_path, 8000, t(9))


def test_sold_counts_and_most_bought(tmp_path, monkeypatch):
    from smh import web
    md = scrape._md_line("https://www.lazada.sg/products/pdp-i1.html", "RedMart 15 Eggs 15 X 60G\n$4.65\n9% Off\n2.0M sold\n(40258)", "https://i/1.jpg")
    r = scrape.parse_redmart(md)[0]
    assert r["sold"] == 2_000_000 and r["name"] == "RedMart 15 Eggs 15 X 60G"     # the count is kept, not part of the name
    r2 = scrape.parse_redmart(scrape._md_line("https://www.lazada.sg/products/pdp-i2.html", "Freedom Eggs 12s 800g\n$9.60\n95.8K sold", ""))[0]
    st = Store(tmp_path)
    st.save_config({"staples": ["eggs"], "brands": {}})
    st.save(date(2026, 10, 9), "eggs", [r2, r])
    st.db.close()
    page = web.page(tmp_path)
    top = page.split('id="top"')[1].split("</section>")[0]
    assert top.index("2.0M sold") < top.index("95.8K sold")                   # best seller first


def test_search_spellings(monkeypatch):
    seen = []
    monkeypatch.setattr(scrape, "fetch", lambda url, line, sleep, route: seen.append(url) or
                        "[$2.50 Baby Cai Xin 300g](https://coldstorage.com.sg/product/cx)")
    one = {"Cold Storage": ("https://x.test/?q={}", scrape.CS_LINE, "jina")}
    rows = scrape.search("choy sum", stores=one, sleep=lambda s: None)
    assert len(seen) == 3 and len(rows) == 1                                     # 3 spellings searched, same product once


def test_page_reads_while_a_refresh_writes(tmp_path):
    """A page view must not fail while another process holds a write transaction (WAL + read-only open)."""
    from smh import web
    st = Store(tmp_path)
    st.save_config({"staples": ["eggs"], "brands": {}})
    st.save(date(2026, 10, 9), "eggs", [r for r in scrape.parse(MD) if "Eggs" in r["name"]])
    import sqlite3
    writer = sqlite3.connect(tmp_path / "prices.db", isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")                       # a refresh in the middle of writing
    writer.execute("INSERT INTO alerts VALUES('u', 'p', '2026-10-09')")
    assert "Farm Choice" in web.page(tmp_path)              # the page still renders
    writer.execute("COMMIT")
    assert st.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_blocked_site_cools_off_and_redmart_once_a_day(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(scrape, "fetch", lambda url, line, sleep, route: calls.append(url) or "")
    stores = {"RedMart": ("https://www.lazada.sg/catalog/?q={}", scrape.RM_LINE, "browser-card"),
              "Cold Storage": ("https://coldstorage.com.sg/search?q={}", scrape.CS_LINE, "jina")}
    monkeypatch.setattr(scrape, "_quiet_until", {})
    monkeypatch.setattr(scrape, "_blocked_until", {})
    monkeypatch.setattr(scrape, "STATE", tmp_path / "scrape_state.json")
    scrape.search("eggs", stores=stores, sleep=lambda s: None)
    assert any("lazada" in u for u in calls)                    # first full pass of the day: RedMart read
    calls.clear()
    scrape.search("eggs", stores=stores, sleep=lambda s: None)  # 3 hours later
    assert calls == ["https://coldstorage.com.sg/search?q=eggs"]   # RedMart not again today; Cold Storage still read
    calls.clear()
    scrape._block("https://coldstorage.com.sg/search?q=eggs", "challenge page")
    scrape.search("eggs", stores=stores, sleep=lambda s: None)
    assert calls == []                                          # blocked site left alone (24 h)
    # 2026-12-26: a restart forgot all of this, Lazada was read twice in one morning and showed its slider check.
    monkeypatch.setattr(scrape, "_quiet_until", {})             # a new container: empty memory ...
    monkeypatch.setattr(scrape, "_blocked_until", {})
    scrape.load_state()                                         # ... which reads data/scrape_state.json at start-up
    scrape.search("eggs", stores=stores, sleep=lambda s: None)
    assert calls == []
    scrape.search("rice", stores=stores, sleep=lambda s: None)  # another search has its own day
    assert [u.split("/")[2] for u in calls] == ["www.lazada.sg"]


def test_fairprice_search_is_never_read():
    """The owner's rule (2026-10-08): "/search stays off (robots.txt disallows it)". It was loaded 120 times a day until 2027-01-01."""
    assert not any("fairprice" in url for url, *_ in scrape.STORES.values())


def test_review_findings_2027_01_01(monkeypatch, tmp_path):
    import json
    import time
    from datetime import timedelta

    from smh import web
    usual = {"u": 3.3}
    assert web.cheaper(dict(url="u", price=3.3, promo="Any 2 at $5"), usual) is None     # a multi-buy is not "usual price"
    assert web.cheaper(dict(url="u", price=3.3, promo="Save $1"), usual) is False
    assert web.cheaper(dict(url="u", price=2.5, promo="Any 2 at $4"), usual) is True
    # a block written by another process (a manual refresh) survives this process's next write
    state = tmp_path / "scrape_state.json"
    monkeypatch.setattr(scrape, "STATE", state)
    monkeypatch.setattr(scrape, "_blocked_until", {})
    monkeypatch.setattr(scrape, "_quiet_until", {})
    state.write_text(json.dumps({"blocked_until": {"www.lazada.sg": time.time() + 999}}))
    scrape._quiet("https://x.test/a")
    assert "www.lazada.sg" in json.loads(state.read_text())["blocked_until"] and scrape.blocked("https://www.lazada.sg/x")
    # an empty page may be a slow render: quiet for hours; a page full of other products: for the day
    for md, hours in ((scrape.NOTHING, 6), ("[$2.10 Xiao Bai Cai 200g](https://coldstorage.com.sg/product/x)", 20)):
        monkeypatch.setattr(scrape, "_quiet_until", {})
        monkeypatch.setattr(scrape, "STATE", None)
        monkeypatch.setattr(scrape, "fetch", lambda url, line, sleep, route: md)
        scrape.search("bak kwa", stores={"Cold Storage": ("https://coldstorage.com.sg/s?q={}", scrape.CS_LINE, "jina")}, sleep=lambda s: None)
        assert round((scrape._quiet_until["https://coldstorage.com.sg/s?q=bak%20kwa"] - time.time()) / 3600) == hours
    # an item nobody sells this week: the last price, weeks old, is not today's best
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(scrape, "search", lambda q, full=True: [])
    events = []
    monkeypatch.setattr(serve.vault, "log_event", lambda icon, *a: events.append((icon, a[0])))
    app = serve.App()
    app.store.save_config({"staples": ["rice"], "brands": {}})
    row = scrape.parse(MD)[0]
    app.store.save(date.today() - timedelta(days=9), "rice", [row])
    app.refresh(full=False, sleep=lambda s: None)
    assert ("⚠️", "no data") in events


def test_a_429_from_jina_stops_the_site_by_every_route(monkeypatch):
    import urllib.error
    asked = []

    def too_many(req, timeout=0):
        asked.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 429, "slow down", {}, None)
    monkeypatch.setattr(scrape, "_blocked_until", {})
    monkeypatch.setattr(scrape, "STATE", None)
    monkeypatch.setattr(scrape.urllib.request, "urlopen", too_many)
    monkeypatch.setattr(scrape, "browser_md", lambda url, cards=False: asked.append("browser"))
    for _ in range(2):
        assert scrape.fetch("https://coldstorage.com.sg/search?q=eggs", scrape.CS_LINE, lambda s: None) == ""
    assert len(asked) == 1   # no browser, and no second question to Jina


def test_a_search_with_nothing_is_asked_once_a_day_and_the_hourly_check_never_opens_the_browser(monkeypatch):
    """2027-01-01: Cold Storage has no bak kwa and answers "choy sum" with xiao bai cai. Jina cannot read those pages, so every
    pass opened the NAS browser for six such searches: about 144 loads a day for nothing (161 on 2026-12-26, the day the
    site answered 403)."""
    monkeypatch.setattr(scrape, "_quiet_until", {})
    monkeypatch.setattr(scrape, "_blocked_until", {})
    monkeypatch.setattr(scrape, "STATE", None)
    monkeypatch.setattr(scrape, "ALSO", {})
    jina, browser = [], []
    pages = {"bak": "", "choy": "[$2.10 SG Farmer's Market Xiao Bai Cai Singapore 200g](https://coldstorage.com.sg/product/xbc)",
             "tart": "[$21.90 Glory Pineapple Tarts Round Shape 650g](https://coldstorage.com.sg/product/tart)"}
    monkeypatch.setattr(scrape, "_jina", lambda url, line, sleep: jina.append(url) or "")
    monkeypatch.setattr(scrape, "browser_md", lambda url, cards=False: browser.append(url) or next(v for k, v in pages.items() if k in url))
    one = {"Cold Storage": ("https://coldstorage.com.sg/search?q={}", scrape.CS_LINE, "jina")}
    look = lambda q, full: scrape.search(q, stores=one, sleep=lambda s: None, full=full)   # noqa: E731
    assert look("bak kwa", False) == [] and browser == []            # the hourly check: Jina only
    assert look("bak kwa", True) == [] and len(browser) == 1         # a full refresh looks with the browser: no products
    asked = len(jina)
    assert look("bak kwa", True) == [] and look("bak kwa", False) == [] and (len(browser), len(jina)) == (1, asked)   # not again today
    assert look("choy sum", True) == [] and look("choy sum", True) == [] and len(browser) == 2    # products, none of them choy sum: same
    assert [r["name"] for r in look("pineapple tart", True)] == ["Glory Pineapple Tarts Round Shape 650g"]
    assert len(look("pineapple tart", True)) == 1 and len(browser) == 4     # a page that has the item is read at every full refresh
    monkeypatch.setattr(scrape, "browser_md", lambda url, cards=False: browser.append(url))     # browser down or site blocked: None
    assert look("eggs", True) == [] and look("eggs", True) == [] and len(browser) == 6         # nothing learned: asked again


def test_one_full_refresh_reads_the_promotions_page_once_and_a_waiting_check_decides_late(monkeypatch, tmp_path):
    from smh import flyers
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(scrape, "search", lambda q, full=True: [])
    reads = []
    monkeypatch.setattr(flyers, "fairprice", lambda staples: reads.append(1) or [])
    for name in ("shengsiong", "prime", "giant", "singpromos"):
        monkeypatch.setattr(flyers, name, lambda *a, **k: [])
    app = serve.App()
    app.store.save_config({"staples": ["rice"], "brands": {}})
    app.refresh(full=True, sleep=lambda s: None)
    assert reads == [1]                   # was 2: once for the price rows and once more for the flyers tab
    seen = []
    monkeypatch.setattr(app, "_refresh", lambda full, sleep: seen.append((full, app.lock.locked())) or {})
    app.refresh(full=lambda: False)
    assert seen == [(False, True)]        # "full?" is asked with the lock held: a check that waited behind the daily update does not repeat it


def test_a_promotion_is_judged_against_the_products_own_usual_price(tmp_path):
    """2027-01-01: 186 promotions on the page, 26 of them really below what the same product cost over the last 4 weeks."""
    from datetime import timedelta
    from smh import web
    st = Store(tmp_path)
    st.save_config({"staples": ["rice"], "brands": {}})
    row = lambda name, key, price, promo, was=None: dict(store="FairPrice", name=name, price=price, was=was, promo=promo,  # noqa: E731
                                                         url="https://www.fairprice.com.sg/product/" + key, unit_price=price / 50,
                                                         unit="/100g", image="", sold=None)
    day = date(2026, 12, 31)
    for k in range(1, 15):                # two weeks of history: one always "on offer" at $8, one at its honest $10
        st.save(day - timedelta(days=k), "rice", [row("Always On Offer Rice 5kg", "a", 8.0, "Save $2", 10.0), row("Honest Rice 5kg", "b", 10.0, "")])
    st.save(day, "rice", [row("Always On Offer Rice 5kg", "a", 8.0, "Save $2", 10.0), row("Honest Rice 5kg", "b", 8.5, "Save $1.50", 10.0),
                          row("Plain Rice 5kg", "c", 7.5, "")])
    assert st.usual("rice", day) == {"https://www.fairprice.com.sg/product/a": 8.0, "https://www.fairprice.com.sg/product/b": 10.0}
    assert web.staple_data(st, "rice", [])["deal"]["name"] == "Honest Rice 5kg"     # the real drop, though the other is cheaper per kg
    st.db.close()
    promo = web.page(tmp_path).split('id="promo"')[1].split("</section>")[0]
    assert promo.index("Honest Rice") < promo.index("Always On Offer")              # really cheaper first
    assert "cheaper than usual" in promo and "usual price" in promo


def test_the_vault_names_the_pages_winner_not_the_first_row(monkeypatch, tmp_path):
    """2027-01-01: the log's "best" was the first row of the search, wrong for 6 of 19 items that day (Milo under milk; a
    green tea under waxed sausage, whose offer was then logged as a new promotion on sausage)."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    row = lambda name, key, price, up, unit, promo="": dict(store="FairPrice", name=name, price=price, was=None, promo=promo,  # noqa: E731
                                                            url="https://www.fairprice.com.sg/product/" + key, unit_price=up, unit=unit,
                                                            image="", sold=None)
    rows = [row("Pokka Green Tea 1.5L", "tea", 1.5, 0.10, "/100ml", "Any 2 at $2.50"),        # another unit: it cannot win
            row("Golden Bridge Waxed Sausage 250g", "ws1", 6.0, 2.4, "/100g"),
            row("Kam Yen Jan Waxed Sausage 300g", "ws2", 9.0, 3.0, "/100g", "Save $1")]
    monkeypatch.setattr(scrape, "search", lambda q, full=True: rows if q == "waxed sausage" else [])
    logged = []
    monkeypatch.setattr(serve.vault, "log_event", lambda emoji, what, detail="", entity=None: logged.append((emoji, what, detail)))
    app = serve.App()
    app.store.save_config({"staples": ["waxed sausage"], "brands": {}})
    app.refresh(full=False, sleep=lambda s: None)
    best = next(d for e, w, d in logged if e == "🔎" and w == "waxed sausage")
    assert "Golden Bridge" in best and "Green Tea" not in best
    today = datetime.now(serve.vault.TZ).date()
    assert app.store.new_promo_urls(today) == {"https://www.fairprice.com.sg/product/ws2"}   # the tea's offer is not news on sausage
