# -*- coding: utf-8 -*-
"""
taf_validator.py
================
Validator sandi TAF (Aerodrome Forecast) berdasarkan
SOP/024/DM/X/2025 — "Penyediaan, Penyebaran, dan Verifikasi Aerodrome Forecast (TAF)".

Modul ini murni logika (tanpa Streamlit) sehingga dapat diuji terpisah:

    from taf_validator import validate_taf, StationConfig
    hasil = validate_taf(teks, StationConfig(icao="WATO"))
    hasil.is_valid       # True bila tidak ada kesalahan
    hasil.findings       # daftar temuan (kesalahan / peringatan / saran)

Tingkat temuan
--------------
ERROR   : melanggar ketentuan SOP yang eksplisit  -> TAF dinyatakan BELUM SESUAI
WARNING : menyimpang dari ketentuan/kebiasaan SOP yang perlu ditinjau forecaster
INFO    : saran / catatan; tidak memengaruhi status benar-salah

Catatan batasan (disengaja)
---------------------------
* Validator memeriksa SINTAKS dan KETENTUAN FORMAL SOP. Validator tidak dapat menilai
  apakah prakiraan meteorologinya masuk akal secara fisis.
* Ambang operasional lokal (perubahan runway, komponen crosswind/tailwind, minima
  aerodrome) ditetapkan stasiun bersama pengelola navigasi (SOP butir 12.i.1.d dan
  12.i.4.d) sehingga tidak dapat dievaluasi otomatis.
"""
from __future__ import annotations

import copy
import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

ERROR = "error"
WARNING = "warning"
INFO = "info"

INF = float("inf")
VALID_START_HOURS = (0, 6, 12, 18)
MONTH_LENGTHS = (28, 29, 30, 31)

PRECIP = {"DZ", "RA", "SN", "GR", "GS"}
OBSCURATION = {"BR", "FG", "FU", "VA", "DU", "SA", "HZ"}
OTHER_WX = {"PO", "SQ", "FC"}


# ════════════════════════════════════════════════════════════════
# STRUKTUR DATA
# ════════════════════════════════════════════════════════════════
@dataclass
class StationConfig:
    """Parameter stasiun. Default = Stasiun Meteorologi Komodo (WATO), SOP Bagian 22."""
    icao: str = "WATO"
    heading: str = "FTID40"          # T1T2A1A2ii untuk TAC
    validity_hours: int = 24         # 12 / 24 / 30 jam
    vfr_significant: bool = True     # ambang 5000 m & 1500 ft ikut dihitung (SOP 12.i)
    send_hours: Tuple[int, ...] = (23, 5, 11, 17)   # jam kirim UTC (validitas 00/06/12/18)
    send_max_minute: int = 15        # paling lambat 45 menit sebelum validitas


@dataclass
class Finding:
    severity: str
    bagian: str
    pesan: str
    rekomendasi: str = ""
    lokasi: str = ""
    ref: str = ""


@dataclass
class ValidationResult:
    findings: List[Finding] = field(default_factory=list)
    decoded: List[Dict[str, str]] = field(default_factory=list)
    ringkasan: Dict[str, str] = field(default_factory=dict)
    header_saran: str = ""
    normalized: str = ""

    @property
    def errors(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == ERROR]

    @property
    def warnings(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == WARNING]

    @property
    def infos(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == INFO]

    @property
    def is_valid(self) -> bool:
        return bool(self.normalized) and not self.errors


class _Ctx:
    """Pengumpul temuan + baris decode."""

    def __init__(self):
        self.findings: List[Finding] = []
        self.decoded: List[Dict[str, str]] = []

    def add(self, sev, bagian, pesan, rek="", lokasi="", ref=""):
        self.findings.append(Finding(sev, bagian, pesan, rek, lokasi, ref))

    def err(self, bagian, pesan, rek="", lokasi="", ref=""):
        self.add(ERROR, bagian, pesan, rek, lokasi, ref)

    def warn(self, bagian, pesan, rek="", lokasi="", ref=""):
        self.add(WARNING, bagian, pesan, rek, lokasi, ref)

    def info(self, bagian, pesan, rek="", lokasi="", ref=""):
        self.add(INFO, bagian, pesan, rek, lokasi, ref)

    def row(self, bagian, kelompok, makna):
        self.decoded.append({"Bagian": bagian, "Kelompok": kelompok, "Makna": makna})


# ════════════════════════════════════════════════════════════════
# REGEX
# ════════════════════════════════════════════════════════════════
_RE_HEAD1 = re.compile(r"^([A-Z]{2})([A-Z]{2})(\d{2})$")
_RE_BBB = re.compile(r"^([A-Z]{2})([A-Z])$")
_RE_ISSUE = re.compile(r"^(\d{2})(\d{2})(\d{2})Z$")
_RE_VALID = re.compile(r"^(\d{2})(\d{2})/(\d{2})(\d{2})$")
_RE_FM = re.compile(r"^FM(\d{2})(\d{2})(\d{2})$")
_RE_PROB = re.compile(r"^PROB(\d{2})$")
_RE_WIND = re.compile(r"^(\d{3}|VRB)(P?\d{2,3})(?:G(P?\d{2,3}))?(KT|MPS|KMH)?$")
_RE_CLOUD = re.compile(r"^(FEW|SCT|BKN|OVC)(\d{3})(CB|TCU)?$")
_RE_CLOUD_LIKE = re.compile(r"^(FEW|SCT|BKN|OVC)")
_RE_VV = re.compile(r"^VV(\d{3}|///)$")
_RE_TEMP = re.compile(r"^T([XN])(M?\d{2})/(\d{2})(\d{2})Z$")
_RE_WX = re.compile(
    r"^([+-])?(MI|BC|PR|DR|BL|SH|TS|FZ)?"
    r"((?:DZ|RA|SN|GR|GS|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC)*)$"
)


# ════════════════════════════════════════════════════════════════
# KAMUS DECODE (Bahasa Indonesia)
# ════════════════════════════════════════════════════════════════
_DESC_ID = {
    "MI": "dangkal", "BC": "bercak", "PR": "sebagian", "DR": "melayang rendah",
    "BL": "berhembus", "SH": "shower", "TS": "badai guntur", "FZ": "beku",
}
_PHEN_ID = {
    "DZ": "gerimis", "RA": "hujan", "SN": "salju", "GR": "hail", "GS": "hail kecil/butir es",
    "BR": "mist (halimun)", "FG": "kabut (fog)", "FU": "asap", "VA": "abu vulkanik",
    "DU": "debu", "SA": "pasir", "HZ": "haze", "PO": "pusaran debu/pasir",
    "SQ": "squall", "FC": "funnel cloud",
}
_AMT_ID = {
    "FEW": "1–2 oktas", "SCT": "3–4 oktas", "BKN": "5–7 oktas", "OVC": "8 oktas",
}


# ════════════════════════════════════════════════════════════════
# UTILITAS WAKTU
# ════════════════════════════════════════════════════════════════
def _hours_between(d1: int, h1: int, d2: int, h2: int) -> set:
    """Himpunan selisih jam (d1,h1)->(d2,h2). Bulan tidak diketahui sehingga
    pergantian bulan menghasilkan beberapa kandidat (28–31 hari)."""
    base = (d2 - d1) * 24 + (h2 - h1)
    if d2 >= d1:
        return {base}
    return {base + n * 24 for n in MONTH_LENGTHS}


def _rel(sd: int, sh: int, d: int, h: int, dur: int, minute: int = 0) -> Tuple[float, bool]:
    """Offset (jam) sebuah waktu terhadap awal validitas. -> (offset, di_dalam_validitas)."""
    cands = sorted(_hours_between(sd, sh, d, h))
    for c in cands:
        if 0 <= c <= dur:
            return c + minute / 60.0, True
    return cands[0] + minute / 60.0, False


def _dhm_problems(d: int, h: int, m: Optional[int] = None) -> List[str]:
    out = []
    if not 1 <= d <= 31:
        out.append(f"tanggal {d:02d} di luar 01–31")
    if h > 23:
        out.append(f"jam {h:02d} di luar 00–23")
    if m is not None and m > 59:
        out.append(f"menit {m:02d} di luar 00–59")
    return out


def _round_vis_down(v: int) -> int:
    """Pembulatan visibilitas ke bawah sesuai SOP 12.c.2."""
    if v >= 9999:
        return 9999
    if v < 800:
        return v // 50 * 50
    if v <= 5000:
        return v // 100 * 100
    return v // 1000 * 1000


# ════════════════════════════════════════════════════════════════
# KLASIFIKASI TOKEN
# ════════════════════════════════════════════════════════════════
def _parse_wx(tok: str) -> Optional[dict]:
    m = _RE_WX.match(tok)
    if not m:
        return None
    inten, desc, ph = m.groups()
    phen = re.findall(r"..", ph) if ph else []
    if not desc and not phen:
        return None
    return {"tok": tok, "int": inten or "", "desc": desc or "", "phen": phen}


