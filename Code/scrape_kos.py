"""
scrape_kos.py  -  Scraper kos Batam (Mamikos), satu skrip untuk semuanya.
 1. Kumpulkan link kamar dari halaman daftar Mamikos (.md).
 2. Ambil detail tiap kos SECARA PARALEL, tanpa browser.
 3. Validasi tiap kos (halaman terbuka, data ada, di Batam, harga bulanan > 0), lalu langsung tulis ke CSV.
 4. Bisa dilanjutkan kalau terhenti (URL yang sudah ada di CSV dilewati).

Uji kecil :  python scrape_kos.py --max 10
Penuh     :  python scrape_kos.py
Kecepatan :  python scrape_kos.py --workers 6  
Mulai ulang dari nol: hapus folder data/ lalu jalankan lagi.

Hasil: data/kos_mentah.csv   (data kos)
       data/room_links.txt   (daftar link, cache)
       data/gagal.txt        (URL yang gagal + alasannya)
"""
import argparse
import csv
import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# Folder data selalu di sebelah skrip ini, apa pun folder tempat perintah dijalankan.
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
OUT = os.path.join(DATA_DIR, "kos_mentah.csv")
LINKS = os.path.join(DATA_DIR, "room_links.txt")
GAGAL = os.path.join(DATA_DIR, "gagal.txt")

SLUGS = [
    "kost-batam-murah", "kost-putra-batam-murah", "kost-putri-batam-murah", "kost-campur-batam-murah",
    "kost-ac-batam-murah", "kost-300k-batam-murah", "kost-1-juta-batam-murah", "kost-2-juta-batam-murah",
    "kost-mewah-batam-murah", "kost-bulanan-batam-murah", "kost-parkir-mobil-batam-murah",
]
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
ROOM_RE = re.compile(r"\((https://mamikos\.com/room/[^)\s]+)\)")
MARKER = "var detail = "

# Kolom yang disimpan (19 kolom).
COLUMNS = [
    "room_id", "name", "url",                                      # identitas
    "price_monthly",                                               # TARGET (Y)
    "gender", "kecamatan", "latitude", "longitude",                # lokasi & tipe
    "size_raw", "building_year", "kost_type",                      # fisik
    "fac_room", "fac_bath", "fac_share", "fac_park", "fac_price",  # fasilitas (daftar JSON)
    "rating", "review_count", "updated_at",                        # info pendukung (bukan fitur harga)
]
_local = threading.local()


def session():
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers.update(HEADERS)
    return _local.s


def kumpulkan_link():
    semua = []
    for slug in SLUGS:
        try:
            r = requests.get(f"https://mamikos.com/kost/{slug}.md", headers=HEADERS, timeout=30)
            links = ROOM_RE.findall(r.text)
            print(f"  {r.status_code}  {len(links):4d} link  <- {slug}")
            semua += links
        except Exception as e:
            print(f"  GAGAL {slug}: {e}")
        time.sleep(1.0)
    unik = list(dict.fromkeys(semua))
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(LINKS, "w") as f:
        f.write("\n".join(unik))
    print(f"Total link unik: {len(unik)}")
    return unik


def fetch_html(url):
    """Unduh halaman; coba ulang bila gagal sementara. Kembalikan (status, html)."""
    for percobaan in range(3):
        try:
            r = session().get(url, timeout=30)
            if r.status_code in (429, 500, 502, 503):
                time.sleep(3 * (percobaan + 1))
                continue
            return r.status_code, r.text
        except Exception:
            time.sleep(2 * (percobaan + 1))
    return 0, ""


