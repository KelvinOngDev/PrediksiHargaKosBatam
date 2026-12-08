"""
clean_kos.py  -  Cleaning data kos Batam:  data/kos_mentah.csv  ->  data/kos_bersih.csv

Jalankan:  python clean_kos.py
Opsi    :  python clean_kos.py --today 2026-12-05      (tanggal acuan batas 12 bulan; default = hari ini)

Yang dilakukan (urut):
  1. buang duplikat URL dan baris tanpa koordinat/harga
  2. buang iklan lama (diperbarui > 12 bulan lalu)
  3. ubah ukuran "3x4" menjadi luas m2
  4. buang yang bukan kamar kos (rumah/villa/apartemen, luas > 30 m2 atau < 4 m2)
  5. seragamkan nama kecamatan (kecamatan kecil digabung jadi "Lainnya")
  6. buang kos yang koordinatnya di luar Batam, hitung umur bangunan
  7. ubah daftar fasilitas menjadi kolom 0/1 (sinonim digabung, fasilitas <10% atau >95% dibuang)
  8. beri nomor gedung (untuk pembagian data latih/uji)

Hasil: data/kos_bersih.csv (dilanjutkan ke hitung_rute.py -> data/kos_final.csv)
       data/kos_dibuang.csv (setiap iklan yang dibuang beserta alasannya)
"""
import argparse
import json
import os
import re
import unicodedata

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- PENGATURAN
LAT_MIN, LAT_MAX = 0.90, 1.30
LON_MIN, LON_MAX = 103.80, 104.30

BATAS_IKLAN_BULAN = 12
LUAS_MIN, LUAS_MAX = 4.0, 30.0       # m2 per kamar
KECAMATAN_MIN = 10                   # kecamatan dengan data < 10 digabung jadi "Lainnya"
FAS_MIN, FAS_MAX = 0.10, 0.95        # fasilitas dipakai bila muncul pada 10%-95% kos
POLA_BUKAN_KAMAR = r"rumah|villa|bedroom|\bbr\b|apartemen|apartment|kontrakan"

# Sinonim fasilitas -> satu nama (None = dibuang agar tidak duplikat atau bukan fasilitas kamar)
SINONIM = {
    "r_jemur": "jemur", "jemuran": "jemur",
    "penjaga_kos": "penjaga", "pengurus_kos": "penjaga",
    "parkir_motor_sepeda": "parkir_motor",
    "lemari_storage": "lemari", "lemari_pakaian": "lemari",
    "k_mandi_dalam": "km_dalam",
    "k_mandi_luar": None, "kamar_mandi_luar_wc_duduk": None, "kamar_mandi_luar_wc_jongkok": None,
    "kloset_jongkok": None,
    "kulkas_bersama": "kulkas", "dispenser_bersama": "dispenser", "dapur_bersama": "dapur",
    "tv_kabel": "tv", "water_heater": "air_panas",
    "duplikat_gerbang_kos": "kunci_gerbang",
    "keset_toilet_untuk_sewa_harian": None, "kos_higienis_mingguan": None,
}
KOLOM_FASILITAS = ["fac_room", "fac_bath", "fac_share", "fac_park"]


def slug(teks):
    t = unicodedata.normalize("NFKD", str(teks)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


def luas_dari_ukuran(s):
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?)\s*[x×X]\s*(\d+(?:[.,]\d+)?)", str(s))
    return float(m.group(1).replace(",", ".")) * float(m.group(2).replace(",", ".")) if m else np.nan


def daftar_fasilitas(row):
    """Gabungkan semua fasilitas satu kos menjadi himpunan nama yang sudah dinormalkan."""
    hasil = set()
    for kol in KOLOM_FASILITAS:
        try:
            items = json.loads(row[kol]) if isinstance(row[kol], str) else []
        except Exception:
            items = []
        for it in items:
            it = str(it).strip()
            if not it or it.isdigit():
                continue
            if kol == "fac_park" and not it.lower().startswith("parkir"):
                continue
            kunci = slug(it)
            nama = SINONIM.get(kunci, kunci)
            if nama:
                hasil.add(nama)
    return hasil