def _is_indicator(tok: str) -> bool:
    return tok in ("BECMG", "TEMPO", "FM") or tok.startswith("PROB") or bool(re.match(r"^FM\d", tok))


def _classify(tok: str) -> Tuple[str, object]:
    if tok == "CAVOK":
        return "cavok", None
    if tok == "NSW":
        return "nsw", None
    if tok == "NSC":
        return "nsc", None
    if tok in ("SKC", "CLR"):
        return "badcloud", tok
    if _RE_VV.match(tok):
        return "vv", tok
    if _RE_CLOUD.match(tok):
        return "cloud", tok
    if _RE_CLOUD_LIKE.match(tok):
        return "badcloud", tok
    if _RE_TEMP.match(tok):
        return "temp", tok
    if re.fullmatch(r"\d{4}", tok):
        return "vis", tok
    mw = _RE_WIND.match(tok)
    if mw:
        d = mw.group(1)
        if not (mw.group(4) is None and d != "VRB" and int(d) > 360):
            return "wind", tok
    wx = _parse_wx(tok)
    if wx:
        return "wx", wx
    return "unknown", tok


def _hint_unknown(tok: str) -> str:
    if re.fullmatch(r"\d{4}/\d{1,3}", tok) or re.fullmatch(r"\d{1,3}", tok):
        return ("Kemungkinan ada spasi di dalam periode waktu. Format periode adalah "
                "YYGG/YeYeGeGe tanpa spasi (contoh 1103/1105).")
    if re.fullmatch(r"\d{5}", tok):
        return "Jika ini visibilitas ≥10 km, tulis 9999 (SOP 12.c.2.d)."
    if tok.startswith("VC"):
        return "Indikator VC (vicinity) tidak terdapat pada Tabel sandi 4678 untuk TAF."
    if tok.endswith("SM") or tok.endswith("KM"):
        return "Visibilitas TAF memakai meter 4 digit (mis. 8000), bukan SM/KM."
    close = difflib.get_close_matches(
        tok, ["BECMG", "TEMPO", "NSW", "NSC", "CAVOK", "PROB30", "PROB40", "NIL", "CNL"], n=1, cutoff=0.7
    )
    if close:
        return f"Apakah maksud Anda {close[0]}?"
    return "Periksa kembali penulisan kelompok ini terhadap format sandi TAF (SOP butir 12)."


# ════════════════════════════════════════════════════════════════
# PEMERIKSAAN UNSUR
# ════════════════════════════════════════════════════════════════
def _speed(x: str) -> Tuple[Optional[int], Optional[str]]:
    if x.startswith("P"):
        if x == "P99":
            return 100, None
        return None, "Setelah indikator P harus 99 (P99KT)."
    if len(x) == 3:
        return int(x), "Kecepatan ≥100 KT dituliskan P99KT."
    return int(x), None


def _check_wind(tok: str, has_ts: bool, ctx: _Ctx, lok: str) -> Optional[dict]:
    m = _RE_WIND.match(tok)
    d, f, g, unit = m.group(1), m.group(2), m.group(3), m.group(4)
    ref = "SOP 12.b"
    if unit is None:
        ctx.err("Angin", f"Kelompok angin '{tok}' tidak memiliki satuan KT.",
                f"Tulis {tok}KT.", lok, ref)
    elif unit != "KT":
        ctx.err("Angin", f"Satuan angin '{unit}' tidak diperbolehkan.",
                "Satuan TAF adalah KT (knots); konversi terlebih dahulu.", lok, ref)

    spd, e1 = _speed(f)
    if e1:
        ctx.err("Angin", f"Kecepatan angin '{f}' salah: {e1}", "Gunakan 2 digit, atau P99KT bila ≥100 KT.", lok, ref)
    gust = None
    if g:
        gust, e2 = _speed(g)
        if e2:
            ctx.err("Angin", f"Kecepatan gust '{g}' salah: {e2}", "Gunakan 2 digit, atau P99 bila ≥100 KT.", lok, ref)
    if spd is None:
        return None

    direction: Optional[int] = None
    if d == "VRB":
        if spd == 0:
            ctx.err("Angin", "VRB00KT tidak valid; angin tenang dituliskan 00000KT.",
                    "Ganti dengan 00000KT.", lok, ref)
        elif spd >= 3 and not has_ts:
            ctx.warn("Angin",
                     f"VRB dengan kecepatan {spd} KT. VRB dipakai bila kecepatan <3 KT, variasi arah ≥180°, "
                     "atau arah tidak dapat diprakirakan (mis. badai guntur).",
                     "Jika arah dominan dapat ditentukan tulis arah 3 digit; bila tidak, pastikan alasan VRB sesuai butir 12.b.2.",
                     lok, ref + ".2")
    else:
        direction = int(d)
        if direction > 360:
            ctx.err("Angin", f"Arah angin {d}° melebihi 360°.", "Arah 001–360 (360 = utara).", lok, ref)
            direction = None
        elif direction == 0 and spd > 0:
            ctx.err("Angin", f"Arah 000 dengan kecepatan {spd} KT tidak valid; 000 hanya untuk 00000KT.",
                    "Gunakan 360 untuk angin utara.", lok, ref)
        elif direction % 10 != 0:
            ctx.warn("Angin", f"Arah angin {direction}° bukan kelipatan 10°.",
                     f"Bulatkan ke 10° terdekat (≈{int(round(direction / 10.0) * 10) % 360 or 360:03d}).", lok, ref)
        if spd == 0 and direction != 0:
            ctx.err("Angin", f"Kecepatan 00 KT dengan arah {d}°; angin tenang dituliskan 00000KT.",
                    "Ganti dengan 00000KT.", lok, ref)
        elif 0 < spd < 3 and direction not in (None, 0) and not has_ts:
            ctx.warn("Angin", f"Kecepatan rata-rata {spd} KT (<3 KT): SOP butir 12.b.2.a mengizinkan sandi VRB.",
                     f"Pertimbangkan VRB{spd:02d}KT.", lok, ref + ".2.a")
        if spd == 0:
            direction = None

    if gust is not None and spd is not None:
        if gust <= spd:
            ctx.err("Angin", f"Gust {gust} KT tidak lebih besar dari kecepatan rata-rata {spd} KT.",
                    "Hapus kelompok G..", lok, ref + ".3")
        elif gust - spd < 10:
            ctx.err("Angin",
                    f"Gust {gust} KT hanya {gust - spd} KT di atas rata-rata {spd} KT. "
                    "Gust disandi bila selisih ≥10 KT.",
                    "Hapus kelompok G.. atau perbaiki nilai gust.", lok, ref + ".3")
    return {"dir": direction, "spd": spd, "gust": gust, "tok": tok}


def _check_vis(tok: str, ctx: _Ctx, lok: str) -> int:
    v = int(tok)
    ref = "SOP 12.c.2"
    if v != _round_vis_down(v):
        ctx.err("Visibilitas",
                f"Visibilitas {tok} tidak sesuai aturan pembulatan.",
                f"Bulatkan ke bawah: {_round_vis_down(v):04d} "
                "(≤800 m kelipatan 50; 800–5000 m kelipatan 100; 5000–9999 m kelipatan 1000; ≥10 km = 9999).",
                lok, ref)
    return v


def _wx_problems(w: dict) -> List[Tuple[str, str, str]]:
    out: List[Tuple[str, str, str]] = []
    inten, desc, phen = w["int"], w["desc"], w["phen"]
    tok = w["tok"]

    def cat(p):
        return "P" if p in PRECIP else "O" if p in OBSCURATION else "X"

    if desc and not phen and desc != "TS":
        out.append((ERROR, f"Descriptor {desc} pada '{tok}' harus diikuti jenis fenomena.",
                    f"Contoh: {desc}RA bila shower hujan." if desc == "SH" else "Lengkapi dengan fenomena yang sesuai Tabel 4678."))
    if desc in ("MI", "BC", "PR") and phen != ["FG"]:
        out.append((ERROR, f"Descriptor {desc} hanya berlaku untuk kabut (FG): {desc}FG.", "Ganti dengan kombinasi yang sesuai Tabel 4678."))
    if desc in ("DR", "BL") and phen and not (len(phen) == 1 and phen[0] in ("DU", "SA")):
        out.append((ERROR, f"Descriptor {desc} hanya berlaku untuk debu (DU) atau pasir (SA).",
                    "Kombinasi yang valid: DRDU, DRSA, BLDU, BLSA."))
    if desc == "SH" and phen and not all(p in ("RA", "SN", "GR", "GS") for p in phen):
        out.append((ERROR, f"Shower (SH) pada '{tok}' hanya dikombinasikan dengan RA/SN/GR/GS.", "Contoh: SHRA."))
    if desc == "TS" and phen and not all(p in ("RA", "SN", "GR", "GS") for p in phen):
        out.append((ERROR, f"Badai guntur (TS) pada '{tok}' hanya dikombinasikan dengan RA/SN/GR/GS.", "Contoh: TSRA, TSGR; atau TS saja."))
    if desc == "FZ" and phen and not (len(phen) == 1 and phen[0] in ("FG", "DZ", "RA")):
        out.append((ERROR, f"Freezing (FZ) hanya berlaku untuk FG, DZ, atau RA: FZFG, FZDZ, FZRA.", "Ganti dengan kombinasi yang valid."))
    if len({cat(p) for p in phen}) > 1:
        out.append((ERROR, f"'{tok}' menggabungkan fenomena berbeda jenis dalam satu kelompok.",
                    "Pisahkan menjadi kelompok cuaca terpisah (maks. 3 kelompok), mis. 'RA BR'."))
    if inten:
        has_p = any(p in PRECIP for p in phen)
        if not has_p and not (inten == "+" and phen == ["FC"]):
            out.append((WARNING, f"Qualifier intensitas '{inten}' pada '{tok}' umumnya hanya untuk presipitasi.",
                        f"Hapus qualifier: {tok.lstrip('+-')}."))
        elif inten == "-" and has_p:
            out.append((WARNING,
                        f"'{tok}' (intensitas ringan). SOP butir 12.d.2.c mendefinisikan cuaca signifikan TAF "
                        "sebagai presipitasi sedang atau lebat; tidak ada qualifier untuk intensitas sedang.",
                        f"Gunakan {tok.lstrip('-')} (sedang) atau +{tok.lstrip('-')} (lebat), atau hapus bila hanya ringan."))
    return out


