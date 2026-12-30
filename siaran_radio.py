"""
siaran_radio.py
================
Pembuat dokumen Word "Narasi Siaran di RRI Labuan Bajo" untuk prakirawan
Stamet Komodo.

Sumber data
-----------
1. Gambar produk "Prakiraan Cuaca Kab. Manggarai Barat" (PNG/JPG, tata letak
   baku 1080 x 1350 px) -> cuaca (pagi/siang/malam/dini hari), suhu, kecepatan
   dan arah angin untuk setiap lokasi.
2. PDF "Prakiraan Cuaca Maritim" BMKG (Stamet Maritim Tenau) -> tinggi
   gelombang, kecepatan & arah angin untuk empat wilayah perairan (konfigurasi
   wilayah sama dengan `maritim_extractor.DEFAULT_WILAYAH_CONFIG`).

Modul ini TIDAK mengubah `maritim_extractor.py`; ia hanya memakai konstanta dan
fungsi bantunya (BULAN_MAP, BULAN_ID, parse_berlaku_date).

Metode pembacaan gambar (ringkas)
---------------------------------
* Ikon cuaca  : pengurangan latar lokal (jarak warna CIE-Lab terhadap latar
                di sela kolom) -> fitur proporsi piksel kuning (matahari), putih
                (awan), abu-abu tengah (garis hujan) dan gelap (awan hujan) ->
                aturan keputusan yang dikalibrasi terhadap 11 ikon legenda.
* Suhu/angin  : OCR Tesseract pada potongan teks (opsional; bila Tesseract tidak
                terpasang, isian dikosongkan dan dapat diisi manual di tabel).
* Arah angin  : orientasi jarum kompas = vektor dari pusat massa piksel jarum ke
                piksel terjauh (ujung runcing). Ujung jarum menunjukkan arah
                TUJUAN angin; arah ASAL (konvensi meteorologi, "dari arah ...")
                = ujung + 180 derajat.
"""

from __future__ import annotations

import difflib
import io
import os
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import IO, Optional, Union

import numpy as np

import maritim_extractor as _mar

# ============================================================
# KONSTANTA
# ============================================================
LABEL_CUACA = [
    "Cerah", "Cerah Berawan", "Berawan", "Berawan Tebal", "Udara Kabur",
    "Kabut", "Hujan Ringan", "Hujan Sedang", "Hujan Lebat", "Petir", "Hujan Petir",
]
# Urutan keparahan (indeks lebih besar = lebih berat) dipakai untuk "cuaca tertinggi"
SEVERITAS = {lab: i for i, lab in enumerate(LABEL_CUACA)}
# Penulisan di narasi
NAMA_NARASI = {"Hujan Petir": "Hujan disertai Petir"}
_NAMA_KE_LABEL = {v: k for k, v in NAMA_NARASI.items()}
HUJAN = ("Hujan Ringan", "Hujan Sedang", "Hujan Lebat", "Hujan Petir")

PERIODE = ("pagi", "siang", "malam", "dini")

# Arah mata angin 8 penjuru, searah jarum jam dari Utara
ARAH_ID = ["Utara", "Timur Laut", "Timur", "Tenggara", "Selatan", "Barat Daya", "Barat", "Barat Laut"]
ARAH_SINGKAT = {"N": 0, "NE": 1, "E": 2, "SE": 3, "S": 4, "SW": 5, "W": 6, "NW": 7}

HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
SESI_OPSI = ["Pagi", "Sore"]

# Opsi peringatan dini cuaca (dapat dipilih bersamaan) & ambang gelombang tinggi
OPSI_PERINGATAN_CUACA = ["Hujan Ringan", "Hujan Sedang", "Hujan Lebat", "Petir", "Angin Kencang"]
GELOMBANG_AMBANG = 1.5      # meter; peringatan muncul bila gelombang LEBIH DARI nilai ini

KNOT_KE_KMH = 1.852

DEFAULT_LOKASI = [
    "KOMODO", "BOLENG", "SANO NGGOANG", "MBELILING", "LEMBOR", "LEMBOR SELATAN",
    "WELAK", "KUWUS", "KUWUS BARAT", "NDOSO", "MACANG PACAR", "PACAR",
]

# ---- Geometri produk gambar (acuan 1080 x 1350 px) ----
REF_W, REF_H = 1080, 1350
ROW_Y0, ROW_STEP, N_ROWS = 381, 63.9, 12
COL_X = (429, 533, 632, 732)          # pagi, siang, malam, dini hari
GAP_X = (381, 482, 582, 682, 775)     # sela kolom -> sampel warna latar
SUHU_X = (790, 880)
ANGIN_X = (955, 1045)
COMPASS_CX = 920
NAMA_X = (90, 320)
TGL_Y = (205, 245)
TGL_X = (200, 900)


class SiaranError(Exception):
    """Kesalahan baca berkas sumber siaran (gambar/PDF tidak sesuai)."""


# ============================================================
# BAGIAN 1 — GAMBAR PRAKIRAAN KAB. MANGGARAI BARAT
# ============================================================
def tesseract_tersedia() -> bool:
    """True bila Tesseract OCR dapat dipakai (mengenali instalasi Windows default)."""
    try:
        import pytesseract
        if shutil.which("tesseract") is None:
            for p in (
                r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            ):
                if os.path.exists(p):
                    pytesseract.pytesseract.tesseract_cmd = p
                    break
        pytesseract.get_tesseract_version()
        return True
    except Exception:  # noqa: BLE001
        return False


def _ocr(rgb, config: str) -> str:
    import cv2
    import pytesseract
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    g = cv2.resize(g, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    g = cv2.normalize(g, None, 0, 255, cv2.NORM_MINMAX)
    _, b = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if b.mean() < 127:
        b = 255 - b
    return pytesseract.image_to_string(b, config=config).strip()


def _klasifikasi_ikon(crop, bg) -> str:
    """Tentukan label cuaca dari potongan ikon (RGB uint8) dan warna latar (RGB)."""
    import cv2
    lab = cv2.cvtColor(crop, cv2.COLOR_RGB2LAB).astype(float)
    bgl = cv2.cvtColor(np.uint8(np.round(bg)).reshape(1, 1, 3), cv2.COLOR_RGB2LAB).astype(float)[0, 0]
    fg = (np.linalg.norm(lab - bgl, axis=2) > 20).astype(float)

    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV).astype(float)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    kuning = float((((H >= 12) & (H <= 35) & (S > 110) & (V > 170)) * fg).mean())
    gelap = float(((V < 120) * fg).mean())
    putih = float((((S < 45) & (V > 200)) * fg).mean())
    h = crop.shape[0]
    tengah = float(((S < 110) & (V >= 80) & (V <= 190))[int(h * .35):int(h * .62)].mean())

    if gelap > 0.08:                                   # awan hitam
        return "Hujan Petir" if kuning > 0.01 else "Hujan Lebat"
    if tengah >= 0.15:                                 # garis hujan rapat
        return "Hujan Sedang"
    if tengah >= 0.06:                                 # garis hujan tipis
        return "Hujan Ringan"
    if kuning >= 0.10:
        return "Cerah"
    if kuning >= 0.055:
        return "Cerah Berawan"
    if kuning > 0.005:
        if putih < 0.02:
            return "Petir"
        if putih < 0.12:
            return "Udara Kabur"
        return "Berawan"
    return "Berawan Tebal" if putih >= 0.22 else "Kabut"