def main():
    ap = argparse.ArgumentParser(description="Cleaning data kos Batam -> data/kos_bersih.csv")
    ap.add_argument("--input", default="data/kos_mentah.csv")
    ap.add_argument("--output", default="data/kos_bersih.csv")
    ap.add_argument("--dibuang", default="data/kos_dibuang.csv", help="file daftar iklan yang dibuang")
    ap.add_argument("--today", default=None, help="YYYY-MM-DD, tanggal acuan batas 12 bulan (default: hari ini)")
    a = ap.parse_args()
    os.makedirs(os.path.dirname(a.output) or ".", exist_ok=True)
    os.makedirs(os.path.dirname(a.dibuang) or ".", exist_ok=True)

    hari_ini = pd.Timestamp(a.today) if a.today else pd.Timestamp.now().normalize()
    df = pd.read_csv(a.input)
    awal = len(df)
    alasan_buang = {}
    log_dibuang = []
    kolom_log = ["room_id", "name", "url", "price_monthly", "size_raw", "building_year", "updated_at"]

    def buang(mask, alasan):
        n_drop = int(mask.sum())
        if n_drop:
            alasan_buang[alasan] = alasan_buang.get(alasan, 0) + n_drop
            x = df.loc[mask, [c for c in kolom_log if c in df.columns]].copy()
            x["alasan"] = alasan
            log_dibuang.append(x)
        return df[~mask].copy()

    # 1. duplikat & data inti kosong
    df = buang(df.duplicated("url"), "duplikat_url")
    df = buang(df["latitude"].isna() | df["longitude"].isna() | df["price_monthly"].isna(), "data_inti_kosong")

    # 2. iklan lama
    df["updated_at"] = pd.to_datetime(df["updated_at"], errors="coerce")
    batas = hari_ini - pd.DateOffset(months=BATAS_IKLAN_BULAN)
    df = buang(df["updated_at"].isna() | (df["updated_at"] < batas), f"iklan_lama(>{BATAS_IKLAN_BULAN}_bulan)")

    # 3-4. luas & jenis properti
    df["luas_m2"] = df["size_raw"].map(luas_dari_ukuran).round(2)
    df = buang(df["luas_m2"].isna(), "ukuran_tak_terbaca")
    nama_aneh = df["name"].str.lower().str.contains(POLA_BUKAN_KAMAR, regex=True, na=False)
    df = buang(nama_aneh | (df["luas_m2"] > LUAS_MAX) | (df["luas_m2"] < LUAS_MIN), "bukan_kamar_kos")

    # 5. kecamatan
    df["kecamatan"] = df["kecamatan"].astype(str).str.replace("Kecamatan ", "", regex=False).str.strip().str.title()
    hit = df["kecamatan"].value_counts()
    kecil = hit[hit < KECAMATAN_MIN].index
    df["kecamatan"] = df["kecamatan"].where(~df["kecamatan"].isin(kecil), "Lainnya")

    # 6. gender, cek koordinat, umur bangunan
    df["gender"] = df["gender"].map({0: "campur", 1: "putra", 2: "putri"})
    di_luar = ~df["latitude"].between(LAT_MIN, LAT_MAX) | ~df["longitude"].between(LON_MIN, LON_MAX)
    df = buang(di_luar, "koordinat_di_luar_Batam")
    umur = hari_ini.year - df["building_year"]
    umur = umur.where((df["building_year"] >= 1980) & (umur >= 0), np.nan).clip(lower=0)
    df["umur_hilang"] = umur.isna().astype(int)
    df["umur_bangunan"] = umur.fillna(umur.median())

    # 7. fasilitas -> 0/1
    himp = df.apply(daftar_fasilitas, axis=1)
    semua = pd.Series([f for s in himp for f in s]).value_counts()
    n = len(df)
    dipakai = [f for f, c in semua.items() if FAS_MIN <= c / n <= FAS_MAX]
    for f in dipakai:
        df[f"f_{f}"] = himp.map(lambda s, f=f: int(f in s))
    df["listrik_termasuk"] = df["fac_price"].astype(str).str.contains("Termasuk listrik", case=False).astype(int)

    # 8. nomor gedung (koordinat dibulatkan ~11 m)
    df["gedung_id"] = pd.factorize(df["latitude"].round(4).astype(str) + "_" + df["longitude"].round(4).astype(str))[0]

    kolom = (["room_id", "name", "url", "gedung_id", "harga_bulanan", "luas_m2",
              "umur_bangunan", "umur_hilang", "gender", "kecamatan", "listrik_termasuk"]
             + sorted(c for c in df.columns if c.startswith("f_"))
             + ["latitude", "longitude"])
    df = df.rename(columns={"price_monthly": "harga_bulanan"})
    df[kolom].to_csv(a.output, index=False)

    # ---------------- daftar iklan yang dibuang
    if log_dibuang:
        pd.concat(log_dibuang).to_csv(a.dibuang, index=False)
    else:
        pd.DataFrame(columns=kolom_log + ["alasan"]).to_csv(a.dibuang, index=False)

    # ---------------- ringkasan
    print(f"Tanggal acuan: {hari_ini.date()}")
    print(f"Data awal: {awal} -> bersih: {len(df)} (dibuang {awal - len(df)})")
    if alasan_buang:
        for alasan, jml in alasan_buang.items():
            print(f"  - {alasan}: {jml}")
    print(f"Harga bulanan: min {df.harga_bulanan.min():,.0f} | median {df.harga_bulanan.median():,.0f} | max {df.harga_bulanan.max():,.0f}")
    print(f"Luas m2: median {df.luas_m2.median():.1f} | gedung unik: {df.gedung_id.nunique()} | fasilitas: {len(dipakai)} (dibuang: {len(semua) - len(dipakai)})")
    print(f"Tersimpan: {a.output} | dibuang: {a.dibuang} ({sum(len(x) for x in log_dibuang)} baris)")


if __name__ == "__main__":
    main()