def _wx_categories(wx_list: List[dict]) -> set:
    cats = set()
    for w in wx_list:
        inten, desc, phen = w["int"], w["desc"], w["phen"]
        precip = [p for p in phen if p in PRECIP]
        if desc == "TS":
            cats.add("badai guntur (TS)")
        if desc == "FZ" and "FG" in phen:
            cats.add("freezing fog")
        if desc == "FZ" and any(p in ("DZ", "RA") for p in phen):
            cats.add("freezing precipitation")
        if precip and desc != "FZ":
            if inten == "+":
                cats.add("presipitasi lebat")
            elif inten == "-":
                cats.add("presipitasi ringan")
            else:
                cats.add("presipitasi sedang")
        if desc == "DR":
            cats.add("low drifting dust/sand")
        if desc == "BL":
            cats.add("blowing dust/sand")
        if "SQ" in phen:
            cats.add("squall")
        if "FC" in phen:
            cats.add("funnel cloud")
    return cats


# ════════════════════════════════════════════════════════════════
# ANALISIS SATU SEGMEN (prakiraan utama / isi kelompok perubahan)
# ════════════════════════════════════════════════════════════════
_RANK = {"wind": 1, "vis": 2, "cavok": 2, "wx": 3, "nsw": 3,
         "cloud": 4, "nsc": 4, "vv": 4, "badcloud": 4, "temp": 5}
_RANK_NAME = {1: "angin", 2: "visibilitas/CAVOK", 3: "cuaca", 4: "awan", 5: "suhu"}


def _new_state() -> dict:
    return {"wind": None, "vis": None, "wx": [], "nsw": False, "cavok": False,
            "layers": [], "nsc": False, "vv": None, "temps": []}


def _analyze_segment(tokens: List[str], kind: str, lok: str, ctx: _Ctx,
                     cfg: StationConfig, validity: Optional[dict]) -> dict:
    """kind: MAIN | BECMG | TEMPO | PROB | FM."""
    st = _new_state()
    sec_name = "Prakiraan utama" if kind == "MAIN" else "Kelompok perubahan"
    pre_wx = [_parse_wx(t) for t in tokens]
    has_ts = any(w and w["desc"] == "TS" for w in pre_wx)

    ranks: List[Tuple[int, str]] = []
    have_wind = have_vis = have_cloud_group = False

    for tok in tokens:
        typ, payload = _classify(tok)
        if typ in _RANK:
            ranks.append((_RANK[typ], tok))

        if typ == "wind":
            if have_wind:
                ctx.err("Angin", f"Kelompok angin ganda ('{tok}').", "Gunakan satu kelompok angin per bagian prakiraan.", lok, "SOP 12.b")
                continue
            have_wind = True
            w = _check_wind(tok, has_ts, ctx, lok)
            st["wind"] = w
            if w:
                dirtxt = "tenang (calm)" if w["spd"] == 0 else (
                    "arah berubah-ubah (VRB)" if w["dir"] is None else f"dari {w['dir']:03d}°")
                spdtxt = "" if w["spd"] == 0 else f", {w['spd']}{'+' if w['spd'] >= 100 else ''} KT"
                gtxt = f", gust {w['gust']} KT" if w["gust"] else ""
                ctx.row(lok, tok, f"Angin {dirtxt}{spdtxt}{gtxt}")
        elif typ == "vis":
            if have_vis:
                ctx.err("Visibilitas", f"Kelompok visibilitas ganda ('{tok}').", "Gunakan satu kelompok VVVV.", lok, "SOP 12.c")
                continue
            have_vis = True
            st["vis"] = _check_vis(tok, ctx, lok)
            v = st["vis"]
            ctx.row(lok, tok, "Visibilitas ≥ 10 km" if v >= 9999 else f"Visibilitas {v} m")
        elif typ == "cavok":
            st["cavok"] = True
            ctx.row(lok, tok, "CAVOK — vis ≥10 km, tidak ada awan <5000 ft/CB/TCU, tidak ada cuaca signifikan")
        elif typ == "nsw":
            st["nsw"] = True
            ctx.row(lok, tok, "Tidak ada lagi cuaca signifikan (NSW)")
        elif typ == "wx":
            for sev, msg, rek in _wx_problems(payload):
                ctx.add(sev, "Cuaca", msg, rek, lok, "SOP 12.d / Tabel 4678")
            st["wx"].append(payload)
            parts = []
            if payload["int"] == "+":
                parts.append("lebat")
            elif payload["int"] == "-":
                parts.append("ringan")
            elif any(p in PRECIP for p in payload["phen"]):
                parts.append("sedang")
            if payload["desc"]:
                parts.append(_DESC_ID[payload["desc"]])
            parts += [_PHEN_ID[p] for p in payload["phen"]]
            ctx.row(lok, tok, "Cuaca: " + " ".join(parts))
        elif typ == "cloud":
            have_cloud_group = True
            m = _RE_CLOUD.match(tok)
            amt, hhh, typ_c = m.group(1), int(m.group(2)), m.group(3) or ""
            st["layers"].append({"amt": amt, "h": hhh * 100, "typ": typ_c, "tok": tok})
            ctx.row(lok, tok, f"Awan {amt} ({_AMT_ID[amt]}) dasar {hhh * 100} ft"
                    + (f", jenis {typ_c}" if typ_c else ""))
        elif typ == "nsc":
            st["nsc"] = True
            have_cloud_group = True
            ctx.row(lok, tok, "Tidak ada awan signifikan operasional (NSC)")
        elif typ == "vv":
            have_cloud_group = True
            h = payload[2:]
            st["vv"] = 0 if h == "///" else int(h) * 100
            ctx.row(lok, tok, "Visibilitas vertikal " + ("tidak tersedia" if h == "///" else f"{int(h) * 100} ft"))
        elif typ == "badcloud":
            have_cloud_group = True
            if tok in ("SKC", "CLR"):
                ctx.err("Awan", f"'{tok}' tidak digunakan pada TAF.",
                        "Gunakan NSC (tidak ada awan signifikan) atau CAVOK bila seluruh syarat CAVOK terpenuhi.", lok, "SOP 12.e.5 / 12.f")
            else:
                ctx.err("Awan", f"Kelompok awan '{tok}' tidak sesuai format NsNsNshshshs.",
                        "Tinggi dasar awan harus 3 digit dalam ratusan kaki, mis. SCT020 (=2000 ft).", lok, "SOP 12.e.2")
        elif typ == "temp":
            if kind != "MAIN":
                ctx.err("Suhu", f"Kelompok suhu '{tok}' hanya boleh pada prakiraan utama, sebelum kelompok perubahan.",
                        "Pindahkan TX/TN ke akhir prakiraan utama.", lok, "SOP 12.g")
            else:
                _check_temp(tok, st, ctx, lok, validity)
        else:  # unknown
            ctx.err("Format", f"Kelompok '{tok}' tidak dikenali.", _hint_unknown(tok), lok, "SOP 12")

    # ── Urutan baku
    prev = None
    for rk, tk in ranks:
        if prev and rk < prev[0]:
            ctx.err("Urutan",
                    f"Urutan salah: '{tk}' ({_RANK_NAME[rk]}) muncul setelah '{prev[1]}' ({_RANK_NAME[prev[0]]}).",
                    "Urutan baku: angin → visibilitas (atau CAVOK) → cuaca → awan → suhu. "
                    "Visibilitas dilaporkan lebih dulu daripada cuaca signifikan.", lok, "SOP 12 / contoh TAF COR")
            break
        prev = (rk, tk) if prev is None or rk >= prev[0] else prev

    # ── CAVOK / NSC / VV / NSW konflik
    if st["cavok"]:
        extra = []
        if st["vis"] is not None:
            extra.append("visibilitas")
        if st["wx"] or st["nsw"]:
            extra.append("cuaca")
        if st["layers"] or st["nsc"] or st["vv"] is not None:
            extra.append("awan")
        if extra:
            ctx.err("CAVOK", f"CAVOK dipakai bersama kelompok {', '.join(extra)}.",
                    "CAVOK menggantikan VVVV, w'w' dan awan; hapus kelompok tersebut atau jangan gunakan CAVOK.", lok, "SOP 12.f")
    if st["nsc"] and (st["layers"] or st["vv"] is not None):
        ctx.err("Awan", "NSC dipakai bersamaan dengan kelompok awan/VV.", "NSC berdiri sendiri bila tidak ada awan signifikan.", lok, "SOP 12.e.5")
    if st["vv"] is not None and st["layers"]:
        ctx.err("Awan", "VV dipakai bersamaan dengan lapisan awan.", "VV menggantikan kelompok awan.", lok, "SOP 12.e.3")
    if st["nsw"] and st["wx"]:
        ctx.err("Cuaca", "NSW dipakai bersamaan dengan kelompok cuaca.", "NSW berarti tidak ada cuaca signifikan; pilih salah satu.", lok, "SOP 12.d.3")
    if st["nsw"] and kind == "MAIN":
        ctx.err("Cuaca", "NSW tidak digunakan pada prakiraan utama.",
                "NSW hanya di kelompok perubahan untuk mengakhiri cuaca signifikan; pada prakiraan utama cukup tidak menulis kelompok cuaca.", lok, "SOP 12.d.3")
    if st["nsw"] and kind == "FM":
        ctx.info("Cuaca", "NSW pada FM tidak diperlukan (FM menggantikan seluruh kondisi sebelumnya).",
                 "Cukup tidak menuliskan kelompok cuaca.", lok, "SOP 12.h.6")
    if len(st["wx"]) > 3:
        ctx.err("Cuaca", f"Terdapat {len(st['wx'])} kelompok cuaca; maksimum 3.",
                "Pilih maksimal tiga fenomena paling signifikan.", lok, "SOP 12.d.2")

    # ── Lapisan awan
    _check_layers(st["layers"], ctx, lok)

    # ── Kelengkapan
    if kind in ("MAIN", "FM"):
        miss = []
        if st["wind"] is None and not have_wind:
            miss.append(("Angin", "kelompok angin dddffKT", "mis. 09008KT"))
        if st["vis"] is None and not st["cavok"]:
            miss.append(("Visibilitas", "kelompok visibilitas VVVV atau CAVOK", "mis. 9999"))
        if not have_cloud_group and not st["cavok"]:
            miss.append(("Awan", "kelompok awan/NSC/VV (atau CAVOK)", "mis. FEW020 atau NSC"))
        for bag, apa, contoh in miss:
            if kind == "MAIN":
                ctx.err(bag, f"Prakiraan utama belum memuat {apa}.",
                        f"Tambahkan {apa} ({contoh}). Kelompok perubahan hanya boleh dipakai setelah seluruh unsur prakiraan utama dijelaskan.",
                        lok, "SOP 12.h.1")
            else:
                ctx.err(bag, f"FM harus memuat uraian lengkap, tetapi {apa} tidak ada.",
                        f"Tambahkan {apa} ({contoh}). FM menggantikan seluruh kondisi sebelumnya.", lok, "SOP 12.h.6")
    else:
        has_any = any([st["wind"], st["vis"] is not None, st["cavok"], st["wx"], st["nsw"],
                       st["layers"], st["nsc"], st["vv"] is not None])
        if not has_any:
            ctx.err("Kelompok Perubahan", f"{kind} tidak diikuti uraian unsur cuaca yang berubah.",
                    "Tuliskan seluruh unsur yang berubah (angin/visibilitas/cuaca/awan).", lok, "SOP 12.h.4")

    # ── Konsistensi cuaca vs visibilitas (SOP butir 21)
    vis_v = 9999 if st["cavok"] else st["vis"]
    if vis_v is not None and st["wx"]:
        for w in st["wx"]:
            ph = w["phen"]
            if "FG" in ph and w["desc"] not in ("MI", "BC", "PR") and vis_v >= 1000:
                ctx.warn("Cuaca", f"FG dengan visibilitas {vis_v} m. Fog menurunkan visibilitas hingga <1000 m (SOP butir 21.2.b).",
                         "Perkecil visibilitas <1000 m atau ganti dengan BR bila 1000–5000 m.", lok, "SOP 21")
            if "BR" in ph and (vis_v < 1000 or vis_v > 5000):
                ctx.warn("Cuaca", f"BR dengan visibilitas {vis_v} m. Mist mengurangi visibilitas pada 1000–5000 m (SOP butir 21.2.a).",
                         "Sesuaikan visibilitas atau jenis fenomena (FG bila <1000 m).", lok, "SOP 21")
            for p in ("HZ", "DU", "SA", "FU"):
                if p in ph and vis_v > 5000:
                    ctx.warn("Cuaca", f"{p} dengan visibilitas {vis_v} m; fenomena ini menurunkan visibilitas hingga ≤5000 m (SOP butir 21.2).",
                             "Sesuaikan visibilitas ≤5000 m atau hapus fenomena.", lok, "SOP 21")

    # ── TS tanpa CB/TCU (saran)
    if any(w["desc"] == "TS" or "TS" in w["phen"] for w in st["wx"]) and st["layers"] \
            and not any(l["typ"] for l in st["layers"]):
        ctx.info("Awan", "Badai guntur (TS) diprakirakan tetapi tidak ada awan CB/TCU.",
                 "Pertimbangkan menambahkan CB (mis. SCT015CB). Awan CB/TCU wajib disertakan bila diprakirakan (SOP 12.e.2.b).", lok, "SOP 12.e")
    return st