def parse_detail(html):
    i = html.find(MARKER)
    if i < 0:
        return None
    try:
        d, _ = json.JSONDecoder().raw_decode(html[i + len(MARKER):])
    except Exception:
        return None
    j = lambda v: json.dumps(v or [], ensure_ascii=False)
    return {
        "room_id": d.get("_id"), "name": d.get("room_title"),
        "url": "https://mamikos.com/room/" + str(d.get("slug", "")),
        "price_monthly": d.get("price_monthly"),
        "gender": d.get("gender"), "kecamatan": d.get("area_subdistrict"),
        "latitude": d.get("latitude"), "longitude": d.get("longitude"),
        "size_raw": d.get("size"), "building_year": d.get("building_year"), "kost_type": d.get("kost_type"),
        "fac_room": j(d.get("fac_room")), "fac_bath": j(d.get("fac_bath")), "fac_share": j(d.get("fac_share")),
        "fac_park": j(d.get("fac_park")), "fac_price": j(d.get("fac_price")),
        "rating": d.get("rating"), "review_count": d.get("review_count"), "updated_at": d.get("updated_at"),
        "_city": d.get("area_city") or "",
    }


def ambil_satu(url):
    """Validasi + parse satu kos. Kembalikan (status, row_atau_None)."""
    time.sleep(random.uniform(0.2, 0.6))              # jeda kecil per pekerja
    kode, html = fetch_html(url)
    if kode != 200:
        return f"http_{kode}", None
    row = parse_detail(html)
    if row is None:
        return "tanpa_data", None
    if "batam" not in row["_city"].lower():
        return "bukan_batam", None
    try:
        if int(row["price_monthly"] or 0) <= 0:
            return "harga_bulanan_kosong", None
    except Exception:
        return "harga_bulanan_kosong", None
    row["url"] = url                                   # pakai URL asli supaya resume akurat
    return "ok", row


def url_sudah_tersimpan():
    if not os.path.exists(OUT):
        return set()
    with open(OUT, newline="", encoding="utf-8") as f:
        return {r["url"] for r in csv.DictReader(f)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=0, help="batasi jumlah kos (untuk uji)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--skip-links", action="store_true",
                    help="pakai data/room_links.txt yang sudah ada tanpa mengumpulkan ulang")
    a = ap.parse_args()

    os.makedirs(DATA_DIR, exist_ok=True)
    if a.skip_links and os.path.exists(LINKS):
        links = [l.strip() for l in open(LINKS) if l.strip()]
    else:
        links = kumpulkan_link()

    sudah = url_sudah_tersimpan()
    todo = [u for u in links if u not in sudah]
    if a.max:
        todo = todo[: a.max]
    print(f"\nAkan diambil: {len(todo)} kos (sudah ada: {len(sudah)}), {a.workers} pekerja paralel\n")

    baru_file = not os.path.exists(OUT)
    f = open(OUT, "a", newline="", encoding="utf-8")
    w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
    if baru_file:
        w.writeheader()
    hitung, gagal_urls, mulai = {}, [], time.time()
    try:
        with ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(ambil_satu, u): u for u in todo}
            for n, fu in enumerate(as_completed(futs), 1):
                url = futs[fu]
                try:
                    status, row = fu.result()
                except Exception as e:
                    status, row = f"error_{type(e).__name__}", None
                hitung[status] = hitung.get(status, 0) + 1
                if row:
                    w.writerow(row)
                    f.flush()
                else:
                    gagal_urls.append(f"{status}\t{url}")
                if n % 25 == 0 or n == len(todo):
                    dtk = time.time() - mulai
                    print(f"[{n}/{len(todo)}] {dtk:5.0f}s  ~{n / dtk:.1f} kos/detik  {hitung}")
    finally:
        f.close()
        if gagal_urls:
            with open(GAGAL, "a") as g:
                g.write("\n".join(gagal_urls) + "\n")
    print(f"\nSELESAI. Hasil: {hitung}\nCSV: {OUT}   (URL gagal: {GAGAL})")
    if hitung.get("tanpa_data", 0) > 0.1 * max(1, len(todo)):
        print("PERHATIAN: >10% halaman tanpa data JSON. Kemungkinan butuh browser; kabari saya.")


if __name__ == "__main__":
    main()