# -*- coding: utf-8 -*-
"""
metar_analyzer.py
==================
Modul untuk mengambil, mem-parsing, dan menghitung statistik data METAR
dari BMKG (sumber acuan: https://web-aviation.bmkg.go.id/web/metar_speci.php).

Fitur:
- fetch_metar_bmkg()      -> mencoba mengambil data METAR mentah secara otomatis
                             (best-effort, lihat catatan di bawah).
- parse_metar_batch()     -> mem-parsing teks METAR mentah (multi-baris) menjadi
                             list of dict terstruktur. Mendukung format tempel
                             manual maupun format endpoint lama (tab-separated
                             dengan kolom timestamp).
- compute_statistics()    -> menghitung persentase arah/kecepatan angin, visibility,
                             awan & tinggi dasar awan, serta ada/tidaknya presipitasi.
- detect_hourly_changes() -> mendeteksi perubahan signifikan kondisi cuaca antar jam.

STATUS SUMBER DATA (harap dibaca):
------------------------------------
Endpoint https://aviation.bmkg.go.id/latest/metar.php yang sebelumnya menjadi
andalan modul ini SUDAH DITUTUP oleh BMKG. Satu-satunya sumber resmi yang
tersisa adalah https://web-aviation.bmkg.go.id/web/metar_speci.php, yang
memuat datanya secara dinamis lewat JavaScript (form "Cari"). Endpoint AJAX
persis di balik form tersebut tidak dapat dipastikan tanpa membuka Chrome
DevTools -> Network -> XHR/Fetch saat form disubmit secara langsung di
browser (informasi ini tidak dapat diambil lewat automated fetch).

Karena itu:
- fetch_metar_bmkg() bersifat BEST-EFFORT: mencoba beberapa pola endpoint
  yang umum dipakai (lihat ENDPOINT_CANDIDATES). Bisa berhasil, bisa juga
  gagal jika BMKG mengubah strukturnya.
- Jalur yang DIJAMIN selalu berfungsi adalah "Tempel Data METAR Manual" di
  UI forecast.py: pengguna membuka metar_speci.php, menyalin hasilnya, lalu
  menempelkannya -- diproses secara instan begitu teks berubah, tanpa perlu
  tombol tambahan.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta
from typing import Optional

import requests


# ============================================================
# KONFIGURASI FETCH OTOMATIS
# ============================================================
#
# CATATAN PENTING:
# Endpoint https://aviation.bmkg.go.id/latest/metar.php (yang sebelumnya
# terbukti berfungsi dan dipakai sebagai andalan modul ini) sudah DITUTUP
# oleh BMKG. Halaman resmi yang tersisa,
# https://web-aviation.bmkg.go.id/web/metar_speci.php, memuat datanya secara
# dinamis lewat JavaScript (form "Cari" pada tab Monitoring/Database), dan
# endpoint AJAX persis di baliknya TIDAK bisa dipastikan tanpa membuka
# Chrome DevTools -> tab Network -> XHR/Fetch saat form itu disubmit
# (informasi ini tidak muncul di HTML statis maupun lewat automated fetch).
#
# Fungsi fetch_metar_bmkg() di bawah ini mencoba beberapa pola endpoint yang
# UMUM dipakai (baik di domain lama aviation.bmkg.go.id maupun domain baru
# web-aviation.bmkg.go.id). Jika situs BMKG mengubah strukturnya lagi, fitur
# auto-fetch bisa gagal kapan saja -- karena itu, opsi "Tempel Data METAR
# Manual" di UI dibuat sebagai jalur utama yang PASTI berfungsi (instan,
# tanpa perlu klik ekstra begitu teks ditempel).
#
# Untuk memperbaiki auto-fetch jika berhenti bekerja:
#   1. Buka https://web-aviation.bmkg.go.id/web/metar_speci.php di Chrome.
#   2. Tekan F12 -> tab "Network" -> filter "Fetch/XHR".
#   3. Isi kode ICAO & tanggal pada form, klik "Cari".
#   4. Klik request yang muncul -> catat URL, method (GET/POST), dan payload.
#   5. Tambahkan pola tersebut ke ENDPOINT_CANDIDATES di bawah.

REQUEST_TIMEOUT = 20  # detik

# Setiap kandidat: (base_url, method, builder_fungsi_params_atau_payload)
ENDPOINT_CANDIDATES = [
    # Domain lama (per-bulan, format terbukti berfungsi jika masih aktif)
    {"url": "https://aviation.bmkg.go.id/latest/metar.php", "method": "GET",
     "params": lambda icao, y, m: {"i": icao.lower(), "y": str(y), "m": str(m)}},
    {"url": "https://web-aviation.bmkg.go.id/latest/metar.php", "method": "GET",
     "params": lambda icao, y, m: {"i": icao.lower(), "y": str(y), "m": str(m)}},
    # Domain baru - pola umum nama endpoint proses/ajax PHP
    {"url": "https://web-aviation.bmkg.go.id/web/proses/metar_speci.php", "method": "POST",
     "params": lambda icao, y, m: {"icao": icao, "kode": icao, "station": icao,
                                    "year": str(y), "month": str(m)}},
    {"url": "https://web-aviation.bmkg.go.id/web/ajax/metar_speci.php", "method": "POST",
     "params": lambda icao, y, m: {"icao": icao, "kode": icao, "station": icao,
                                    "year": str(y), "month": str(m)}},
    {"url": "https://web-aviation.bmkg.go.id/web/metar_speci.php", "method": "GET",
     "params": lambda icao, y, m: {"icao": icao, "y": str(y), "m": str(m)}},
]

# Baris data diawali pola tanggal "DD/MM/YYYY HH:MM:SSZ" diikuti tab (format lama).
_LINE_WITH_TIMESTAMP_RE = re.compile(
    r"^(?P<dd>\d{2})/(?P<mm>\d{2})/(?P<yyyy>\d{4})\s+"
    r"(?P<hh>\d{2}):(?P<mi>\d{2}):(?P<ss>\d{2})Z\s*\t"
)

# Baris header bulletin WMO yang menyertai hasil tempel dari metar_speci.php,
# mis. "SAID40 WATO 050000" -- 4-6 huruf/digit kode bulletin, ICAO, lalu
# 6 digit waktu TANPA "Z" di akhir (pembeda dari baris METAR sesungguhnya).
# Baris ini tidak mengandung data cuaca sehingga harus dibuang sebelum parsing.
_WMO_HEADER_RE = re.compile(r"^[A-Z]{4}\d{2}\s+[A-Z]{4}\s+\d{6}\s*$")


class MetarFetchError(Exception):
    """Dilempar bila auto-fetch dari BMKG gagal (semua pola endpoint tidak merespons data valid)."""


def _iter_months(tgl_mulai: date, tgl_akhir: date):
    """Iterasi (tahun, bulan) dari tgl_mulai s.d. tgl_akhir (inklusif), sebulan sekali."""
    tahun, bulan = tgl_mulai.year, tgl_mulai.month
    while (tahun, bulan) <= (tgl_akhir.year, tgl_akhir.month):
        yield tahun, bulan
        if bulan == 12:
            tahun, bulan = tahun + 1, 1
        else:
            bulan += 1


def _looks_like_metar_text(teks: str) -> bool:
    return bool(teks) and bool(re.search(r"\bMETAR\s+[A-Z]{4}\s+\d{6}Z\b", teks))


def _fetch_one_month(icao: str, tahun: int, bulan: int,
                      session: requests.Session) -> Optional[str]:
    """Coba semua kandidat endpoint untuk satu (tahun, bulan); kembalikan teks
    pertama yang terlihat valid sebagai data METAR, atau None jika semua gagal."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Komodo-Forecast-System/1.0",
        "Referer": "https://web-aviation.bmkg.go.id/web/metar_speci.php",
        "X-Requested-With": "XMLHttpRequest",
    }
    for cand in ENDPOINT_CANDIDATES:
        try:
            data = cand["params"](icao, tahun, bulan)
            if cand["method"] == "GET":
                resp = session.get(cand["url"], params=data, headers=headers, timeout=REQUEST_TIMEOUT)
            else:
                resp = session.post(cand["url"], data=data, headers=headers, timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200 or not resp.text.strip():
                continue
            if _looks_like_metar_text(resp.text):
                return resp.text
            try:
                payload = resp.json()
                texts = []
                _collect_strings(payload, texts)
                joined = "\n".join(texts)
                if _looks_like_metar_text(joined):
                    return joined
            except ValueError:
                pass
        except requests.RequestException:
            continue
    return None


def _collect_strings(obj, out: list):
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_strings(v, out)


def fetch_metar_bmkg(icao: str, tgl_mulai: date, tgl_akhir: date,
                      session: Optional[requests.Session] = None) -> str:
    """
    Mencoba mengambil data METAR mentah secara otomatis dari BMKG untuk kode
    ICAO & rentang tanggal tertentu, dengan mencoba beberapa pola endpoint
    (lihat ENDPOINT_CANDIDATES). Jika rentang tanggal melewati beberapa bulan,
    dilakukan satu percobaan per bulan lalu digabungkan.

    Returns
    -------
    str : gabungan teks mentah hasil fetch.

    Raises
    ------
    MetarFetchError : jika seluruh pola endpoint gagal untuk seluruh bulan
                       dalam rentang -- gunakan opsi tempel manual sebagai gantinya.
    """
    sess = session or requests.Session()
    icao_clean = icao.strip().upper()

    hasil_per_bulan = []
    for tahun, bulan in _iter_months(tgl_mulai, tgl_akhir):
        teks = _fetch_one_month(icao_clean, tahun, bulan, sess)
        if teks:
            hasil_per_bulan.append(teks)

    if not hasil_per_bulan:
        raise MetarFetchError(
            f"Auto-fetch gagal untuk '{icao_clean}' pada rentang {tgl_mulai} s.d. "
            f"{tgl_akhir}: semua pola endpoint yang dicoba tidak mengembalikan data "
            f"METAR yang valid (kemungkinan situs BMKG memuat data lewat JavaScript "
            f"yang endpoint-nya berbeda dari yang dicoba modul ini). Silakan gunakan "
            f"opsi 'Tempel Data METAR Manual' di bawah -- salin langsung dari "
            f"https://web-aviation.bmkg.go.id/web/metar_speci.php."
        )

    return "\n".join(hasil_per_bulan)


# ============================================================
# PARSER METAR
# ============================================================

WIND_RE = re.compile(r"\b(?P<dir>\d{3}|VRB)(?P<spd>\d{2,3})(G(?P<gust>\d{2,3}))?(?P<unit>KT|MPS)\b")
VIS_M_RE = re.compile(r"\b(?P<vis>\d{4})\b(?!/)")
VIS_SM_RE = re.compile(r"\b(?P<vis>\d{1,2})SM\b")
CLOUD_RE = re.compile(r"\b(?P<cover>FEW|SCT|BKN|OVC)(?P<height>\d{3})(?P<type>CB|TCU)?\b")
VV_RE = re.compile(r"\bVV(?P<height>\d{3}|///)\b")
WX_RE = re.compile(
    r"\b(?P<intensity>[+-]?)"
    r"(?:"
    r"(?P<desc1>MI|BC|DR|BL|SH|TS|FZ|PR)(?P<phen1>DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)?"
    r"|(?P<phen2>DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)"
    r")\b"
)
TIME_RE = re.compile(r"\b(?P<day>\d{2})(?P<hour>\d{2})(?P<minute>\d{2})Z\b")
STATION_RE = re.compile(r"\b(?P<icao>[A-Z]{4})\b")

# Mengekstrak hanya substring "METAR/SPECI <ICAO> <DDHHMM>Z ... =" dari baris
# yang mungkin memiliki header WMO (SAID40 dst) menempel di depan/belakang.
_CLEAN_METAR_RE = re.compile(
    r"(?:METAR|SPECI)(?:\s+COR)?\s+[A-Z]{4}\s+\d{6}Z.*?=", re.DOTALL
)

# ------------------------------------------------------------
# FORMAT TEMPEL BARU (tabel web-aviation.bmkg.go.id, tab-separated)
# ------------------------------------------------------------
# Contoh (jam berdiri sendiri di baris terpisah, lalu baris tabel):
#   00:00Z
#   2026-12-08<TAB>METAR<TAB>WATO<TAB>SAID40 WATO 080000<TAB>METAR WATO 080000Z ... NOSIG=
# Kolom "METAR" / "WATO" / "SAID40 ..." sengaja TIDAK cocok dengan pola ini
# karena setelah ICAO wajib ada grup waktu DDHHMMZ.
_METAR_BLOCK_RE = re.compile(
    r"\b(?P<type>METAR|SPECI)(?P<cor>\s+COR)?\s+(?P<icao>[A-Z]{4})\s+"
    r"(?P<day>\d{2})(?P<hh>\d{2})(?P<mm>\d{2})Z"
    r"(?P<body>(?:(?!\b(?:METAR|SPECI)\b).)*)",
    re.DOTALL | re.IGNORECASE,
)
_ROW_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
# Header bulletin koreksi, mis. "SAID40 WATO 080030 CCA" (CCA, CCB, ...)
_HEADER_COR_RE = re.compile(r"\b[A-Z]{4}\d{2}\s+[A-Z]{4}\s+\d{6}\s+CC[A-Z]\b", re.IGNORECASE)
_COR_WORD_RE = re.compile(r"\bCOR\b", re.IGNORECASE)

COMPASS_16 = [
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
]


@dataclass
class MetarObservation:
    raw: str
    icao: Optional[str] = None
    waktu: Optional[datetime] = None
    wind_dir: Optional[int] = None          # derajat, None jika VRB atau calm
    wind_is_variable: bool = False
    wind_speed_kt: Optional[float] = None
    wind_gust_kt: Optional[float] = None
    visibility_m: Optional[int] = None
    clouds: list = field(default_factory=list)   # list of dict {cover, height_ft, type}
    lowest_ceiling_ft: Optional[int] = None       # BKN/OVC terendah (ft)
    vv_ft: Optional[int] = None                   # vertical visibility (bila ada)
    weather_codes: list = field(default_factory=list)  # list of dict {intensity, desc, phen}
    has_precip: bool = False
    cavok: bool = False
    is_cor: bool = False                          # True bila laporan koreksi (METAR COR / CCx)


def _to_kt(value: float, unit: str) -> float:
    if unit == "MPS":
        return round(value * 1.94384, 1)
    return value


def parse_metar_line(raw: str, tahun_acuan: Optional[int] = None,
                      bulan_acuan: Optional[int] = None) -> Optional[MetarObservation]:
    """
    Parsing satu baris METAR mentah menjadi MetarObservation.
    `tahun_acuan` / `bulan_acuan` dipakai untuk merekonstruksi tanggal penuh,
    karena group waktu METAR hanya berisi tanggal (DD) & jam (HHMM) UTC.

    Sebelum parsing, baris dibersihkan dari header bulletin WMO (mis. "SAID40
    WATO 032330") yang kadang menempel LANGSUNG di awal ATAU akhir baris yang
    sama dengan teks METAR (tergantung cara data disalin dari halaman BMKG) --
    hanya substring "METAR ... =" / "SPECI ... =" yang dipertahankan.
    """
    line = raw.strip()
    if not line:
        return None

    # Ekstrak hanya bagian "METAR/SPECI <ICAO> <DDHHMM>Z ... =" -- membuang
    # header WMO yang mungkin menempel di depan maupun di belakang baris.
    m_clean = _CLEAN_METAR_RE.search(line.upper())
    if m_clean:
        clean_raw = line[m_clean.start():m_clean.end()]
    else:
        clean_raw = line

    is_cor = bool(re.match(r"^(METAR|SPECI)\s+COR\b", clean_raw.strip().upper()))
    line = re.sub(r"^(METAR|SPECI)\s+(COR\s+)?", "", clean_raw.upper())
    line = line.replace("=", "").strip()

    obs = MetarObservation(raw=clean_raw.strip(), is_cor=is_cor)

    m_station = STATION_RE.search(line)
    if m_station:
        obs.icao = m_station.group("icao")

    m_time = TIME_RE.search(line)
    if m_time and tahun_acuan and bulan_acuan:
        day = int(m_time.group("day"))
        hour = int(m_time.group("hour"))
        minute = int(m_time.group("minute"))
        try:
            obs.waktu = datetime(tahun_acuan, bulan_acuan, day, hour, minute)
        except ValueError:
            obs.waktu = None

    if "CAVOK" in line:
        obs.cavok = True
        obs.visibility_m = 10000  # CAVOK berarti visibility >=10km & tak ada awan signifikan

    m_wind = WIND_RE.search(line)
    if m_wind:
        if m_wind.group("dir") == "VRB":
            obs.wind_is_variable = True
        else:
            obs.wind_dir = int(m_wind.group("dir"))
        spd = float(m_wind.group("spd"))
        obs.wind_speed_kt = _to_kt(spd, m_wind.group("unit"))
        if m_wind.group("gust"):
            obs.wind_gust_kt = _to_kt(float(m_wind.group("gust")), m_wind.group("unit"))

    if not obs.cavok:
        m_vis = VIS_M_RE.search(line)
        if m_vis:
            vis_val = int(m_vis.group("vis"))
            if vis_val == 9999:
                obs.visibility_m = 10000
            else:
                obs.visibility_m = vis_val
        else:
            m_vis_sm = VIS_SM_RE.search(line)
            if m_vis_sm:
                obs.visibility_m = int(round(int(m_vis_sm.group("vis")) * 1609.34))

    for m_cloud in CLOUD_RE.finditer(line):
        height_ft = int(m_cloud.group("height")) * 100
        obs.clouds.append({
            "cover": m_cloud.group("cover"),
            "height_ft": height_ft,
            "type": m_cloud.group("type"),
        })

    m_vv = VV_RE.search(line)
    if m_vv and m_vv.group("height") != "///":
        obs.vv_ft = int(m_vv.group("height")) * 100

    ceilings = [c["height_ft"] for c in obs.clouds if c["cover"] in ("BKN", "OVC")]
    if ceilings:
        obs.lowest_ceiling_ft = min(ceilings)
    elif obs.vv_ft:
        obs.lowest_ceiling_ft = obs.vv_ft

    for m_wx in WX_RE.finditer(line):
        desc = m_wx.group("desc1") or ""
        phen = m_wx.group("phen1") or m_wx.group("phen2") or ""
        if not desc and not phen:
            continue
        obs.weather_codes.append({
            "intensity": m_wx.group("intensity") or "",
            "desc": desc,
            "phen": phen,
        })
        if phen in ("DZ", "RA", "SN", "SG", "IC", "PL", "GR", "GS", "UP") or desc in ("SH", "TS", "FZ"):
            obs.has_precip = True

    return obs


def _nearest_date(row_date: date, day: int) -> Optional[date]:
    """Tanggal dengan hari `day` (dari grup DDHHMMZ) yang paling dekat dengan
    tanggal kolom tabel -- menangani pergantian bulan (mis. kolom 2026-12-01
    memuat METAR 302330Z)."""
    kandidat = []
    for delta_bulan in (-1, 0, 1):
        idx = row_date.year * 12 + (row_date.month - 1) + delta_bulan
        y, m = divmod(idx, 12)
        try:
            kandidat.append(date(y, m + 1, day))
        except ValueError:
            continue
    if not kandidat:
        return None
    return min(kandidat, key=lambda d: abs((d - row_date).days))


def _extract_tabular_records(raw_text: str) -> list:
    """Ekstrak setiap laporan "METAR/SPECI [COR] ICAO DDHHMMZ ... =" dari teks
    tempel, apa pun pembungkusnya (baris jam "00:00Z" yang berdiri sendiri,
    kolom tanggal/jenis/ICAO/header bulletin dipisah TAB, atau METAR polos).

    Returns list of (raw_metar, override_datetime | None, cor_hint: bool).
    """
    teks = raw_text.replace("\r", "\n")
    hasil = []
    pos_akhir_sebelumnya = 0
    for m in _METAR_BLOCK_RE.finditer(teks):
        body = m.group("body")
        if "=" in body:
            potong = m.start("body") + body.index("=") + 1
        else:
            # Tanpa tanda "=": hentikan di akhir baris agar sisa kolom tabel
            # (jam, tanggal baris berikutnya) tidak ikut terbawa.
            potong = m.start("body") + len(body.split("\n", 1)[0])
        raw = re.sub(r"\s+", " ", teks[m.start():potong]).strip()

        # Konteks di depan laporan (kolom tanggal, jenis, header bulletin)
        awal_konteks = max(pos_akhir_sebelumnya, m.start() - 200)
        konteks = teks[awal_konteks:m.start()]
        pos_akhir_sebelumnya = potong

        cor_hint = bool(m.group("cor")) or bool(
            _HEADER_COR_RE.search(konteks) or _COR_WORD_RE.search(konteks)
        )

        override_dt = None
        tgl_baris = _ROW_DATE_RE.findall(konteks)
        if tgl_baris:
            try:
                y, mo, d = (int(x) for x in tgl_baris[-1])
                tgl = _nearest_date(date(y, mo, d), int(m.group("day")))
                if tgl is not None:
                    override_dt = datetime(tgl.year, tgl.month, tgl.day,
                                           int(m.group("hh")), int(m.group("mm")))
            except ValueError:
                override_dt = None
        hasil.append((raw, override_dt, cor_hint))
    return hasil


def _terapkan_pengganti_cor(observations: list) -> list:
    """Laporan COR menggantikan laporan non-COR pada waktu observasi yang SAMA
    (kunci: ICAO + tanggal-jam-menit). Bila ada beberapa COR untuk waktu yang
    sama, yang muncul terakhir di teks yang dipakai. Urutan input dipertahankan."""
    cor_terpilih = {}
    for o in observations:
        if o.is_cor and o.waktu is not None:
            cor_terpilih[(o.icao, o.waktu)] = o
    if not cor_terpilih:
        return observations

    hasil = []
    for o in observations:
        if o.waktu is None:
            hasil.append(o)
            continue
        kunci = (o.icao, o.waktu)
        if kunci in cor_terpilih:
            if o is cor_terpilih[kunci]:
                hasil.append(o)
        else:
            hasil.append(o)
    return hasil


def parse_metar_batch(raw_text: str, tahun_acuan: Optional[int] = None,
                       bulan_acuan: Optional[int] = None,
                       tgl_mulai: Optional[date] = None,
                       tgl_akhir: Optional[date] = None) -> list:
    """
    Parsing teks multi-baris menjadi list[MetarObservation].

    Mendukung 3 format input:
    1. Format lama https://aviation.bmkg.go.id/latest/metar.php (sudah tidak
       aktif per catatan di atas, tapi tetap didukung untuk berjaga-jaga):
       "DD/MM/YYYY HH:MM:SSZ<TAB> SAID40 ICAO DDHHMM<TAB>METAR ICAO DDHHMMZ ...="
       Kolom timestamp di awal baris dipakai langsung sebagai waktu observasi.
    2. Format tempel manual dari web-aviation.bmkg.go.id/web/metar_speci.php:
       baris header bulletin WMO ("SAID40 WATO 050000") berselang-seling
       dengan baris METAR sesungguhnya ("METAR WATO 050000Z ...="). Baris
       header otomatis DIBUANG (tidak dianggap sebagai observasi terpisah);
       hanya baris "METAR ..." yang diparsing, tahun_acuan/bulan_acuan
       dipakai untuk merekonstruksi tanggal penuh dari kode DDHHMMZ.
    3. Format METAR polos tanpa header sama sekali (satu baris = satu
       observasi) — diperlakukan sama seperti format 2.

    Jika tgl_mulai / tgl_akhir diberikan, observasi di luar rentang tanggal
    tersebut akan disaring (berguna karena endpoint resmi selalu mengembalikan
    data satu bulan penuh).
    """
    lines = [l for l in raw_text.splitlines() if l.strip()]

    # Format lama ber-timestamp tetap memakai jalur lama (lihat di bawah).
    ada_format_timestamp = any(_LINE_WITH_TIMESTAMP_RE.match(l.strip()) for l in lines)
    # Format tempel tabel baru / METAR polos ber-"=" / METAR COR.
    parsed_tabular = [] if ada_format_timestamp else _extract_tabular_records(raw_text)

    parsed_raw = []  # list of (raw_metar_text, override_datetime_or_None)
    buffer = ""
    for line in ([] if parsed_tabular else lines):
        stripped = line.strip()

        # Buang baris header bulletin WMO, mis. "SAID40 WATO 050000" atau
        # "SIID60 WADD 050030" -- pola: 4 huruf + 2 digit, spasi, ICAO 4 huruf,
        # spasi, 6 digit waktu (TANPA trailing "Z", berbeda dari baris METAR).
        if _WMO_HEADER_RE.match(stripped):
            continue

        m_ts = _LINE_WITH_TIMESTAMP_RE.match(stripped)
        if m_ts:
            if buffer:
                parsed_raw.append((buffer, None))
                buffer = ""
            cols = stripped.split("\t")
            metar_text = cols[-1].strip() if len(cols) >= 2 else stripped
            override_dt = datetime(
                int(m_ts.group("yyyy")), int(m_ts.group("mm")), int(m_ts.group("dd")),
                int(m_ts.group("hh")), int(m_ts.group("mi")), int(m_ts.group("ss")),
            )
            parsed_raw.append((metar_text, override_dt))
            continue

        upper = stripped.upper()
        starts_new = bool(re.match(r"^(METAR|SPECI)?\s*[A-Z]{4}\s+\d{6}Z", upper))
        if starts_new and buffer:
            parsed_raw.append((buffer, None))
            buffer = stripped
        else:
            buffer = (buffer + " " + stripped).strip()
    if buffer:
        parsed_raw.append((buffer, None))

    if parsed_tabular:
        parsed_records = parsed_tabular
    else:
        parsed_records = [(r, d, False) for r, d in parsed_raw]

    observations = []
    for raw, override_dt, cor_hint in parsed_records:
        obs = parse_metar_line(raw, tahun_acuan, bulan_acuan)
        if not obs:
            continue
        if cor_hint:
            obs.is_cor = True
        if override_dt is not None:
            obs.waktu = override_dt
        if obs.wind_speed_kt is None and obs.visibility_m is None and not obs.waktu:
            continue
        if obs.waktu and tgl_mulai and tgl_akhir:
            if not (tgl_mulai <= obs.waktu.date() <= tgl_akhir):
                continue
        observations.append(obs)

    # COR menggantikan laporan non-COR pada waktu observasi yang sama.
    observations = _terapkan_pengganti_cor(observations)

    observations.sort(key=lambda o: (o.waktu is None, o.waktu))
    return observations


# ============================================================
# KATEGORISASI
# ============================================================

def deg_to_compass16(deg: int) -> str:
    idx = int((deg / 22.5) + 0.5) % 16
    return COMPASS_16[idx]


def kategori_kecepatan_angin(kt: float) -> str:
    if kt < 15:
        return "LEMAH (<15 KT)"
    elif kt < 25:
        return "SEDANG (15-24 KT)"
    elif kt < 35:
        return "KENCANG (25-34 KT)"
    else:
        return "EKSTREM (>=35 KT)"


def kategori_visibility(vis_m: Optional[int]) -> str:
    if vis_m is None:
        return "Tidak Diketahui"
    if vis_m >= 10000:
        return "BAIK (>=10 km)"
    elif vis_m >= 5000:
        return "CUKUP (5-10 km)"
    elif vis_m >= 1500:
        return "MARGINAL (1.5-5 km)"
    else:
        return "BURUK (<1.5 km)"


def kategori_ceiling(ceiling_ft: Optional[int]) -> str:
    if ceiling_ft is None:
        return "CERAH / TAK TERDETEKSI"
    if ceiling_ft < 1500:
        return "RENDAH (<1500 ft)"
    elif ceiling_ft < 3000:
        return "SEDANG (1500-3000 ft)"
    else:
        return "TINGGI (>3000 ft)"


# Urutan tingkat tutupan awan (dipakai untuk deteksi perubahan melewati ambang BKN)
COVER_ORDER = {None: 0, "FEW": 1, "SCT": 2, "BKN": 3, "OVC": 4}
COVER_LABEL = {0: "Cerah (tidak ada awan signifikan)", 1: "FEW (1-2 oktas)",
               2: "SCT (3-4 oktas)", 3: "BKN (5-7 oktas)", 4: "OVC (8 oktas)"}


def max_cover_level(obs: "MetarObservation") -> int:
    """Tingkat tutupan awan TERBANYAK (paling pekat) pada satu observasi.
    0 = cerah, 1 = FEW, 2 = SCT, 3 = BKN, 4 = OVC."""
    if not obs.clouds:
        return 0
    return max(COVER_ORDER.get(c["cover"], 0) for c in obs.clouds)


def wind_rose_degrees(observations: list, bin_deg: int = 30) -> dict:
    """
    Distribusi arah angin dalam PERSEN, dikelompokkan per sektor derajat
    (default 30 derajat -> 12 sektor: 000°, 030°, 060°, ... 330°), lebih
    presisi & lebih mudah dibaca di grafik dibanding label 16-arah-mata-angin.
    Menyertakan kategori CALM (angin tenang) & VRB (arah berubah-ubah).
    """
    bins = {b: 0 for b in range(0, 360, bin_deg)}
    calm = 0
    variable = 0
    total = 0
    for o in observations:
        if o.wind_speed_kt is None:
            continue
        total += 1
        if o.wind_is_variable:
            variable += 1
        elif o.wind_dir is None or o.wind_speed_kt == 0:
            calm += 1
        else:
            b = (int(o.wind_dir) // bin_deg) * bin_deg % 360
            bins[b] += 1

    if total == 0:
        return {}
    hasil = {f"{b:03d}°": round(v / total * 100, 1) for b, v in bins.items()}
    hasil["CALM"] = round(calm / total * 100, 1)
    hasil["VRB"] = round(variable / total * 100, 1)
    return hasil


def circular_diff_deg(a: float, b: float) -> float:
    """Selisih terpendek antara dua arah (derajat), hasil selalu 0-180."""
    d = abs(a - b) % 360
    return min(d, 360 - d)


# ============================================================
# STATISTIK
# ============================================================

def compute_statistics(observations: list) -> dict:
    """
    Menghitung ringkasan statistik dari list[MetarObservation]:
    - distribusi arah angin (16 arah mata angin) dalam persen
    - distribusi kategori kecepatan angin dalam persen
    - rata-rata & maksimum kecepatan angin (KT)
    - distribusi kategori visibility dalam persen
    - distribusi kategori cover awan (FEW/SCT/BKN/OVC) dalam persen kemunculan
    - distribusi kategori tinggi dasar awan (ceiling) dalam persen
    - persentase observasi dengan presipitasi
    - jumlah total observasi valid
    """
    n = len(observations)
    if n == 0:
        return {"total_observasi": 0}

    # --- Angin ---
    dir_counts = {c: 0 for c in COMPASS_16}
    calm_count = 0
    variable_count = 0
    speed_values = []
    speed_cat_counts = {}
    gust_count = 0
    obs_max_speed = None
    obs_max_speed_waktu = None
    for o in observations:
        if o.wind_speed_kt is not None:
            speed_values.append(o.wind_speed_kt)
            cat = kategori_kecepatan_angin(o.wind_speed_kt)
            speed_cat_counts[cat] = speed_cat_counts.get(cat, 0) + 1
            if obs_max_speed is None or o.wind_speed_kt > obs_max_speed:
                obs_max_speed = o.wind_speed_kt
                obs_max_speed_waktu = o.waktu
        if o.wind_gust_kt is not None:
            gust_count += 1
        if o.wind_is_variable:
            variable_count += 1
        elif o.wind_dir is not None:
            if o.wind_speed_kt == 0:
                calm_count += 1
            else:
                dir_counts[deg_to_compass16(o.wind_dir)] += 1
        elif o.wind_speed_kt == 0:
            calm_count += 1

    total_arah = sum(dir_counts.values()) + calm_count + variable_count
    wind_dir_pct = {
        k: round(v / total_arah * 100, 1) if total_arah else 0.0
        for k, v in dir_counts.items()
    }
    wind_dir_pct["CALM"] = round(calm_count / total_arah * 100, 1) if total_arah else 0.0
    wind_dir_pct["VRB"] = round(variable_count / total_arah * 100, 1) if total_arah else 0.0

    speed_cat_pct = {
        k: round(v / len(speed_values) * 100, 1) for k, v in speed_cat_counts.items()
    } if speed_values else {}

    # --- Visibility ---
    vis_cat_counts = {}
    vis_min = None
    vis_min_waktu = None
    for o in observations:
        cat = kategori_visibility(o.visibility_m)
        vis_cat_counts[cat] = vis_cat_counts.get(cat, 0) + 1
        if o.visibility_m is not None and (vis_min is None or o.visibility_m < vis_min):
            vis_min = o.visibility_m
            vis_min_waktu = o.waktu
    vis_cat_pct = {k: round(v / n * 100, 1) for k, v in vis_cat_counts.items()}

    # --- Awan (cover) ---
    cloud_cover_counts = {"FEW": 0, "SCT": 0, "BKN": 0, "OVC": 0}
    obs_dengan_awan = 0
    for o in observations:
        seen_covers = set()
        for c in o.clouds:
            seen_covers.add(c["cover"])
        for cov in seen_covers:
            cloud_cover_counts[cov] += 1
        if o.clouds:
            obs_dengan_awan += 1
    cloud_cover_pct = {k: round(v / n * 100, 1) for k, v in cloud_cover_counts.items()}
    persentase_cerah = round((n - obs_dengan_awan) / n * 100, 1)

    # --- Ceiling (tinggi dasar awan terendah BKN/OVC) ---
    ceiling_cat_counts = {}
    ceiling_min = None
    ceiling_min_waktu = None
    for o in observations:
        cat = kategori_ceiling(o.lowest_ceiling_ft)
        ceiling_cat_counts[cat] = ceiling_cat_counts.get(cat, 0) + 1
        if o.lowest_ceiling_ft is not None and (ceiling_min is None or o.lowest_ceiling_ft < ceiling_min):
            ceiling_min = o.lowest_ceiling_ft
            ceiling_min_waktu = o.waktu
    ceiling_cat_pct = {k: round(v / n * 100, 1) for k, v in ceiling_cat_counts.items()}

    # --- Presipitasi ---
    precip_count = sum(1 for o in observations if o.has_precip)
    precip_pct = round(precip_count / n * 100, 1)

    return {
        "total_observasi": n,
        "wind_dir_pct": wind_dir_pct,
        "wind_rose_deg": wind_rose_degrees(observations),
        "wind_speed_avg_kt": round(statistics.mean(speed_values), 1) if speed_values else None,
        "wind_speed_max_kt": round(max(speed_values), 1) if speed_values else None,
        "wind_speed_max_waktu": obs_max_speed_waktu,
        "wind_speed_cat_pct": speed_cat_pct,
        "gust_count": gust_count,
        "gust_pct": round(gust_count / n * 100, 1),
        "visibility_cat_pct": vis_cat_pct,
        "visibility_min_m": vis_min,
        "visibility_min_waktu": vis_min_waktu,
        "cloud_cover_pct": cloud_cover_pct,
        "persentase_cerah": persentase_cerah,
        "ceiling_cat_pct": ceiling_cat_pct,
        "ceiling_min_ft": ceiling_min,
        "ceiling_min_waktu": ceiling_min_waktu,
        "precip_pct": precip_pct,
        "precip_count": precip_count,
    }


# ============================================================
# DETEKSI PERUBAHAN PER JAM (bahan pertimbangan penyusunan TAF)
# ============================================================

WIND_SPEED_THRESHOLDS = (10, 15, 20)  # KT — ambang yang lazim dipakai kriteria perubahan signifikan


def detect_hourly_changes(observations: list,
                           threshold_wind_dir_deg: float = 60.0,
                           threshold_vis_drop_m: int = 3000,
                           wind_speed_thresholds=WIND_SPEED_THRESHOLDS) -> list:
    """
    Membandingkan observasi berurutan (diasumsikan sudah terurut waktu) dan
    menandai jam-jam dengan perubahan signifikan -- kriteria disusun sebagai
    bahan pertimbangan penyusunan TAF:

    - Perubahan ARAH angin >= threshold_wind_dir_deg (default 60°)
    - Kecepatan angin MELEWATI ambang 10 / 15 / 20 KT (naik ATAU turun
      melintasi ambang tsb, bukan sekadar delta)
    - GUST mulai terdeteksi (sebelumnya tidak ada gust, lalu muncul)
    - Penurunan VISIBILITY >= threshold_vis_drop_m
    - Tinggi dasar awan (CEILING) naik ATAU turun kategori
      (RENDAH <1500 ft / SEDANG 1500-3000 ft / TINGGI >3000 ft / CERAH)
    - Tutupan awan berubah MELEWATI ambang BKN (dari <BKN ke >=BKN atau
      sebaliknya) -- relevan karena BKN/OVC dianggap "ceiling" dalam TAF
    - Presipitasi mulai / berhenti

    Returns
    -------
    list[dict] : setiap dict berisi waktu, jenis perubahan, deskripsi, dan
                 level kepentingan ("tinggi"/"sedang") untuk penekanan visual.
    """
    events = []
    valid_obs = [o for o in observations if o.waktu is not None]
    valid_obs.sort(key=lambda o: o.waktu)

    urutan_ceiling = ["CERAH / TAK TERDETEKSI", "TINGGI (>3000 ft)",
                      "SEDANG (1500-3000 ft)", "RENDAH (<1500 ft)"]

    for prev, curr in zip(valid_obs, valid_obs[1:]):
        waktu_label = curr.waktu.strftime("%d-%m-%Y %H:%M UTC")

        # --- 1. Perubahan arah angin > threshold ---
        if (not prev.wind_is_variable and not curr.wind_is_variable
                and prev.wind_dir is not None and curr.wind_dir is not None):
            selisih = circular_diff_deg(prev.wind_dir, curr.wind_dir)
            if selisih >= threshold_wind_dir_deg:
                events.append({
                    "waktu": waktu_label,
                    "jenis": "🧭 Perubahan Arah Angin",
                    "deskripsi": f"Arah angin berubah {selisih:.0f}° "
                                 f"({prev.wind_dir:03d}° -> {curr.wind_dir:03d}°)",
                    "level": "tinggi" if selisih >= 90 else "sedang",
                })

        # --- 2. Kecepatan angin melewati ambang 10/15/20 KT ---
        if prev.wind_speed_kt is not None and curr.wind_speed_kt is not None:
            for T in wind_speed_thresholds:
                naik = prev.wind_speed_kt < T <= curr.wind_speed_kt
                turun = prev.wind_speed_kt >= T > curr.wind_speed_kt
                if naik or turun:
                    arah = "meningkat melewati" if naik else "menurun melewati"
                    events.append({
                        "waktu": waktu_label,
                        "jenis": "💨 Ambang Kecepatan Angin",
                        "deskripsi": f"Kecepatan angin {arah} {T} KT "
                                     f"({prev.wind_speed_kt:.0f} -> {curr.wind_speed_kt:.0f} KT)",
                        "level": "tinggi" if T >= 15 else "sedang",
                    })

        # --- 3. Gust mulai terdeteksi ---
        if prev.wind_gust_kt is None and curr.wind_gust_kt is not None:
            events.append({
                "waktu": waktu_label,
                "jenis": "🌬️ Gust Terdeteksi",
                "deskripsi": f"Hembusan (gust) mulai terdeteksi: {curr.wind_gust_kt:.0f} KT",
                "level": "tinggi",
            })

        # --- 4. Penurunan visibility ---
        if prev.visibility_m is not None and curr.visibility_m is not None:
            delta_vis = curr.visibility_m - prev.visibility_m
            if delta_vis <= -threshold_vis_drop_m:
                events.append({
                    "waktu": waktu_label,
                    "jenis": "👁️ Penurunan Visibility",
                    "deskripsi": f"Visibility turun dari {prev.visibility_m} m "
                                 f"menjadi {curr.visibility_m} m",
                    "level": "tinggi" if curr.visibility_m < 1500 else "sedang",
                })

        # --- 5. Perubahan kategori ceiling (naik ATAU turun) ---
        cat_prev = kategori_ceiling(prev.lowest_ceiling_ft)
        cat_curr = kategori_ceiling(curr.lowest_ceiling_ft)
        if cat_prev != cat_curr:
            try:
                idx_prev, idx_curr = urutan_ceiling.index(cat_prev), urutan_ceiling.index(cat_curr)
                if idx_curr > idx_prev:
                    events.append({
                        "waktu": waktu_label,
                        "jenis": "☁️ Penurunan Ceiling",
                        "deskripsi": f"Dasar awan TURUN dari '{cat_prev}' menjadi '{cat_curr}'",
                        "level": "tinggi" if "RENDAH" in cat_curr else "sedang",
                    })
                else:
                    events.append({
                        "waktu": waktu_label,
                        "jenis": "☁️ Kenaikan Ceiling",
                        "deskripsi": f"Dasar awan NAIK dari '{cat_prev}' menjadi '{cat_curr}'",
                        "level": "sedang",
                    })
            except ValueError:
                pass

        # --- 6. Tutupan awan melewati ambang BKN ---
        lvl_prev, lvl_curr = max_cover_level(prev), max_cover_level(curr)
        if lvl_prev != lvl_curr:
            ambang_bkn = COVER_ORDER["BKN"]
            melewati_naik = lvl_prev < ambang_bkn <= lvl_curr
            melewati_turun = lvl_prev >= ambang_bkn > lvl_curr
            if melewati_naik or melewati_turun:
                arah = "bertambah" if melewati_naik else "berkurang"
                events.append({
                    "waktu": waktu_label,
                    "jenis": "☁️ Tutupan Awan Melewati BKN",
                    "deskripsi": f"Jumlah awan {arah} melewati ambang BKN "
                                 f"({COVER_LABEL[lvl_prev]} -> {COVER_LABEL[lvl_curr]})",
                    "level": "tinggi" if melewati_naik else "sedang",
                })

        # --- 7. Presipitasi mulai / berhenti ---
        if prev.has_precip != curr.has_precip:
            if curr.has_precip:
                kode = ", ".join(f"{w['intensity']}{w['desc']}{w['phen']}" for w in curr.weather_codes)
                events.append({
                    "waktu": waktu_label,
                    "jenis": "🌧️ Mulai Presipitasi",
                    "deskripsi": f"Presipitasi terdeteksi ({kode})",
                    "level": "tinggi",
                })
            else:
                events.append({
                    "waktu": waktu_label,
                    "jenis": "🌧️ Presipitasi Berhenti",
                    "deskripsi": "Presipitasi tidak lagi terdeteksi",
                    "level": "sedang",
                })

    return events


def summarize_for_taf(observations: list, stats: dict, events: list) -> dict:
    """
    Menyusun ringkasan siap-pakai sebagai bahan pertimbangan penyusunan TAF:
    - titik waktu ekstrem (angin maksimum, visibility minimum, ceiling minimum)
    - jumlah kejadian perubahan signifikan per kategori
    - daftar kejadian dengan level kepentingan "tinggi" (prioritas utama)
    """
    n = len(observations)
    if n == 0:
        return {}

    fmt = lambda dt: dt.strftime("%d-%m-%Y %H:%M UTC") if dt else "-"

    jumlah_per_jenis = {}
    for e in events:
        jumlah_per_jenis[e["jenis"]] = jumlah_per_jenis.get(e["jenis"], 0) + 1

    kejadian_prioritas = [e for e in events if e.get("level") == "tinggi"]

    return {
        "periode": f"{fmt(observations[0].waktu)} s.d. {fmt(observations[-1].waktu)}",
        "total_observasi": n,
        "total_kejadian_signifikan": len(events),
        "total_kejadian_prioritas_tinggi": len(kejadian_prioritas),
        "jumlah_per_jenis": jumlah_per_jenis,
        "waktu_angin_maksimum": fmt(stats.get("wind_speed_max_waktu")),
        "angin_maksimum_kt": stats.get("wind_speed_max_kt"),
        "waktu_visibility_minimum": fmt(stats.get("visibility_min_waktu")),
        "visibility_minimum_m": stats.get("visibility_min_m"),
        "waktu_ceiling_minimum": fmt(stats.get("ceiling_min_waktu")),
        "ceiling_minimum_ft": stats.get("ceiling_min_ft"),
        "persentase_gust": stats.get("gust_pct"),
        "kejadian_prioritas": kejadian_prioritas,
    }


def observations_to_table_rows(observations: list) -> list:
    """Konversi list[MetarObservation] menjadi list[dict] siap ditampilkan st.dataframe.
    Selalu diurutkan ascending berdasarkan waktu (observasi terlama di atas)."""
    urut = sorted(observations, key=lambda o: (o.waktu is None, o.waktu))
    rows = []
    for o in urut:
        clouds_str = ", ".join(
            f"{c['cover']}{c['height_ft']//100:03d}{c['type'] or ''}" for c in o.clouds
        ) or "-"
        wx_str = ", ".join(
            f"{w['intensity']}{w['desc']}{w['phen']}" for w in o.weather_codes
        ) or "-"
        rows.append({
            "Waktu (UTC)": o.waktu.strftime("%d-%m-%Y %H:%M") if o.waktu else "-",
            "Raw METAR": o.raw,
            "Arah Angin": "VRB" if o.wind_is_variable else (f"{o.wind_dir:03d}°" if o.wind_dir is not None else "-"),
            "Kec. Angin (KT)": o.wind_speed_kt if o.wind_speed_kt is not None else "-",
            "Gust (KT)": o.wind_gust_kt if o.wind_gust_kt is not None else "-",
            "Visibility (m)": o.visibility_m if o.visibility_m is not None else "-",
            "Awan": clouds_str,
            "Cuaca": wx_str,
        })
    return rows


# ============================================================
# VISUALISASI (matplotlib) — dipanggil dari forecast.py via st.pyplot()
# ============================================================

import matplotlib
matplotlib.use("Agg")  # backend non-GUI, aman untuk server Streamlit
import matplotlib.pyplot as plt
import numpy as np

_PALETTE = {
    "biru": "#2563eb", "biru_muda": "#60a5fa", "hijau": "#16a34a",
    "kuning": "#eab308", "oranye": "#f97316", "merah": "#dc2626",
    "abu": "#94a3b8", "ungu": "#7c3aed",
}


def _style_axes(ax):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#cbd5e1")
    ax.spines["bottom"].set_color("#cbd5e1")
    ax.tick_params(colors="#475569", labelsize=9)
    ax.grid(axis="y", color="#e2e8f0", linewidth=0.8, zorder=0)
    ax.set_axisbelow(True)


def plot_wind_rose(wind_rose_deg: dict):
    """Wind rose (mawar angin) polar chart berlabel derajat -- lebih menarik &
    presisi dibanding bar chart 16-arah-mata-angin biasa."""
    sektor_labels = [k for k in wind_rose_deg.keys() if k not in ("CALM", "VRB")]
    sektor_labels.sort(key=lambda s: int(s.replace("°", "")))
    nilai = [wind_rose_deg[k] for k in sektor_labels]
    n_sektor = len(sektor_labels)
    theta = np.linspace(0, 2 * np.pi, n_sektor, endpoint=False)
    theta = (np.pi / 2 - theta) % (2 * np.pi)  # 0° = utara (atas), searah jarum jam

    fig = plt.figure(figsize=(5.2, 5.2), facecolor="none")
    ax = fig.add_subplot(111, projection="polar", facecolor="none")
    ax.set_theta_zero_location("N")
    ax.set_theta_direction(-1)
    width = (2 * np.pi / n_sektor) * 0.9

    warna = plt.cm.Blues(np.interp(nilai, (min(nilai) if nilai else 0, max(nilai) if nilai else 1), (0.35, 0.95)))
    bars = ax.bar(np.deg2rad([int(s.replace("°", "")) for s in sektor_labels]), nilai,
                   width=width, color=warna, edgecolor="white", linewidth=1.2, zorder=3)

    ax.set_xticks(np.deg2rad(range(0, 360, 30)))
    ax.set_xticklabels([f"{d}°" for d in range(0, 360, 30)], fontsize=9, color="#334155")
    ax.set_ylim(0, max(nilai) * 1.25 if nilai and max(nilai) > 0 else 10)
    ax.tick_params(axis="y", labelsize=8, colors="#64748b")
    ax.grid(color="#e2e8f0", linewidth=0.8)
    ax.set_title("", pad=15)

    calm = wind_rose_deg.get("CALM", 0)
    vrb = wind_rose_deg.get("VRB", 0)
    fig.text(0.02, 0.02, f"Calm: {calm:.1f}%   |   Variable: {vrb:.1f}%",
              fontsize=9, color="#64748b")
    fig.tight_layout()
    return fig


def plot_horizontal_bar(data: dict, warna_map: Optional[dict] = None, xlabel: str = "Persentase (%)"):
    """Bar chart horizontal dengan warna kustom per kategori -- untuk kecepatan
    angin, visibility, ceiling, dsb."""
    labels = list(data.keys())
    nilai = list(data.values())
    default_colors = plt.cm.Blues(np.linspace(0.45, 0.9, len(labels)))
    colors = [warna_map.get(l, default_colors[i]) if warna_map else default_colors[i]
              for i, l in enumerate(labels)]

    fig, ax = plt.subplots(figsize=(6.5, max(1.8, 0.55 * len(labels))), facecolor="none")
    ax.set_facecolor("none")
    y_pos = np.arange(len(labels))
    bars = ax.barh(y_pos, nilai, color=colors, edgecolor="white", height=0.62, zorder=3)
    ax.set_yticks(y_pos)
    ax.set_yticklabels(labels, fontsize=9.5, color="#334155")
    ax.invert_yaxis()
    ax.set_xlabel(xlabel, fontsize=9, color="#64748b")
    ax.set_xlim(0, max(nilai) * 1.2 if nilai and max(nilai) > 0 else 10)
    _style_axes(ax)

    for bar, val in zip(bars, nilai):
        ax.text(bar.get_width() + (max(nilai) * 0.02 if nilai else 0.2), bar.get_y() + bar.get_height() / 2,
                 f"{val:.1f}%", va="center", fontsize=9, color="#1e293b", fontweight="medium")

    fig.tight_layout()
    return fig


WARNA_KATEGORI_ANGIN = {
    "LEMAH (<15 KT)": _PALETTE["hijau"],
    "SEDANG (15-24 KT)": _PALETTE["kuning"],
    "KENCANG (25-34 KT)": _PALETTE["oranye"],
    "EKSTREM (>=35 KT)": _PALETTE["merah"],
}
WARNA_KATEGORI_VISIBILITY = {
    "BAIK (>=10 km)": _PALETTE["hijau"],
    "CUKUP (5-10 km)": _PALETTE["biru_muda"],
    "MARGINAL (1.5-5 km)": _PALETTE["kuning"],
    "BURUK (<1.5 km)": _PALETTE["merah"],
    "Tidak Diketahui": _PALETTE["abu"],
}
WARNA_KATEGORI_CEILING = {
    "TINGGI (>3000 ft)": _PALETTE["hijau"],
    "SEDANG (1500-3000 ft)": _PALETTE["kuning"],
    "RENDAH (<1500 ft)": _PALETTE["merah"],
    "CERAH / TAK TERDETEKSI": _PALETTE["abu"],
}
WARNA_KATEGORI_AWAN = {
    "FEW": _PALETTE["biru_muda"], "SCT": _PALETTE["biru"],
    "BKN": _PALETTE["oranye"], "OVC": _PALETTE["merah"],
}