def _check_layers(layers: List[dict], ctx: _Ctx, lok: str):
    if not layers:
        return
    ref = "SOP 12.e.2"
    if len(layers) > 4:
        ctx.err("Awan", f"Terdapat {len(layers)} lapisan awan; maksimum 4 (3 lapisan + 1 tambahan CB/TCU).",
                "Kurangi lapisan awan sesuai kriteria Lapisan I–III.", lok, ref)
    prev_h = None
    for l in layers:
        if l["h"] == 0:
            ctx.err("Awan", f"Tinggi dasar awan {l['tok']} bernilai 000.", "Gunakan minimal 001 (100 ft).", lok, ref)
        if prev_h is not None:
            if l["h"] < prev_h:
                ctx.err("Awan", f"Lapisan awan tidak berurutan: {l['tok']} lebih rendah dari lapisan sebelumnya.",
                        "Urutkan dari lapisan terendah ke tertinggi.", lok, ref)
            elif l["h"] == prev_h:
                ctx.warn("Awan", f"Dua lapisan dengan tinggi dasar sama ({l['tok']}).",
                         "Gabungkan; bila CB/TCU, jumlah awan = total dan jenis dilaporkan CB (SOP 12.e.2.e).", lok, "SOP 12.e.2.e")
        prev_h = l["h"]
        if l["h"] > 5000 and not l["typ"]:
            ctx.warn("Awan", f"Lapisan {l['tok']} berada di atas 5000 ft tanpa CB/TCU.",
                     "Prakiraan awan terbatas pada awan <5000 ft (atau di bawah MSA tertinggi) atau CB/TCU; "
                     "gunakan NSC bila tidak ada awan bermakna.", lok, "SOP 12.e.4")
    cb = [l["h"] for l in layers if l["typ"] == "CB"]
    tcu = [l["h"] for l in layers if l["typ"] == "TCU"]
    for h in set(cb) & set(tcu):
        ctx.err("Awan", f"CB dan TCU pada tinggi dasar yang sama ({h} ft).",
                "Laporkan satu kelompok: jumlah total CB+TCU dengan jenis CB.", lok, "SOP 12.e.2.e")
    normal = 0
    for l in layers:
        nxt = normal + 1
        ok = nxt == 1 or (nxt == 2 and l["amt"] in ("SCT", "BKN", "OVC")) or (nxt == 3 and l["amt"] in ("BKN", "OVC"))
        if nxt <= 3 and ok:
            normal += 1
            continue
        if l["typ"]:
            continue   # lapisan tambahan CB/TCU
        if nxt > 3:
            ctx.err("Awan", f"Lapisan {l['tok']} melebihi 3 lapisan.",
                    "Maksimum 3 lapisan; lapisan tambahan hanya untuk CB/TCU.", lok, ref)
        elif nxt == 2:
            ctx.err("Awan", f"Lapisan II ({l['tok']}) harus >2 oktas (SCT/BKN/OVC).",
                    "Hapus lapisan ini atau ubah jumlah awan menjadi SCT/BKN/OVC.", lok, ref + ".c")
        else:
            ctx.err("Awan", f"Lapisan III ({l['tok']}) harus >4 oktas (BKN/OVC).",
                    "Hapus lapisan ini atau ubah jumlah awan menjadi BKN/OVC.", lok, ref + ".c")


