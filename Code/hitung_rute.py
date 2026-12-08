"""
hitung_rute.py  -  Langkah 3: tambahkan WAKTU TEMPUH (menit) dari tiap kos ke kampus dan tempat penting, memakai TravelTime API.

Alur:   data/kos_bersih.csv  +  tempat_penting.csv   ->   data/kos_final.csv   (dibaca notebook)

tempat_penting.csv berisi kolom: kategori,nama,latitude,longitude. Wajib ada satu kategori "kampus".
Untuk tiap kategori, kolom hasil menit_<kategori> = menit ke tempat TERCEPAT di kategori itu,
pada jam berangkat acuan (default: Senin depan pukul 07.30 WIB), dengan perkiraan lalu lintas dari TravelTime.

KUNCI API (diisi di terminal, BUKAN di file ini; berlaku selama terminal itu terbuka):
    export TRAVELTIME_APP_ID="isi_application_id"
    export TRAVELTIME_API_KEY="isi_api_key"

URUTAN YANG AMAN:
    python hitung_rute.py --cek                 # hanya menghitung jumlah panggilan, tidak memanggil TravelTime
    python hitung_rute.py --limit 5             # uji 5 titik kos -> data/kos_final_uji.csv
    python hitung_rute.py                       # semua kos -> data/kos_final.csv

Jawaban TravelTime disimpan di data/rute_cache.csv: dijalankan ulang tidak memanggil lagi untuk pasangan yang sama.
Waktu tiap kos ke tiap tempat ada di data/rute_detail.csv.
"""
import argparse
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

WIB = timezone(timedelta(hours=7))
FILE_TEMPAT = "tempat_penting.csv"
CACHE = "data/rute_cache.csv"
DETAIL = "data/rute_detail.csv"
TT_URL = "https://api.traveltimeapp.com/v4/time-filter"
KOS_PER_PERMINTAAN = 10        # batas TravelTime: maksimum 10 departure_searches per permintaan
HIT_PER_MENIT = 60             # TravelTime menghitung 1 hit per kos (per departure_search); sesuaikan dengan batas paket Anda
TUNGGU_429 = 65                # detik menunggu bila TravelTime menjawab 429 (kena batas per menit), lalu mencoba lagi
PERINGATAN_MENIT = 90          # menit ke kampus di atas ini dicetak sebagai peringatan (kemungkinan koordinat salah)


