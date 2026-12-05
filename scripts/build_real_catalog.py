"""One-time build of the demo catalog from real Georgian shops (Zoommer, Elit Electronics, GPC).

Names, prices and photos were read once from the shops' public pages on 2026-12-05 and are frozen here.
Nothing is fetched at run time. Stock, delivery fees and delivery days are demo assumptions.
All payments still go to the one Flitt SANDBOX test merchant (1549901); no shop is a real payee.

    python scripts/build_real_catalog.py            # writes catalog.json, trusted_skus.json, downloads photos
    python scripts/build_real_catalog.py --no-images
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAT = ROOT / "fixtures" / "catalogs"
IMG = CAT / "images" / "real"
GPC_IMG = "https://cdn.gpc.ge/cdn-cgi/image/width=640,quality=80,format=auto,fit=scale-down/uploads/medicament_image/image/{}/image.{}"

MERCHANTS = [
    # merchant_id, name_ka, name_en, type, delivery_fee (tetri, demo assumption), site
    ("m_zoommer", "Zoommer", "Zoommer", "electronics", 500, "https://zoommer.ge"),
    ("m_elit", "Elit Electronics", "Elit Electronics", "electronics", 500, "https://ee.ge"),
    ("m_gpc", "GPC", "GPC", "pharmacy", 300, "https://gpc.ge"),
]

KETTLE_TAGS = ["ჩაიდანი", "ელექტრო ჩაიდანი", "ჩაიდნი", "kettle", "chaidani"]
P = []


def add(sku, m, cat, title_ka, title_en, price, img, *, tags, attrs=None, stock=8, days=1, desc="", url="", med=None, age=0):
    P.append(dict(sku=sku, merchant_id=m, category=cat, title_ka=title_ka, title_en=title_en, price=round(price * 100),
                  stock=stock, delivery_days=days, image_url=img, tags=tags, attributes=attrs or {},
                  description=desc, reviews=[], source_url=url, med_group=med, age_min=age))


# --- Zoommer (zoommer.ge) -------------------------------------------------------------
Z = "https://s3.zoommer.ge/site/"
add("ZM-44706", "m_zoommer", "kettle", "ელექტრო ჩაიდანი Xiaomi Electric Kettle 2 Lite, 1.7 ლ, თეთრი",
    "Xiaomi Electric Kettle 2 Lite, 1.7 L, white", 69, Z + "c4d67488-dd5e-4d07-be6e-3afbef9364fe_Thumb.png",
    tags=KETTLE_TAGS + ["xiaomi"], attrs={"capacity_l": "1.7", "color": "თეთრი", "brand": "Xiaomi"}, stock=12,
    desc="ავტომატური გამორთვა, 360° სადგამი.", url="https://zoommer.ge/samzareulo-chaidani-c459s")
add("ZM-20610", "m_zoommer", "kettle", "ელექტრო ჩაიდანი Xiaomi Electric Kettle 2, 1.7 ლ, თეთრი",
    "Xiaomi Electric Kettle 2 BHR5927EU, 1.7 L, white",
    89, "https://s3.zoommer.ge/zoommer-images/thumbs/0183296_xiaomi-electric-kettle-2-bhr5927eu-white_550.jpeg",
    tags=KETTLE_TAGS + ["xiaomi"], attrs={"capacity_l": "1.7", "color": "თეთრი", "brand": "Xiaomi"}, stock=6,
    desc="ორმაგი კედელი, ჩუმი ადუღება.", url="https://zoommer.ge/samzareulo-chaidani-c459s")
add("ZM-45417", "m_zoommer", "kettle", "ჭკვიანი ჩაიდანი Xiaomi Smart Kettle 2 Pro, 1.7 ლ",
    "Xiaomi Smart Kettle 2 Pro, 1.7 L, white", 139, Z + "6dc08577-2433-486b-9a9e-a9f627593449_Thumb.jpeg",
    tags=KETTLE_TAGS + ["xiaomi", "smart"], attrs={"capacity_l": "1.7", "color": "თეთრი", "brand": "Xiaomi"}, stock=3,
    desc="ტემპერატურის ეკრანი, თბილად შენახვა.", url="https://zoommer.ge/samzareulo-chaidani-c459s")
add("ZM-48215", "m_zoommer", "household", "ჭკვიანი LED ნათურა Xiaomi Smart LED Bulb",
    "Xiaomi Smart LED Bulb BHR9434GL", 39, Z + "2f02de3f-79b9-41be-926a-bc9df5f84332_Thumb.jpeg",
    tags=["ნათურა", "ლამპა", "led", "bulb", "naturа", "natura"], attrs={"brand": "Xiaomi", "socket": "E27"}, stock=20,
    desc="თეთრი და თბილი შუქი, ტელეფონით მართვა.", url="https://zoommer.ge")
add("ZM-49946", "m_zoommer", "household", "LED ნათურა Aqara LED Bulb T2, GU10",
    "Aqara LED Bulb T2 GU10", 39, Z + "e67ea04f-1c96-47ec-acc0-45bf6ed4bc81_Thumb.jpeg",
    tags=["ნათურა", "ლამპა", "led", "bulb", "natura"], attrs={"brand": "Aqara", "socket": "GU10"}, stock=9,
    desc="ჭკვიანი სახლისთვის.", url="https://zoommer.ge")
add("ZM-53587", "m_zoommer", "kids", "ბავშვის აუდიო მონიტორი Motorola PIP10",
    "Motorola PIP10 audio baby monitor", 99, Z + "f8108f1d-58ab-4bc8-a737-21ab4a74ebda_Thumb.jpeg",
    tags=["ძიძა", "ბავშვის მონიტორი", "baby monitor", "motorola"], attrs={"brand": "Motorola"}, stock=4,
    desc="ხმის მონიტორი ბავშვის ოთახისთვის.", url="https://zoommer.ge")

# --- Elit Electronics (ee.ge) ---------------------------------------------------------
E = "https://static.ee.ge/Elite/"
add("EE-828", "m_elit", "kettle", "ელექტრო ჩაიდანი GORENJE K17WE, 1.7 ლ, თეთრი",
    "GORENJE K17WE electric kettle, 1.7 L, white", 44.99, E + "569f8c49-8ea0-4ce2-90bd-75036c5f5e22_Thumb.jpeg",
    tags=KETTLE_TAGS + ["gorenje"], attrs={"capacity_l": "1.7", "color": "თეთრი", "brand": "Gorenje"}, stock=10, days=2,
    desc="მარტივი და საიმედო, ავტომატური გამორთვა.", url="https://ee.ge/chaidani-c215t")
add("EE-790", "m_elit", "kettle", "ელექტრო ჩაიდანი GORENJE K17BK, 1.7 ლ, შავი",
    "GORENJE K17BK electric kettle, 1.7 L, black", 44.99, E + "5f141ecd-9d19-4d5f-ba5b-3bf3d5dc54c6_Thumb.png",
    tags=KETTLE_TAGS + ["gorenje"], attrs={"capacity_l": "1.7", "color": "შავი", "brand": "Gorenje"}, stock=0, days=2,
    desc="შავი კორპუსი, ავტომატური გამორთვა.", url="https://ee.ge/chaidani-c215t")
add("EE-8716", "m_elit", "kettle", "ელექტრო ჩაიდანი GORENJE K15DWW, 1.5 ლ",
    "GORENJE K15DWW electric kettle, 1.5 L", 54.99, E + "d4d5ac16-d921-4257-8251-02e5664bd04f_Thumb.jpeg",
    tags=KETTLE_TAGS + ["gorenje"], attrs={"capacity_l": "1.5", "color": "თეთრი", "brand": "Gorenje"}, stock=5, days=2,
    desc="კომპაქტური, მსუბუქი.", url="https://ee.ge/chaidani-c215t")
add("EE-21473", "m_elit", "kettle", "ელექტრო ჩაიდანი ETA SOFIE",
    "ETA SOFIE electric kettle", 59.99, E + "af2fd4ce-73cc-40ac-857c-692352de553f_Thumb.jpeg",
    tags=KETTLE_TAGS + ["eta"], attrs={"color": "თეთრი", "brand": "ETA"}, stock=7, days=1,
    desc="ლამაზი დიზაინი, ფარული გამაცხელებელი.", url="https://ee.ge/chaidani-c215t")
add("EE-4430", "m_elit", "kettle", "ელექტრო ჩაიდანი BRAUN WK1100WH, 1.7 ლ",
    "BRAUN WK1100WH electric kettle, 1.7 L", 90.99, E + "00dcfe8f-387c-4432-8d8c-6be409e28d10_Thumb.jpeg",
    tags=KETTLE_TAGS + ["braun"], attrs={"capacity_l": "1.7", "color": "თეთრი", "brand": "Braun"}, stock=4, days=2,
    desc="სწრაფი ადუღება, ფილტრი ნადების წინააღმდეგ.", url="https://ee.ge/chaidani-c215t")
add("EE-3336", "m_elit", "appliance", "მიკროტალღური ღუმელი GORENJE MO17E1BH, 17 ლ",
    "GORENJE MO17E1BH microwave, 17 L", 179.99, E + "55b8303c-b476-40c4-9f87-1a1b8ad61e27_Thumb.png",
    tags=["მიკროტალღური", "ღუმელი", "მიკროტალღოვანი", "microwave"], attrs={"volume_l": "17", "brand": "Gorenje"}, stock=3, days=2,
    desc="მექანიკური მართვა, 5 სიმძლავრე.", url="https://ee.ge/mikrotalghuri-c224t")

# --- GPC pharmacy (gpc.ge) -------------------------------------------------------------
G = lambda i, ext="png": GPC_IMG.format(i, ext)  # noqa: E731
add("GPC-286", "m_gpc", "medicine", "პარაცეტამოლი 500 მგ, ტაბლეტი #20", "Paracetamol 500 mg, 20 tablets",
    5.16, G(69188), tags=["პარაცეტამოლი", "წამალი", "ტკივილი", "სიცხე", "paracetamol"],
    attrs={"strength": "500 მგ", "pack": "20 ტაბლეტი", "origin": "ბულგარეთი"}, stock=50, med="III", age=18,
    desc="ურეცეპტო. მიიღეთ ინსტრუქციის მიხედვით.", url="https://gpc.ge/ka/search?keyword=პარაცეტამოლი")
add("GPC-3122", "m_gpc", "medicine", "პარაცეტამოლი ნორმონი 500 მგ, ტაბლეტი #20", "Paracetamol Normon 500 mg, 20 tablets",
    4.90, G(23389), tags=["პარაცეტამოლი", "წამალი", "ნორმონი", "paracetamol"],
    attrs={"strength": "500 მგ", "pack": "20 ტაბლეტი", "origin": "ესპანეთი"}, stock=30, med="III", age=18,
    desc="ურეცეპტო.", url="https://gpc.ge/ka/search?keyword=პარაცეტამოლი")
add("GPC-52448", "m_gpc", "medicine", "ბენე ვიტამინი D3, წვეთები 2000 სე, 10 მლ", "Bene Vitamin D3 drops 2000 IU, 10 ml",
    16.75, G(67746), tags=["ვიტამინი", "ვიტამინი დ", "d3", "vitamin"],
    attrs={"strength": "2000 სე", "pack": "10 მლ"}, stock=25, med="III", age=18,
    desc="საკვები დანამატი.", url="https://gpc.ge/ka/search?keyword=ვიტამინი")
add("GPC-7143", "m_gpc", "medicine", "იბუპროფენი დენკი 400 მგ, ტაბლეტი #20", "Ibuprofen Denk 400 mg, 20 tablets",
    7.19, G(26446, "jpeg"), tags=["იბუპროფენი", "წამალი", "ტკივილი", "ibuprofen"],
    attrs={"strength": "400 მგ", "pack": "20 ტაბლეტი"}, stock=40, med="III", age=18,
    desc="ურეცეპტო.", url="https://gpc.ge/ka/search?keyword=იბუპროფენი")
add("GPC-29692", "m_gpc", "medicine", "ამოქსიცილინი 500 მგ, კაფსულა #10 (რეცეპტით)", "Amoxicillin 500 mg, 10 capsules (prescription)",
    3.30, G(84349), tags=["ამოქსიცილინი", "ანტიბიოტიკი", "წამალი", "amoxicillin"],
    attrs={"strength": "500 მგ", "pack": "10 კაფსულა"}, stock=20, med="II", age=18,
    desc="გაიცემა რეცეპტით.", url="https://gpc.ge/ka/search?keyword=ამოქსიცილინი")
add("GPC-25272", "m_gpc", "grocery", "გვირილის ჩაი, პაკეტი #20", "Chamomile tea, 20 bags",
    5.25, G(66144), tags=["ჩაი", "გვირილა", "გვირილის ჩაი", "tea", "chai"],
    attrs={"pack": "20 პაკეტი", "origin": "საქართველო"}, stock=40,
    desc="მცენარეული ჩაი.", url="https://gpc.ge/ka/search?keyword=გვირილა")
add("GPC-8281", "m_gpc", "health_device", "წნევის აპარატი Omron M2", "Omron M2 blood pressure monitor",
    160.00, G(27225), tags=["წნევის აპარატი", "წნევის საზომი", "ტონომეტრი", "omron", "tonometri"],
    attrs={"brand": "Omron", "type": "მხრის"}, stock=6,
    desc="ავტომატური, მხრის მანჟეტით.", url="https://gpc.ge/ka/search?keyword=ომრონი")
add("GPC-17788", "m_gpc", "health_device", "ციფრული თერმომეტრი Rossmax TG380", "Rossmax TG380 digital thermometer",
    29.00, G(33521), tags=["თერმომეტრი", "სიცხის საზომი", "thermometer"],
    attrs={"brand": "Rossmax"}, stock=10,
    desc="სწრაფი გაზომვა.", url="https://gpc.ge/ka/search?keyword=თერმომეტრი")
add("GPC-34645", "m_gpc", "kids", "ჯონსონი საბავშვო საპონი, ლავანდა, 90 გ", "Johnson's baby soap, lavender, 90 g",
    5.45, G(52119), tags=["საბავშვო", "საპონი", "ბავშვის საპონი", "soap"], attrs={"brand": "Johnson's"}, stock=15,
    desc="ნაზი საპონი ბავშვებისთვის.", url="https://gpc.ge/ka/search?keyword=საბავშვო")
add("GPC-8267", "m_gpc", "grocery", "წყალი ბაკურიანი, საბავშვო, 1.5 ლ", "Bakuriani baby water, 1.5 L",
    1.85, G(63691), tags=["წყალი", "საბავშვო წყალი", "water"], attrs={"pack": "1.5 ლ", "origin": "საქართველო"}, stock=30,
    desc="ჩვილებისთვის, 0 თვიდან.", url="https://gpc.ge/ka/search?keyword=საბავშვო")


def download(url: str, sku: str) -> str:
    import httpx
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass
    existing = list(IMG.glob(sku + ".*"))
    if existing:
        return "real/" + existing[0].name
    r = httpx.get(url, headers={"User-Agent": "Mozilla/5.0 (demo catalog build)"}, timeout=30, follow_redirects=True)
    r.raise_for_status()
    ctype = r.headers.get("content-type", "")
    ext = "png" if "png" in ctype else "webp" if "webp" in ctype else "jpg"
    (IMG / f"{sku}.{ext}").write_bytes(r.content)
    return f"real/{sku}.{ext}"


def main() -> None:
    IMG.mkdir(parents=True, exist_ok=True)
    products = []
    for p in P:
        image = p.pop("image_url")
        p["image"] = image if "--no-images" in sys.argv else download(image, p["sku"])
        products.append({k: v for k, v in p.items() if k not in ("med_group", "age_min")})
    fee = {m[0]: m[4] for m in MERCHANTS}
    catalog = {
        "_note": ("Demo snapshot of real Georgian shops (Zoommer, Elit Electronics, GPC): product names, prices and photos were "
                  "read once from their public pages on 2026-12-05. Stock, delivery fees and delivery days are demo assumptions. "
                  "No affiliation. Money in integer tetri. Every shop settles to the single Flitt SANDBOX test merchant 1549901."),
        "merchants": [{"merchant_id": m, "name_ka": ka, "name_en": en, "type": t, "delivery_fee": fee[m], "site": site, "fictional": False}
                      for m, ka, en, t, _, site in MERCHANTS],
        "products": products,
    }
    trusted = {
        "_note": "Wall-owned trusted SKU table: category and medicine classification come from HERE, never from merchant text. "
                 "reference_price is a sanity ceiling input (quotes >25% above are flagged).",
        "skus": {p["sku"]: {"merchant_id": p["merchant_id"], "category": p["category"], "med_group": p["med_group"],
                            "prohibited": False, "age_min": p["age_min"], "reference_price": p["price"]} for p in P},
        "registry": {m: {"name_ka": ka, "name_en": en, "type": t, "flitt_merchant_id": 1549901} for m, ka, en, t, _, _ in MERCHANTS},
    }
    (CAT / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
    (CAT / "trusted_skus.json").write_text(json.dumps(trusted, ensure_ascii=False, indent=1), encoding="utf-8")
    imgmap = {p["sku"]: "/media/" + p["image"] for p in products}
    (ROOT / "apps" / "gateway" / "static" / "catalog-images.json").write_text(json.dumps(imgmap, indent=1), encoding="utf-8")
    print(f"{len(products)} products from {len(MERCHANTS)} shops written; images in {IMG}")


if __name__ == "__main__":
    main()