def _check_temp(tok: str, st: dict, ctx: _Ctx, lok: str, validity: Optional[dict]):
    m = _RE_TEMP.match(tok)
    kind, tv, d, h = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
    val = -int(tv[1:]) if tv.startswith("M") else int(tv)
    for p in _dhm_problems(d, h):
        ctx.err("Suhu", f"Waktu kelompok {tok}: {p}.", "Periksa YFYFGFGFZ.", lok, "SOP 12.g")
    if tv.startswith("M") and int(tv[1:]) == 0:
        ctx.warn("Suhu", f"'{tv}' (minus nol).", "Tulis 00 tanpa M.", lok, "SOP 12.g.3")
    if validity and validity.get("dur") is not None and not _dhm_problems(d, h):
        _, inside = _rel(validity["sd"], validity["sh"], d, h, validity["dur"])
        if not inside:
            ctx.err("Suhu", f"Waktu {tok} di luar periode validitas TAF.", "Gunakan waktu di dalam validitas.", lok, "SOP 12.g")
    ctx.row(lok, tok, f"Suhu {'maksimum' if kind == 'X' else 'minimum'} {val}°C pada tgl {d:02d} jam {h:02d} UTC")
    st["temps"].append((kind, val))
    ctx.info("Suhu", "Kelompok suhu (TX/TN) hanya digunakan sesuai perjanjian navigasi udara regional.",
             "Pastikan kelompok ini memang diminta untuk bandar udara ini.", lok, "SOP 12.g.1")


# ════════════════════════════════════════════════════════════════
# KRITERIA PERUBAHAN SIGNIFIKAN (SOP 12.i)
# ════════════════════════════════════════════════════════════════
def _merge(base: dict, g: dict, fm: bool) -> dict:
    new = _new_state() if fm else copy.deepcopy(base)
    if g["wind"]:
        new["wind"] = g["wind"]
    if g["cavok"]:
        new.update(cavok=True, vis=9999, wx=[], layers=[], vv=None, nsc=False)
    else:
        new["cavok"] = False
        if g["vis"] is not None:
            new["vis"] = g["vis"]
        if g["nsw"]:
            new["wx"] = []
        elif g["wx"]:
            new["wx"] = g["wx"]
        if g["nsc"]:
            new["layers"], new["vv"] = [], None
        elif g["vv"] is not None:
            new["vv"], new["layers"] = g["vv"], []
        elif g["layers"]:
            new["layers"], new["vv"] = g["layers"], None
    return new


def _eff(st: dict) -> dict:
    vis = 9999 if st["cavok"] else st["vis"]
    hs = [l["h"] for l in st["layers"]]
    bk = [l["h"] for l in st["layers"] if l["amt"] in ("BKN", "OVC")]
    if st["vv"] is not None:
        lowest = ceil = st["vv"]
    else:
        lowest = min(hs) if hs else None
        ceil = min(bk) if bk else None
    return {"vis": vis, "lowest": lowest, "ceil": ceil,
            "cb": any(l["typ"] for l in st["layers"]),
            "cats": _wx_categories(st["wx"]) - {"presipitasi ringan"}}


def _crossed(b, a, thr) -> List[int]:
    b = INF if b is None else b
    a = INF if a is None else a
    return [t for t in thr if (b < t) != (a < t)]


def _significance(prev: dict, new: dict, cfg: StationConfig) -> List[str]:
    reasons: List[str] = []
    pw, nw = prev.get("wind"), new.get("wind")
    if pw and nw:
        if pw["dir"] is not None and nw["dir"] is not None:
            diff = abs(pw["dir"] - nw["dir"])
            diff = min(diff, 360 - diff)
            if diff >= 60 and (pw["spd"] >= 10 or nw["spd"] >= 10):
                reasons.append(f"arah angin berubah {diff}° (≥60°) dengan kecepatan ≥10 KT")
        if abs(pw["spd"] - nw["spd"]) >= 10:
            reasons.append(f"kecepatan angin berubah {abs(pw['spd'] - nw['spd'])} KT (≥10 KT)")
        gp = (pw["gust"] - pw["spd"]) if pw["gust"] else 0
        gn = (nw["gust"] - nw["spd"]) if nw["gust"] else 0
        if abs(gn - gp) >= 10 and max(pw["spd"], nw["spd"]) >= 15:
            reasons.append("variasi gust berubah ≥10 KT dengan kecepatan rata-rata ≥15 KT")
    pe, ne = _eff(prev), _eff(new)
    vthr = [150, 350, 600, 800, 1500, 3000] + ([5000] if cfg.vfr_significant else [])
    if pe["vis"] is not None and ne["vis"] is not None:
        c = _crossed(pe["vis"], ne["vis"], vthr)
        if c:
            reasons.append(f"visibilitas {pe['vis']}→{ne['vis']} m melewati ambang {', '.join(map(str, c))} m")
    chg = pe["cats"] ^ ne["cats"]
    if chg:
        reasons.append("cuaca signifikan berubah: " + ", ".join(sorted(chg)))
    cthr = [100, 200, 500, 1000] + ([1500] if cfg.vfr_significant else [])
    c1 = _crossed(pe["lowest"], ne["lowest"], cthr)
    c2 = _crossed(pe["ceil"], ne["ceil"], cthr)
    if c1 or c2:
        reasons.append("tinggi dasar awan melewati ambang " + ", ".join(map(str, sorted(set(c1 + c2)))) + " ft")
    bp = pe["ceil"] is not None and pe["ceil"] < 1500
    bn = ne["ceil"] is not None and ne["ceil"] < 1500
    if bp != bn:
        reasons.append("tutupan awan di bawah 1500 ft berubah antara NSC/FEW/SCT dan BKN/OVC")
    if pe["cb"] != ne["cb"]:
        reasons.append("awan CB/TCU muncul/hilang (kebiasaan operasional; tidak disebut eksplisit pada SOP)")
    return reasons


# ════════════════════════════════════════════════════════════════
# HEADER
# ════════════════════════════════════════════════════════════════
def _check_header(head: List[str], ttype: str, cfg: StationConfig, ctx: _Ctx) -> Optional[dict]:
    ref = "SOP 14.b–c"
    if not head:
        ctx.err("Header", "Header pengiriman tidak ditemukan di atas sandi TAF.",
                f"Tambahkan baris pertama: {cfg.heading} {cfg.icao} DDHHMM (DDHHMM = tanggal-jam-menit penerbitan UTC).",
                "Header", ref)
        return None
    info = {}
    if len(head) < 3 or len(head) > 4:
        ctx.err("Header", f"Header terdiri dari {len(head)} kelompok; seharusnya T1T2A1A2ii CCCC YYGGgg [BBB].",
                f"Contoh: {cfg.heading} {cfg.icao} 101700", "Header", ref)
    m = _RE_HEAD1.match(head[0])
    if not m:
        ctx.err("Header", f"Kelompok pertama header '{head[0]}' tidak sesuai T1T2A1A2ii.",
                f"Untuk {cfg.icao} gunakan {cfg.heading}.", "Header", ref)
    else:
        t, a = m.group(1), m.group(2)
        if t == "LT":
            ctx.err("Header", "LTID.. adalah heading IWXXM (XML), bukan sandi TAC.",
                    f"Untuk TAC gunakan {cfg.heading}.", "Header", ref)
        elif t != "FT":
            ctx.err("Header", f"T1T2 '{t}' bukan penunjuk TAF.", "T1T2 untuk TAF (TAC) = FT.", "Header", ref)
        if a != "ID":
            ctx.err("Header", f"A1A2 '{a}' bukan penanda Indonesia.", "A1A2 untuk Indonesia = ID.", "Header", ref)
        if head[0] != cfg.heading and t == "FT" and a == "ID":
            ctx.err("Header", f"Nomor seri buletin '{m.group(3)}' tidak sesuai Pembagian Wilayah (Bagian 22).",
                    f"Heading TAF {cfg.icao} adalah {cfg.heading}.", "Header", "SOP 22")
    if len(head) >= 2:
        if not re.fullmatch(r"[A-Z]{4}", head[1]):
            ctx.err("Header", f"Indikator lokasi '{head[1]}' bukan 4 huruf ICAO.", f"Gunakan {cfg.icao}.", "Header", ref)
        else:
            info["cccc"] = head[1]
            if head[1] != cfg.icao:
                ctx.err("Header", f"Indikator lokasi header '{head[1]}' tidak sama dengan stasiun ({cfg.icao}).",
                        f"Ganti menjadi {cfg.icao}.", "Header", ref)
    if len(head) >= 3:
        mt = re.fullmatch(r"(\d{2})(\d{2})(\d{2})", head[2])
        if not mt:
            ctx.err("Header", f"Kelompok waktu header '{head[2]}' harus 6 digit DDHHMM (tanpa huruf Z).",
                    "Contoh: 101700 untuk tanggal 10 jam 17.00 UTC.", "Header", ref)
        else:
            d, h, mi = int(mt.group(1)), int(mt.group(2)), int(mt.group(3))
            for p in _dhm_problems(d, h, mi):
                ctx.err("Header", f"Waktu header {head[2]}: {p}.", "Periksa DDHHMM.", "Header", ref)
            info["ddhhmm"] = head[2]
    if len(head) >= 4:
        bbb = head[3]
        mb = _RE_BBB.match(bbb)
        if not mb or mb.group(1) not in ("AA", "CC", "RR"):
            ctx.err("Header", f"Kelompok BBB '{bbb}' tidak valid.",
                    "BBB: AAx (amandemen), CCx (koreksi), RRx (terlambat); x = A–X.", "Header", "SOP 14.c")
        else:
            info["bbb"] = bbb
    bbb = info.get("bbb", "")
    if ttype == "AMD" and not bbb.startswith("AA"):
        ctx.err("Header", "TAF AMD wajib memakai BBB AAx pada header.",
                "Tambahkan AAA (amandemen pertama), AAB (kedua), dst. di akhir baris header.", "Header", "SOP 14.c.1")
    if ttype == "COR" and not bbb.startswith("CC"):
        ctx.err("Header", "TAF COR wajib memakai BBB CCx pada header.",
                "Tambahkan CCA (koreksi pertama), CCB (kedua), dst. di akhir baris header.", "Header", "SOP 14.c.2")
    if ttype == "TAF" and bbb[:2] in ("AA", "CC"):
        ctx.err("Header", f"BBB {bbb} hanya untuk TAF AMD/TAF COR, tetapi sandi adalah TAF reguler.",
                "Hapus BBB, atau ubah sandi menjadi TAF AMD/TAF COR.", "Header", "SOP 14.c")
    if ttype == "TAF" and bbb.startswith("RR"):
        ctx.info("Header", f"BBB {bbb}: TAF ditandai terlambat.", "", "Header", "SOP 14.c.3")
    return info


