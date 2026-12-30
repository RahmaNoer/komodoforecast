"""
maritim_extractor.py
=====================
Ekstraksi data tinggi gelombang dari PDF Prakiraan Cuaca Maritim BMKG.

Diporting dari notebook Colab `Ekstrak_informasi_Maritim.ipynb`.
Perubahan dari versi Colab:
  - Tidak lagi bergantung pada google.colab.drive -> menerima path ATAU
    file-like object (BytesIO) langsung dari st.file_uploader.
  - Fungsi murni (pure function), tidak ada I/O tersembunyi / print,
    sehingga aman dipanggil berulang kali dari Streamlit rerun-loop
    dan mudah di-cache dengan st.cache_data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import IO, Union

import pdfplumber

# ============================================================
# KONSTANTA
# ============================================================
BULAN_MAP = {
    "Januari": 1, "Februari": 2, "Maret": 3, "April": 4,
    "Mei": 5, "Juni": 6, "Juli": 7, "Agustus": 8,
    "September": 9, "Oktober": 10, "November": 11, "Desember": 12,
}
BULAN_ID = {v: k for k, v in BULAN_MAP.items()}

# Konfigurasi default wilayah (bisa dioverride dari UI Streamlit)
DEFAULT_WILAYAH_CONFIG = [
    {
        "nama_wilayah": "Perairan Labuan Bajo",
        "keyword": "Perairan Labuan Bajo",
        "url": "https://maritim.bmkg.go.id/cuaca/perairan/perairan-labuan-bajo",
    },
    {
        "nama_wilayah": "Perairan Taman Nasional Komodo",
        "keyword": "Perairan Taman Nasional Komodo",
        "url": "https://maritim.bmkg.go.id/cuaca/perairan/perairan-taman-nasional-komodo",
    },
    {
        "nama_wilayah": "Selat Sape Bagian Utara",
        "keyword": "Selat Sape Bagian Utara",
        "url": "https://maritim.bmkg.go.id/cuaca/perairan/selat-sape-bagian-utara",
    },
    {
        "nama_wilayah": "Selat Sape Bagian Selatan",
        "keyword": "Selat Sape Bagian Selatan",
        "url": "https://maritim.bmkg.go.id/cuaca/perairan/selat-sape-bagian-selatan",
    },
]

DEFAULT_JUDUL_HEADER = (
    "Prakiraan Cuaca Wilayah Perairan Labuan Bajo, "
    "Taman Nasional Komodo, dan Selat Sape"
)

DEFAULT_HIMBAUAN = """Himbauan Keselamatan:
1. Dihimbau kepada para pengguna jasa transportasi laut, nelayan, dan operator kapal untuk tetap waspada terhadap potensi gelombang sedang serta peningkatan kecepatan angin (gust) yang dapat terjadi sewaktu-waktu.
2. Mengingat karakteristik Perairan Kepulauan Taman Nasional yang memiliki arus cukup kuat, para nakhoda dan nelayan dihimbau untuk memperhatikan Jadwal Pasang Surut yang dapat menyebabkan perubahan kecepatan serta arah arus secara mendadak dan berisiko mempengaruhi stabilitas kapal."""


# ============================================================
# DATA MODEL
# ============================================================
@dataclass
class WilayahResult:
    nama_wilayah: str
    url: str
    wave_data: dict = field(default_factory=dict)  # {date: {"min": float, "max": float}}


class ExtractionError(Exception):
    """Raised when the uploaded file cannot be parsed as a valid BMKG PDF."""


# ============================================================
# HELPERS
# ============================================================
def format_tanggal(dt: datetime) -> str:
    return f"{dt.day} {BULAN_ID[dt.month]} {dt.year}"


def parse_berlaku_date(text: str) -> Union[datetime, None]:
    """Ambil tanggal mulai berlaku dari teks halaman PDF."""
    pattern = r"Berlaku\s+(\d{1,2})\s+(\w+)\s+(\d{4})"
    match = re.search(pattern, text)
    if match:
        day, month_str, year = match.groups()
        month = BULAN_MAP.get(month_str)
        if month:
            return datetime(int(year), month, int(day))
    return None


def format_range(min_val: float, max_val: float) -> str:
    if abs(min_val - max_val) < 0.05:
        return f"{min_val:.1f} meter"
    return f"{min_val:.1f} - {max_val:.1f} meter"


# ============================================================
# CORE EXTRACTION
# ============================================================
def extract_wave_data(pdf_source: Union[str, IO[bytes]], keyword: str):
    """
    Baca semua halaman PDF, cari halaman yang mengandung `keyword` wilayah,
    ekstrak data tinggi gelombang signifikan per tanggal.

    pdf_source: path (str) ATAU file-like object (mis. BytesIO dari
                st.file_uploader). pdfplumber mendukung keduanya secara
                native.

    Returns:
        wave_by_date : dict {date: {"min": float, "max": float}}
        start_date   : datetime tanggal berlaku pertama (atau None)
    """
    wave_by_date: dict = {}
    start_date = None

    # Jika file-like, pastikan pointer di awal (penting karena Streamlit
    # bisa memanggil ulang fungsi ini pada rerun berikutnya)
    if hasattr(pdf_source, "seek"):
        pdf_source.seek(0)

    with pdfplumber.open(pdf_source) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""

            if keyword not in text:
                continue

            if start_date is None:
                start_date = parse_berlaku_date(text)

            lines = text.split("\n")

            idx_tanggal = None
            idx_jam = None
            idx_gelombang = None

            for i, line in enumerate(lines):
                stripped = line.strip()
                if re.match(r"^Tanggal\b", stripped) and idx_tanggal is None:
                    idx_tanggal = i
                if re.match(r"^Jam\b", stripped) and idx_tanggal is not None and idx_jam is None:
                    idx_jam = i
                if "Tinggi Gelombang Signifikan" in line and idx_gelombang is None:
                    idx_gelombang = i

            if idx_tanggal is None or idx_gelombang is None:
                continue

            tanggal_line = lines[idx_tanggal]
            tanggal_matches = re.findall(
                r"(\d{1,2})\s+(Januari|Februari|Maret|April|Mei|Juni|Juli|"
                r"Agustus|September|Oktober|November|Desember)\s+(\d{4})",
                tanggal_line,
            )

            page_dates = []
            for d, m, y in tanggal_matches:
                try:
                    page_dates.append(datetime(int(y), BULAN_MAP[m], int(d)).date())
                except Exception:
                    pass

            if not page_dates:
                continue

            gelombang_line = lines[idx_gelombang]
            if idx_gelombang + 1 < len(lines):
                next_l = lines[idx_gelombang + 1]
                if re.search(r"\d+\.\d+", next_l) and "Arah" not in next_l:
                    gelombang_line += " " + next_l

            wave_values = [
                float(v) for v in re.findall(r"\b(\d+\.\d+)\b", gelombang_line)
                if 0.1 <= float(v) <= 10.0
            ]

            if not wave_values:
                continue

            n = len(page_dates)
            total = len(wave_values)

            dist = None
            if idx_jam is not None:
                jam_line = lines[idx_jam]
                jam_hours = [
                    int(h) for h in re.findall(r"\b(\d{2})\b", jam_line)
                    if 0 <= int(h) <= 23
                ]
                if jam_hours:
                    groups = []
                    count = 0
                    prev = None
                    for h in jam_hours:
                        if prev is not None and h < prev:
                            groups.append(count)
                            count = 0
                        count += 1
                        prev = h
                    groups.append(count)

                    if len(groups) == n and sum(groups) == total:
                        dist = groups

            if dist is None:
                base = total // n
                remainder = total % n
                dist = [base + (1 if i < remainder else 0) for i in range(n)]

            idx = 0
            for i, d in enumerate(page_dates):
                chunk = wave_values[idx: idx + dist[i]]
                if chunk:
                    wave_by_date.setdefault(d, []).extend(chunk)
                idx += dist[i]

    result = {
        d: {"min": min(vals), "max": max(vals)}
        for d, vals in sorted(wave_by_date.items())
    }
    return result, start_date


def process_pdf(pdf_source: Union[str, IO[bytes]], wilayah_config: list[dict]) -> dict:
    """
    Jalankan ekstraksi untuk seluruh wilayah dalam `wilayah_config`.

    Returns dict:
        {
          "results": {nama_wilayah: WilayahResult, ...},
          "global_start": datetime | None,
        }

    Raises ExtractionError jika file bukan PDF yang valid / tidak terbaca.
    """
    try:
        results: dict[str, WilayahResult] = {}
        global_start = None

        for cfg in wilayah_config:
            wave_data, start_date = extract_wave_data(pdf_source, cfg["keyword"])
            results[cfg["nama_wilayah"]] = WilayahResult(
                nama_wilayah=cfg["nama_wilayah"],
                url=cfg["url"],
                wave_data=wave_data,
            )
            if global_start is None and start_date:
                global_start = start_date

        return {"results": results, "global_start": global_start}

    except Exception as exc:  # noqa: BLE001 - surface as domain error for UI
        raise ExtractionError(
            f"Gagal membaca PDF. Pastikan file adalah PDF Prakiraan Cuaca "
            f"Maritim BMKG yang valid. Detail: {exc}"
        ) from exc


def build_wa_message(
    extraction: dict,
    judul_header: str = DEFAULT_JUDUL_HEADER,
    himbauan: str = DEFAULT_HIMBAUAN,
    n_hari: int = 3,
) -> str:
    """Susun pesan WA siap-kirim dari hasil `process_pdf`."""
    from datetime import date, timedelta

    global_start = extraction["global_start"]
    results: dict[str, WilayahResult] = extraction["results"]

    if global_start:
        dates_n = [(global_start + timedelta(days=i)).date() for i in range(n_hari)]
        end_date = global_start + timedelta(days=n_hari)
        berlaku_str = f"Berlaku: {format_tanggal(global_start)} \u2013 {format_tanggal(end_date)}"
    else:
        today = date.today()
        dates_n = [today + timedelta(days=i) for i in range(n_hari)]
        berlaku_str = ""

    lines_out = [judul_header, berlaku_str]

    for nama, res in results.items():
        wave_data = res.wave_data
        lines_out.append(f"\nRingkasan Kondisi Tinggi Gelombang di {nama}")

        for dt in dates_n:
            dt_obj = datetime(dt.year, dt.month, dt.day)
            if dt in wave_data:
                wv = wave_data[dt]
                rng = format_range(wv["min"], wv["max"])
                lines_out.append(f"{format_tanggal(dt_obj)}: Tinggi gelombang berkisar antara {rng}.")
            else:
                lines_out.append(f"{format_tanggal(dt_obj)}: Data tidak tersedia.")

        lines_out.append(f"Informasi prakiraan cuaca selengkapnya untuk {nama}: {res.url}")

    lines_out += ["", himbauan]
    return "\n".join(lines_out)