def slug(teks):
    t = unicodedata.normalize("NFKD", str(teks)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


def senin_berikutnya_0730():
    n = datetime.now(WIB)
    d = n + timedelta(days=(7 - n.weekday()) % 7 or 7)
    return d.replace(hour=7, minute=30, second=0, microsecond=0)


def baca_tujuan():
    """tempat_penting.csv -> DataFrame(kategori, nama, lat, lon). Baris tanpa koordinat dilewati; kategori 'kampus' wajib ada."""
    if not os.path.exists(FILE_TEMPAT):
        sys.exit(f"{FILE_TEMPAT} tidak ditemukan (jalankan dari folder ScrapKost).")
    t = pd.read_csv(FILE_TEMPAT).dropna(subset=["latitude", "longitude"])
    t = pd.DataFrame({"kategori": t["kategori"].map(slug), "nama": t["nama"].astype(str).str.strip(),
                      "lat": t["latitude"].astype(float).round(5), "lon": t["longitude"].astype(float).round(5)})
    if "kampus" not in set(t["kategori"]):
        sys.exit('tempat_penting.csv harus punya baris dengan kategori "kampus".')
    return t.reset_index(drop=True)


def panggil_traveltime(asal, tujuan, berangkat, app_id, api_key, mode="driving"):
    """TravelTime Time Filter: satu 'departure_search' per kos, tujuan = semua tempat.
    asal, tujuan = daftar (lat, lon). Mengembalikan (detik, meter), array [jumlah asal x jumlah tujuan]; NaN bila tidak ada rute."""
    lokasi = [{"id": f"t{j}", "coords": {"lat": la, "lng": lo}} for j, (la, lo) in enumerate(tujuan)]
    lokasi += [{"id": f"o{i}", "coords": {"lat": la, "lng": lo}} for i, (la, lo) in enumerate(asal)]
    cari = [{"id": f"s{i}", "departure_location_id": f"o{i}", "arrival_location_ids": [f"t{j}" for j in range(len(tujuan))],
             "departure_time": berangkat, "travel_time": 14400, "properties": ["travel_time", "distance"],
             "transportation": {"type": mode}} for i in range(len(asal))]
    h = {"X-Application-Id": app_id, "X-Api-Key": api_key, "Content-Type": "application/json", "Accept": "application/json"}
    for percobaan in range(6):
        r = requests.post(TT_URL, json={"locations": lokasi, "departure_searches": cari}, headers=h, timeout=90)
        if r.status_code != 429:
            break
        print(f"  Kena batas permintaan per menit (429). Menunggu {TUNGGU_429} detik lalu mencoba lagi ({percobaan + 1}/6)...")
        time.sleep(TUNGGU_429)
    if r.status_code != 200:
        raise RuntimeError(f"TravelTime {r.status_code}: {r.text[:400]}")
    dur = np.full((len(asal), len(tujuan)), np.nan)
    jar = np.full((len(asal), len(tujuan)), np.nan)
    for res in r.json().get("results", []):
        i = int(res["search_id"][1:])
        for loc in res.get("locations", []):
            p = loc.get("properties", {})
            p = p[0] if isinstance(p, list) and p else p            # bila berbentuk daftar, ambil yang pertama
            j = int(loc["id"][1:])
            dur[i, j] = p.get("travel_time", np.nan)
            jar[i, j] = p.get("distance", np.nan)
    return dur, jar


# ---------------------------------------------------------------- cache
def muat_cache():
    if not os.path.exists(CACHE):
        return {}
    c = pd.read_csv(CACHE)
    return {(r.mode, r.berangkat, r.olat, r.olon, r.dlat, r.dlon): (r.detik, r.meter) for r in c.itertuples()}


def simpan_cache(cache):
    kolom = ["mode", "berangkat", "olat", "olon", "dlat", "dlon", "detik", "meter"]
    pd.DataFrame([k + v for k, v in cache.items()], columns=kolom).to_csv(CACHE, index=False)


def main():
    ap = argparse.ArgumentParser(description="Tambahkan waktu tempuh kos -> kampus dan tempat penting (TravelTime)")
    ap.add_argument("--berangkat", default=None, help='jam berangkat acuan WIB, mis. "2026-12-07 07:30" (default: Senin depan 07:30)')
    ap.add_argument("--mode", default="driving", help='moda perjalanan TravelTime (default: driving)')
    ap.add_argument("--hit-per-menit", type=int, default=HIT_PER_MENIT, help="batas hit per menit paket Anda (default 60); perkecil bila masih kena 429")
    ap.add_argument("--limit", type=int, default=None, help="uji dengan N titik kos pertama (hasil ke kos_final_uji.csv)")
    ap.add_argument("--input", default="data/kos_bersih.csv")
    ap.add_argument("--output", default="data/kos_final.csv")
    ap.add_argument("--cek", action="store_true", help="hanya hitung jumlah panggilan, tidak memanggil TravelTime")
    a = ap.parse_args()
    os.makedirs("data", exist_ok=True)

    df = pd.read_csv(a.input)
    df["lat5"], df["lon5"] = df["latitude"].round(5), df["longitude"].round(5)
    asal = df[["lat5", "lon5"]].drop_duplicates().reset_index(drop=True)      # kamar di gedung yang sama dihitung sekali
    if a.limit:
        asal = asal.head(a.limit)
    tujuan = baca_tujuan()
    tpl = list(zip(tujuan["lat"], tujuan["lon"]))

    b = datetime.strptime(a.berangkat, "%Y-%m-%d %H:%M").replace(tzinfo=WIB) if a.berangkat else senin_berikutnya_0730()
    berangkat = b.isoformat()                                                  # contoh 2026-12-07T07:30:00+07:00
    kunci = lambda o, d: (a.mode, berangkat, o[0], o[1], d[0], d[1])

    cache = muat_cache()
    kosong = [o for o in asal.itertuples(index=False) if any(kunci(o, d) not in cache for d in tpl)]
    print(f"Titik kos unik: {len(asal)} | tujuan: {len(tujuan)} ({', '.join(tujuan['kategori'].unique())})")
    print(f"Jam berangkat acuan: {b:%A %d %B %Y %H:%M} WIB | moda: {a.mode}")
    print(f"{len(kosong)} titik kos perlu dipanggil (sisanya sudah ada di cache) -> sekitar {len(kosong)} hit TravelTime")
    if a.cek:
        print("\n--cek: tidak ada panggilan dilakukan.")
        return

    if kosong:
        app_id, api_key = os.environ.get("TRAVELTIME_APP_ID"), os.environ.get("TRAVELTIME_API_KEY")
        if not (app_id and api_key):
            sys.exit('Isi dulu:  export TRAVELTIME_APP_ID="..."   export TRAVELTIME_API_KEY="..."   (di terminal yang sama)')
        for i in range(0, len(kosong), KOS_PER_PERMINTAAN):
            grup = kosong[i:i + KOS_PER_PERMINTAAN]
            dur, jar = panggil_traveltime([(o.lat5, o.lon5) for o in grup], tpl, berangkat, app_id, api_key, a.mode)
            for gi, o in enumerate(grup):
                for dj, d in enumerate(tpl):
                    cache[kunci(o, d)] = (dur[gi, dj], jar[gi, dj])
            simpan_cache(cache)                        # simpan tiap batch: bila terhenti, bisa dilanjutkan
            print(f"  {min(i + KOS_PER_PERMINTAAN, len(kosong))}/{len(kosong)} titik kos")
            time.sleep(len(grup) / a.hit_per_menit * 60)       # atur kecepatan agar tidak melewati batas per menit

    # ---- susun hasil: menit ke tempat TERCEPAT per kategori + tabel detail
    mat = np.array([[cache.get(kunci(o, d), (np.nan, np.nan))[0] / 60 for d in tpl] for o in asal.itertuples(index=False)])
    met = np.array([[cache.get(kunci(o, d), (np.nan, np.nan))[1] / 1000 for d in tpl] for o in asal.itertuples(index=False)])
    hasil = asal.copy()
    for kat in tujuan["kategori"].unique():
        sub = mat[:, np.where(tujuan["kategori"].values == kat)[0]]
        hasil[f"menit_{kat}"] = np.where(np.isnan(sub).all(axis=1), np.nan,
                         np.nanmin(np.where(np.isnan(sub), np.inf, sub), axis=1)).round(1)
    detail = [pd.DataFrame({"lat5": asal["lat5"], "lon5": asal["lon5"], "kategori": d.kategori, "tempat": d.nama,
                            "menit": mat[:, j].round(1), "km_jalan": met[:, j].round(2)}) for j, d in enumerate(tujuan.itertuples())]
    pd.concat(detail).to_csv(DETAIL, index=False)

    final = df.merge(hasil, on=["lat5", "lon5"], how="inner", validate="many_to_one").drop(columns=["lat5", "lon5"])
    out = a.output.replace(".csv", "_uji.csv") if a.limit else a.output
    final.to_csv(out, index=False)

    print(f"\nTersimpan: {out} ({len(final)} kos) | detail: {DETAIL} | cache: {CACHE}")
    for c in [c for c in final.columns if c.startswith("menit_")]:
        print(f"  {c:<28s} median {final[c].median():5.1f} menit | min {final[c].min():5.1f} | max {final[c].max():5.1f} | kosong {final[c].isna().sum()}")
    jauh = int((final["menit_kampus"] > PERINGATAN_MENIT).sum())
    if jauh:
        print(f"PERINGATAN: {jauh} kos punya menit_kampus > {PERINGATAN_MENIT} menit; periksa koordinatnya di {out}.")
    if a.limit:
        print("Ini hanya uji. Jalankan tanpa --limit untuk semua kos.")


if __name__ == "__main__":
    main()