# ════════════════════════════════════════════════════════════════
# FUNGSI UTAMA
# ════════════════════════════════════════════════════════════════
def validate_taf(text: str, cfg: Optional[StationConfig] = None) -> ValidationResult:
    cfg = cfg or StationConfig()
    cfg.icao = cfg.icao.strip().upper()
    cfg.heading = cfg.heading.strip().upper()
    ctx = _Ctx()
    res = ValidationResult()

    def finish() -> ValidationResult:
        res.findings = ctx.findings
        res.decoded = ctx.decoded
        return res

    raw = text or ""
    if not raw.strip():
        ctx.err("Format", "Sandi TAF belum diisi.", "Tempel header dan sandi TAF pada kotak input.")
        return finish()
    if raw != raw.upper():
        ctx.info("Format", "Teks mengandung huruf kecil; dikonversi ke huruf kapital untuk pemeriksaan.",
                 "Sandi TAF ditulis dengan huruf kapital.", "", "SOP 12")

    toks = raw.upper().strip().replace("=", " = ").split()
    if "=" not in toks:
        ctx.err("Format", "Sandi TAF tidak diakhiri tanda sama dengan (=).",
                "Tambahkan '=' tepat setelah kelompok terakhir (SOP 15.c.3).", "Penutup", "SOP 15.c.3")
        body = toks
    else:
        idx = toks.index("=")
        body = toks[:idx]
        rest = [t for t in toks[idx + 1:] if t != "="]
        if rest:
            ctx.err("Format", "Ada teks setelah tanda '='. Validator memeriksa satu TAF per proses.",
                    "Pisahkan TAF/buletin lain dan periksa satu per satu.", "Penutup", "SOP 15.c.3")
        if idx != len(toks) - 1 and not rest:
            ctx.warn("Format", "Terdapat lebih dari satu tanda '='.", "Gunakan satu '=' di akhir.", "Penutup")

    if "TAF" not in body:
        ctx.err("Identifikasi", "Kata 'TAF' tidak ditemukan.",
                "Sandi diawali: TAF [AMD|COR] CCCC YYGGggZ ...", "Identifikasi", "SOP 12.a")
        return finish()
    ti = body.index("TAF")
    head, core = body[:ti], body[ti:]
    res.normalized = " ".join(core) + "="

    # ── Identifikasi ───────────────────────────────────────────
    p = 1
    ttype = "TAF"
    if p < len(core) and core[p] in ("AMD", "COR"):
        ttype = core[p]
        p += 1
    cccc = None
    if p < len(core) and re.fullmatch(r"[A-Z]{4}", core[p]) and core[p] not in ("NIL", "BECM"):
        cccc = core[p]
        p += 1
        if cccc != cfg.icao:
            ctx.err("Identifikasi", f"Indikator lokasi '{cccc}' tidak sesuai stasiun ({cfg.icao}).",
                    f"Gunakan {cfg.icao}.", "Identifikasi", "SOP 12.a.2")
    else:
        ctx.err("Identifikasi", "Indikator lokasi ICAO (CCCC) tidak ditemukan setelah TAF/TAF AMD/TAF COR.",
                f"Tulis: TAF {cfg.icao} YYGGggZ ...", "Identifikasi", "SOP 12.a.2")

    issue = None
    if p < len(core):
        mi = _RE_ISSUE.match(core[p])
        if mi:
            issue = tuple(int(mi.group(i)) for i in (1, 2, 3))
            p += 1
        elif re.fullmatch(r"\d{6}", core[p]):
            issue = (int(core[p][:2]), int(core[p][2:4]), int(core[p][4:]))
            ctx.err("Identifikasi", f"Waktu penerbitan '{core[p]}' tidak memakai huruf Z.",
                    f"Tulis {core[p]}Z.", "Identifikasi", "SOP 12.a.3")
            p += 1
        else:
            ctx.err("Identifikasi", f"Kelompok waktu penerbitan YYGGggZ tidak ditemukan (ditemukan '{core[p]}').",
                    "Contoh: 101700Z.", "Identifikasi", "SOP 12.a.3")
    else:
        ctx.err("Identifikasi", "Kelompok waktu penerbitan YYGGggZ tidak ditemukan.", "Contoh: 101700Z.", "Identifikasi", "SOP 12.a.3")
    if issue:
        for pr in _dhm_problems(*issue):
            ctx.err("Identifikasi", f"Waktu penerbitan {issue[0]:02d}{issue[1]:02d}{issue[2]:02d}Z: {pr}.",
                    "Periksa YYGGgg.", "Identifikasi", "SOP 12.a.3")

    # ── Header + konsistensi dengan sandi ──────────────────────
    hinfo = _check_header(head, ttype, cfg, ctx)
    if issue:
        dh = f"{issue[0]:02d}{issue[1]:02d}{issue[2]:02d}"
        bbb_s = ""
        if ttype == "AMD":
            bbb_s = " AAA"
        elif ttype == "COR":
            bbb_s = " CCA"
        res.header_saran = f"{cfg.heading} {cfg.icao} {dh}{bbb_s}\n" + \
            f"TAF{'' if ttype == 'TAF' else ' ' + ttype} {cfg.icao} {dh}Z …="
        if hinfo and hinfo.get("ddhhmm") and hinfo["ddhhmm"] != dh:
            ctx.err("Header", f"Waktu header {hinfo['ddhhmm']} tidak sama dengan waktu penerbitan sandi {dh}Z.",
                    f"Samakan: {cfg.heading} {cfg.icao} {dh}.", "Header", "SOP 14.b")
    if hinfo and hinfo.get("cccc") and cccc and hinfo["cccc"] != cccc:
        ctx.err("Header", f"Lokasi header ({hinfo['cccc']}) berbeda dengan lokasi sandi ({cccc}).",
                "Samakan keduanya.", "Header", "SOP 14.b")

    # ── NIL / validitas / CNL ──────────────────────────────────
    nil = cnl = False
    validity = None
    vm = None
    if p < len(core) and core[p] == "NIL":
        nil = True
        p += 1
        if p < len(core):
            ctx.err("Identifikasi", "TAF NIL tidak boleh diikuti kelompok lain.",
                    f"Bentuk yang benar: TAF {cfg.icao} YYGGggZ NIL=", "Identifikasi", "SOP 12.a.6")
        ctx.row("Identifikasi", "NIL", "TAF tidak tersedia untuk bandar udara ini")
    elif p < len(core):
        vm = _RE_VALID.match(core[p])
        if vm:
            p += 1
        else:
            ctx.err("Validitas", f"Periode validitas Y1Y1G1G1/Y2Y2G2G2 tidak ditemukan (ditemukan '{core[p]}').",
                    "Contoh: 1018/1118 (tanggal 10 jam 18 UTC sampai tanggal 11 jam 18 UTC).", "Validitas", "SOP 12.a.8")
    else:
        ctx.err("Validitas", "Periode validitas Y1Y1G1G1/Y2Y2G2G2 tidak ditemukan.", "Contoh: 1018/1118.", "Validitas", "SOP 12.a.8")

    res.ringkasan = {
        "Jenis": "TAF NIL" if nil else ("TAF" if ttype == "TAF" else f"TAF {ttype}"),
        "Stasiun": cccc or "—",
        "Terbit (UTC)": f"tgl {issue[0]:02d} {issue[1]:02d}.{issue[2]:02d}" if issue else "—",
        "Validitas": "—", "Durasi": "—", "Kelompok perubahan": "0",
    }

    if nil:
        ctx.row("Identifikasi", f"TAF {cccc or ''} …", "TAF NIL")
        return finish()

    if vm:
        sd, sh, ed, eh = (int(vm.group(i)) for i in (1, 2, 3, 4))
        vlbl = f"{sd:02d}{sh:02d}/{ed:02d}{eh:02d}"
        ok = True
        for d_, h_, nm in ((sd, sh, "awal"), (ed, eh, "akhir")):
            if h_ == 24:
                ctx.err("Validitas", f"Jam {nm} validitas 24 tidak dipakai ({vlbl}).",
                        "Bila berakhir tepat 24.00 UTC, tulis tanggal berikutnya dengan jam 00 (SOP 12.h.1 catatan).",
                        "Validitas", "SOP 12.h.1")
                ok = False
            else:
                for pr in _dhm_problems(d_, h_):
                    ctx.err("Validitas", f"Validitas {vlbl}, {nm}: {pr}.", "Periksa Y1Y1G1G1/Y2Y2G2G2.", "Validitas", "SOP 12.a.8")
                    ok = False
        if ok:
            opts = sorted(x for x in _hours_between(sd, sh, ed, eh) if 0 < x <= 48)
            dur = cfg.validity_hours if cfg.validity_hours in opts else (opts[0] if opts else None)
            validity = {"sd": sd, "sh": sh, "ed": ed, "eh": eh, "dur": dur}
            res.ringkasan["Validitas"] = f"{vlbl} UTC"
            res.ringkasan["Durasi"] = f"{dur} jam" if dur else "tidak valid"
            ctx.row("Identifikasi", vlbl, f"Berlaku tgl {sd:02d} {sh:02d}.00 UTC s.d. tgl {ed:02d} {eh:02d}.00 UTC"
                    + (f" ({dur} jam)" if dur else ""))
            if dur is None:
                ctx.err("Validitas", f"Periode {vlbl} tidak menghasilkan durasi yang masuk akal.",
                        f"Durasi TAF {cfg.icao} = {cfg.validity_hours} jam.", "Validitas", "SOP 11.b")
            else:
                _check_validity_rules(ttype, issue, validity, cfg, ctx, vlbl, cnl_next=(p < len(core) and core[p] == "CNL"))

    if p < len(core) and core[p] == "CNL":
        cnl = True
        p += 1
        if p < len(core):
            ctx.err("Identifikasi", "TAF CNL tidak boleh diikuti kelompok lain.",
                    f"Bentuk yang benar: TAF {cfg.icao} YYGGggZ Y1Y1G1G1/Y2Y2G2G2 CNL=", "Identifikasi", "SOP 12.a.7")
        ctx.row("Identifikasi", "CNL", "TAF dibatalkan")
        return finish()

    # ── Prakiraan utama ────────────────────────────────────────
    main_tokens = []
    while p < len(core) and not _is_indicator(core[p]):
        main_tokens.append(core[p])
        p += 1
    main = _analyze_segment(main_tokens, "MAIN", "Prakiraan utama", ctx, cfg, validity)

    # ── Kelompok perubahan ─────────────────────────────────────
    groups = []
    while p < len(core):
        tok = core[p]
        g = {"kind": None, "tok": tok, "period": None, "fm": None, "tokens": [], "prob": None}
        if tok in ("BECMG", "TEMPO"):
            g["kind"] = tok
            p += 1
            p = _take_period(core, p, g, ctx)
        elif tok.startswith("PROB"):
            mp = _RE_PROB.match(tok)
            if not mp:
                ctx.err("Kelompok Perubahan", f"'{tok}' bukan format PROBC2C2.", "Gunakan PROB30 atau PROB40.", tok, "SOP 12.h.7")
                prob = None
            else:
                prob = int(mp.group(1))
                if prob not in (30, 40):
                    ctx.err("Kelompok Perubahan", f"PROB{prob} tidak diperbolehkan.",
                            "Hanya PROB30 / PROB40. Probabilitas <30% tidak digunakan; ≥50% dinyatakan dengan BECMG, TEMPO atau FM.",
                            tok, "SOP 12.h.7.a")
            g["prob"] = prob
            p += 1
            nxt = core[p] if p < len(core) else ""
            if nxt == "TEMPO":
                g["kind"] = "PROB TEMPO"
                p += 1
            elif nxt == "BECMG" or re.match(r"^FM\d*$", nxt):
                ctx.err("Kelompok Perubahan", f"{tok} tidak dapat dikombinasikan dengan {nxt[:5]}.",
                        "PROB hanya berdiri sendiri atau bersama TEMPO (mis. PROB30 TEMPO 1318/1322).", tok, "SOP 12.h.7.c")
                g["kind"] = "PROB"
            else:
                g["kind"] = "PROB"
            p = _take_period(core, p, g, ctx)
        else:  # FM
            mf = _RE_FM.match(tok)
            g["kind"] = "FM"
            p += 1
            if mf:
                g["fm"] = tuple(int(mf.group(i)) for i in (1, 2, 3))
            else:
                ctx.err("Kelompok Perubahan", f"Format FM '{tok}' salah.",
                        "Format FMYYGGgg: 'FM' + tanggal, jam, menit 6 digit tanpa spasi (mis. FM101230).", tok, "SOP 12.h.6")
        while p < len(core) and not _is_indicator(core[p]):
            g["tokens"].append(core[p])
            p += 1
        groups.append(g)

    res.ringkasan["Kelompok perubahan"] = str(len(groups))
    if len(groups) > 5:
        ctx.err("Kelompok Perubahan", f"Terdapat {len(groups)} kelompok perubahan; maksimum 5.",
                "Sederhanakan prakiraan; gunakan FM untuk memecah periode agar tidak terlalu kompleks.",
                "Kelompok perubahan", "SOP 11.l / 12.h.3")

    baseline = main
    intervals = []
    starts = []
    for g in groups:
        k = g["kind"]
        if k == "FM":
            lok = f"FM{''.join(f'{x:02d}' for x in g['fm'])}" if g["fm"] else "FM"
        elif g["period"]:
            a_d, a_h, b_d, b_h = g["period"]
            lok = f"{k} {a_d:02d}{a_h:02d}/{b_d:02d}{b_h:02d}" if k != "PROB" else f"{g['tok']} {a_d:02d}{a_h:02d}/{b_d:02d}{b_h:02d}"
            if k == "PROB TEMPO":
                lok = f"{g['tok']} TEMPO {a_d:02d}{a_h:02d}/{b_d:02d}{b_h:02d}"
        else:
            lok = g["tok"]

        # waktu
        rng = None
        if k == "FM" and g["fm"]:
            d, h, mi = g["fm"]
            probs = _dhm_problems(d, h, mi)
            for pr in probs:
                ctx.err("Kelompok Perubahan", f"{lok}: {pr}.", "Periksa FMYYGGgg.", lok, "SOP 12.h.6")
            if not probs and validity and validity["dur"] is not None:
                off, inside = _rel(validity["sd"], validity["sh"], d, h, validity["dur"], mi)
                if not inside or off >= validity["dur"]:
                    ctx.err("Kelompok Perubahan", f"Waktu {lok} di luar periode validitas TAF.",
                            "Gunakan waktu FM setelah awal dan sebelum akhir validitas.", lok, "SOP 12.h")
                elif off <= 0:
                    ctx.warn("Kelompok Perubahan", f"{lok} bertepatan dengan awal validitas.",
                             "Tuliskan kondisi tersebut sebagai prakiraan utama.", lok, "SOP 12.h.6")
                else:
                    starts.append((off, lok))
        elif g["period"]:
            rng = _check_period(k, lok, g["period"], validity, ctx)
            if rng:
                intervals.append((rng[0], rng[1], lok))
                starts.append((rng[0], lok))

        gst = _analyze_segment(g["tokens"], "PROB" if k.startswith("PROB") else k, lok, ctx, cfg, validity)
        if k in ("BECMG", "TEMPO", "PROB", "PROB TEMPO", "FM"):
            if gst["nsw"] and not baseline["wx"]:
                ctx.warn("Cuaca", "NSW dipakai tetapi tidak ada cuaca signifikan sebelumnya.",
                         "NSW hanya untuk mengakhiri cuaca signifikan (w'w') yang sudah diprakirakan.", lok, "SOP 12.i.3.c")
            if baseline["wind"] or baseline["vis"] is not None or baseline["cavok"]:
                newst = _merge(baseline, gst, fm=(k == "FM"))
                reasons = _significance(baseline, newst, cfg)
                if not reasons:
                    ctx.warn("Kriteria Perubahan",
                             f"{lok}: tidak ada unsur yang memenuhi kriteria perubahan signifikan SOP 12.i "
                             "(angin, visibilitas, cuaca, awan).",
                             "Pertimbangkan menghapus kelompok ini, kecuali melewati ambang operasional lokal "
                             "(runway/crosswind/minima) yang disepakati dengan unit navigasi.", lok, "SOP 12.i")
                else:
                    ctx.info("Kriteria Perubahan", f"{lok} memenuhi kriteria: " + "; ".join(reasons) + ".", "", lok, "SOP 12.i")
                if k in ("BECMG", "FM"):
                    baseline = newst

    # ── Tumpang tindih & urutan
    for i in range(len(intervals)):
        for j in range(i + 1, len(intervals)):
            a1, b1, l1 = intervals[i]
            a2, b2, l2 = intervals[j]
            if max(a1, a2) < min(b1, b2):
                ctx.warn("Kelompok Perubahan", f"Periode {l1} dan {l2} saling tumpang tindih.",
                         "Hindari periode overlapping; rapikan atau gabungkan kelompok.", f"{l1} / {l2}", "SOP 12.h.3")
    for (o1, l1), (o2, l2) in zip(starts, starts[1:]):
        if o2 < o1:
            ctx.info("Kelompok Perubahan", f"{l2} dimulai lebih awal dari {l1}.",
                     "Susun kelompok perubahan secara kronologis (praktik umum Annex 3).", l2, "SOP 12.h")
            break
    return finish()