def _arah_jarum(A, y: int) -> Optional[float]:
    """Sudut ujung jarum kompas (0 = Utara, searah jarum jam), atau None."""
    import cv2
    c = A[y - 30:y + 30, COMPASS_CX - 30:COMPASS_CX + 30]
    if c.shape[0] != 60 or c.shape[1] != 60:
        return None
    g = cv2.cvtColor(c, cv2.COLOR_RGB2GRAY)
    yy, xx = np.mgrid[-30:30, -30:30]
    m = ((g > 170) & (np.hypot(yy, xx) < 17)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m)
    if n < 2:
        return None
    k = 1 + int(np.argmax(st[1:, 4]))
    ys, xs = np.where(lab == k)
    px = np.stack([xs - 30, ys - 30], 1).astype(float)
    ctr = px.mean(0)
    tip = px[int(np.argmax(np.hypot(*(px - ctr).T)))] - ctr
    return float((np.degrees(np.arctan2(tip[0], -tip[1])) + 360) % 360)


def nama_arah(derajat: float) -> str:
    """Derajat -> nama 8 penjuru (Indonesia)."""
    return ARAH_ID[int(((derajat % 360) + 22.5) // 45) % 8]


def _cocokkan_nama(raw: str, idx: int) -> str:
    bersih = re.sub(r"[^A-Z ]", "", raw.upper()).strip()
    if not bersih:
        return DEFAULT_LOKASI[idx] if idx < len(DEFAULT_LOKASI) else f"LOKASI {idx + 1}"
    kunci = {n.replace(" ", ""): n for n in DEFAULT_LOKASI}
    m = difflib.get_close_matches(bersih.replace(" ", ""), list(kunci), n=1, cutoff=0.8)
    return kunci[m[0]] if m else bersih


@dataclass
class HasilGambar:
    baris: list = field(default_factory=list)   # list[dict] satu per lokasi
    tanggal: Optional[date] = None
    ocr_dipakai: bool = False
    catatan: list = field(default_factory=list)


def ekstrak_gambar(sumber: Union[str, IO[bytes], bytes], arah_ujung_adalah_tujuan: bool = True) -> HasilGambar:
    """
    Baca gambar produk prakiraan Kab. Manggarai Barat.

    arah_ujung_adalah_tujuan=True : ujung jarum = arah tujuan angin, jadi arah asal = ujung + 180.
    Return HasilGambar.baris: [{lokasi, pagi, siang, malam, dini, suhu_min, suhu_max,
                               angin_kmh, arah (nama Indonesia, arah ASAL)}]
    """
    try:
        import cv2  # noqa: F401
        from PIL import Image
    except ImportError as exc:
        raise SiaranError(
            f"Library belum terpasang ({exc.name}). Jalankan: "
            "pip install opencv-python-headless pillow pytesseract python-docx"
        ) from exc

    try:
        if isinstance(sumber, (bytes, bytearray)):
            sumber = io.BytesIO(sumber)
        elif hasattr(sumber, "seek"):
            sumber.seek(0)
        im = Image.open(sumber).convert("RGB")
    except Exception as exc:  # noqa: BLE001
        raise SiaranError(f"Gambar tidak dapat dibuka: {exc}") from exc

    w, h = im.size
    if abs((h / w) - (REF_H / REF_W)) > 0.03:
        raise SiaranError(
            f"Rasio gambar {w}x{h} tidak sesuai produk baku (1080x1350). "
            "Gunakan gambar asli produk Prakiraan Cuaca Kab. Manggarai Barat tanpa dipotong."
        )
    if w != REF_W:
        im = im.resize((REF_W, round(h * REF_W / w)), Image.LANCZOS)
    A = np.array(im)

    hasil = HasilGambar()
    hasil.ocr_dipakai = tesseract_tersedia()
    if not hasil.ocr_dipakai:
        hasil.catatan.append(
            "Tesseract OCR tidak ditemukan: suhu, kecepatan angin, nama lokasi dan tanggal perlu "
            "diisi manual pada tabel. Ikon cuaca dan arah angin tetap terbaca otomatis."
        )

    # tanggal produk
    if hasil.ocr_dipakai:
        try:
            teks = _ocr(A[TGL_Y[0]:TGL_Y[1], TGL_X[0]:TGL_X[1]], "--psm 7")
            mm = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", teks)
            if mm:
                bln = {k.lower(): v for k, v in _mar.BULAN_MAP.items()}.get(mm.group(2).lower())
                if bln:
                    hasil.tanggal = date(int(mm.group(3)), bln, int(mm.group(1)))
        except Exception:  # noqa: BLE001
            pass

    for i in range(N_ROWS):
        y = int(round(ROW_Y0 + i * ROW_STEP))
        baris = {"lokasi": DEFAULT_LOKASI[i] if i < len(DEFAULT_LOKASI) else f"LOKASI {i + 1}"}

        for ci, (key, x) in enumerate(zip(PERIODE, COL_X)):
            crop = A[y - 35:y + 35, x - 45:x + 45]
            bgs = [np.median(A[y - 10:y + 10, gx - 3:gx + 3].reshape(-1, 3), axis=0) for gx in GAP_X[ci:ci + 2]]
            baris[key] = _klasifikasi_ikon(crop, np.mean(bgs, axis=0))

        ujung = _arah_jarum(A, y)
        if ujung is None:
            baris["arah"] = None
        else:
            asal = (ujung + 180.0) % 360 if arah_ujung_adalah_tujuan else ujung
            baris["arah"] = nama_arah(asal)

        baris.update({"suhu_min": None, "suhu_max": None, "angin_kmh": None})
        if hasil.ocr_dipakai:
            try:
                nm = _ocr(A[y - 14:y + 14, NAMA_X[0]:NAMA_X[1]], "--psm 7")
                baris["lokasi"] = _cocokkan_nama(nm, i)
                t = _ocr(A[y - 16:y + 16, SUHU_X[0]:SUHU_X[1]], "--psm 7 -c tessedit_char_whitelist=0123456789-C")
                m = re.search(r"(\d{1,2})\s*-\s*(\d{1,2})", t)
                if m:
                    baris["suhu_min"], baris["suhu_max"] = int(m.group(1)), int(m.group(2))
                a = _ocr(A[y - 16:y + 16, ANGIN_X[0]:ANGIN_X[1]], "--psm 7 -c tessedit_char_whitelist=0123456789KMJA/")
                m = re.search(r"(\d{1,3})", a)
                if m:
                    baris["angin_kmh"] = int(m.group(1))
            except Exception:  # noqa: BLE001
                pass
        hasil.baris.append(baris)

    return hasil


# ============================================================
# BAGIAN 2 — PDF MARITIM (gelombang + angin)
# ------------------------------------------------------------
# Alur baca (per halaman PDF), sesuai urutan kerja forecaster:
#   1. JUDUL   : nama perairan = baris tepat setelah "PRAKIRAAN CUACA MARITIM".
#                Dicocokkan ke konfigurasi wilayah lewat JUDUL (bukan pencarian
#                kata di seluruh halaman, yang bisa salah halaman, mis.
#                "Selat Sape" cocok ke Bagian Utara DAN Selatan).
#   2. TANGGAL : baris "Berlaku dd Bulan yyyy HH:MM WITA - ..." + baris "Jam"
#                -> setiap kolom diberi stempel waktu (WITA) yang pasti,
#                termasuk pergantian hari (23 -> 00). Halaman 24-jam (per jam)
#                dan halaman 3-jam digabung, lalu dipilih kolom pada TANGGAL
#                siaran yang diminta.
#   3. ARAH    : baca HURUF sandi di PDF (N, NE, E, SE, S, SW, W, NW) apa adanya
#                -> petakan ke nama mata angin Indonesia. Sandi PDF sudah berupa
#                arah ASAL angin ("dari ..."), jadi TIDAK ada konversi 180 derajat.
#                Jumlah huruf harus sama dengan jumlah kolom jam; bila tidak,
#                baris itu ditolak (tidak ditebak) dan diberi catatan.
# ============================================================
_BULAN_LC = {
    "januari": 1, "februari": 2, "maret": 3, "april": 4, "mei": 5, "juni": 6,
    "juli": 7, "agustus": 8, "september": 9, "oktober": 10, "november": 11, "desember": 12,
}


@dataclass
class KolomPdf:
    waktu: datetime                     # WITA
    arah: Optional[str] = None          # sandi mentah PDF, mis. "SE"
    kec_knot: Optional[float] = None
    gel: Optional[float] = None


@dataclass
class SeriesPerairan:
    """Seluruh kolom (semua halaman) satu perairan, sebelum dipilih per tanggal."""
    nama: str
    judul_pdf: str = ""
    kolom: list = field(default_factory=list)      # list[KolomPdf], terurut waktu
    catatan: list = field(default_factory=list)
    berlaku: list = field(default_factory=list)    # teks "Berlaku ..." tiap halaman


@dataclass
class Perairan:
    nama: str
    gel_min: Optional[float] = None
    gel_max: Optional[float] = None
    angin_min_kmh: Optional[int] = None
    angin_max_kmh: Optional[int] = None
    arah: str = ""          # teks rentang arah ASAL, mis. "Timur Laut – Utara"
    # --- jejak verifikasi (tidak dipakai narasi) ---
    judul_pdf: str = ""
    sumber: str = ""
    arah_mentah: str = ""   # urutan sandi PDF pada tanggal terpilih, mis. "E E N N NE"
    catatan: list = field(default_factory=list)
    detail: list = field(default_factory=list)   # list[dict] satu per kolom jam


def rentang_arah(indeks: list) -> str:
    """
    Daftar indeks 8 penjuru -> teks rentang searah jarum jam yang memuat seluruh arah.
    Busur terkecil yang memuat semua arah dipilih (celah terbesar di lingkaran dibuang).
    Jika busur > 180 derajat, dipakai dua arah paling sering muncul.
    """
    if not indeks:
        return ""
    uniq = sorted(set(indeks))
    if len(uniq) == 1:
        return ARAH_ID[uniq[0]]

    celah = []
    for a, b in zip(uniq, uniq[1:] + [uniq[0] + 8]):
        celah.append((b - a, b % 8))            # (lebar celah, indeks awal busur)
    lebar, awal = max(celah, key=lambda t: t[0])
    akhir = (awal + (8 - lebar)) % 8
    if (8 - lebar) * 45 > 180:
        (p, _), (q, _) = Counter(indeks).most_common(2)
        awal, akhir = (p, q) if (q - p) % 8 <= 4 else (q, p)
    return f"{ARAH_ID[awal]} – {ARAH_ID[akhir]}"


def _norm(s: str) -> str:
    return re.sub(r"[\s\-–—]+", " ", (s or "").lower()).strip()


_RE_BERLAKU = re.compile(r"Berlaku\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s+(\d{1,2})[:.](\d{2})", re.I)


def _baris_data(baris: list, awalan: str, n: int, jenis: str, tolak_awalan: str = ""):
    """
    Ambil n nilai pada baris berlabel `awalan`.
    jenis 'arah' -> sandi huruf (boleh pada baris label atau baris-baris sesudahnya);
    jenis 'angka' -> bilangan setelah ')' (boleh menyambung ke baris angka murni berikutnya).
    Return (list | None, catatan | None). None bila baris tak ada / jumlah tak sama n.
    """
    for i, b in enumerate(baris):
        if not b.lower().startswith(awalan.lower()):
            continue
        if tolak_awalan and b.lower().startswith(tolak_awalan.lower()):
            continue
        sisa = b[len(awalan):]
        if jenis == "arah":
            isi = [t.upper() for t in sisa.split() if t.upper() in ARAH_SINGKAT]
            for nxt in baris[i + 1:i + 4]:
                if len(isi) >= n:
                    break
                tok = [t.upper() for t in nxt.split()]
                if tok and all(t in ARAH_SINGKAT for t in tok):
                    isi += tok
                else:
                    break
        else:
            sisa = sisa.split(")", 1)[-1] if ")" in sisa else sisa
            isi = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", sisa)]
            for nxt in baris[i + 1:i + 3]:
                if len(isi) >= n:
                    break
                if re.fullmatch(r"[\d.\s]+", nxt):
                    isi += [float(x) for x in re.findall(r"\d+(?:\.\d+)?", nxt)]
                else:
                    break
        if len(isi) != n:
            return None, f"Baris '{awalan}' berisi {len(isi)} nilai, kolom jam {n} — baris dilewati."
        return isi, None
    return None, f"Baris '{awalan}' tidak ditemukan."


def _parse_halaman(teks: str) -> Optional[dict]:
    """Langkah 1-3 untuk satu halaman. None bila bukan halaman prakiraan maritim."""
    baris = [b.strip() for b in teks.split("\n") if b.strip()]
    idx = next((i for i, b in enumerate(baris) if b.upper().startswith("PRAKIRAAN CUACA MARITIM")), None)
    if idx is None or idx + 1 >= len(baris):
        return None
    judul = baris[idx + 1]
    catatan = []

    m = _RE_BERLAKU.search(teks)
    bln = _BULAN_LC.get(m.group(2).lower()) if m else None
    if not (m and bln):
        return {"judul": judul, "kolom": [], "catatan": ["Baris 'Berlaku' tidak terbaca — halaman dilewati."], "berlaku": ""}
    mulai = datetime(int(m.group(3)), bln, int(m.group(1)), int(m.group(4)), int(m.group(5)))
    berlaku_txt = next((b for b in baris if b.startswith("Berlaku")), "")

    jam_line = next((b for b in baris if re.match(r"^Jam\b", b)), "")
    jam = [int(x) for x in re.findall(r"\b\d{1,2}\b", jam_line[3:])]
    if not jam:
        return {"judul": judul, "kolom": [], "catatan": ["Baris 'Jam' tidak terbaca."], "berlaku": berlaku_txt}
    if jam[0] != mulai.hour:
        catatan.append(f"Jam kolom pertama {jam[0]:02d} ≠ jam 'Berlaku' {mulai.hour:02d}.")

    # stempel waktu tiap kolom (pergantian hari saat jam turun, mis. 23 -> 00 atau 23 -> 02)
    waktu, hari, prev = [], mulai.date(), None
    for h in jam:
        if prev is not None and h < prev:
            hari = hari + timedelta(days=1)
        waktu.append(datetime(hari.year, hari.month, hari.day, h))
        prev = h

    n = len(jam)
    arah, c1 = _baris_data(baris, "Arah Angin", n, "arah", tolak_awalan="Arah Arus")
    kec, c2 = _baris_data(baris, "Kecepatan Angin", n, "angka")
    gel, c3 = _baris_data(baris, "Tinggi Gelombang", n, "angka")
    catatan += [c for c in (c1, c2, c3) if c]

    kolom = [
        KolomPdf(waktu=w,
                 arah=arah[i] if arah else None,
                 kec_knot=kec[i] if kec else None,
                 gel=gel[i] if gel else None)
        for i, w in enumerate(waktu)
    ]
    return {"judul": judul, "kolom": kolom, "catatan": catatan, "berlaku": berlaku_txt}


def _skor_judul(c: dict, judul: str) -> int:
    """2 = judul sama persis dengan nama/keyword; 1 = keyword termuat di judul; 0 = tak cocok."""
    nj = _norm(judul)
    kand = {_norm(c.get("nama_wilayah", "")), _norm(c.get("keyword", ""))} - {""}
    if nj in kand:
        return 2
    if any(k in nj for k in kand):
        return 1
    return 0


def baca_pdf_maritim(pdf_source, wilayah_config: Optional[list] = None) -> list:
    """Baca seluruh PDF -> list[SeriesPerairan], satu per wilayah pada konfigurasi (urutan sama)."""
    import pdfplumber

    cfg = wilayah_config or _mar.DEFAULT_WILAYAH_CONFIG
    if hasattr(pdf_source, "seek"):
        pdf_source.seek(0)
    try:
        with pdfplumber.open(pdf_source) as pdf:
            halaman = [h for h in (_parse_halaman(p.extract_text() or "") for p in pdf.pages) if h]
    except Exception as exc:  # noqa: BLE001
        raise SiaranError(f"Gagal membaca PDF maritim: {exc}") from exc
    if not halaman:
        raise SiaranError("Tidak ada halaman 'PRAKIRAAN CUACA MARITIM' pada PDF ini.")

    hasil = []
    for c in cfg:
        s = SeriesPerairan(nama=c["nama_wilayah"])
        skor = {h["judul"]: _skor_judul(c, h["judul"]) for h in halaman}
        tepat = sorted({j for j, v in skor.items() if v == 2})
        sebagian = sorted({j for j, v in skor.items() if v == 1})
        if tepat:
            judul_pakai = tepat
        elif len(sebagian) == 1:
            judul_pakai = sebagian
        elif len(sebagian) > 1:
            s.catatan.append(
                f"Keyword '{c.get('keyword')}' ambigu — cocok dengan {', '.join(sebagian)}. "
                "Perjelas keyword pada Konfigurasi Wilayah (tab Maritim) agar sama persis dengan judul PDF.")
            hasil.append(s)
            continue
        else:
            s.catatan.append(f"Tidak ada halaman PDF berjudul '{c.get('keyword') or c['nama_wilayah']}'.")
            hasil.append(s)
            continue
        if len(judul_pakai) > 1:
            s.catatan.append(f"Lebih dari satu judul cocok ({', '.join(judul_pakai)}); dipakai '{judul_pakai[0]}'.")
        s.judul_pdf = judul_pakai[0]

        kolom = {}
        for h in [h for h in halaman if h["judul"] == s.judul_pdf]:
            s.berlaku.append(h["berlaku"])
            s.catatan += h["catatan"]
            for k in h["kolom"]:
                kolom.setdefault(k.waktu, k)      # halaman per-jam (lebih rapat) didahulukan
        s.kolom = [kolom[w] for w in sorted(kolom)]
        hasil.append(s)
    return hasil


def ringkas_perairan(seri: "SeriesPerairan", tanggal: Optional[date] = None) -> Perairan:
    """
    Langkah 2-3: pilih kolom pada TANGGAL siaran (WITA), lalu ringkas gelombang,
    kecepatan angin (knot -> km/jam) dan arah angin (sandi -> mata angin Indonesia).
    """
    p = Perairan(nama=seri.nama, judul_pdf=seri.judul_pdf, catatan=list(seri.catatan))
    if not seri.kolom:
        return p

    kol = [k for k in seri.kolom if tanggal is not None and k.waktu.date() == tanggal]
    if not kol:
        awal, akhir = seri.kolom[0].waktu, seri.kolom[-1].waktu
        if tanggal is not None:
            p.catatan.append(
                f"PDF tidak memuat tanggal {tanggal:%d-%m-%Y} (cakupan {awal:%d-%m-%Y %H:%M} s.d. "
                f"{akhir:%d-%m-%Y %H:%M} WITA). Dipakai 24 kolom pertama PDF — periksa tanggal siaran / PDF.")
        kol = seri.kolom[:24]
    elif kol[0].waktu.hour > 1 or kol[-1].waktu.hour < 22:
        p.catatan.append(
            f"Data PDF untuk {kol[0].waktu:%d-%m-%Y} hanya mencakup jam {kol[0].waktu:%H}–{kol[-1].waktu:%H} WITA.")

    gel = [k.gel for k in kol if k.gel is not None]
    kec = [k.kec_knot for k in kol if k.kec_knot is not None]
    idx = [ARAH_SINGKAT[k.arah] for k in kol if k.arah in ARAH_SINGKAT]
    if gel:
        p.gel_min, p.gel_max = min(gel), max(gel)
    if kec:
        p.angin_min_kmh = int(round(min(kec) * KNOT_KE_KMH))
        p.angin_max_kmh = int(round(max(kec) * KNOT_KE_KMH))
    p.arah = rentang_arah(idx)
    p.arah_mentah = " ".join(k.arah for k in kol if k.arah)
    p.sumber = (f"{seri.judul_pdf} · {len(kol)} kolom · {kol[0].waktu:%d-%m %H:%M} s.d. "
                f"{kol[-1].waktu:%d-%m %H:%M} WITA")
    p.detail = [
        {"Waktu (WITA)": k.waktu.strftime("%d-%m %H:%M"), "Sandi arah PDF": k.arah or "-",
         "Arah (Indonesia)": ARAH_ID[ARAH_SINGKAT[k.arah]] if k.arah in ARAH_SINGKAT else "-",
         "Kec. (knot)": k.kec_knot, "Gelombang (m)": k.gel}
        for k in kol
    ]
    return p


def ekstrak_perairan(pdf_source, wilayah_config: Optional[list] = None, tanggal_mulai: Optional[date] = None) -> list:
    """Kompatibilitas lama: baca PDF lalu ringkas pada `tanggal_mulai` (WITA)."""
    return [ringkas_perairan(s, tanggal_mulai) for s in baca_pdf_maritim(pdf_source, wilayah_config)]


# ============================================================
# BAGIAN 3 — RINGKASAN & NARASI
# ============================================================
def _label_narasi(lab: str) -> str:
    return NAMA_NARASI.get(lab, lab)


def rentang_cuaca(labels: list, mode: str = "rentang") -> tuple:
    """(terendah, tertinggi) menurut urutan keparahan. mode 'tertinggi' -> keduanya sama."""
    valid = [l for l in labels if l in SEVERITAS]
    if not valid:
        return ("-", "-")
    lo = min(valid, key=SEVERITAS.get)
    hi = max(valid, key=SEVERITAS.get)
    return (hi, hi) if mode == "tertinggi" else (lo, hi)


def _gabung(lo_hi: tuple, pemisah: str, huruf_kecil: bool = False) -> str:
    lo, hi = _label_narasi(lo_hi[0]), _label_narasi(lo_hi[1])
    if huruf_kecil:
        lo, hi = lo.lower(), hi.lower()
    return lo if lo == hi else f"{lo}{pemisah}{hi}"


def _angka(x, koma=False, desimal=1) -> str:
    s = f"{x:.{desimal}f}"
    return s.replace(".", ",") if koma else s


def _tgl(d: date, nol: bool = True) -> str:
    return f"{d.day:02d} {_mar.BULAN_ID[d.month]} {d.year}" if nol else f"{d.day} {_mar.BULAN_ID[d.month]} {d.year}"


def ringkas_cuaca(baris: list, mode: str = "rentang") -> dict:
    """Ringkasan Kab. Manggarai Barat dari tabel lokasi (list dict, sudah boleh diedit)."""
    per = {k: rentang_cuaca([b.get(k) for b in baris], mode) for k in PERIODE}
    suhu_min = [b["suhu_min"] for b in baris if b.get("suhu_min") is not None]
    suhu_max = [b["suhu_max"] for b in baris if b.get("suhu_max") is not None]
    kec = [b["angin_kmh"] for b in baris if b.get("angin_kmh") is not None]
    arah_idx = [ARAH_ID.index(b["arah"]) for b in baris if b.get("arah") in ARAH_ID]
    semua = [b.get(k) for b in baris for k in PERIODE]
    return {
        "periode": per,
        "suhu": (min(suhu_min), max(suhu_max)) if suhu_min and suhu_max else None,
        "kec": (min(kec), max(kec)) if kec else None,
        "arah": rentang_arah(arah_idx),
        "semua_label": [l for l in semua if l in SEVERITAS],
    }


def kalimat_peringatan_cuaca(pilihan: list) -> str:
    """
    Pilihan (multi) -> kalimat peringatan dini cuaca.
    Contoh: [Hujan Ringan, Hujan Sedang, Petir, Angin Kencang] ->
    'Waspadai Potensi Hujan Ringan – Sedang yang dapat disertai Petir dan Angin Kencang'.
    """
    hujan = [p.split()[1] for p in ("Hujan Ringan", "Hujan Sedang", "Hujan Lebat") if p in pilihan]
    extra = [p for p in ("Petir", "Angin Kencang") if p in pilihan]
    if not hujan and not extra:
        return ""
    if hujan:
        teks = f"Hujan {hujan[0]}" if len(hujan) == 1 else f"Hujan {hujan[0]} – {hujan[-1]}"
        kal = f"Waspadai Potensi {teks}"
        if extra:
            kal += " yang dapat disertai " + " dan ".join(extra)
        return kal
    return "Waspadai Potensi " + " dan ".join(extra)


def _nama_laut(nama: str) -> str:
    return re.sub(r"^\s*perairan\s+", "", nama, flags=re.I).strip()


def deteksi_gelombang_tinggi(perairan: list, ambang: float = GELOMBANG_AMBANG) -> tuple:
    """(gelombang maksimum, [nama perairan]) untuk perairan dengan gelombang > ambang; (None, []) bila tidak ada."""
    tinggi = [p for p in perairan if p.gel_max is not None and p.gel_max > ambang + 1e-9]
    if not tinggi:
        return None, []
    return max(p.gel_max for p in tinggi), [_nama_laut(p.nama) for p in tinggi]


def kalimat_gelombang(maks: float, lokasi: list, koma: bool = False) -> str:
    daftar = lokasi[0] if len(lokasi) == 1 else ", ".join(lokasi[:-1]) + " dan " + lokasi[-1]
    return (f"Untuk wilayah perairan, waspadai potensi gelombang tinggi yang dapat mencapai "
            f"{_angka(maks, koma)} meter di perairan {daftar}")


@dataclass
class KonfigSiaran:
    nama: str = "Dewangga Palguna"
    sesi: str = "Sore"                         # 'Pagi' | 'Sore'
    tanggal: date = field(default_factory=date.today)
    mode_rentang: str = "rentang"              # 'rentang' | 'tertinggi' (agregasi antar-lokasi dari gambar)
    # --- WAJIB diisi forecaster untuk sesi Sore (daftar label cuaca; rentang = terendah – tertinggi) ---
    saat_ini: list = field(default_factory=list)
    malam_ini: list = field(default_factory=list)
    dini_nanti: list = field(default_factory=list)
    # --- Peringatan dini ---
    peringatan_cuaca: list = field(default_factory=list)   # subset OPSI_PERINGATAN_CUACA
    gelombang_tinggi: bool = True                          # sertakan peringatan gelombang > ambang (bila terdeteksi)
    peringatan_tambahan: str = ""
    arah_angin: str = ""                                   # kosong = otomatis dari jarum kompas


def validasi_sore(cfg: KonfigSiaran) -> list:
    """Daftar isian wajib yang belum terisi untuk sesi Sore (kosong = lengkap / sesi Pagi)."""
    if cfg.sesi.lower() != "sore":
        return []
    kurang = []
    if not cfg.saat_ini:
        kurang.append("Cuaca saat ini")
    if not cfg.malam_ini:
        kurang.append("Cuaca malam hari")
    if not cfg.dini_nanti:
        kurang.append("Cuaca dini hari")
    return kurang


def kumpulkan_peringatan(cfg: KonfigSiaran, perairan: list, koma: bool = False) -> list:
    """Daftar kalimat peringatan dini (tanpa titik akhir) dari pilihan forecaster + deteksi gelombang."""
    out = []
    k = kalimat_peringatan_cuaca(cfg.peringatan_cuaca)
    if k:
        out.append(k)
    if cfg.gelombang_tinggi:
        maks, lokasi = deteksi_gelombang_tinggi(perairan)
        if lokasi:
            out.append(kalimat_gelombang(maks, lokasi, koma))
    if cfg.peringatan_tambahan.strip():
        out.append(cfg.peringatan_tambahan.strip().rstrip("."))
    return out or ["Tidak terdapat peringatan dini cuaca signifikan untuk wilayah Kab. Manggarai Barat"]


# Satu "run" teks: (teks, {"hl": bool, "sup": bool, "b": bool})
Run = tuple
# Satu paragraf: dict(kind='title'|'plain'|'blank'|'bullet_dash'|'bullet_dot'|'list_plain'|'pagebreak', runs=[Run])


def _p(kind, *runs, bold=False):
    return {"kind": kind, "runs": [(r, {"b": bold}) if isinstance(r, str) else r for r in runs]}


def _hl(t):
    return (t, {"hl": True})


def susun_narasi(ringkas: dict, perairan: list, cfg: KonfigSiaran) -> list:
    """Susun seluruh paragraf dokumen (dua versi narasi) -> list paragraf."""
    kurang = validasi_sore(cfg)
    if kurang:
        raise SiaranError("Isian wajib sesi Sore belum lengkap: " + ", ".join(kurang))

    per = ringkas["periode"]
    hari = HARI_ID[cfg.tanggal.weekday()]
    sesi, sesi_l = cfg.sesi.capitalize(), cfg.sesi.lower()
    sore = sesi_l == "sore"
    nama = cfg.nama.strip() or "-"

    suhu = ringkas["suhu"]
    kec = ringkas["kec"]
    arah = cfg.arah_angin.strip() or ringkas["arah"] or "-"
    arah_pecah = [a.strip() for a in re.split(r"\s*[–-]\s*", arah)] if arah != "-" else ["-"]
    arah_a, arah_b = arah_pecah[0], arah_pecah[-1]

    def kec_txt(sep):
        if not kec:
            return "-"
        return f"{kec[0]}" if kec[0] == kec[1] else f"{kec[0]}{sep}{kec[1]}"

    def gel_dash(p: Perairan):
        if p.gel_min is None:
            return "data tidak tersedia"
        if abs(p.gel_min - p.gel_max) < 0.05:
            return f"{_angka(p.gel_min)} meter"
        return f"{_angka(p.gel_min)} – {_angka(p.gel_max)} meter"

    def gel_koma(p: Perairan, sep=" hingga "):
        if p.gel_min is None:
            return "data tidak tersedia"
        if abs(p.gel_min - p.gel_max) < 0.05:
            return f"{_angka(p.gel_min, True)} meter"
        return f"{_angka(p.gel_min, True)}{sep}{_angka(p.gel_max, True)} meter"

    def kec_laut(p: Perairan, sep):
        if p.angin_min_kmh is None:
            return "-"
        if p.angin_min_kmh == p.angin_max_kmh:
            return f"{p.angin_min_kmh}"
        return f"{p.angin_min_kmh}{sep}{p.angin_max_kmh}"

    def nm(p: Perairan):
        return p.nama if p.nama.lower().startswith("perairan") else f"Perairan {p.nama}"

    # Isian forecaster (sesi Sore) -> rentang terendah–tertinggi
    if sore:
        r_now = rentang_cuaca(cfg.saat_ini)
        r_mal = rentang_cuaca(cfg.malam_ini)
        r_din = rentang_cuaca(cfg.dini_nanti)
        mal_sama_din = r_mal == r_din

    app = ("Untuk mengetahui informasi prakiraan cuaca terupdate, pendengar dapat mendownload aplikasi "
           "info BMKG yang telah tersedia di Google Play dan Apps Store, atau dapat membuka web bmkg.go.id")
    tutup = ("Demikian informasi prakiraan cuaca wilayah Kab. Manggarai Barat yang dapat saya sampaikan, "
             "selanjutnya saya kembalikan kepada penyiar di studio.")

    # ---------------- Versi 1: poin-poin ----------------
    peringatan_v1 = ". ".join(kumpulkan_peringatan(cfg, perairan, koma=False))
    d = []
    d.append(_p("title", "NARASI SIARAN DI RRI LABUAN BAJO", bold=True))
    d.append(_p("blank"))
    d.append(_p("plain", "Terima kasih, ", bold=True))
    cakupan = "ini dan esok hari" if sore else "ini"
    d.append(_p("plain",
                f"Selamat {sesi} pendengar setia RRI dimanapun berada, saya {nama} prakirawan cuaca BMKG Komodo, "
                f"akan menginformasikan prakiraan cuaca pada {sesi_l} hari {cakupan} untuk wilayah Kab. Manggarai Barat."))
    if sore:
        if mal_sama_din:
            sambung = f"Pada malam dan dini hari kondisi cuaca diperkirakan {_gabung(r_mal, ' – ')}."
        else:
            sambung = (f"Pada malam hari kondisi cuaca diperkirakan {_gabung(r_mal, ' – ')} dan pada dini hari "
                       f"diperkirakan {_gabung(r_din, ' – ')}.")
        d.append(_p("bullet_dash", _hl("Saat ini kondisi cuaca di kab. Manggarai Barat terpantau"),
                    f" {_gabung(r_now, ' – ')}. {sambung}"))
        d.append(_p("list_blank"))
        pembuka = "Berikutnya, Untuk Cuaca hari"
    else:
        pembuka = "Untuk Cuaca hari"
    d.append(_p("bullet_dash", f"{pembuka} {hari}, {_tgl(cfg.tanggal)} pada pagi hari diprakirakan {_gabung(per['pagi'], ' – ')}"))
    d.append(_p("bullet_dash", f"Pada siang hari, diprakirakan {_gabung(per['siang'], ' – ')}"))
    d.append(_p("bullet_dash", f"Pada malam hari diprakirakan {_gabung(per['malam'], ' – ')}"))
    d.append(_p("bullet_dash", f"Dan pada dini hari diprakirakan {_gabung(per['dini'], ' – ')}"))
    d.append(_p("list_blank"))
    if suhu:
        s_txt = f"{suhu[0]}" if suhu[0] == suhu[1] else f"{suhu[0]} - {suhu[1]}"
        d.append(_p("list_plain", f"Untuk suhu udara berkisar antara {s_txt}", ("0", {"sup": True}), "C"))
    else:
        d.append(_p("list_plain", "Untuk suhu udara berkisar antara -"))
    d.append(_p("bullet_dot", f"Dan angin bertiup dari arah {arah_a if arah_a == arah_b else arah_a + ' - ' + arah_b} dengan kecepatan {kec_txt(' – ')} km/jam"))
    d.append(_p("blank"))
    d.append(_p("bullet_dot", "Selanjutnya Prakiraan Cuaca Perairan sebagai berikut:"))
    for pr in perairan:
        d.append(_p("bullet_dot",
                    f"Kondisi Tinggi Gelombang di {nm(pr)} ",
                    _hl(f"diprakirakan mencapai {gel_dash(pr)} dan arah angin bertiup dari {pr.arah or '-'} "
                        f"dengan kecepatan {kec_laut(pr, ' hingga ')} Km/Jam,")))
    d.append(_p("blank"))
    d.append(_p("bullet_dot", f"Untuk Peringatan Dini : {peringatan_v1}"))
    d.append(_p("list_blank"))
    d.append(_p("bullet_dot", app))
    d.append(_p("list_blank"))
    d.append(_p("bullet_dot", tutup))
    d.append(_p("pagebreak"))

    # ---------------- Versi 2: narasi mengalir ----------------
    labels_hook = list(ringkas["semua_label"])
    if sore:
        labels_hook += list(cfg.saat_ini) + list(cfg.malam_ini) + list(cfg.dini_nanti)
    jenis_hujan = [l for l in labels_hook if l in HUJAN or l == "Petir"]
    if jenis_hujan:
        terberat = max(jenis_hujan, key=SEVERITAS.get)
        frasa = {"Hujan Ringan": "hujan ringan", "Hujan Sedang": "hujan sedang", "Hujan Lebat": "hujan lebat",
                 "Hujan Petir": "hujan disertai petir", "Petir": "petir"}[terberat]
        hujan_per = [k for k in PERIODE if per[k][1] in HUJAN or per[k][1] == "Petir"]
        if hujan_per:
            nama_p = [{"dini": "dini hari"}.get(k, k) for k in hujan_per]
            gabung = nama_p[0] if len(nama_p) == 1 else ", ".join(nama_p[:-1]) + " dan " + nama_p[-1]
            waktu = f"pada {gabung}" + ("" if nama_p[-1] == "dini hari" else " hari")
        else:
            waktu = "hari ini"
        hook = f"Labuan Bajo dan Manggarai Barat berpotensi diguyur {frasa} {waktu}, tetap waspada!"
    else:
        tertinggi = max(labels_hook, key=SEVERITAS.get) if labels_hook else "berawan"
        hook = f"Labuan Bajo dan Manggarai Barat hari ini didominasi cuaca {_label_narasi(tertinggi).lower()}."
    p1 = (f"Halo pendengar setia RRI! {hook} Bagaimana dengan gelombang di perairan Taman Nasional Komodo? "
          f"Simak info cuaca selengkapnya, bersama saya {nama}, prakirawan cuaca BMKG Komodo.")

    teks_suhu = (f"{suhu[0]} derajat Celsius" if suhu and suhu[0] == suhu[1]
                 else (f"{suhu[0]} hingga {suhu[1]} derajat Celsius" if suhu else "-"))
    arah_h = arah_a if arah_a == arah_b else f"{arah_a} hingga {arah_b}"

    if sore:
        now_h = _gabung(r_now, " hingga ", True)
        mal_h = _gabung(r_mal, " hingga ", True)
        din_h = _gabung(r_din, " hingga ", True)
        if mal_sama_din:
            ubah = "masih" if mal_h == now_h else "akan berubah menjadi"
            nanti = f"diperkirakan {ubah} {mal_h} pada malam hingga dini hari nanti"
        else:
            nanti = f"diperkirakan {mal_h} pada malam hari dan {din_h} pada dini hari nanti"
        awal = (f"Saat ini, kondisi cuaca di Kabupaten Manggarai Barat terpantau {now_h}, dan {nanti}. "
                f"Memasuki hari {hari}, {_tgl(cfg.tanggal, nol=False)}, ")
    else:
        awal = f"Untuk hari {hari}, {_tgl(cfg.tanggal, nol=False)}, "
    p2 = (f"{awal}cuaca pada pagi hari diprakirakan {_gabung(per['pagi'], ' hingga ', True)}, lalu berlanjut dengan "
          f"{_gabung(per['siang'], ' hingga ', True)} pada siang hari, {_gabung(per['malam'], ' hingga ', True)} pada malam hari, "
          f"serta {_gabung(per['dini'], ' hingga ', True)} pada dini hari, dengan kisaran suhu udara {teks_suhu} "
          f"dan angin bertiup dari arah {arah_h} berkecepatan {kec_txt(' sampai ')} km/jam.")

    bagian = []
    for pr in perairan:
        ar = (pr.arah or "-").replace(" – ", " ke ")
        bagian.append(f"{nm(pr)} tinggi gelombang mencapai {gel_koma(pr)} dengan angin dari {ar} "
                      f"berkecepatan {kec_laut(pr, '–')} km/jam")
    if len(bagian) > 1:
        rangkai = "; ".join(bagian[:-1]) + "; serta " + bagian[-1]
    else:
        rangkai = bagian[0] if bagian else ""
    kal = kumpulkan_peringatan(cfg, perairan, koma=True)
    if kal[0].startswith("Tidak terdapat"):
        kalimat_peringatan = f"Untuk saat ini, {kal[0][0].lower() + kal[0][1:]}. "
    else:
        kal[0] = kal[0].lower() if kal[0].startswith("Waspadai Potensi") else kal[0][0].lower() + kal[0][1:]
        kalimat_peringatan = "Kami juga mengeluarkan peringatan dini: " + kal[0] + "".join(f". {k}" for k in kal[1:]) + ". "
    p3 = (f"Bagi Anda yang beraktivitas di laut, kondisi cuaca dan tinggi gelombang perairan diprakirakan bervariasi: "
          f"di {rangkai}. {kalimat_peringatan}"
          f"Untuk informasi terupdate, unduh aplikasi Info BMKG di Google Play Store atau App Store, atau kunjungi laman bmkg.go.id. "
          f"Demikian informasi prakiraan cuaca kali ini, selanjutnya saya kembalikan kepada penyiar di studio.")

    d.append(_p("title", "NARASI SIARAN DI RRI LABUAN BAJO", bold=True))
    d.append(_p("blank"))
    d.append(_p("plain", "Terima kasih, ", bold=True))
    d.append(_p("plain", p1))
    d.append(_p("plain", p2))
    d.append(_p("plain", p3))
    return d


def teks_pratinjau(paragraf: list) -> str:
    out = []
    for p in paragraf:
        if p["kind"] == "pagebreak":
            out.append("\n" + "─" * 40 + "\n")
        elif p["kind"] in ("blank", "list_blank"):
            out.append("")
        else:
            t = "".join(r[0] for r in p["runs"])
            pre = {"bullet_dash": "- ", "bullet_dot": "• "}.get(p["kind"], "")
            out.append(pre + t)
    return "\n".join(out)


# ============================================================
# BAGIAN 4 — DOKUMEN WORD
# ============================================================
def _tambah_numbering(doc):
    """Tambah dua definisi bullet ('-' dan titik Symbol) seperti pada contoh; return (id_dash, id_dot)."""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls, qn

    root = doc.part.numbering_part.element

    def abstract(aid, teks, font):
        return parse_xml(
            f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{aid}">'
            f'<w:multiLevelType w:val="hybridMultilevel"/>'
            f'<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/>'
            f'<w:lvlText w:val="{teks}"/><w:lvlJc w:val="left"/>'
            f'<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr>'
            f'<w:rPr><w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:cs="{font}" w:hint="default"/></w:rPr>'
            f'</w:lvl></w:abstractNum>'
        )

    def num(nid, aid):
        return parse_xml(f'<w:num {nsdecls("w")} w:numId="{nid}"><w:abstractNumId w:val="{aid}"/></w:num>')

    pertama_num = root.find(qn("w:num"))
    for aid, teks, font in ((91, "-", "Calibri"), (92, "\uf0b7", "Symbol")):
        a = abstract(aid, teks, font)
        if pertama_num is not None:
            pertama_num.addprevious(a)
        else:
            root.append(a)
    root.append(num(91, 91))
    root.append(num(92, 92))
    return 91, 92


def buat_docx(paragraf: list) -> bytes:
    """Render list paragraf hasil `susun_narasi` menjadi file .docx (bytes)."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_COLOR_INDEX
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Emu, Pt

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Emu(7772400), Emu(10058400)          # Letter
    sec.left_margin = sec.right_margin = sec.bottom_margin = Emu(914400)
    sec.top_margin = Emu(720725)

    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    normal.paragraph_format.space_after = Pt(8)

    try:
        lp = doc.styles["List Paragraph"]
        lp.paragraph_format.left_indent = Emu(457200)                      # 720 twip
        ppr = lp.element.get_or_add_pPr()
        if ppr.find(qn("w:contextualSpacing")) is None:
            ppr.append(OxmlElement("w:contextualSpacing"))
        nama_list = "List Paragraph"
    except KeyError:
        nama_list = None

    id_dash, id_dot = _tambah_numbering(doc)

    def tambah_run(par, teks, props, ukuran=12):
        r = par.add_run(teks)
        r.font.name = "Arial"
        r._r.get_or_add_rPr().rFonts.set(qn("w:cs"), "Arial")
        r.font.size = Pt(ukuran)
        if props.get("b"):
            r.bold = True
        if props.get("hl"):
            r.font.highlight_color = WD_COLOR_INDEX.BRIGHT_GREEN
        if props.get("sup"):
            r.font.superscript = True
        return r

    def beri_bullet(par, nid):
        ppr = par._p.get_or_add_pPr()
        ppr.append(parse_xml(
            f'<w:numPr {nsdecls("w")}><w:ilvl w:val="0"/><w:numId w:val="{nid}"/></w:numPr>'))

    for p in paragraf:
        kind = p["kind"]
        if kind == "pagebreak":
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
            continue

        gaya = nama_list if kind in ("bullet_dash", "bullet_dot", "list_plain", "list_blank") else None
        par = doc.add_paragraph(style=gaya) if gaya else doc.add_paragraph()
        par.paragraph_format.line_spacing = 1.15
        par.alignment = WD_ALIGN_PARAGRAPH.CENTER if kind == "title" else WD_ALIGN_PARAGRAPH.JUSTIFY

        if kind == "bullet_dash":
            beri_bullet(par, id_dash)
        elif kind == "bullet_dot":
            beri_bullet(par, id_dot)

        for teks, props in p.get("runs", []):
            tambah_run(par, teks, props, 14 if kind == "title" else 12)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def nama_berkas(cfg: KonfigSiaran) -> str:
    """Pola nama contoh: DDMMYY__INISIAL__SESI.docx  (mis. 091126__DEWA__SORE.docx)."""
    ini = re.sub(r"[^A-Za-z]", "", cfg.nama.split()[0] if cfg.nama.split() else "X").upper()[:4] or "X"
    return f"{cfg.tanggal:%d%m%y}__{ini}__{cfg.sesi.upper()}.docx"