def _take_period(core: List[str], p: int, g: dict, ctx: _Ctx) -> int:
    kind = g["kind"] or g["tok"]
    if p < len(core):
        mv = _RE_VALID.match(core[p])
        if mv:
            g["period"] = tuple(int(mv.group(i)) for i in (1, 2, 3, 4))
            return p + 1
    nxt = core[p] if p < len(core) else "(tidak ada)"
    ctx.err("Kelompok Perubahan", f"{g['tok']} harus diikuti periode YYGG/YeYeGeGe (ditemukan '{nxt}').",
            "Contoh: BECMG 1103/1105. " + (_hint_unknown(nxt) if nxt != "(tidak ada)" and _classify(nxt)[0] == "unknown" else ""),
            g["tok"], "SOP 12.h.1")
    return p


def _check_period(kind: str, lok: str, period: tuple, validity: Optional[dict], ctx: _Ctx):
    a_d, a_h, b_d, b_h = period
    ok = True
    for d_, h_, nm in ((a_d, a_h, "awal"), (b_d, b_h, "akhir")):
        if h_ == 24:
            ctx.err("Kelompok Perubahan", f"{lok}: jam {nm} 24 tidak dipakai.",
                    "Gunakan jam 00 pada tanggal berikutnya (SOP 12.h.1 catatan).", lok, "SOP 12.h.1")
            ok = False
        else:
            for pr in _dhm_problems(d_, h_):
                ctx.err("Kelompok Perubahan", f"{lok}, {nm}: {pr}.", "Periksa YYGG/YeYeGeGe.", lok, "SOP 12.h")
                ok = False
    if not ok or not validity or validity["dur"] is None:
        return None
    dur = validity["dur"]
    a, ain = _rel(validity["sd"], validity["sh"], a_d, a_h, dur)
    b, bin_ = _rel(validity["sd"], validity["sh"], b_d, b_h, dur)
    if not ain or not bin_:
        ctx.err("Kelompok Perubahan",
                f"{lok} berada di luar periode validitas TAF "
                f"({validity['sd']:02d}{validity['sh']:02d}/{validity['ed']:02d}{validity['eh']:02d}).",
                "Periode kelompok perubahan harus berada di dalam periode validitas TAF.", lok, "SOP 12.h")
        return None
    if b <= a:
        ctx.err("Kelompok Perubahan", f"{lok}: waktu akhir harus setelah waktu awal.", "Perbaiki YYGG/YeYeGeGe.", lok, "SOP 12.h")
        return None
    if kind == "BECMG":
        if b - a < 1 or b - a > 4:
            ctx.err("Kelompok Perubahan", f"Durasi {lok} = {b - a:g} jam; harus 1–4 jam (umumnya 2 jam).",
                    "Perpendek periode BECMG; untuk perubahan yang lebih lama gunakan FM atau BECMG berikutnya.", lok, "SOP 12.h.4")
    return a, b


def _check_validity_rules(ttype, issue, validity, cfg, ctx, vlbl, cnl_next):
    sd, sh, ed, eh, dur = validity["sd"], validity["sh"], validity["ed"], validity["eh"], validity["dur"]
    ref = "SOP 11 / Tabel I"
    # durasi
    if ttype == "TAF" and not cnl_next:
        if dur != cfg.validity_hours:
            ctx.err("Validitas", f"Durasi validitas {dur} jam; TAF {cfg.icao} berlaku {cfg.validity_hours} jam (SOP Bagian 22).",
                    "Contoh 24 jam: 1018/1118. Awal = jam 00/06/12/18 UTC.", "Validitas", "SOP 11.b / 22")
        if sh not in VALID_START_HOURS:
            ctx.err("Validitas", f"Validitas dimulai jam {sh:02d} UTC; TAF reguler dimulai pada 00, 06, 12, atau 18 UTC.",
                    "Gunakan salah satu jam awal sesuai Tabel I, atau gunakan TAF AMD bila ini amandemen.", "Validitas", ref)
        if issue:
            di, hi, mi_ = issue
            if hi not in cfg.send_hours:
                ctx.err("Waktu Terbit", f"TAF reguler terbit jam {hi:02d}.{mi_:02d} UTC. Jadwal terbit: "
                        + ", ".join(f"{x:02d}" for x in sorted(cfg.send_hours)) + " UTC.",
                        "Terbitkan 1 jam sebelum awal validitas (23→00, 05→06, 11→12, 17→18 UTC).", "Waktu terbit", "SOP 11.d–e / 15.c.4")
            else:
                if mi_ > cfg.send_max_minute:
                    ctx.warn("Waktu Terbit",
                             f"TAF terbit jam {hi:02d}.{mi_:02d} UTC; batas paling lambat jam {hi:02d}.{cfg.send_max_minute:02d} UTC "
                             "(45 menit sebelum validitas).",
                             "Bila terlambat, tandai dengan BBB RRx pada header.", "Waktu terbit", "SOP 15.c.4")
                if 1 not in _hours_between(di, hi, sd, sh):
                    ctx.err("Waktu Terbit",
                            f"Awal validitas {sd:02d}{sh:02d} tidak 1 jam setelah jam terbit {hi:02d} UTC.",
                            f"Untuk terbit {hi:02d} UTC, validitas dimulai {(hi + 1) % 24:02d} UTC "
                            + ("pada tanggal berikutnya." if hi == 23 else "pada tanggal yang sama."),
                            "Validitas", "SOP 11.d / Tabel I")
    else:
        if dur > cfg.validity_hours:
            ctx.err("Validitas", f"Durasi {dur} jam melebihi periode TAF ({cfg.validity_hours} jam).",
                    "Periode validitas amandemen/koreksi adalah sisa periode TAF asal (SOP 11.k, 11.n).", "Validitas", "SOP 11.k")
        if eh not in VALID_START_HOURS:
            ctx.warn("Validitas", f"Akhir validitas {ed:02d}{eh:02d} bukan jam 00/06/12/18 UTC.",
                     "Akhir validitas AMD/COR/CNL harus sama dengan akhir TAF asal.", "Validitas", "SOP 11.k")
        if ttype == "AMD" and issue and not cnl_next:
            if all(x < 0 for x in _hours_between(issue[0], issue[1], sd, sh)):
                ctx.warn("Validitas", "Validitas amandemen dimulai sebelum waktu terbit amandemen.",
                         "Awal validitas TAF AMD = waktu mulai berlaku amandemen (sama atau setelah waktu terbit).", "Validitas", "SOP 11.k")
        if ttype == "COR":
            ctx.info("Validitas", "TAF COR harus mencakup sisa periode TAF yang dikoreksi dan hanya memperbaiki penulisan, bukan kondisi meteorologi.",
                     "", "Validitas", "SOP 11.m–n")


# ════════════════════════════════════════════════════════════════
# CONTOH (untuk tombol muat contoh di UI)
# ════════════════════════════════════════════════════════════════
CONTOH_BENAR = (
    "FTID40 WATO 101700\n"
    "TAF WATO 101700Z 1018/1118 12006KT 9999 FEW020\n"
    "BECMG 1021/1023 VRB02KT 8000 BKN012\n"
    "TEMPO 1106/1110 25012G25KT 3000 RA SCT012CB BKN020\n"
    "BECMG 1114/1116 09008KT 9999 SCT020="
)

CONTOH_AMD = (
    "FTID40 WATO 110820 AAA\n"
    "TAF AMD WATO 110820Z 1109/1206 27015G28KT 4000 +TSRA SCT010CB BKN020\n"
    "BECMG 1112/1114 09008KT 9999 NSW SCT020="
)

CONTOH_SALAH = (
    "FTID40 WATO 101730\n"
    "TAF WATO 101700Z 1018/1118 05012KT 8000 SCT020\n"
    "TEMPO 1018/1021 RA 4000 FEW018CB BKN019\n"
    "BECMG 1119/1121 22005KT 4000 HZ\n"
    "BECMG 1101/11 03 VRB02KT 8000 NSW"
)
