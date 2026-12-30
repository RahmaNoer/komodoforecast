import streamlit as st
import geopandas as gpd
import re
from generate import generate_image
from generate_adwrng import generate_adwrng
from generate_windshear import (
    generate_windshear, generate_windshear_cnl, LOKASI_OPSI,
    BULAN_INDO as BULAN_INDO_WS, LG_DISTANCE_NM, LG_DISTANCE_KM,
)
import maritim_extractor as maritim
import metar_analyzer as metar
import taf_validator as tafv
import siaran_radio as siaran
import io
import base64
from datetime import datetime, time, timedelta, timezone
import os
import hmac
import config
import json
import pandas as pd

# =========================
# CONFIG
# =========================
st.set_page_config(
    page_title="Komodo Forecast System",
    page_icon="🐊",
    layout="wide",
    initial_sidebar_state="expanded"
)


# =========================
# KONTROL AKSES
# =========================
def wajib_login():
    """Aplikasi ini menghasilkan produk peringatan resmi: tidak boleh terbuka untuk umum."""
    if st.session_state.get("_login_ok"):
        return
    try:
        rahasia = st.secrets["APP_PASSWORD"]
    except Exception:
        rahasia = os.environ.get("APP_PASSWORD")
    if not rahasia:
        st.error("APP_PASSWORD belum diatur pada Secrets. Aplikasi dikunci.")
        st.stop()
    st.title("🔒 Komodo Forecast System")
    sandi = st.text_input("Kata sandi", type="password")
    if sandi:
        if hmac.compare_digest(sandi.encode(), str(rahasia).encode()):
            st.session_state["_login_ok"] = True
            st.rerun()
        st.error("Kata sandi salah.")
    st.stop()


wajib_login()

_hilang = config.aset_hilang()
if _hilang:
    st.error("Berkas aset belum ada di folder assets/: " + ", ".join(_hilang))
    st.stop()

# =========================
# HELPER
# =========================
def get_base64_image(path):
    with open(path, "rb") as img:
        return base64.b64encode(img.read()).decode()

def selisih_jam(t_mulai, t_akhir):
    """Hitung durasi antara dua objek time, return string 'Xj Ym'."""
    menit_mulai = t_mulai.hour * 60 + t_mulai.minute
    menit_akhir = t_akhir.hour * 60 + t_akhir.minute
    delta = menit_akhir - menit_mulai
    if delta <= 0:
        return None
    j, m = divmod(delta, 60)
    if j > 0 and m > 0:
        return f"{j}j {m}m"
    elif j > 0:
        return f"{j} jam"
    else:
        return f"{m} menit"

# ─────────────────────────────────────────────────────────────
# INPUT JAM MANUAL (HH:MM) — dipakai Tab Nowcasting & Tab AD WRNG
# ─────────────────────────────────────────────────────────────
JAM_PLACEHOLDER = "HH:MM"

# 1-2 digit jam, pemisah opsional ( : . spasi - ), 2 digit menit.
_POLA_JAM = re.compile(r"^(\d{1,2})\s*[:.\-\s]?\s*(\d{2})$")


def parse_jam(teks):
    """Ubah ketikan manual forecaster menjadi objek datetime.time.

    Sengaja toleran terhadap gaya ketik yang lazim di ruang operasional
    (semua di bawah ini valid dan menghasilkan 09:45):
        "09:45"   "09.45"   "0945"   "9:45"   "9 45"
    Namun validasi nilainya tetap ketat: jam 00-23, menit 00-59.

    Return: (datetime.time | None, pesan_error | None)
    """
    if teks is None:
        return None, "Jam belum diisi."

    bersih = str(teks).strip()
    if not bersih:
        return None, "Jam belum diisi."

    cocok = _POLA_JAM.match(bersih)
    if not cocok:
        return None, "Format tidak dikenal. Gunakan HH:MM — contoh 09:45 atau 0945."

    jam = int(cocok.group(1))
    menit = int(cocok.group(2))

    if jam > 23:
        return None, f"Jam {jam:02d} di luar rentang 00-23."
    if menit > 59:
        return None, f"Menit {menit:02d} di luar rentang 00-59."

    return time(jam, menit), None


def format_jam(t, pemisah=":"):
    """Objek time -> string. pemisah ':' untuk UI, '.' untuk mesin generate."""
    return t.strftime(f"%H{pemisah}%M")


def _normalisasi_jam(key):
    """Callback on_change: rapikan '945' / '9.45' menjadi '09:45'.

    Ditulis sebagai callback (bukan di badan skrip) karena Streamlit
    melarang perubahan session_state sebuah widget setelah widget itu
    ter-instansiasi pada run yang sama.
    """
    t, _ = parse_jam(st.session_state.get(key, ""))
    if t is not None:
        st.session_state[key] = format_jam(t)


def input_jam_manual(label, key, default="00:00", help_text=None):
    """Kotak isian jam yang diketik manual + validasi inline.

    Return: (datetime.time | None). None berarti isian belum valid,
    pemanggil wajib memblokir aksi lanjutan (mis. tombol Generate).
    """
    if key not in st.session_state:
        st.session_state[key] = default

    st.text_input(
        label,
        key=key,
        max_chars=5,
        placeholder=JAM_PLACEHOLDER,
        help=help_text or "Ketik langsung, contoh 0945 atau 09:45. Otomatis dirapikan.",
        on_change=_normalisasi_jam,
        args=(key,),
    )

    t, err = parse_jam(st.session_state.get(key, ""))
    if err:
        # Pesan error hanya berisi teks statis / angka hasil parsing,
        # tidak pernah meng-echo mentah isian pengguna ke dalam HTML.
        st.markdown(
            f'<div class="jam-error">⚠️ {err}</div>',
            unsafe_allow_html=True,
        )
    return t


def selisih_utc(str_mulai, str_akhir):
    """Durasi antara dua string jam ('HH.MM' atau 'HH:MM').

    Dipertahankan demi kompatibilitas pemanggil lama; logikanya kini
    didelegasikan ke selisih_jam() agar tidak ada rumus ganda.
    """
    t1, _ = parse_jam(str_mulai)
    t2, _ = parse_jam(str_akhir)
    if t1 is None or t2 is None:
        return None
    return selisih_jam(t1, t2)

def level_angin(kecepatan):
    """Return (label, warna_bg, warna_teks) berdasarkan kecepatan angin KT."""
    if kecepatan < 15:
        return "LEMAH", "#D1FAE5", "#065F46"
    elif kecepatan < 25:
        return "SEDANG", "#FEF3C7", "#92400E"
    elif kecepatan < 35:
        return "KENCANG", "#FED7AA", "#9A3412"
    else:
        return "EKSTREM", "#FEE2E2", "#991B1B"

# =========================
# LOAD ASSETS
# =========================
logo_base64 = get_base64_image(config.asset("logo-bmkg.webp"))
peta_base64 = get_base64_image(config.asset("Kabupaten_MABAR.jpeg"))
bg_base64   = get_base64_image(config.asset("logo-bmkg.webp"))

# =========================
# CSS
# =========================
st.markdown(f"""
<style>

@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');

/* ─── 1. BASE ─── */
.stApp {{
    background: linear-gradient(160deg, #D6E4F0 0%, #E8F0F7 35%, #EDF2F7 70%, #E2EEF5 100%) !important;
    font-family: 'Inter', system-ui, sans-serif !important;
    min-height: 100vh;
}}

[data-testid="stAppViewContainer"],
[data-testid="stHeader"],
[data-testid="stToolbar"] {{
    background: transparent !important;
}}

#MainMenu, footer, header {{ visibility: hidden; }}

/* ─── 2. WATERMARK ─── */
#bmkg-watermark {{
    position: fixed;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    pointer-events: none;
    z-index: 0;
}}
#bmkg-watermark img {{
    width: 46%;
    max-width: 340px;
    opacity: 0.09;
    filter: none;
    mix-blend-mode: multiply;
    user-select: none;
}}

/* ─── 3. LAYOUT ─── */
.block-container {{
    position: relative;
    z-index: 1;
    padding-top: 2rem !important;
    padding-bottom: 3rem !important;
    max-width: 740px !important;
    font-family: 'Inter', system-ui, sans-serif !important;
}}

/* ─── 4. HEADER ─── */
.bmkg-header {{
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 18px 24px;
    margin-bottom: 24px;
    background: #FFFFFF;
    border: 1px solid #C8DCE8;
    border-left: 5px solid #1A3F5C;
    border-radius: 16px;
    box-shadow: 0 4px 24px rgba(13, 31, 45, 0.10),
                0 1px 4px rgba(13, 31, 45, 0.05);
}}
.bmkg-header-logo {{
    width: 56px;
    height: 56px;
    flex-shrink: 0;
    display: block;
    filter: drop-shadow(0 2px 6px rgba(13,31,45,0.15));
}}
.bmkg-header-text .t1 {{
    font-size: 21px;
    font-weight: 800;
    color: #0D1F2D;
    letter-spacing: -0.4px;
    line-height: 1.2;
    margin: 0 0 4px 0;
    font-family: 'Inter', system-ui, sans-serif;
}}
.bmkg-header-text .t2 {{
    font-size: 11px;
    font-weight: 600;
    color: #5A7184;
    letter-spacing: 1.6px;
    text-transform: uppercase;
    margin: 0;
    font-family: 'Inter', system-ui, sans-serif;
}}
.bmkg-header-badge {{
    margin-left: auto;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 5px;
    flex-shrink: 0;
}}
.live-dot {{
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: #22C55E;
    animation: pulse-live 2s infinite;
}}
@keyframes pulse-live {{
    0%   {{ box-shadow: 0 0 0 0 rgba(34,197,94,0.5); }}
    70%  {{ box-shadow: 0 0 0 8px rgba(34,197,94,0); }}
    100% {{ box-shadow: 0 0 0 0 rgba(34,197,94,0); }}
}}
.live-label {{
    font-size: 9px;
    font-weight: 800;
    letter-spacing: 1.5px;
    text-transform: uppercase;
    color: #22C55E;
    font-family: 'Inter', system-ui, sans-serif;
}}

/* ─── 5. FEATURE CARD (peta) ─── */
.feature-card {{
    background: #FFFFFF;
    border: 1.5px solid #B8CDD8;
    border-left: 5px solid #1A3F5C;
    border-radius: 14px;
    overflow: hidden;
    margin-bottom: 22px;
    box-shadow: 0 6px 24px rgba(13,31,45,0.12),
                0 2px 6px rgba(13,31,45,0.06);
    transition: box-shadow 0.2s ease, transform 0.2s ease;
}}
.feature-card:hover {{
    box-shadow: 0 10px 32px rgba(13,31,45,0.16);
    transform: translateY(-1px);
}}
.feature-card-header {{
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 13px 18px;
    background: linear-gradient(90deg, #1A3F5C 0%, #22527A 100%);
}}
.fc-dot {{
    width: 7px; height: 7px;
    border-radius: 50%;
    background: rgba(255,255,255,0.55);
    flex-shrink: 0;
}}
.fc-label {{
    font-size: 11.5px !important;
    font-weight: 700 !important;
    letter-spacing: 1.4px;
    text-transform: uppercase;
    color: rgba(255,255,255,0.92) !important;
    font-family: 'Inter', system-ui, sans-serif !important;
}}
.map-img {{
    width: 100%;
    display: block;
    border-top: 3px solid #2A7FAD;
}}

/* ─── 6. SECTION CARD — Kontras tinggi terhadap background ───
   Background #FFFFFF solid, border kiri navy tebal,
   border keseluruhan medium-dark, shadow kuat.
   Kontras ratio vs background gradient (~#DDE8F0): tinggi.
───────────────────────────────────────────── */
.section-card {{
    background: #FFFFFF;
    border: 1.5px solid #B0C8D8;
    border-left: 5px solid #1A3F5C;
    border-radius: 14px;
    overflow: hidden;
    margin-bottom: 20px;
    box-shadow: 0 6px 24px rgba(13,31,45,0.12),
                0 2px 6px rgba(13,31,45,0.05);
}}
.section-card-head {{
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 13px 20px;
    background: linear-gradient(90deg, #1A3F5C 0%, #1E4D70 100%);
    border-bottom: none;
}}
.sc-icon {{
    font-size: 16px;
    line-height: 1;
}}
.sc-title {{
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 1.4px;
    text-transform: uppercase;
    color: rgba(255,255,255,0.93);
    font-family: 'Inter', system-ui, sans-serif;
}}
.sc-badge {{
    margin-left: auto;
    font-size: 9.5px;
    font-weight: 800;
    letter-spacing: 0.8px;
    text-transform: uppercase;
    background: rgba(255,255,255,0.18);
    color: rgba(255,255,255,0.9);
    padding: 3px 10px;
    border-radius: 5px;
    border: 1px solid rgba(255,255,255,0.25);
    font-family: 'Inter', system-ui, sans-serif;
}}
.section-card-body {{
    padding: 18px 20px;
    background: #FFFFFF;
}}

/* ─── Sub-section card (nested, warna berbeda) ─── */
.subsection-card {{
    background: #F7FAFD;
    border: 1.5px solid #C8DCE8;
    border-left: 4px solid #2A7FAD;
    border-radius: 10px;
    overflow: hidden;
    margin-bottom: 14px;
    box-shadow: 0 2px 8px rgba(13,31,45,0.06);
}}
.subsection-card-head {{
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 10px 16px;
    background: #EEF6FD;
    border-bottom: 1px solid #C8DCE8;
}}
.ssc-title {{
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1.2px;
    text-transform: uppercase;
    color: #2A7FAD;
    font-family: 'Inter', system-ui, sans-serif;
}}
.subsection-card-body {{
    padding: 14px 16px;
    background: #F7FAFD;
}}

/* ─── 7. TABS ─── */
[data-testid="stTabs"] [data-baseweb="tab-list"] {{
    background: #FFFFFF !important;
    border: 1.5px solid #B8CDD8 !important;
    border-radius: 12px !important;
    padding: 5px !important;
    gap: 4px !important;
    margin-bottom: 22px !important;
    box-shadow: 0 3px 12px rgba(13,31,45,0.08) !important;
}}
[data-testid="stTabs"] [data-baseweb="tab"] {{
    background: transparent !important;
    border: none !important;
    border-radius: 9px !important;
    color: #7A92A4 !important;
    font-size: 13.5px !important;
    font-weight: 600 !important;
    padding: 10px 20px;
    font-family: 'Inter', system-ui, sans-serif !important;
    transition: all 0.18s ease;
}}
[data-testid="stTabs"] [aria-selected="true"] {{
    background: #1A3F5C !important;
    color: #FFFFFF !important;
    font-weight: 700 !important;
    border-radius: 9px !important;
    box-shadow: 0 2px 10px rgba(26,63,92,0.35) !important;
}}

/* ─── 8. CHECKBOX — Kontras tinggi, putih solid ─── */
[data-testid="stCheckbox"] {{
    background: #FFFFFF !important;
    border: 1.5px solid #B8CDD8 !important;
    border-left: 4px solid #1A3F5C !important;
    border-radius: 9px !important;
    padding: 11px 13px !important;
    margin-bottom: 8px !important;
    box-shadow: 0 2px 8px rgba(13,31,45,0.09) !important;
    transition: all 0.15s ease !important;

    /* Kunci simetri: tanpa ini kartu menciut mengikuti panjang teks
       (fit-content), sehingga tiap kolom punya lebar berbeda. */
    width: 100% !important;
    box-sizing: border-box !important;
    min-height: 56px !important;
    height: 100% !important;
    display: flex !important;
    align-items: center !important;
}}
/* ── AKAR MASALAH ASIMETRI ──
   Kolom Streamlit adalah flex item ber-`min-width: auto`, sehingga kolom
   TIDAK BOLEH menyusut di bawah lebar konten terpanjangnya. Label panjang
   ("Hujan Sedang–Lebat") memaksa kolomnya melar melewati sepertiga, dan
   dua kolom sisanya terdesak mengecil. `min-width: 0` mencabut kunci itu
   sehingga ketiga kolom kembali persis sama lebar.
   Dibatasi pada baris yang memuat checkbox agar kolom ber-rasio di tab
   lain (mis. st.columns([1, 3])) tidak ikut terpengaruh. */
[data-testid="stHorizontalBlock"]:has([data-testid="stCheckbox"]) > div {{
    min-width: 0 !important;
}}

/* Lebar dikunci di SETIAP lapisan DOM checkbox — cukup satu lapisan
   tersisa fit-content untuk membuat kartu kembali menciut. */
[data-testid="stElementContainer"]:has(> [data-testid="stCheckbox"]) {{
    width: 100% !important;
}}
[data-testid="stCheckbox"] > label,
[data-testid="stCheckbox"] label[data-baseweb="checkbox"] {{
    width: 100% !important;
    display: flex !important;
    align-items: center !important;
    gap: 9px !important;
    margin: 0 !important;
}}
/* Blok teks label mengisi sisa ruang; tanpa flex:1 ia hanya selebar
   teksnya dan kartu ikut menciut mengikutinya. */
[data-testid="stCheckbox"] label > div:last-child {{
    flex: 1 1 auto !important;
    min-width: 0 !important;
}}
/* Kotak centang tidak boleh ikut mengecil saat ruang sempit. */
[data-testid="stCheckbox"] label > span:first-child,
[data-testid="stCheckbox"] label [data-baseweb="checkbox"] > span {{
    flex: 0 0 auto !important;
}}
[data-testid="stCheckbox"]:hover {{
    background: #EDF5FF !important;
    border-left-color: #22527A !important;
    box-shadow: 0 3px 12px rgba(13,31,45,0.13) !important;
    /* Diangkat ke atas, bukan digeser ke samping — pada susunan
       berdampingan, geseran horizontal merusak kesan sejajar. */
    transform: translateY(-2px);
}}
[data-testid="stCheckbox"]:has(input:checked) {{
    background: linear-gradient(135deg, #EAF4FF 0%, #F0F8FF 100%) !important;
    border-color: #2A7FAD !important;
    border-left-color: #1A3F5C !important;
    box-shadow: 0 2px 10px rgba(42,127,173,0.2) !important;
}}
[data-testid="stCheckbox"] label p {{
    color: #0D1F2D !important;
    font-size: 13px !important;
    /* Pemisah baris otomatis dibuat seimbang, agar label dua baris
       tidak menyisakan satu kata menggantung sendirian. */
    text-wrap: balance;
    font-weight: 600 !important;
    line-height: 1.3 !important;
    margin: 0 !important;
    font-family: 'Inter', system-ui, sans-serif !important;
}}

/* ─── 8b. JUDUL KELOMPOK PILIHAN ─── */
.group-label {{
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 1.4px;
    text-transform: uppercase;
    color: #5A7184;
    font-family: 'Inter', system-ui, sans-serif;
    margin: 4px 0 9px 2px;
}}
.group-label::after {{
    content: "";
    flex: 1;
    height: 1px;
    background: linear-gradient(90deg, #C8DCE8 0%, rgba(200,220,232,0) 100%);
}}

/* ─── UPDATE checkbox — amber warning ─── */
.update-toggle [data-testid="stCheckbox"] {{
    background: #FFFBEB !important;
    border: 1.5px solid #FCD34D !important;
    border-left: 4px solid #D97706 !important;
    box-shadow: 0 2px 10px rgba(217,119,6,0.15) !important;
}}
.update-toggle [data-testid="stCheckbox"]:has(input:checked) {{
    background: linear-gradient(135deg, #FEF3C7 0%, #FFF8E1 100%) !important;
    border-color: #D97706 !important;
    box-shadow: 0 2px 14px rgba(217,119,6,0.28) !important;
}}
.update-toggle [data-testid="stCheckbox"] label p {{
    color: #92400E !important;
    font-weight: 700 !important;
}}

/* ─── 9. INPUT & SELECT ─── */
.stTextInput > div > div > input,
.stDateInput > div > div > input,
.stTimeInput > div > div > input,
.stNumberInput > div > div > input {{
    background-color: #FFFFFF !important;
    color: #0D1F2D !important;
    border: 1.5px solid #B8CDD8 !important;
    border-radius: 9px !important;
    font-size: 14.5px !important;
    font-weight: 500 !important;
    font-family: 'Inter', system-ui, sans-serif !important;
    box-shadow: 0 1px 4px rgba(13,31,45,0.07) !important;
    transition: all 0.16s ease !important;
}}

/* ─── 9a. WRAPPER/CONTAINER BaseWeb — cerahkan seluruh cardbox,
    bukan cuma elemen <input> di dalamnya (sumber tampilan "redup") ─── */
.stTextInput > div > div,
.stDateInput > div > div,
.stTimeInput > div > div,
.stNumberInput > div > div,
div[data-baseweb="base-input"],
div[data-baseweb="input"] {{
    background-color: #FFFFFF !important;
    border-radius: 9px !important;
}}
.stTextInput [data-baseweb="base-input"] > input,
.stDateInput [data-baseweb="base-input"] > input,
.stTimeInput [data-baseweb="base-input"] > input,
.stNumberInput [data-baseweb="base-input"] > input {{
    background-color: #FFFFFF !important;
}}
/* Ikon kalender/jam di sisi kanan (chevron/svg) — pastikan tidak ikut abu-abu */
.stDateInput svg,
.stTimeInput svg {{
    fill: #5A7184 !important;
}}
/* Label "Tanggal" / "Jam Mulai" dsb agar tetap kontras di atas cardbox terang */
.stDateInput label p,
.stTimeInput label p {{
    color: #1A3F5C !important;
    font-weight: 700 !important;
}}

.stTextInput > div > div > input:focus,
.stDateInput > div > div > input:focus,
.stTimeInput > div > div > input:focus,
.stNumberInput > div > div > input:focus {{
    border-color: #1A3F5C !important;
    box-shadow: 0 0 0 3px rgba(26,63,92,0.15),
                0 1px 4px rgba(13,31,45,0.08) !important;
    outline: none !important;
}}
.stSelectbox > div > div,
.stMultiSelect > div > div {{
    background-color: #FFFFFF !important;
    color: #0D1F2D !important;
    border: 1.5px solid #B8CDD8 !important;
    border-radius: 9px !important;
    font-family: 'Inter', system-ui, sans-serif !important;
    box-shadow: 0 1px 4px rgba(13,31,45,0.07) !important;
}}

/* ─── 9b. DROPDOWN POPOVER (list wilayah) — di-render BaseWeb di luar .stMultiSelect,
    jadi harus ditata terpisah agar teks tidak buram/tipis ─── */
div[data-baseweb="popover"],
[data-testid="stSelectboxVirtualDropdown"] {{
    font-family: 'Inter', system-ui, sans-serif !important;
    -webkit-font-smoothing: antialiased !important;
    -moz-osx-font-smoothing: grayscale !important;
    text-rendering: optimizeLegibility !important;
}}

div[data-baseweb="popover"] ul[data-baseweb="menu"],
[data-testid="stSelectboxVirtualDropdown"] ul {{
    background-color: #FFFFFF !important;
    border: 1.5px solid #B8CDD8 !important;
    border-radius: 10px !important;
    box-shadow: 0 8px 28px rgba(13,31,45,0.18) !important;
}}

div[data-baseweb="popover"] li,
div[data-baseweb="popover"] li[role="option"],
[data-testid="stSelectboxVirtualDropdown"] li {{
    font-family: 'Inter', system-ui, sans-serif !important;
    font-size: 14.5px !important;
    font-weight: 600 !important;
    color: #0D1F2D !important;
    -webkit-font-smoothing: antialiased !important;
    line-height: 1.5 !important;
    padding-top: 9px !important;
    padding-bottom: 9px !important;
}}

div[data-baseweb="popover"] li:hover,
div[data-baseweb="popover"] li[aria-selected="true"],
[data-testid="stSelectboxVirtualDropdown"] li:hover {{
    background-color: #EAF2F8 !important;
    color: #1A3F5C !important;
}}

/* Teks "Select all" pada multiselect */
div[data-baseweb="popover"] li span,
[data-testid="stSelectboxVirtualDropdown"] li span {{
    font-weight: 600 !important;
    color: inherit !important;
}}

/* ─── 10. BUTTON — Generate utama ─── */
.stButton > button {{
    background: linear-gradient(135deg, #1A3F5C 0%, #22527A 60%, #1E4A6F 100%) !important;
    color: #FFFFFF !important;
    font-weight: 700 !important;
    font-size: 14.5px !important;
    letter-spacing: 0.6px;
    height: 50px;
    border-radius: 10px !important;
    border: none !important;
    width: 100%;
    font-family: 'Inter', system-ui, sans-serif !important;
    box-shadow: 0 4px 16px rgba(26,63,92,0.38),
                0 1px 3px rgba(26,63,92,0.2) !important;
    transition: all 0.18s ease !important;
}}
.stButton > button:hover {{
    background: linear-gradient(135deg, #22527A 0%, #2A6494 100%) !important;
    box-shadow: 0 7px 22px rgba(26,63,92,0.42) !important;
    transform: translateY(-2px) !important;
}}
.stButton > button:active {{
    background: #163449 !important;
    transform: translateY(0) !important;
}}

/* ─── 11. PRE-FLIGHT SUMMARY CARD ─── */
.preflight-card {{
    background: #FFFFFF;
    border: 1.5px solid #93C5FD;
    border-left: 5px solid #2563EB;
    border-radius: 12px;
    overflow: hidden;
    margin: 18px 0;
    box-shadow: 0 4px 16px rgba(37,99,235,0.12);
}}
.preflight-head {{
    background: linear-gradient(90deg, #2563EB 0%, #3B82F6 100%);
    padding: 11px 18px;
    display: flex;
    align-items: center;
    gap: 8px;
}}
.preflight-head-label {{
    font-size: 11.5px;
    font-weight: 700;
    letter-spacing: 1.3px;
    text-transform: uppercase;
    color: rgba(255,255,255,0.95);
    font-family: 'Inter', system-ui, sans-serif;
}}
.preflight-body {{
    padding: 14px 18px;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
}}
.pf-item {{
    display: flex;
    flex-direction: column;
    gap: 2px;
}}
.pf-label {{
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1px;
    text-transform: uppercase;
    color: #7A92A4;
    font-family: 'Inter', system-ui, sans-serif;
}}
.pf-value {{
    font-size: 14px;
    font-weight: 700;
    color: #0D1F2D;
    font-family: 'Inter', system-ui, sans-serif;
}}
.pf-value.empty {{
    color: #E53E3E;
    font-style: italic;
    font-weight: 600;
}}
.pf-value.ok {{
    color: #065F46;
}}

/* ─── 12. DURASI BADGE ─── */
.durasi-badge {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    background: #EEF4FF;
    border: 1px solid #93C5FD;
    border-radius: 20px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: 700;
    color: #1E40AF;
    font-family: 'Inter', system-ui, sans-serif;
    margin: 6px 0 12px 0;
}}
.durasi-badge.warning {{
    background: #FEF2F2;
    border-color: #FCA5A5;
    color: #991B1B;
}}

/* ─── 12a. KOTAK ISIAN JAM MANUAL (HH:MM) ───
   Selektor memakai atribut placeholder, bukan class internal Streamlit,
   supaya tidak pecah saat versi Streamlit dinaikkan. */
.stTextInput input[placeholder="HH:MM"] {{
    font-family: ui-monospace, 'SFMono-Regular', 'Roboto Mono', Consolas, monospace !important;
    font-size: 17px !important;
    font-weight: 700 !important;
    letter-spacing: 3px !important;
    text-align: center !important;
    color: #0D1F2D !important;
    padding-top: 9px !important;
    padding-bottom: 9px !important;
}}
.stTextInput input[placeholder="HH:MM"]::placeholder {{
    color: #A3B5C2 !important;
    font-weight: 600 !important;
    letter-spacing: 3px !important;
    opacity: 1 !important;
}}
.stTextInput input[placeholder="HH:MM"]:focus {{
    border-color: #1A3F5C !important;
    background: #FBFDFF !important;
}}
.jam-error {{
    display: flex;
    align-items: center;
    gap: 6px;
    background: #FEF2F2;
    border: 1px solid #FCA5A5;
    border-left: 3px solid #DC2626;
    border-radius: 8px;
    padding: 6px 10px;
    margin-top: 6px;
    font-size: 11.5px;
    font-weight: 600;
    line-height: 1.35;
    color: #991B1B;
    font-family: 'Inter', system-ui, sans-serif;
}}
.jam-hint {{
    font-size: 11.5px;
    font-weight: 600;
    color: #5A7184;
    font-family: 'Inter', system-ui, sans-serif;
    margin: -4px 0 12px 0;
}}

/* ─── 13. ANGIN LEVEL BADGE ─── */
.angin-badge {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 14px;
    border-radius: 20px;
    font-size: 12px;
    font-weight: 800;
    letter-spacing: 0.8px;
    text-transform: uppercase;
    font-family: 'Inter', system-ui, sans-serif;
    margin-top: 6px;
}}

/* ─── 14. NARASI OUTPUT BOX ─── */
.narasi-box {{
    background: #FFFFFF;
    border: 1.5px solid #B0C8D8;
    border-left: 5px solid #2A7FAD;
    border-radius: 12px;
    overflow: hidden;
    margin-top: 16px;
    box-shadow: 0 4px 18px rgba(42,127,173,0.12);
}}
.narasi-head {{
    background: linear-gradient(90deg, #2A7FAD 0%, #3A8FBD 100%);
    padding: 12px 18px;
    display: flex;
    align-items: center;
    gap: 8px;
}}
.narasi-head-label {{
    font-size: 11.5px;
    font-weight: 700;
    letter-spacing: 1.2px;
    text-transform: uppercase;
    color: rgba(255,255,255,0.95);
    font-family: 'Inter', system-ui, sans-serif;
}}
.narasi-body {{
    padding: 18px 20px;
    font-size: 14.5px;
    color: #1A3244;
    line-height: 1.84;
    font-weight: 400;
    font-family: 'Inter', system-ui, sans-serif;
}}

/* ─── 15. WIDGET LABEL ─── */
[data-testid="stWidgetLabel"] p {{
    color: #1A3F5C !important;
    font-size: 12.5px !important;
    font-weight: 700 !important;
    letter-spacing: 0.3px;
    font-family: 'Inter', system-ui, sans-serif !important;
    margin-bottom: 5px !important;
}}
.stMarkdown p, .stMarkdown li {{
    color: #2D4A5E !important;
    font-size: 14.5px !important;
    line-height: 1.74;
    font-family: 'Inter', system-ui, sans-serif !important;
}}

/* ─── 16. ALERT ─── */
[data-testid="stAlert"] {{
    border-radius: 10px !important;
    font-family: 'Inter', system-ui, sans-serif !important;
    font-size: 14px !important;
    font-weight: 500 !important;
    border-left-width: 4px !important;
}}

/* ─── 17. DIVIDER ─── */
hr {{
    border: none !important;
    height: 1.5px !important;
    background: linear-gradient(90deg, transparent, #B0C4D4 30%, #B0C4D4 70%, transparent) !important;
    margin: 22px 0 !important;
}}

/* ─── 18. SCROLLBAR ─── */
::-webkit-scrollbar {{ width: 6px; height: 6px; }}
::-webkit-scrollbar-track {{ background: #E8F0F7; }}
::-webkit-scrollbar-thumb {{ background: #A0BCCC; border-radius: 3px; }}
::-webkit-scrollbar-thumb:hover {{ background: #7A9EAE; }}

/* ─── 19. TEXT AREA ─── */
.stTextArea > div > div > textarea {{
    background: #FFFFFF !important;
    border: 1.5px solid #B8CDD8 !important;
    border-radius: 9px !important;
    font-family: 'Inter', system-ui, sans-serif !important;
    font-size: 14px !important;
    color: #0D1F2D !important;
    box-shadow: 0 1px 4px rgba(13,31,45,0.07) !important;
}}

/* ─── 20. FORECASTER BADGE ─── */
.forecaster-badge {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    background: linear-gradient(135deg, #1A3F5C, #22527A);
    color: #FFFFFF;
    padding: 6px 16px;
    border-radius: 20px;
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.5px;
    font-family: 'Inter', system-ui, sans-serif;
    box-shadow: 0 2px 10px rgba(26,63,92,0.35);
    margin-top: 4px;
}}

</style>
""", unsafe_allow_html=True)

# =========================
# TEMA OVERRIDE — "Island Dashboard" (biru BMKG + kartu putih)
# Hanya presentasi (CSS). Ditaruh setelah CSS lama agar menimpa warna
# tanpa mengubah satu pun logika/fitur.
# =========================
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Nunito:wght@400;600;700;800&family=Fredoka:wght@500;600&display=swap');

:root{
  --g900:#0A2E63; --g800:#0E4A94; --g700:#1565B5; --g600:#2A7DC9;
  --g500:#5B9BD5; --g200:#CFE2F5; --g100:#E4EFFA; --g50:#F2F7FD;
  --line:#D3E2F2; --ink:#14253F; --muted:#5F7189;
}

/* ── Dasar ── */
.stApp{
  background:
    radial-gradient(1200px 380px at 50% -120px,#D7EAF0 0%,rgba(215,234,240,0) 70%),
    linear-gradient(180deg,#E3EEFA 0%,#EEF4FB 45%,#E6EFF9 100%) !important;
  font-family:'Nunito',system-ui,sans-serif !important;
}
.block-container{ max-width:800px !important; font-family:'Nunito',system-ui,sans-serif !important; }
.stMarkdown p,.stMarkdown li{ color:var(--ink) !important; font-family:'Nunito',sans-serif !important; }
[data-testid="stWidgetLabel"] p{ color:var(--g900) !important; font-family:'Nunito',sans-serif !important; font-weight:700 !important; }
#bmkg-watermark img{ opacity:.06; }

/* ── Header: langit + gelombang biru (warna logo BMKG) ── */
.bmkg-header{
  position:relative; overflow:hidden;
  padding:22px 28px; border:1px solid var(--line); border-left:1px solid var(--line);
  border-radius:26px;
  background:
    radial-gradient(120px 60px at 82% 105%,#9CC3EA 0%,rgba(156,195,234,0) 70%),
    radial-gradient(180px 70px at 96% 110%,#7FB0E0 0%,rgba(127,176,224,0) 70%),
    radial-gradient(160px 60px at 60% 112%,#B5D3F0 0%,rgba(181,211,240,0) 70%),
    linear-gradient(180deg,#D9ECF2 0%,#E7F1FB 62%,#D2E4F6 100%);
  box-shadow:0 8px 28px rgba(10,46,99,.12);
}
.bmkg-header-text .t1{ font-family:'Fredoka','Nunito',sans-serif; font-weight:600; font-size:24px; color:var(--g900); letter-spacing:-.2px; }
.bmkg-header-text .t2{ color:var(--g700); font-weight:700; letter-spacing:1.3px; }
.live-label{ color:var(--g600); }
.live-dot{ background:#6FBF73; }

/* ── Kartu: putih, sudut lembut, tanpa strip kiri ── */
.feature-card,.section-card,.subsection-card,.preflight-card,.narasi-box{
  background:#FFFFFF !important; border:1px solid var(--line) !important;
  border-left:1px solid var(--line) !important; border-radius:24px !important;
  box-shadow:0 6px 22px rgba(10,46,99,.09) !important;
}
.feature-card:hover{ box-shadow:0 10px 28px rgba(10,46,99,.14) !important; }
.feature-card-header,.section-card-head,.preflight-head,.narasi-head,.subsection-card-head{
  background:#FFFFFF !important; border-bottom:1px solid var(--g100) !important; padding:14px 22px !important;
}
.fc-label,.sc-title,.preflight-head-label,.narasi-head-label,.ssc-title{
  color:var(--g900) !important; font-family:'Fredoka','Nunito',sans-serif !important;
  font-size:15px !important; font-weight:600 !important; letter-spacing:.2px !important; text-transform:none !important;
}
.fc-dot{ width:12px; height:12px; border-radius:0 100% 0 100%; background:var(--g600); transform:rotate(-8deg); }
.sc-badge{ background:var(--g100); color:var(--g800); border:1px solid var(--g200); }
.map-img{ border-top:none; }
.section-card-body,.subsection-card-body{ background:#FFFFFF; }

/* ── Tab = "sidebar" biru BMKG ── */
[data-testid="stTabs"] [data-baseweb="tab-list"]{
  background:linear-gradient(180deg,#1A5BA8 0%,#0B3A7A 100%) !important;
  border:none !important; border-radius:22px !important; padding:7px !important; gap:5px !important;
  box-shadow:0 8px 22px rgba(10,46,99,.28) !important; flex-wrap:wrap;
}
[data-testid="stTabs"] [data-baseweb="tab"]{
  color:rgba(255,255,255,.82) !important; border-radius:16px !important;
  font-family:'Nunito',sans-serif !important; font-weight:700 !important;
}
[data-testid="stTabs"] [data-baseweb="tab"]:hover{ background:rgba(255,255,255,.12) !important; color:#fff !important; }
[data-testid="stTabs"] [aria-selected="true"]{
  background:#FFFFFF !important; color:var(--g900) !important;
  box-shadow:0 3px 10px rgba(0,0,0,.18) !important;
}
[data-testid="stTabs"] [data-baseweb="tab-highlight"],
[data-testid="stTabs"] [data-baseweb="tab-border"]{ display:none !important; }

/* ── Checkbox ── */
[data-testid="stCheckbox"]{
  background:#FFFFFF !important; border:1px solid var(--line) !important;
  border-left:4px solid var(--g600) !important; border-radius:16px !important;
  box-shadow:0 2px 8px rgba(10,46,99,.07) !important;
}
[data-testid="stCheckbox"]:hover{ background:var(--g50) !important; border-left-color:var(--g800) !important; }
[data-testid="stCheckbox"]:has(input:checked){
  background:linear-gradient(135deg,var(--g100) 0%,#FFFFFF 100%) !important;
  border-color:var(--g500) !important; border-left-color:var(--g800) !important;
  box-shadow:0 2px 10px rgba(42,125,201,.2) !important;
}
[data-testid="stCheckbox"] label p{ color:var(--ink) !important; font-family:'Nunito',sans-serif !important; }
.group-label{ color:var(--g700); font-family:'Nunito',sans-serif; }
.group-label::after{ background:linear-gradient(90deg,var(--line) 0%,rgba(211,226,242,0) 100%); }

/* ── Input & select ── */
.stTextInput > div > div > input,.stDateInput > div > div > input,
.stTimeInput > div > div > input,.stNumberInput > div > div > input,
.stSelectbox > div > div,.stMultiSelect > div > div,.stTextArea > div > div > textarea{
  background:#FFFFFF !important; border:1.5px solid var(--g200) !important;
  border-radius:14px !important; color:var(--ink) !important;
  font-family:'Nunito',sans-serif !important; box-shadow:none !important;
}
.stTextInput > div > div > input:focus,.stDateInput > div > div > input:focus,
.stNumberInput > div > div > input:focus,.stTextArea > div > div > textarea:focus,
.stTextInput input[placeholder="HH:MM"]:focus{
  border-color:var(--g600) !important; box-shadow:0 0 0 3px rgba(42,125,201,.18) !important; background:#FFFFFF !important;
}
.stTextInput input[placeholder="HH:MM"]{ color:var(--g900) !important; }
.stDateInput label p,.stTimeInput label p{ color:var(--g900) !important; }
.stDateInput svg,.stTimeInput svg{ fill:var(--g700) !important; }
span[data-baseweb="tag"]{ background:var(--g100) !important; color:var(--g900) !important; border-radius:999px !important; }
div[data-baseweb="popover"] ul[data-baseweb="menu"],[data-testid="stSelectboxVirtualDropdown"] ul{
  border:1px solid var(--line) !important; border-radius:16px !important;
}
div[data-baseweb="popover"] li:hover,div[data-baseweb="popover"] li[aria-selected="true"],
[data-testid="stSelectboxVirtualDropdown"] li:hover{ background:var(--g100) !important; color:var(--g900) !important; }
div[data-baseweb="popover"] li{ font-family:'Nunito',sans-serif !important; }

/* ── Tombol pill olive ── */
.stButton > button,.stDownloadButton > button{
  background:linear-gradient(135deg,#5B9BD5 0%,#2A7DC9 100%) !important; color:#FFFFFF !important;
  border:none !important; border-radius:999px !important; height:48px;
  font-family:'Nunito',sans-serif !important; font-weight:800 !important; letter-spacing:.3px;
  box-shadow:0 5px 14px rgba(42,125,201,.35) !important;
}
.stButton > button:hover,.stDownloadButton > button:hover{
  background:linear-gradient(135deg,#2F75BE 0%,#1565B5 100%) !important;
  box-shadow:0 8px 20px rgba(42,125,201,.42) !important; transform:translateY(-2px) !important;
}
.stButton > button:active{ background:var(--g800) !important; }
.stButton > button:disabled{ background:#D5DEE9 !important; color:#8A98AB !important; box-shadow:none !important; }

/* ── Badge, ringkasan, narasi ── */
.durasi-badge{ background:var(--g100); border:1px solid var(--g200); color:var(--g800); font-family:'Nunito',sans-serif; }
.durasi-badge.warning{ background:#FEF2F2; border-color:#FCA5A5; color:#991B1B; }
.preflight-card{ border-color:var(--g200) !important; }
.pf-label{ color:var(--muted); font-family:'Nunito',sans-serif; }
.pf-value{ color:var(--ink); font-family:'Nunito',sans-serif; }
.pf-value.ok{ color:var(--g800); }
.narasi-body{ color:var(--ink); font-family:'Nunito',sans-serif; }
.jam-hint{ color:var(--muted); font-family:'Nunito',sans-serif; }
.forecaster-badge{ background:linear-gradient(135deg,var(--g700),var(--g900)); }

/* ── Metric, expander, uploader, tabel, alert ── */
[data-testid="stMetric"]{
  background:#FFFFFF; border:1px solid var(--line); border-radius:18px;
  padding:12px 14px; box-shadow:0 3px 12px rgba(10,46,99,.07);
}
[data-testid="stMetricLabel"] p{ color:var(--muted) !important; font-weight:700 !important; }
[data-testid="stMetricValue"]{ color:var(--g900) !important; font-family:'Fredoka','Nunito',sans-serif !important; }
[data-testid="stExpander"]{
  background:#FFFFFF; border:1px solid var(--line) !important; border-radius:20px !important;
  box-shadow:0 3px 12px rgba(10,46,99,.06);
}
[data-testid="stExpander"] summary p{ color:var(--g900) !important; font-weight:700 !important; }
[data-testid="stFileUploaderDropzone"]{
  background:#FFFFFF !important; border:2px dashed var(--g500) !important; border-radius:20px !important;
}
[data-testid="stDataFrame"]{ border:1px solid var(--line); border-radius:16px; overflow:hidden; }
[data-testid="stAlert"]{ border-radius:16px !important; font-family:'Nunito',sans-serif !important; }
[data-testid="stImage"] img{ border-radius:20px; box-shadow:0 6px 20px rgba(10,46,99,.12); }
hr{ background:linear-gradient(90deg,transparent,var(--g200) 30%,var(--g200) 70%,transparent) !important; }
::-webkit-scrollbar-track{ background:var(--g100); }
::-webkit-scrollbar-thumb{ background:var(--g500); }
</style>
""", unsafe_allow_html=True)

# =========================
# WATERMARK
# =========================
st.markdown(f"""
<div id="bmkg-watermark">
    <img src="data:image/webp;base64,{bg_base64}" alt="">
</div>
""", unsafe_allow_html=True)

st.markdown("""
<style>
/* Header bawaan disembunyikan CSS lama; kembalikan agar tombol buka-sidebar tetap ada */
header[data-testid="stHeader"]{ visibility:visible !important; background:transparent !important; }
[data-testid="stDecoration"],[data-testid="stStatusWidget"],[data-testid="stToolbarActions"],
[data-testid="stMainMenu"],[data-testid="stAppDeployButton"]{ visibility:hidden !important; }

/* ── TOMBOL BUKA / TUTUP SIDEBAR — besar, kontras, selalu terlihat ── */
/* Buka (saat sidebar tertutup): pil biru melayang di kiri-atas dengan label "Menu" */
[data-testid="stExpandSidebarButton"],
[data-testid="stSidebarCollapsedControl"]{
  visibility:visible !important; opacity:1 !important;
  position:fixed !important; top:14px !important; left:14px !important; z-index:1000002 !important;
  display:inline-flex !important; align-items:center; gap:8px;
  background:linear-gradient(135deg,#1565B5 0%,#0B3A7A 100%) !important;
  color:#FFFFFF !important; border:2px solid #FFFFFF !important; border-radius:999px !important;
  padding:8px 16px 8px 12px !important; height:auto !important; width:auto !important;
  box-shadow:0 6px 18px rgba(10,46,99,.4) !important; cursor:pointer;
  transition:transform .15s ease, box-shadow .15s ease;
}
[data-testid="stExpandSidebarButton"]:hover,
[data-testid="stSidebarCollapsedControl"]:hover{ transform:translateY(-1px); box-shadow:0 9px 22px rgba(10,46,99,.5) !important; }
[data-testid="stExpandSidebarButton"]::after,
[data-testid="stSidebarCollapsedControl"]::after{
  content:"Menu"; font-family:'Nunito',sans-serif; font-weight:800; font-size:14px; letter-spacing:.4px; color:#FFFFFF;
}
[data-testid="stExpandSidebarButton"] *,
[data-testid="stSidebarCollapsedControl"] *{ color:#FFFFFF !important; fill:#FFFFFF !important; background:transparent !important; border:none !important; box-shadow:none !important; }
/* Tombol di dalam wadah lama tidak perlu ikut melayang/berbingkai sendiri */
[data-testid="stSidebarCollapsedControl"] button{ position:static !important; padding:0 !important; }

/* Tutup (di dalam sidebar): selalu tampak, bukan hanya saat kursor di atas sidebar */
[data-testid="stSidebarCollapseButton"],
[data-testid="stSidebarHeader"] [data-testid="stBaseButton-headerNoPadding"]{ opacity:1 !important; visibility:visible !important; }
[data-testid="stSidebarCollapseButton"] button{
  background:rgba(255,255,255,.16) !important; border:1px solid rgba(255,255,255,.35) !important;
  border-radius:999px !important; padding:6px 12px !important; width:auto !important; height:auto !important;
  display:inline-flex !important; align-items:center; gap:6px;
}
[data-testid="stSidebarCollapseButton"] button:hover{ background:rgba(255,255,255,.28) !important; }
[data-testid="stSidebarCollapseButton"] button::after{
  content:"Tutup"; font-family:'Nunito',sans-serif; font-weight:800; font-size:12.5px; color:#FFFFFF;
}
[data-testid="stSidebarCollapseButton"] svg,[data-testid="stSidebarCollapseButton"] span{ color:#FFFFFF !important; fill:#FFFFFF !important; }
/* Elemen <style> yang disuntik lewat markdown tidak perlu memakan celah layout */
[data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] style){ display:none !important; }

.block-container{ max-width:1280px !important; padding:1rem 2rem 3rem 2rem !important; }
/* Saat sidebar tertutup, beri ruang agar tombol "Menu" tidak menimpa judul halaman */
.stApp:has(section[data-testid="stSidebar"][aria-expanded="false"]) .block-container{ padding-top:4.2rem !important; }

/* ── SIDEBAR ── */
section[data-testid="stSidebar"]{
  background:linear-gradient(180deg,#1A5BA8 0%,#0B3A7A 100%) !important; border-right:none !important;
}
section[data-testid="stSidebar"][aria-expanded="true"]{ min-width:272px !important; width:272px !important; }
section[data-testid="stSidebar"] > div{ background:transparent !important; }
.side-brand{ display:flex; align-items:center; gap:12px; padding:14px 8px 4px 8px; }
.side-brand img{ width:46px; height:46px; border-radius:12px; background:#fff; padding:5px; box-shadow:0 3px 10px rgba(0,0,0,.22); }
.sb-t1{ font-family:'Fredoka','Nunito',sans-serif; font-size:22px; font-weight:600; color:#fff; letter-spacing:1.2px; line-height:1.1; }
.sb-t2{ font-size:11px; font-weight:700; color:rgba(255,255,255,.75); letter-spacing:1.6px; text-transform:uppercase; }
.side-station{ margin:10px 6px 16px; padding:9px 12px; border-radius:14px; background:rgba(255,255,255,.10);
  color:rgba(255,255,255,.9); font-size:12px; font-weight:700; line-height:1.45; text-align:center; }
.side-label{ margin:4px 10px 6px; font-size:10.5px; font-weight:800; letter-spacing:1.6px; text-transform:uppercase; color:rgba(255,255,255,.6); }

section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"]{ gap:6px !important; }
section[data-testid="stSidebar"] [data-testid="stRadio"] label{
  width:100%; margin:0 !important; padding:11px 14px !important; border-radius:16px !important;
  cursor:pointer; transition:all .15s ease; background:transparent;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] label > div:first-child{ display:none !important; }
section[data-testid="stSidebar"] [data-testid="stRadio"] label p{
  color:rgba(255,255,255,.9) !important; font-size:14.5px !important; font-weight:700 !important; margin:0 !important;
  font-family:'Nunito',sans-serif !important;
}
section[data-testid="stSidebar"] [data-testid="stRadio"] label:hover{ background:rgba(255,255,255,.13); }
section[data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked){
  background:#FFFFFF; box-shadow:0 4px 14px rgba(0,0,0,.2);
}
section[data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) p{ color:#0A2E63 !important; }

.side-clock{ margin:20px 6px 10px; padding:12px 14px; border-radius:18px; background:rgba(255,255,255,.12); border:1px solid rgba(255,255,255,.18); }
.clk-row{ display:flex; justify-content:space-between; align-items:baseline; color:rgba(255,255,255,.8); font-size:12px; font-weight:800; letter-spacing:1.2px; }
.clk-row + .clk-row{ margin-top:4px; }
.clk-row b{ font-family:ui-monospace,Consolas,monospace; font-size:22px; color:#fff; letter-spacing:2px; }
.clk-date{ margin-top:8px; font-size:10.5px; font-weight:700; color:rgba(255,255,255,.62); }
.side-tip{ margin:10px 6px; padding:12px 14px; border-radius:18px; background:rgba(255,255,255,.08);
  color:rgba(255,255,255,.85); font-size:12px; font-weight:600; line-height:1.55; }
.side-tip b{ color:#fff; }

/* ── KEPALA HALAMAN ── */
.page-head{
  display:flex; align-items:center; gap:16px; padding:20px 28px; margin-bottom:20px;
  border:1px solid var(--line); border-radius:26px; box-shadow:0 8px 28px rgba(10,46,99,.12);
  background:
    radial-gradient(120px 60px at 82% 105%,#9CC3EA 0%,rgba(156,195,234,0) 70%),
    radial-gradient(180px 70px at 96% 110%,#7FB0E0 0%,rgba(127,176,224,0) 70%),
    radial-gradient(160px 60px at 60% 112%,#B5D3F0 0%,rgba(181,211,240,0) 70%),
    linear-gradient(180deg,#D9ECF2 0%,#E7F1FB 62%,#D2E4F6 100%);
}
.ph-t1{ font-family:'Fredoka','Nunito',sans-serif; font-size:26px; font-weight:600; color:var(--g900); letter-spacing:-.2px; line-height:1.2; }
.ph-t2{ margin-top:3px; font-size:13px; font-weight:700; color:var(--g700); }

/* ── KARTU FORM ── */
[class*="st-key-card_"]{
  background:#FFFFFF; border:1px solid var(--line); border-radius:24px;
  box-shadow:0 6px 22px rgba(10,46,99,.09); padding:6px 22px 20px 22px;
}
.kc-head{ display:flex; align-items:center; gap:10px; padding:10px 0 12px; border-bottom:1px solid var(--g100); }
.kc-leaf{ width:12px; height:12px; border-radius:0 100% 0 100%; background:#5BB04A; transform:rotate(-8deg); flex-shrink:0; }
.kc-title{ font-family:'Fredoka','Nunito',sans-serif; font-size:16px; font-weight:600; color:var(--g900); }
.kc-badge{ margin-left:auto; font-size:10px; font-weight:800; letter-spacing:.8px; text-transform:uppercase;
  background:var(--g100); color:var(--g800); border:1px solid var(--g200); padding:3px 10px; border-radius:999px; }

/* Kotak UPDATE (amber) — kini benar-benar terpasang lewat container ber-key */
.st-key-nc_update [data-testid="stCheckbox"]{
  background:#FFFBEB !important; border:1.5px solid #FCD34D !important; border-left:4px solid #D97706 !important;
}
.st-key-nc_update [data-testid="stCheckbox"]:has(input:checked){
  background:linear-gradient(135deg,#FEF3C7 0%,#FFF8E1 100%) !important; border-color:#D97706 !important;
}
.st-key-nc_update [data-testid="stCheckbox"] label p{ color:#92400E !important; }

/* ── KOMPONEN FORM: font & gaya seragam (radio, select, angka, teks, caption) ── */
/* Radio di area utama → pilihan minimalis berbentuk kapsul */
.stApp :is([data-testid="stMain"], section.main) [data-testid="stRadio"] [role="radiogroup"]{ gap:8px !important; }
.stApp :is([data-testid="stMain"], section.main) [data-testid="stRadio"] label{
  background:#FFFFFF; border:1.5px solid var(--g200); border-radius:14px;
  padding:9px 14px !important; margin:0 !important; cursor:pointer; transition:all .15s ease;
}
.stApp :is([data-testid="stMain"], section.main) [data-testid="stRadio"] label:hover{ background:var(--g50); border-color:var(--g500); }
.stApp :is([data-testid="stMain"], section.main) [data-testid="stRadio"] label:has(input:checked){
  background:var(--g100); border-color:var(--g600); box-shadow:0 2px 8px rgba(42,125,201,.16);
}
[data-testid="stRadio"] label p{
  font-family:'Nunito',sans-serif !important; font-size:13.5px !important; font-weight:700 !important;
  color:var(--ink) !important; margin:0 !important;
}
/* Bulatan radio: biru (bukan merah bawaan) */
.stApp :is([data-testid="stMain"], section.main) [data-testid="stRadio"] label > div:first-child{
  background-color:#FFFFFF !important; border-color:var(--g500) !important;
}
.stApp :is([data-testid="stMain"], section.main) [data-testid="stRadio"] label:has(input:checked) > div:first-child{
  background-color:var(--g600) !important; border-color:var(--g600) !important;
}
/* Radio horizontal (Ya/Tidak): kapsul rapat, tidak melebar */
[data-testid="stRadio"] [role="radiogroup"][aria-orientation="horizontal"] label{ width:auto !important; }

/* Selectbox / multiselect */
[data-baseweb="select"] *{ font-family:'Nunito',sans-serif !important; }
[data-baseweb="select"] div[value],[data-baseweb="select"] [class*="singleValue"],[data-baseweb="select"] input{
  font-size:14px !important; font-weight:600 !important; color:var(--ink) !important;
}
[data-baseweb="select"] svg{ fill:var(--g700) !important; }
/* Teks isian & angka */
.stTextInput input,.stNumberInput input,.stDateInput input,.stTextArea textarea{
  font-family:'Nunito',sans-serif !important; font-weight:600 !important; color:var(--ink) !important;
}
.stTextInput input::placeholder,.stTextArea textarea::placeholder{ color:#A3B5C2 !important; font-weight:600 !important; }
[data-testid="stNumberInput"] button{ background:var(--g50) !important; color:var(--g800) !important; border-color:var(--g200) !important; }
[data-testid="stNumberInput"] button:hover{ background:var(--g100) !important; }
/* Caption, tooltip bantuan, expander */
[data-testid="stCaptionContainer"],[data-testid="stCaptionContainer"] p{
  font-family:'Nunito',sans-serif !important; color:var(--muted) !important; font-size:12.5px !important; font-weight:600 !important;
}
[data-testid="stTooltipIcon"] svg{ color:var(--g500) !important; fill:var(--g500) !important; }
[data-testid="stExpander"] summary,[data-testid="stExpander"] summary p{ font-family:'Nunito',sans-serif !important; }
.stApp code,.stApp pre{ font-family:ui-monospace,'SFMono-Regular',Consolas,monospace !important; }

/* Sub-tab di dalam halaman (METAR): versi ringan, bukan panel biru */
[data-testid="stTabs"] [data-baseweb="tab-list"]{
  background:#FFFFFF !important; border:1px solid var(--line) !important; box-shadow:0 3px 12px rgba(10,46,99,.07) !important;
}
[data-testid="stTabs"] [data-baseweb="tab"]{ color:var(--g700) !important; }
[data-testid="stTabs"] [data-baseweb="tab"]:hover{ background:var(--g100) !important; color:var(--g900) !important; }
[data-testid="stTabs"] [aria-selected="true"]{
  background:var(--g700) !important; color:#FFFFFF !important; box-shadow:0 3px 10px rgba(21,101,181,.35) !important;
}
/* Aksen primer Streamlit (merah bawaan) → biru BMKG */
section[data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) > div:first-child{
  background-color:var(--g700) !important; border-color:var(--g700) !important;
}
[data-baseweb="tab-highlight"]{ background-color:var(--g700) !important; }
[data-testid="stTabs"] [aria-selected="true"]{ border-bottom-color:var(--g700) !important; }
</style>
""", unsafe_allow_html=True)

# =========================
# NAVIGASI (SIDEBAR) & KERANGKA HALAMAN
# =========================
def _kontainer(key, **kw):
    """Container ber-key (Streamlit >= 1.39). Fallback: container biasa."""
    try:
        return st.container(key=key, **kw)
    except TypeError:
        return st.container(**kw)


def kartu(judul, ikon="🍃", key="x", badge=None):
    """Kartu putih ber-header daun. Pemakaian: with kartu(...):"""
    box = _kontainer(f"card_{key}")
    with box:
        lencana = f'<span class="kc-badge">{badge}</span>' if badge else ""
        st.markdown(
            f'<div class="kc-head"><span class="kc-leaf"></span>'
            f'<span class="kc-title">{ikon}&nbsp; {judul}</span>{lencana}</div>',
            unsafe_allow_html=True,
        )
    return box


# (kunci, label menu, judul halaman, subjudul)
HALAMAN = [
    ("nowcasting", "🌧️  NOWCASTING", "Nowcasting — Peringatan Dini Cuaca",
     "Hujan sedang–lebat · Petir · Angin kencang — Kabupaten Manggarai Barat"),
    ("adwrng", "✈️  AD WRNG", "Aerodrome Warning (AD WRNG)",
     "Peringatan cuaca aerodrome — waktu dalam UTC, konversi WITA otomatis"),
    ("wswrng", "🌪️  WS WRNG", "Wind Shear Warning (WS WRNG)",
     "Sandi & narasi sesuai Perka BMKG No. 18/2015 Lampiran A"),
    ("maritim", "🌊  MARITIM", "Prakiraan Cuaca Maritim",
     "Ekstraksi tinggi gelombang dari PDF menjadi pesan WhatsApp siap kirim"),
    ("metar", "📡  METAR STATISTIK", "Statistik METAR",
     "Analisis angin, visibility, awan & deteksi perubahan untuk bahan TAF"),
    ("tafval", "✅  TAF VALIDATOR", "TAF Validator",
     "Pemeriksaan sandi TAF terhadap SOP/024/DM/X/2025 — koreksi & rekomendasi perbaikan"),
    ("siaran", "📻  SIARAN RADIO", "Narasi Siaran Radio RRI",
     "Gambar prakiraan Kab. Manggarai Barat + PDF maritim menjadi dokumen Word narasi siaran"),
]

with st.sidebar:
    st.markdown(f"""
    <div class="side-brand">
        <img src="data:image/webp;base64,{logo_base64}" alt="Logo BMKG">
        <div>
            <div class="sb-t1">KOMODO</div>
            <div class="sb-t2">Forecast System</div>
        </div>
    </div>
    <div class="side-station">Stasiun Meteorologi Komodo<br>Manggarai Barat</div>
    <div class="side-label">Menu Utama</div>
    """, unsafe_allow_html=True)

    menu_label = st.radio(
        "Menu", [h[1] for h in HALAMAN], key="nav_menu", label_visibility="collapsed"
    )

    _utc = datetime.now(timezone.utc)
    _wita = _utc + timedelta(hours=8)
    st.markdown(f"""
    <div class="side-clock">
        <div class="clk-row"><span>UTC</span><b>{_utc:%H:%M}</b></div>
        <div class="clk-row"><span>WITA</span><b>{_wita:%H:%M}</b></div>
        <div class="clk-date">{_wita:%d-%m-%Y} · diperbarui tiap interaksi</div>
    </div>
    <div class="side-tip">
        <b>💡 Tips</b><br>
        Ketik jam 4 digit, mis. <b>0930</b>. Tombol Generate aktif otomatis
        setelah semua isian wajib valid.
    </div>
    """, unsafe_allow_html=True)

_cur = next(h for h in HALAMAN if h[1] == menu_label)
halaman_aktif = _cur[0]

st.markdown(f"""
<div class="page-head">
    <div class="ph-text">
        <div class="ph-t1">{_cur[2]}</div>
        <div class="ph-t2">{_cur[3]}</div>
    </div>
    <div class="bmkg-header-badge">
        <div class="live-dot"></div>
        <span class="live-label">Live</span>
    </div>
</div>
""", unsafe_allow_html=True)

# Semua halaman tetap dijalankan tiap rerun (state isian tidak hilang saat pindah menu);
# halaman yang tidak aktif cukup disembunyikan lewat CSS.
_sembunyi = ",".join(f".st-key-page_{k}" for k, *_ in HALAMAN if k != halaman_aktif)
st.markdown(f"<style>{_sembunyi}{{display:none !important;}}</style>", unsafe_allow_html=True)

page_nowcasting = _kontainer("page_nowcasting")
page_adwrng = _kontainer("page_adwrng")
page_wswrng = _kontainer("page_wswrng")
page_maritim = _kontainer("page_maritim")
page_metar = _kontainer("page_metar")
page_tafval = _kontainer("page_tafval")
page_siaran = _kontainer("page_siaran")

# ══════════════════════════════════════════════════
# TAB 1 — NOWCASTING
# ══════════════════════════════════════════════════
with page_nowcasting:

    shp_path = config.asset("shp/WADM_KEC_MANGGARAIBARAT.shp")
    gdf = gpd.read_file(shp_path)
    wilayah_list = sorted(gdf["WADMKC"].dropna().unique())

    bulan_indo_list = [
        "Januari","Februari","Maret","April","Mei","Juni",
        "Juli","Agustus","September","Oktober","November","Desember"
    ]

    col_form, col_side = st.columns([3, 2], gap="large")

    with col_form:
        with kartu("Jenis Peringatan & Fenomena", "🌩️", "nc_fenomena"):
            with _kontainer("nc_update"):
                is_update = st.checkbox(
                    "🔄  UPDATE — Tandai jika ini adalah Update dari warning sebelumnya",
                    value=False
                )
            if is_update:
                st.info("⚠️ Mode UPDATE aktif. Pastikan waktu dan wilayah sudah diperbarui.", icon=None)
            # ── FENOMENA — tiga pilihan independen, boleh 1, 2, atau ketiganya ──
            st.markdown(
                '<div class="group-label">🌩️ Fenomena Cuaca Signifikan</div>',
                unsafe_allow_html=True
            )

            col_h, col_p, col_a = st.columns(3, gap="small")
            with col_h:
                potensi_hujan = st.checkbox(
                    "🌧️  Hujan Sedang–Lebat", value=True, key="fen_hujan"
                )
            with col_p:
                potensi_petir = st.checkbox(
                    "⚡  Petir", value=True, key="fen_petir"
                )
            with col_a:
                potensi_angin = st.checkbox(
                    "🌬️  Angin Kencang", value=True, key="fen_angin"
                )

            # Daftar fenomena terpilih — dipakai ringkasan pre-flight & gerbang Generate.
            fenomena_terpilih = [
                label for aktif, label in (
                    (potensi_hujan, "Hujan Sedang-Lebat"),
                    (potensi_petir, "Petir"),
                    (potensi_angin, "Angin Kencang"),
                ) if aktif
            ]

            if not fenomena_terpilih:
                st.warning("⚠️ Minimal satu fenomena wajib dipilih sebelum Generate.")

        with kartu("Tanggal & Waktu Berlaku", "⏱️", "nc_waktu", badge="WITA"):
            tanggal_input = st.date_input("🗓️ Tanggal", config.hari_ini_wita())
            tanggal = f"{tanggal_input.day} {bulan_indo_list[tanggal_input.month-1]} {tanggal_input.year}"

            col1, col2, col3 = st.columns(3)
            with col1:
                jam_narasi = input_jam_manual(
                    "🕒 Jam Narasi (WITA)", key="jam_narasi_wita", default="09:15"
                )
            with col2:
                jam_mulai = input_jam_manual(
                    "⏰ Jam Mulai (WITA)", key="jam_mulai_wita", default="09:30"
                )
            with col3:
                jam_akhir = input_jam_manual(
                    "⌛ Jam Akhir (WITA)", key="jam_akhir_wita", default="11:40"
                )

            st.markdown(
                '<div class="jam-hint">Ketik manual 4 digit — <strong>0930</strong>, '
                '<strong>09:30</strong>, atau <strong>09.30</strong>. '
                'Isian dirapikan otomatis ke format HH:MM.</div>',
                unsafe_allow_html=True
            )

            # Pengganti st.stop(): halaman lain & ringkasan tetap tampil, tombol Generate saja yang terkunci.
            jam_ok = None not in (jam_narasi, jam_mulai, jam_akhir)
            if not jam_ok:
                st.markdown(
                    '<div class="durasi-badge warning">⚠️ Lengkapi ketiga isian jam '
                    'dengan format HH:MM sebelum melanjutkan</div>',
                    unsafe_allow_html=True
                )
                jam_narasi_str = jam_mulai_str = jam_akhir_str = "—"
                jam = "—"
            else:
                jam_narasi_str = jam_narasi.strftime('%H.%M')
                jam_mulai_str  = jam_mulai.strftime('%H.%M')
                jam_akhir_str  = jam_akhir.strftime('%H.%M')
                jam = f"{jam_mulai_str} – {jam_akhir_str} WITA"

                # Durasi otomatis — feedback real-time
                durasi = selisih_jam(jam_mulai, jam_akhir)
                if durasi:
                    st.markdown(
                        f'<div class="durasi-badge">⏱️ Durasi peringatan: <strong>{durasi}</strong></div>',
                        unsafe_allow_html=True
                    )
                else:
                    st.markdown(
                        '<div class="durasi-badge warning">⚠️ Jam akhir harus lebih besar dari jam mulai</div>',
                        unsafe_allow_html=True
                    )
                jam_ok = bool(durasi)

        with kartu("Wilayah Peringatan", "📍", "nc_wilayah"):
            st.markdown(
                '<div class="group-label">🟠 Bahaya Utama — wilayah peringatan</div>',
                unsafe_allow_html=True
            )
            wilayah_orange = st.multiselect(
                "Pilih kecamatan dengan potensi bahaya utama",
                wilayah_list,
                label_visibility="collapsed"
            )
            st.markdown(
                '<div class="group-label">🟡 Potensi Berkembang — wilayah meluas</div>',
                unsafe_allow_html=True
            )
            wilayah_kuning_options = [w for w in wilayah_list if w not in wilayah_orange]
            wilayah_kuning = st.multiselect(
                "Pilih kecamatan yang berpotensi meluas",
                wilayah_kuning_options,
                label_visibility="collapsed"
            )

            # Peringatan wilayah kosong
            if not wilayah_orange:
                st.warning("⚠️ Wilayah Peringatan (🟠) belum dipilih. Wajib diisi sebelum Generate.")

        with kartu("Forecaster On Duty", "👤", "nc_petugas"):
            nama_petugas = st.selectbox(
                "Forecaster On Duty",
                ["DIKA", "DEWA", "BEST", "ROBBY", "INDRA"],
                label_visibility="collapsed"
            )

    with col_side:
        # ── PRE-FLIGHT SUMMARY — Review sebelum Generate ──
        fenomena_str_nc = " + ".join(fenomena_terpilih) if fenomena_terpilih else "—"
        fenomena_cls_nc = "ok" if fenomena_terpilih else "empty"
        w_orange_str = ", ".join(wilayah_orange) if wilayah_orange else "—"
        w_kuning_str = ", ".join(wilayah_kuning) if wilayah_kuning else "—"
        orange_cls = "ok" if wilayah_orange else "empty"
        update_str = "✅ YA — MODE UPDATE" if is_update else "Tidak"

        st.markdown(f"""
        <div class="preflight-card">
            <div class="preflight-head">
                <span style="font-size:15px">🔍</span>
                <span class="preflight-head-label">Ringkasan — Periksa sebelum Generate</span>
            </div>
            <div class="preflight-body">
                <div class="pf-item">
                    <span class="pf-label">Tanggal</span>
                    <span class="pf-value ok">{tanggal}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Petugas</span>
                    <span class="pf-value ok">{nama_petugas}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Jam Narasi</span>
                    <span class="pf-value ok">{jam_narasi_str} WITA</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Jam Berlaku</span>
                    <span class="pf-value ok">{jam}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Mode Update</span>
                    <span class="pf-value {'ok' if is_update else ''}">{update_str}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Fenomena</span>
                    <span class="pf-value {fenomena_cls_nc}">{fenomena_str_nc}</span>
                </div>
                <div class="pf-item" style="grid-column: 1 / -1">
                    <span class="pf-label">🟠 Wilayah Peringatan</span>
                    <span class="pf-value {orange_cls}">{w_orange_str}</span>
                </div>
                <div class="pf-item" style="grid-column: 1 / -1">
                    <span class="pf-label">🟡 Wilayah Meluas</span>
                    <span class="pf-value">{w_kuning_str}</span>
                </div>
            </div>
        </div>
        """, unsafe_allow_html=True)


        # ── GENERATE ──
        generate_disabled = (not wilayah_orange) or (not fenomena_terpilih) or (not jam_ok)
        if st.button("🚀 Generate Nowcasting", disabled=generate_disabled):
            output, text_web = generate_image(
                shp_path=shp_path,
                canvas_path=config.asset("UJI2.jpg"),
                wilayah_orange=wilayah_orange,
                wilayah_kuning=wilayah_kuning,
                tanggal=tanggal,
                jam=jam,
                is_update=is_update,
                potensi_hujan=potensi_hujan,
                potensi_petir=potensi_petir,
                potensi_angin=potensi_angin,
                jam_narasi=jam_narasi_str
            )
            st.session_state["output"]        = output
            st.session_state["text_web"]      = text_web
            st.session_state["tanggal_input"] = tanggal_input
            st.session_state["jam_mulai"]     = jam_mulai
            st.session_state["nama_petugas"]  = nama_petugas

        st.markdown(f"""
        <div class="feature-card">
            <div class="feature-card-header">
                <div class="fc-dot"></div>
                <span class="fc-label">Peta Administrasi — Kabupaten Manggarai Barat</span>
            </div>
            <img class="map-img"
                 src="data:image/jpeg;base64,{peta_base64}"
                 alt="Peta Administrasi Kabupaten Manggarai Barat">
        </div>
        """, unsafe_allow_html=True)


    # ── HASIL & NARASI ──
    if "output" in st.session_state:
        col_res_img, col_res_txt = st.columns([3, 2], gap="large")
        with col_res_img:
            st.image(st.session_state["output"], use_container_width=True)
        with col_res_txt:

            st.markdown("""
            <div class="narasi-box">
                <div class="narasi-head">
                    <span style="font-size:15px">📢</span>
                    <span class="narasi-head-label">Narasi Peringatan Dini</span>
                </div>
            </div>
            """, unsafe_allow_html=True)

            st.text_area(
                "Salin teks narasi di bawah ini",
                st.session_state["text_web"],
                height=220
            )
            st.markdown("---")

            def buat_nama_file(tanggal_input, jam_mulai, nama_petugas):
                bulan_map = {
                    1:"Januari",2:"Februari",3:"Maret",4:"April",5:"Mei",6:"Juni",
                    7:"Juli",8:"Agustus",9:"September",10:"Oktober",11:"November",12:"Desember"
                }
                tanggal_str = f"{tanggal_input.day}{bulan_map[tanggal_input.month]}{tanggal_input.year}"
                jam_str = jam_mulai.replace(".", "") if isinstance(jam_mulai, str) else jam_mulai.strftime("%H%M")
                return f"{tanggal_str}_{jam_str}_{nama_petugas}.png"

            nama_file = buat_nama_file(
                st.session_state["tanggal_input"],
                st.session_state["jam_mulai"],
                st.session_state["nama_petugas"]
            )
            with open(st.session_state["output"], "rb") as berkas:
                st.download_button(
                    "⬇️ Unduh Arsip Nowcasting", data=berkas.read(),
                    file_name=config.nama_aman(nama_file), mime="image/png", key="arsip_nowcasting",
                )


# ══════════════════════════════════════════════════
# TAB 2 — AD WRNG
# ══════════════════════════════════════════════════
with page_adwrng:

    bulan_indo_adwrng = [
        "JANUARI","FEBRUARI","MARET","APRIL","MEI","JUNI",
        "JULI","AGUSTUS","SEPTEMBER","OKTOBER","NOVEMBER","DESEMBER"
    ]

    col_form, col_side = st.columns([3, 2], gap="large")

    with col_form:
        with kartu("Identitas Berita", "🗂️", "ad_identitas"):
            urutan_kejadian = st.number_input(
                "No. Kejadian",
                min_value=1,
                value=1,
                step=1
            )

            tanggal_input_adwrng = st.date_input(
                "Tanggal AD WRNG",
                config.hari_ini_utc(),
                key="adwrng_date"
            )

            tanggal_adwrng_str = (
                f"{tanggal_input_adwrng.day:02d} "
                f"{bulan_indo_adwrng[tanggal_input_adwrng.month-1]} "
                f"{tanggal_input_adwrng.year}"
            )

        with kartu("Waktu Berlaku (UTC)", "🌐", "ad_waktu", badge="UTC"):
            # ── CARD 2: WAKTU UTC (diketik manual, bebas menit) ──
            t_buat_utc = input_jam_manual(
                "🕑 Jam Pengamatan/Pembuatan (UTC)",
                key="buat_utc",
                default="00:45",
                help_text="Jam pengamatan/pembuatan dalam UTC. Ketik 0045 atau 00:45."
            )


            col_utc1, col_utc2 = st.columns(2)
            with col_utc1:
                t_mulai_utc = input_jam_manual(
                    "Jam Mulai Berlaku (UTC)", key="mulai_utc", default="01:00"
                )
            with col_utc2:
                t_selesai_utc = input_jam_manual(
                    "Jam Akhir Berlaku (UTC)", key="selesai_utc", default="03:00"
                )

            waktu_adwrng_valid = None not in (t_buat_utc, t_mulai_utc, t_selesai_utc)

            if waktu_adwrng_valid:
                # Adapter UI -> mesin: generate_adwrng.py mem-parse "HH.MM",

                waktu_pembuatan_utc = format_jam(t_buat_utc, ".")
                waktu_mulai_utc = format_jam(t_mulai_utc, ".")
                waktu_selesai_utc = format_jam(t_selesai_utc, ".")

                durasi_utc = selisih_jam(t_mulai_utc, t_selesai_utc)
                if durasi_utc:
                    wita_mulai = (
                        datetime.combine(tanggal_input_adwrng, t_mulai_utc) + timedelta(hours=8)
                    ).strftime("%H:%M")
                    wita_selesai = (
                        datetime.combine(tanggal_input_adwrng, t_selesai_utc) + timedelta(hours=8)
                    ).strftime("%H:%M")
                    st.markdown(
                        f'<div class="durasi-badge">🌐 Durasi berlaku: <strong>{durasi_utc}</strong> '
                        f'(UTC) · setara <strong>{wita_mulai}–{wita_selesai}</strong> WITA</div>',
                        unsafe_allow_html=True
                    )
                else:
                    st.markdown(
                        '<div class="durasi-badge warning">⚠️ Jam akhir harus lebih besar dari '
                        'jam mulai (UTC) — periode lintas tengah malam belum didukung</div>',
                        unsafe_allow_html=True
                    )
                    waktu_adwrng_valid = False
            else:
                waktu_pembuatan_utc = "—"
                waktu_mulai_utc = "—"
                waktu_selesai_utc = "—"
                st.markdown(
                    '<div class="durasi-badge warning">⚠️ Lengkapi ketiga isian jam UTC '
                    'dengan format HH:MM</div>',
                    unsafe_allow_html=True
                )

        with kartu("Fenomena & Kondisi", "🌩️", "ad_fenomena"):
            # ── CARD 3: FENOMENA ──

            fenomena = st.multiselect(
                "Fenomena yang Teramati",
                ["TS", "TSRA", "RA", "FG", "WS", "TURB", "VA", "SFC WSPD"],
                default=["SFC WSPD"]
            )

            if not fenomena:
                st.warning("⚠️ Minimal satu fenomena wajib dipilih.")

            # Kondisi angin — hanya muncul jika SFC WSPD dipilih
            if "SFC WSPD" in fenomena:

                col_a1, col_a2 = st.columns(2)
                with col_a1:
                    angin_teramati = st.number_input(
                        "Kecepatan Angin Teramati (KT)", min_value=1, value=8
                    )
                    lv_obs, bg_obs, fg_obs = level_angin(angin_teramati)
                    st.markdown(
                        f'<div class="angin-badge" style="background:{bg_obs};color:{fg_obs}">'
                        f'💨 {lv_obs} ({angin_teramati} KT)</div>',
                        unsafe_allow_html=True
                    )
                with col_a2:
                    angin_max = st.number_input(
                        "Kecepatan Angin Maksimum (KT)", min_value=1, value=20
                    )
                    lv_max, bg_max, fg_max = level_angin(angin_max)
                    st.markdown(
                        f'<div class="angin-badge" style="background:{bg_max};color:{fg_max}">'
                        f'⚡ {lv_max} ({angin_max} KT)</div>',
                        unsafe_allow_html=True
                    )

            else:
                angin_teramati = None
                angin_max      = None

            col_jenis, col_intsf = st.columns(2)
            with col_jenis:
                obs_fct = st.selectbox("Jenis Warning", ["OBS", "FCT"])
            with col_intsf:
                intensitas = st.selectbox("Intensitas", ["WKN", "NC", "INTSF"])

        with kartu("Forecaster", "👤", "ad_petugas"):
            # ── CARD 4: FORECASTER AD WRNG ──
            nama_petugas_adwrng = st.selectbox(
                "Forecaster AD WRNG",
                ["DIKA", "DEWA", "BEST", "ROBBY", "INDRA"],
                key="petugas_adwrng",
                label_visibility="collapsed"
            )

    with col_side:
        # ── PRE-FLIGHT SUMMARY AD WRNG ──
        fenomena_str = ", ".join(fenomena) if fenomena else "—"
        fenomena_cls = "ok" if fenomena else "empty"

        st.markdown(f"""
        <div class="preflight-card">
            <div class="preflight-head">
                <span style="font-size:15px">🔍</span>
                <span class="preflight-head-label">Ringkasan — Periksa sebelum Generate</span>
            </div>
            <div class="preflight-body">
                <div class="pf-item">
                    <span class="pf-label">Tanggal</span>
                    <span class="pf-value ok">{tanggal_adwrng_str}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">No. Kejadian</span>
                    <span class="pf-value ok">#{urutan_kejadian}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Mulai Berlaku (UTC)</span>
                    <span class="pf-value ok">{waktu_mulai_utc}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Akhir Berlaku (UTC)</span>
                    <span class="pf-value ok">{waktu_selesai_utc}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Dibuat (UTC)</span>
                    <span class="pf-value ok">{waktu_pembuatan_utc}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Petugas</span>
                    <span class="pf-value ok">{nama_petugas_adwrng}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Jenis / Intensitas</span>
                    <span class="pf-value ok">{obs_fct} / {intensitas}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Fenomena</span>
                    <span class="pf-value {fenomena_cls}">{fenomena_str}</span>
                </div>
            </div>
        </div>
        """, unsafe_allow_html=True)

        # ── GENERATE AD WRNG ──
        def buat_nama_file(tanggal_input, jam_mulai, nama_petugas):
            bulan_map = {
                1:"Januari",2:"Februari",3:"Maret",4:"April",5:"Mei",6:"Juni",
                7:"Juli",8:"Agustus",9:"September",10:"Oktober",11:"November",12:"Desember"
            }
            tanggal_str = f"{tanggal_input.day}{bulan_map[tanggal_input.month]}{tanggal_input.year}"
            jam_str = jam_mulai.replace(".", "") if isinstance(jam_mulai, str) else jam_mulai.strftime("%H%M")
            return f"{tanggal_str}_{jam_str}_{nama_petugas}.png"

        generate_adwrng_disabled = (not fenomena) or (not waktu_adwrng_valid)
        if generate_adwrng_disabled and fenomena and not waktu_adwrng_valid:
            st.info("ℹ️ Tombol Generate terkunci sampai seluruh jam UTC valid.")

        if st.button("🚀 Generate AD WRNG", disabled=generate_adwrng_disabled):
            output_adwrng = generate_adwrng(
                canvas_path=config.asset("AD_WRNG_CANVAS.png"),
                urutan_kejadian=urutan_kejadian,
                tanggal=tanggal_input_adwrng,
                waktu_mulai_utc=waktu_mulai_utc,
                waktu_selesai_utc=waktu_selesai_utc,
                waktu_pembuatan_utc=waktu_pembuatan_utc,
                fenomena=fenomena,
                obs_fct=obs_fct,
                intensitas=intensitas,
                angin_teramati=angin_teramati,
                angin_max=angin_max
            )
            st.session_state["output_adwrng"]       = output_adwrng
            st.session_state["tanggal_adwrng"]      = tanggal_input_adwrng
            st.session_state["waktu_mulai_adwrng"]  = waktu_mulai_utc
            st.session_state["petugas_adwrng_nama"] = nama_petugas_adwrng


    if "output_adwrng" in st.session_state:
        st.success("✅ AD WRNG berhasil dibuat")
        col_res_img, col_res_txt = st.columns([3, 2], gap="large")
        with col_res_img:
            st.image(st.session_state["output_adwrng"], use_container_width=True)
        with col_res_txt:
            st.markdown("---")
            nama_file = buat_nama_file(
                st.session_state["tanggal_adwrng"],
                st.session_state["waktu_mulai_adwrng"],
                st.session_state["petugas_adwrng_nama"]
            )
            with open(st.session_state["output_adwrng"], "rb") as berkas:
                st.download_button(
                    "⬇️ Unduh Arsip AD WRNG", data=berkas.read(),
                    file_name=config.nama_aman(nama_file), mime="image/png", key="arsip_adwrng",
                )


# ══════════════════════════════════════════════════
# TAB — WS WRNG (Wind Shear Warning, Perka BMKG No. 18/2015 Lampiran A)
# ══════════════════════════════════════════════════
with page_wswrng:

    # Label tampilan untuk setiap opsi lokasi kejadian (key internal -> label UI)
    LOKASI_LABEL = {
        "IN_APCH": "Di daerah APPROACH (tanpa nomor runway)",
        "APCH_RWY": "APPROACH RUNWAY tertentu",
        "IN_CLIMBOUT": "Di daerah CLIMB-OUT (tanpa nomor runway)",
        "CLIMBOUT_RWY": "CLIMB-OUT RUNWAY tertentu",
    }
    LOKASI_LABEL_TERBALIK = {v: k for k, v in LOKASI_LABEL.items()}

    col_form, col_side = st.columns([3, 2], gap="large")

    with col_form:
        with kartu("Identitas Berita", "🗂️", "ws_identitas"):
            # ── NOMOR & TANGGAL ──
            col_no_ws, col_tgl_ws = st.columns(2)
            with col_no_ws:
                urutan_kejadian_ws = st.number_input(
                    "No. WS WRNG", min_value=1, value=1, step=1, key="ws_urutan"
                )
            with col_tgl_ws:
                tanggal_input_ws = st.date_input(
                    "Tanggal WS WRNG", config.hari_ini_utc(), key="ws_date"
                )

            tanggal_ws_str = (
                f"{tanggal_input_ws.day:02d} "
                f"{BULAN_INDO_WS[tanggal_input_ws.month-1]} "
                f"{tanggal_input_ws.year}"
            )


            # ── JAM PEMBUATAN / TERBIT (UTC) ──
            t_buat_utc_ws = input_jam_manual(
                "🕑 Jam Pembuatan/Terbit Berita (UTC)",
                key="ws_buat_utc",
                default="00:45",
                help_text="Waktu diterbitkannya berita WS WRNG dalam UTC. Ketik 0045 atau 00:45."
            )

        with kartu("Periode Validitas", "⏱️", "ws_validitas", badge="UTC"):
            # ── MODE VALIDITAS ──
            # Sesuai Lampiran A: VALID TL (dari laporan pilot/pengamatan otomatis,
            # hanya diketahui waktu berakhir) ATAU VALID rentang penuh (dari prakiraan).
            mode_validitas_label = st.radio(
                "Mode Periode Validitas",
                ["VALID TL — dari Laporan Pilot / Pengamatan Otomatis", "VALID rentang — dari Prakiraan (FCST)"],
                key="ws_mode_validitas",
                label_visibility="collapsed"
            )
            valid_mode_ws = "TL" if mode_validitas_label.startswith("VALID TL") else "RANGE"

            if valid_mode_ws == "TL":
                t_valid_akhir_ws = input_jam_manual(
                    "Jam Berakhir Validitas (UTC)", key="ws_valid_akhir_tl", default="01:30",
                    help_text="Waktu berakhirnya validitas WS WRNG (GeGegege) dalam UTC."
                )
                t_valid_awal_ws = None
                waktu_ws_valid = t_buat_utc_ws is not None and t_valid_akhir_ws is not None
            else:
                col_va1, col_va2 = st.columns(2)
                with col_va1:
                    t_valid_awal_ws = input_jam_manual(
                        "Jam Mulai Validitas (UTC)", key="ws_valid_awal_range", default="01:00"
                    )
                with col_va2:
                    t_valid_akhir_ws = input_jam_manual(
                        "Jam Akhir Validitas (UTC)", key="ws_valid_akhir_range", default="02:00"
                    )
                waktu_ws_valid = None not in (t_buat_utc_ws, t_valid_awal_ws, t_valid_akhir_ws)
                if waktu_ws_valid and t_valid_akhir_ws <= t_valid_awal_ws:
                    st.markdown(
                        '<div class="durasi-badge warning">⚠️ Jam akhir validitas harus lebih besar dari jam mulai '
                        '(UTC) — periode lintas tengah malam belum didukung</div>',
                        unsafe_allow_html=True
                    )
                    waktu_ws_valid = False

            if not waktu_ws_valid:
                st.markdown(
                    '<div class="durasi-badge warning">⚠️ Lengkapi seluruh isian jam UTC dengan format HH:MM</div>',
                    unsafe_allow_html=True
                )

        with kartu("Fenomena & Lokasi", "🌪️", "ws_fenomena"):
            # ── FENOMENA (WS vs MBST) ──
            st.markdown(
                '<div class="group-label">🌪️ Jenis Fenomena</div>',
                unsafe_allow_html=True
            )
            fenomena_type_label = st.radio(
                "Jenis Fenomena",
                ["WS — Wind Shear (dengan derajat intensitas)", "MBST — Microburst (tanpa derajat intensitas)"],
                key="ws_fenomena_type",
                label_visibility="collapsed"
            )
            fenomena_type_ws = "WS" if fenomena_type_label.startswith("WS") else "MBST"

            if fenomena_type_ws == "WS":
                intensitas_ws_label = st.selectbox(
                    "Intensitas", ["(tidak dicantumkan)", "MOD — Moderate", "SEV — Severe"],
                    key="ws_intensitas"
                )
                intensitas_ws_val = None if intensitas_ws_label.startswith("(") else intensitas_ws_label.split(" ")[0]
            else:
                intensitas_ws_val = None
                st.caption("ℹ️ MBST tidak memiliki kelompok intensitas MOD/SEV sesuai Lampiran A.")

            # ── LOKASI KEJADIAN ──
            lokasi_label_ws = st.selectbox(
                "Lokasi Kejadian", list(LOKASI_LABEL.values()), key="ws_lokasi"
            )
            lokasi_ws = LOKASI_LABEL_TERBALIK[lokasi_label_ws]

            if lokasi_ws in ("APCH_RWY", "CLIMBOUT_RWY"):
                runway_ws = st.text_input(
                    "Nomor Runway (contoh: 07)", value="07", key="ws_runway", max_chars=3
                )
            else:
                runway_ws = None

        with kartu("Sumber Data", "📡", "ws_sumber"):
            # ── SUMBER DATA ──
            sumber_data_label = st.radio(
                "Sumber Data",
                ["REP AT — Laporan Pilot", "OBS AT — Pengamatan Otomatis", "FCST — Prakiraan"],
                key="ws_sumber_data",
                label_visibility="collapsed"
            )
            sumber_data_ws = sumber_data_label.split(" ")[0]  # REP / OBS / FCST

            jam_sumber_ws = None
            tipe_pesawat_ws = None
            sumber_ws_valid = True

            if sumber_data_ws == "REP":
                col_r1, col_r2 = st.columns(2)
                with col_r1:
                    t_jam_sumber_ws = input_jam_manual(
                        "Jam Diterima Laporan (UTC)", key="ws_jam_rep", default="01:10"
                    )
                with col_r2:
                    tipe_pesawat_ws = st.text_input(
                        "Tipe/Registrasi Pesawat (FFFFF)", value="B737", key="ws_tipe_pesawat"
                    )
                sumber_ws_valid = t_jam_sumber_ws is not None and bool(tipe_pesawat_ws)
                jam_sumber_ws = format_jam(t_jam_sumber_ws, ".") if t_jam_sumber_ws else None
                if not sumber_ws_valid:
                    st.markdown(
                        '<div class="durasi-badge warning">⚠️ Jam terima laporan dan tipe pesawat wajib diisi</div>',
                        unsafe_allow_html=True
                    )

            elif sumber_data_ws == "OBS":
                sertakan_jam_obs = st.checkbox(
                    "Sertakan jam pengamatan (opsional sesuai Lampiran A)", value=True, key="ws_obs_pakai_jam"
                )
                if sertakan_jam_obs:
                    t_jam_sumber_ws = input_jam_manual(
                        "Jam Pengamatan (UTC)", key="ws_jam_obs", default="01:05"
                    )
                    sumber_ws_valid = t_jam_sumber_ws is not None
                    jam_sumber_ws = format_jam(t_jam_sumber_ws, ".") if t_jam_sumber_ws else None
                else:
                    jam_sumber_ws = None
                    sumber_ws_valid = True

            # FCST: tidak butuh field tambahan

        with kartu("Kelompok Angin", "💨", "ws_angin"):
            # ── KELOMPOK ANGIN ──
            wind_mode_label = st.radio(
                "Kelompok Angin",
                ["Profil 2-Layer (SFC WIND + WIND pada ketinggian)", "LOSS/GAIN Headwind di Approach"],
                key="ws_wind_mode",
                label_visibility="collapsed"
            )
            wind_mode_ws = "PROFILE" if wind_mode_label.startswith("Profil") else "LOSS_GAIN"

            sfc_dir_ws = sfc_speed_ws = level_height_ws = level_dir_ws = level_speed_ws = None
            include_level_wind_ws = False
            lg_type_ws = lg_speed_ws = lg_runway_ws = None

            if wind_mode_ws == "PROFILE":
                col_w1, col_w2 = st.columns(2)
                with col_w1:
                    sfc_dir_ws = st.number_input("Arah Angin Permukaan (°)", 0, 360, 100, key="ws_sfc_dir")
                with col_w2:
                    sfc_speed_ws = st.number_input("Kecepatan Permukaan (KT)", 0, 150, 10, key="ws_sfc_speed")

                # BARU (Poin 2): angin pada ketinggian tertentu kini opsional.
                # Jika forecaster memilih "Tidak", sandi & narasi otomatis berhenti
                # di kelompok SFC WIND saja (tanpa hhhFT-WIND).
                sertakan_level_label = st.radio(
                    "Sertakan data angin pada ketinggian tertentu (hhhFT-WIND)?",
                    ["Tidak", "Ya"],
                    key="ws_pakai_level_wind",
                    horizontal=True,
                )
                include_level_wind_ws = (sertakan_level_label == "Ya")

                if include_level_wind_ws:
                    col_w3, col_w4, col_w5 = st.columns(3)
                    with col_w3:
                        level_height_ws = st.number_input("Ketinggian Level (FT)", 0, 5000, 200, step=50, key="ws_level_height")
                    with col_w4:
                        level_dir_ws = st.number_input("Arah Angin di Level (°)", 0, 360, 100, key="ws_level_dir")
                    with col_w5:
                        level_speed_ws = st.number_input("Kecepatan di Level (KT)", 0, 150, 26, key="ws_level_speed")
            else:
                col_lg1, col_lg2, col_lg3 = st.columns(3)
                with col_lg1:
                    lg_type_ws = st.selectbox("Jenis", ["LOSS", "GAIN"], key="ws_lg_type")
                with col_lg2:
                    lg_speed_ws = st.number_input("Kecepatan (KT)", 0, 150, 30, key="ws_lg_speed")
                with col_lg3:
                    lg_runway_ws = st.text_input("Runway (nn)", value="07", key="ws_lg_runway", max_chars=3)
                # BARU (Poin 1): jarak tidak lagi diisi forecaster -- SELALU 1 NM
                # (dikonversi otomatis ke ~2 KM untuk kebutuhan format sandi Lampiran A).
                st.caption(
                    f"ℹ️ Jarak LOSS/GAIN headwind mengikuti kebijakan baku: "
                    f"**{LG_DISTANCE_NM} Nautical Mile** (≈{LG_DISTANCE_KM} KM) dari final "
                    f"approach runway — nilai ini tetap dan tidak dapat diubah."
                )

        with kartu("Forecaster", "👤", "ws_petugas"):
            # ── FORECASTER ──
            nama_petugas_ws = st.selectbox(
                "Forecaster WS WRNG",
                ["DIKA", "DEWA", "BEST", "ROBBY", "INDRA"],
                key="petugas_ws",
                label_visibility="collapsed"
            )

    with col_side:
        # ── PRE-FLIGHT SUMMARY ──
        lokasi_ringkas = f"{lokasi_label_ws}" + (f" RWY{runway_ws}" if runway_ws else "")
        intensitas_ringkas = intensitas_ws_val or "—"
        valid_ringkas = (
            f"TL s.d. {t_valid_akhir_ws.strftime('%H:%M') if t_valid_akhir_ws else '—'}"
            if valid_mode_ws == "TL" else
            f"{t_valid_awal_ws.strftime('%H:%M') if t_valid_awal_ws else '—'}–"
            f"{t_valid_akhir_ws.strftime('%H:%M') if t_valid_akhir_ws else '—'}"
        )
        sumber_ringkas = sumber_data_label

        st.markdown(f"""
        <div class="preflight-card">
            <div class="preflight-head">
                <span style="font-size:15px">🔍</span>
                <span class="preflight-head-label">Ringkasan — Periksa sebelum Generate</span>
            </div>
            <div class="preflight-body">
                <div class="pf-item">
                    <span class="pf-label">Tanggal</span>
                    <span class="pf-value ok">{tanggal_ws_str}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">No. WS WRNG</span>
                    <span class="pf-value ok">#{urutan_kejadian_ws}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Validitas (UTC)</span>
                    <span class="pf-value ok">{valid_ringkas}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Petugas</span>
                    <span class="pf-value ok">{nama_petugas_ws}</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Fenomena</span>
                    <span class="pf-value ok">{fenomena_type_ws} ({intensitas_ringkas})</span>
                </div>
                <div class="pf-item">
                    <span class="pf-label">Lokasi</span>
                    <span class="pf-value ok">{lokasi_ringkas}</span>
                </div>
                <div class="pf-item" style="grid-column: 1 / -1">
                    <span class="pf-label">Sumber Data</span>
                    <span class="pf-value ok">{sumber_ringkas}</span>
                </div>
                <div class="pf-item" style="grid-column: 1 / -1">
                    <span class="pf-label">Kelompok Angin</span>
                    <span class="pf-value ok">{wind_mode_label}</span>
                </div>
            </div>
        </div>
        """, unsafe_allow_html=True)


        def buat_nama_file_ws(tanggal_input, jam_acuan, nama_petugas):
            bulan_map = {
                1: "Januari", 2: "Februari", 3: "Maret", 4: "April", 5: "Mei", 6: "Juni",
                7: "Juli", 8: "Agustus", 9: "September", 10: "Oktober", 11: "November", 12: "Desember"
            }
            tanggal_str = f"{tanggal_input.day}{bulan_map[tanggal_input.month]}{tanggal_input.year}"
            jam_str = jam_acuan.replace(".", "") if isinstance(jam_acuan, str) else jam_acuan.strftime("%H%M")
            return f"WSWRNG_{tanggal_str}_{jam_str}_{nama_petugas}.png"

        # ── GERBANG VALIDASI SEBELUM GENERATE ──
        lokasi_butuh_runway_belum_diisi = lokasi_ws in ("APCH_RWY", "CLIMBOUT_RWY") and not runway_ws
        wind_belum_lengkap = (wind_mode_ws == "LOSS_GAIN" and not lg_runway_ws)
        generate_ws_disabled = (
            not waktu_ws_valid
            or not sumber_ws_valid
            or lokasi_butuh_runway_belum_diisi
            or wind_belum_lengkap
        )

        if generate_ws_disabled:
            st.info("ℹ️ Tombol Generate terkunci sampai seluruh isian wajib (jam UTC, sumber data, runway) valid.")

        if st.button("🚀 Generate WS WRNG", disabled=generate_ws_disabled, key="btn_generate_ws"):
            waktu_pembuatan_utc_ws = format_jam(t_buat_utc_ws, ".")
            waktu_valid_akhir_ws_str = format_jam(t_valid_akhir_ws, ".")
            waktu_valid_awal_ws_str = format_jam(t_valid_awal_ws, ".") if t_valid_awal_ws else None

            output_ws, sandi_ws, narasi_ws = generate_windshear(
                canvas_path=config.asset("WS_WRNG_CANVAS.png"),
                urutan_kejadian=urutan_kejadian_ws,
                tanggal=tanggal_input_ws,
                waktu_pembuatan_utc=waktu_pembuatan_utc_ws,
                valid_mode=valid_mode_ws,
                waktu_valid_akhir=waktu_valid_akhir_ws_str if valid_mode_ws == "TL" else None,
                waktu_valid_awal=waktu_valid_awal_ws_str if valid_mode_ws == "RANGE" else None,
                waktu_valid_akhir_range=waktu_valid_akhir_ws_str if valid_mode_ws == "RANGE" else None,
                fenomena_type=fenomena_type_ws,
                intensitas_ws=intensitas_ws_val,
                lokasi=lokasi_ws,
                runway=runway_ws,
                sumber_data=sumber_data_ws,
                jam_sumber=jam_sumber_ws,
                tipe_pesawat=tipe_pesawat_ws,
                wind_mode=wind_mode_ws,
                include_level_wind=include_level_wind_ws,
                sfc_dir=sfc_dir_ws, sfc_speed=sfc_speed_ws,
                level_height=level_height_ws, level_dir=level_dir_ws, level_speed=level_speed_ws,
                lg_type=lg_type_ws, lg_speed=lg_speed_ws, lg_runway=lg_runway_ws,
                forecaster_on_duty=nama_petugas_ws,
            )
            st.session_state["output_ws"] = output_ws
            st.session_state["sandi_ws"] = sandi_ws
            st.session_state["narasi_ws"] = narasi_ws
            st.session_state["tanggal_ws"] = tanggal_input_ws
            st.session_state["jam_acuan_ws"] = waktu_pembuatan_utc_ws
            st.session_state["petugas_ws_nama"] = nama_petugas_ws


    if "output_ws" in st.session_state:
        st.success("✅ WS WRNG berhasil dibuat")
        col_res_img, col_res_txt = st.columns([3, 2], gap="large")
        with col_res_img:
            st.image(st.session_state["output_ws"], use_container_width=True)
        with col_res_txt:

            st.markdown("""
            <div class="narasi-box">
                <div class="narasi-head">
                    <span style="font-size:15px">📟</span>
                    <span class="narasi-head-label">Sandi WS WRNG</span>
                </div>
            </div>
            """, unsafe_allow_html=True)
            st.code(st.session_state["sandi_ws"], language=None)

            st.markdown("""
            <div class="narasi-box">
                <div class="narasi-head">
                    <span style="font-size:15px">📢</span>
                    <span class="narasi-head-label">Narasi WS WRNG</span>
                </div>
            </div>
            """, unsafe_allow_html=True)
            st.text_area("Salin teks narasi di bawah ini", st.session_state["narasi_ws"], height=180)

            st.markdown("---")
            nama_file = buat_nama_file_ws(
                st.session_state["tanggal_ws"],
                st.session_state["jam_acuan_ws"],
                st.session_state["petugas_ws_nama"]
            )
            with open(st.session_state["output_ws"], "rb") as berkas:
                st.download_button(
                    "⬇️ Unduh Arsip WS WRNG", data=berkas.read(),
                    file_name=config.nama_aman(nama_file), mime="image/png", key="arsip_ws",
                )

    # ── SUB-BAGIAN: PEMBATALAN (CNL WS WRNG) ──
    with st.expander("🛑 Buat Pembatalan (CNL WS WRNG)"):
        col_cnl1, col_cnl2 = st.columns(2)
        with col_cnl1:
            no_dibatalkan = st.number_input(
                "No. WS WRNG yang Dibatalkan", min_value=1, value=int(urutan_kejadian_ws), step=1, key="ws_cnl_no_lama"
            )
        with col_cnl2:
            no_cnl_baru = st.number_input(
                "No. WS WRNG untuk Berita CNL Ini", min_value=1, value=int(urutan_kejadian_ws) + 1, step=1, key="ws_cnl_no_baru"
            )

        t_buat_cnl = input_jam_manual(
            "Jam Terbit CNL (UTC)", key="ws_cnl_jam_buat", default="01:40"
        )
        t_sisa_cnl = input_jam_manual(
            "Sisa Waktu Akhir Validitas Lama (UTC)", key="ws_cnl_jam_sisa", default="02:00",
            help_text="GcGcgcgc — sisa waktu dari akhir periode validitas WS WRNG yang dibatalkan."
        )

        cnl_valid = t_buat_cnl is not None and t_sisa_cnl is not None
        if not cnl_valid:
            st.markdown(
                '<div class="durasi-badge warning">⚠️ Lengkapi jam terbit CNL dan sisa waktu validitas</div>',
                unsafe_allow_html=True
            )

        if st.button("🚀 Generate CNL WS WRNG", disabled=not cnl_valid, key="btn_generate_cnl_ws"):
            output_cnl, sandi_cnl, narasi_cnl = generate_windshear_cnl(
                canvas_path=config.asset("WS_WRNG_CANVAS.png"),
                urutan_kejadian_dibatalkan=no_dibatalkan,
                urutan_kejadian_cnl=no_cnl_baru,
                tanggal=tanggal_input_ws,
                waktu_pembuatan_utc=format_jam(t_buat_cnl, "."),
                sisa_valid_akhir_utc=format_jam(t_sisa_cnl, "."),
                forecaster_on_duty=nama_petugas_ws,
            )
            st.session_state["output_cnl_ws"] = output_cnl
            st.session_state["sandi_cnl_ws"] = sandi_cnl
            st.session_state["narasi_cnl_ws"] = narasi_cnl
            st.session_state["tanggal_cnl_ws"] = tanggal_input_ws
            st.session_state["jam_acuan_cnl_ws"] = format_jam(t_buat_cnl, ".")
            st.session_state["petugas_cnl_ws_nama"] = nama_petugas_ws

        if "output_cnl_ws" in st.session_state:
            st.success("✅ CNL WS WRNG berhasil dibuat")
            st.image(st.session_state["output_cnl_ws"], use_container_width=True)
            st.code(st.session_state["sandi_cnl_ws"], language=None)
            st.text_area("Narasi Pembatalan", st.session_state["narasi_cnl_ws"], height=140, key="narasi_cnl_ws_area")

            nama_file_cnl = buat_nama_file_ws(
                st.session_state["tanggal_cnl_ws"],
                st.session_state["jam_acuan_cnl_ws"],
                st.session_state["petugas_cnl_ws_nama"]
            ).replace("WSWRNG_", "CNL_WSWRNG_")
            with open(st.session_state["output_cnl_ws"], "rb") as berkas:
                st.download_button(
                    "⬇️ Unduh Arsip CNL WS WRNG", data=berkas.read(),
                    file_name=config.nama_aman(nama_file_cnl), mime="image/png", key="arsip_cnl_ws",
                )



# ══════════════════════════════════════════════════
# TAB 3 — MARITIM (Ekstraksi PDF Prakiraan Cuaca Maritim BMKG)
# ══════════════════════════════════════════════════
with page_maritim:

    # ── STATE DEFAULT ──
    if "maritim_wilayah_config" not in st.session_state:
        st.session_state["maritim_wilayah_config"] = json.loads(
            json.dumps(maritim.DEFAULT_WILAYAH_CONFIG)
        )

    col_in, col_out = st.columns([2, 3], gap="large")

    with col_in:
        with kartu("Berkas & Parameter", "📥", "mar_input"):
            # ── DRAG & DROP UPLOADER ──
            uploaded_pdf = st.file_uploader(
                "📥 Seret & lepas (drag and drop) file PDF Prakiraan Cuaca Maritim di sini, "
                "atau klik untuk memilih file",
                type=["pdf"],
                accept_multiple_files=False,
                key="maritim_pdf_uploader",
                help="Maksimal 200MB. Hanya menerima file .pdf.",
            )

            if uploaded_pdf is not None:
                st.markdown(
                    f'<div class="durasi-badge">📄 File dimuat: <strong>{uploaded_pdf.name}</strong> '
                    f'({uploaded_pdf.size / 1024:.1f} KB)</div>',
                    unsafe_allow_html=True,
                )

            col_n1, col_n2 = st.columns(2)
            with col_n1:
                n_hari_maritim = st.number_input(
                    "Jumlah hari ditampilkan", min_value=1, max_value=7, value=3, step=1,
                    key="maritim_n_hari",
                )
            with col_n2:
                judul_header_input = st.text_input(
                    "Judul Header Pesan", value=maritim.DEFAULT_JUDUL_HEADER,
                    key="maritim_judul_header",
                )

            himbauan_input = st.text_area(
                "Himbauan Keselamatan", value=maritim.DEFAULT_HIMBAUAN,
                height=140, key="maritim_himbauan",
            )

            st.markdown('<div style="height:6px"></div>', unsafe_allow_html=True)

            process_disabled = uploaded_pdf is None
            if st.button("🔍 Ekstrak Data Gelombang", disabled=process_disabled, key="maritim_process_btn"):
                with st.spinner("Membaca PDF dan mengekstrak data gelombang..."):
                    try:
                        extraction = maritim.process_pdf(
                            uploaded_pdf,
                            st.session_state["maritim_wilayah_config"],
                        )
                        wa_message = maritim.build_wa_message(
                            extraction,
                            judul_header=judul_header_input,
                            himbauan=himbauan_input,
                            n_hari=int(n_hari_maritim),
                        )
                        st.session_state["maritim_extraction"] = extraction
                        st.session_state["maritim_wa_message"] = wa_message
                        st.session_state["maritim_source_name"] = uploaded_pdf.name
                    except maritim.ExtractionError as exc:
                        st.session_state.pop("maritim_extraction", None)
                        st.session_state.pop("maritim_wa_message", None)
                        st.error(f"❌ {exc}")

        with st.expander("⚙️ Konfigurasi Wilayah (opsional — edit jika perlu)"):
            st.caption(
                "Format JSON list wilayah. Setiap item wajib punya "
                "`nama_wilayah`, `keyword` (teks unik di PDF), dan `url`."
            )
            wilayah_json_str = st.text_area(
                "Konfigurasi Wilayah (JSON)",
                value=json.dumps(st.session_state["maritim_wilayah_config"], indent=2, ensure_ascii=False),
                height=220,
                label_visibility="collapsed",
                key="maritim_wilayah_json_input",
            )
            col_cfg1, col_cfg2 = st.columns(2)
            with col_cfg1:
                if st.button("💾 Terapkan Konfigurasi", key="maritim_apply_cfg"):
                    try:
                        parsed_cfg = json.loads(wilayah_json_str)
                        if not isinstance(parsed_cfg, list) or not parsed_cfg:
                            raise ValueError("Konfigurasi harus berupa list wilayah yang tidak kosong.")
                        for item in parsed_cfg:
                            if not all(k in item for k in ("nama_wilayah", "keyword", "url")):
                                raise ValueError(
                                    "Setiap wilayah wajib memiliki nama_wilayah, keyword, dan url."
                                )
                        st.session_state["maritim_wilayah_config"] = parsed_cfg
                        st.success("✅ Konfigurasi wilayah diperbarui.")
                    except Exception as cfg_err:
                        st.error(f"❌ Konfigurasi tidak valid: {cfg_err}")
            with col_cfg2:
                if st.button("↩️ Reset ke Default", key="maritim_reset_cfg"):
                    st.session_state["maritim_wilayah_config"] = json.loads(
                        json.dumps(maritim.DEFAULT_WILAYAH_CONFIG)
                    )
                    st.rerun()

        st.markdown('<div style="height:8px"></div>', unsafe_allow_html=True)

    with col_out:
        # ── HASIL EKSTRAKSI ──
        if "maritim_extraction" in st.session_state:
            extraction = st.session_state["maritim_extraction"]
            results = extraction["results"]

            any_data_found = any(res.wave_data for res in results.values())
            if not any_data_found:
                st.warning(
                    "⚠️ Tidak ada data gelombang yang ditemukan untuk wilayah manapun. "
                    "Periksa kembali keyword wilayah pada konfigurasi, atau pastikan "
                    "PDF yang diunggah adalah dokumen Prakiraan Cuaca Maritim BMKG."
                )

            st.markdown("#### 📊 Ringkasan per Wilayah")
            for nama, res in results.items():
                status = f"{len(res.wave_data)} tanggal ditemukan" if res.wave_data else "⚠️ tidak ada data"
                st.markdown(f"**{nama}** — {status}")
                if res.wave_data:
                    rows = [
                        {
                            "Tanggal": maritim.format_tanggal(datetime(d.year, d.month, d.day)),
                            "Min (m)": f'{v["min"]:.2f}',
                            "Max (m)": f'{v["max"]:.2f}',
                        }
                        for d, v in sorted(res.wave_data.items())
                    ]
                    st.dataframe(rows, use_container_width=True, hide_index=True)

            st.markdown("#### 📱 Pesan WA Siap Kirim")
            wa_message = st.session_state["maritim_wa_message"]
            st.text_area(
                "Salin teks pesan di bawah ini",
                wa_message,
                height=320,
                key="maritim_wa_output",
            )

            col_dl1, col_dl2 = st.columns(2)
            with col_dl1:
                st.download_button(
                    "⬇️ Unduh sebagai .txt",
                    data=wa_message.encode("utf-8"),
                    file_name=f"pesan_maritim_{datetime.now().strftime('%Y%m%d_%H%M')}.txt",
                    mime="text/plain",
                    key="maritim_download_txt",
                )
            with col_dl2:
                st.caption(f"📄 Sumber: {st.session_state.get('maritim_source_name', '-')} · {len(wa_message)} karakter")
        else:
            st.info("ℹ️ Unggah PDF Prakiraan Cuaca Maritim lalu klik Ekstrak Data Gelombang — ringkasan dan pesan WA akan muncul di sini.")


# ══════════════════════════════════════════════════
# TAB 4 — METAR STATISTIK (Dashboard Statistik METAR BMKG)
# ══════════════════════════════════════════════════
with page_metar:
    with kartu("Parameter Data", "🛰️", "met_param"):
            st.caption(
                "Ambil data METAR untuk kode bandara & rentang tanggal tertentu, lalu hitung "
                "statistik arah/kecepatan angin, visibility, awan & tinggi dasar awan, dan "
                "keberadaan presipitasi. Sistem juga mendeteksi perubahan kondisi meteorologi "
                "signifikan antar jam pengamatan."
            )

            col_m1, col_m2, col_m3 = st.columns([1, 1, 1])
            with col_m1:
                kode_bandara_metar = st.text_input(
                    "Kode Bandara (ICAO)",
                    value="WATO",
                    max_chars=4,
                    help="Contoh: WATO, WADD, WIII",
                    key="metar_icao_input",
                ).strip().upper()
            with col_m2:
                tgl_mulai_metar = st.date_input(
                    "Tanggal Mulai",
                    value=config.hari_ini_utc() - timedelta(days=1),
                    key="metar_tgl_mulai",
                )
            with col_m3:
                tgl_akhir_metar = st.date_input(
                    "Tanggal Akhir",
                    value=config.hari_ini_utc(),
                    key="metar_tgl_akhir",
                )

            icao_valid = len(kode_bandara_metar) == 4 and kode_bandara_metar.isalpha()
            rentang_valid = tgl_akhir_metar >= tgl_mulai_metar

            if kode_bandara_metar and not icao_valid:
                st.warning("⚠️ Kode bandara harus terdiri dari 4 huruf (contoh: WATO).")
            if not rentang_valid:
                st.warning("⚠️ Tanggal akhir harus sama dengan atau setelah tanggal mulai.")

    with kartu("Sumber Data METAR", "✍️", "met_data"):
            # ── JALUR UTAMA: TEMPEL DATA (INSTAN) ──
            st.markdown("##### ✍️ Tempel Data METAR")
            st.caption(
                "Buka [web-aviation.bmkg.go.id/web/metar_speci.php]"
                "(https://web-aviation.bmkg.go.id/web/metar_speci.php), cari kode bandara & "
                "rentang tanggal yang diinginkan, salin hasilnya, lalu tempelkan di kotak "
                "berikut. Statistik akan dihitung **otomatis dan instan** begitu teks ditempel — "
                "tidak perlu klik tombol apa pun."
            )
            manual_text = st.text_area(
                "Data METAR Mentah",
                height=180,
                placeholder="METAR WATO 010000Z 09012KT 9999 FEW018 28/24 Q1010 NOSIG=\n"
                            "METAR WATO 010100Z 10015G25KT 8000 -RA SCT015 BKN025 27/24 Q1009 NOSIG=\n...",
                key="metar_manual_input",
                label_visibility="collapsed",
            )
            if manual_text.strip():
                # Diproses instan tanpa tombol — cukup update session_state setiap kali teks berubah.
                st.session_state["metar_raw_text"] = manual_text
                st.session_state["metar_source"] = "manual"

            # ── OPSI SEKUNDER: AUTO-FETCH (BEST-EFFORT) ──
            with st.expander("🔄 Coba Ambil Otomatis dari Server BMKG (opsional, tidak dijamin berhasil)"):
                st.caption(
                    "Situs BMKG saat ini memuat data lewat JavaScript sehingga endpoint "
                    "otomatisnya bisa berubah sewaktu-waktu. Tombol ini mencoba beberapa pola "
                    "endpoint umum — jika gagal, gunakan kotak tempel data di atas (dijamin berfungsi)."
                )
                fetch_disabled = not (icao_valid and rentang_valid)
                if st.button("🔄 Coba Ambil Otomatis", disabled=fetch_disabled, key="metar_fetch_btn"):
                    with st.spinner(f"Mencoba mengambil data METAR {kode_bandara_metar}..."):
                        try:
                            raw_text = metar.fetch_metar_bmkg(kode_bandara_metar, tgl_mulai_metar, tgl_akhir_metar)
                            st.session_state["metar_raw_text"] = raw_text
                            st.session_state["metar_source"] = "auto"
                            st.success("✅ Data METAR berhasil diambil secara otomatis.")
                        except metar.MetarFetchError as exc:
                            st.error(f"❌ {exc}")

            st.markdown('<div style="height:6px"></div>', unsafe_allow_html=True)

    if "metar_raw_text" in st.session_state:
        observations = metar.parse_metar_batch(
            st.session_state["metar_raw_text"],
            tahun_acuan=tgl_mulai_metar.year,
            bulan_acuan=tgl_mulai_metar.month,
            tgl_mulai=tgl_mulai_metar,
            tgl_akhir=tgl_akhir_metar,
        )

        if not observations:
            st.error(
                "❌ Tidak ada observasi METAR valid yang berhasil di-parsing dari data ini. "
                "Periksa kembali format data (setiap baris idealnya diawali kode ICAO diikuti "
                "waktu 6 digit + 'Z', contoh: WATO 010000Z ...)."
            )
        else:
            sumber_label = "Otomatis (BMKG)" if st.session_state.get("metar_source") == "auto" else "Manual (tempel)"
            waktu_awal = observations[0].waktu.strftime("%d-%m-%Y %H:%M") if observations[0].waktu else "-"
            waktu_akhir = observations[-1].waktu.strftime("%d-%m-%Y %H:%M") if observations[-1].waktu else "-"
            st.markdown(
                f'<div class="durasi-badge">📡 {len(observations)} observasi · '
                f'{waktu_awal} → {waktu_akhir} UTC · Bandara: {kode_bandara_metar} · Sumber: {sumber_label}</div>',
                unsafe_allow_html=True,
            )

            tab_obs, tab_stat, tab_taf = st.tabs(["📋  Tabel Observasi", "📊  Statistik", "⚠️  Deteksi Perubahan (TAF)"])

            with tab_obs:
                # ══════════════════════════════════════════
                # TABEL OBSERVASI — BAGIAN UTAMA
                # ══════════════════════════════════════════
                st.markdown('<div style="height:14px"></div>', unsafe_allow_html=True)
                st.markdown("""
                <div class="feature-card">
                    <div class="feature-card-header">
                        <div class="fc-dot"></div>
                        <span class="fc-label">📋 Tabel Observasi METAR — terurut dari yang terlama ke terbaru</span>
                    </div>
                </div>
                """, unsafe_allow_html=True)
                st.caption(
                    "Kolom **Raw METAR** sudah dibersihkan dari header bulletin (SAID40 dst.) "
                    "sehingga siap disalin (blok sel → Ctrl+C) dan ditempel langsung ke spreadsheet."
                )

                df_raw = pd.DataFrame(metar.observations_to_table_rows(observations))
                st.dataframe(
                    df_raw,
                    use_container_width=True,
                    hide_index=True,
                    height=min(70 + 35 * len(df_raw), 560),
                    column_config={
                        "Waktu (UTC)": st.column_config.TextColumn("🕒 Waktu (UTC)", width="small"),
                        "Raw METAR": st.column_config.TextColumn("📄 Raw METAR", width="large"),
                        "Arah Angin": st.column_config.TextColumn("🧭 Arah", width="small"),
                        "Kec. Angin (KT)": st.column_config.NumberColumn("💨 Angin (KT)", width="small", format="%.0f"),
                        "Gust (KT)": st.column_config.NumberColumn("🌬️ Gust (KT)", width="small", format="%.0f"),
                        "Visibility (m)": st.column_config.NumberColumn("👁️ Visibility (m)", width="small", format="%d"),
                        "Awan": st.column_config.TextColumn("☁️ Awan", width="medium"),
                        "Cuaca": st.column_config.TextColumn("🌦️ Cuaca", width="small"),
                    },
                )

                csv_bytes = df_raw.to_csv(index=False).encode("utf-8")
                col_dl_metar1, col_dl_metar2 = st.columns([1, 3])
                with col_dl_metar1:
                    st.download_button(
                        "⬇️ Unduh sebagai CSV",
                        data=csv_bytes,
                        file_name=f"metar_{kode_bandara_metar}_{tgl_mulai_metar}_{tgl_akhir_metar}.csv",
                        mime="text/csv",
                        key="metar_download_csv",
                        use_container_width=True,
                    )
                with col_dl_metar2:
                    st.caption("Format CSV kompatibel langsung dengan Excel / Google Sheets.")


            with tab_stat:
                # ══════════════════════════════════════════
                # STATISTIK & ANALISIS — BAGIAN SEKUNDER
                # ══════════════════════════════════════════
                st.markdown('<div style="height:22px"></div>', unsafe_allow_html=True)
                st.markdown("""
                <div class="feature-card">
                    <div class="feature-card-header">
                        <div class="fc-dot"></div>
                        <span class="fc-label">📊 Ringkasan Statistik & Deteksi Perubahan</span>
                    </div>
                </div>
                """, unsafe_allow_html=True)

                stats = metar.compute_statistics(observations)

                m1, m2, m3, m4, m5 = st.columns(5)
                m1.metric("Total Observasi", stats["total_observasi"])
                m2.metric(
                    "Kec. Angin Rata-rata",
                    f'{stats["wind_speed_avg_kt"]:.1f} KT' if stats["wind_speed_avg_kt"] is not None else "-",
                )
                m3.metric(
                    "Kec. Angin Maksimum",
                    f'{stats["wind_speed_max_kt"]:.1f} KT' if stats["wind_speed_max_kt"] is not None else "-",
                )
                m4.metric("Observasi dengan Presipitasi", f'{stats["precip_pct"]:.1f}%')
                m5.metric("Observasi dengan Gust", f'{stats["gust_pct"]:.1f}%')

                st.markdown('<div style="height:8px"></div>', unsafe_allow_html=True)
                col_rose, col_speed = st.columns([1, 1])
                with col_rose:
                    st.markdown("##### 🧭 Mawar Angin (Wind Rose) — per 30° Derajat")
                    if stats["wind_rose_deg"]:
                        fig_rose = metar.plot_wind_rose(stats["wind_rose_deg"])
                        st.pyplot(fig_rose, use_container_width=True)
                    else:
                        st.info("Tidak ada data arah angin yang dapat ditampilkan.")
                with col_speed:
                    st.markdown("##### 💨 Distribusi Kategori Kecepatan Angin")
                    if stats["wind_speed_cat_pct"]:
                        fig_speed = metar.plot_horizontal_bar(
                            stats["wind_speed_cat_pct"], metar.WARNA_KATEGORI_ANGIN
                        )
                        st.pyplot(fig_speed, use_container_width=True)
                    else:
                        st.info("Tidak ada data kecepatan angin yang dapat ditampilkan.")

                col_v, col_c = st.columns(2)
                with col_v:
                    st.markdown("##### 👁️ Distribusi Kategori Visibility")
                    fig_vis = metar.plot_horizontal_bar(
                        stats["visibility_cat_pct"], metar.WARNA_KATEGORI_VISIBILITY
                    )
                    st.pyplot(fig_vis, use_container_width=True)
                with col_c:
                    st.markdown("##### ☁️ Distribusi Tinggi Dasar Awan (Ceiling)")
                    fig_ceil = metar.plot_horizontal_bar(
                        stats["ceiling_cat_pct"], metar.WARNA_KATEGORI_CEILING
                    )
                    st.pyplot(fig_ceil, use_container_width=True)

                col_cov1, col_cov2 = st.columns([2, 1])
                with col_cov1:
                    st.markdown("##### ☁️ Frekuensi Kemunculan Jenis Tutupan Awan")
                    fig_cover = metar.plot_horizontal_bar(
                        stats["cloud_cover_pct"], metar.WARNA_KATEGORI_AWAN,
                        xlabel="Persentase Kemunculan (%)",
                    )
                    st.pyplot(fig_cover, use_container_width=True)
                with col_cov2:
                    st.markdown('<div style="height:38px"></div>', unsafe_allow_html=True)
                    st.metric("Persentase Langit Cerah", f'{stats["persentase_cerah"]:.1f}%')
                    st.metric("Visibility Minimum", f'{stats["visibility_min_m"]} m' if stats["visibility_min_m"] is not None else "-")
                    st.metric("Ceiling Minimum", f'{stats["ceiling_min_ft"]} ft' if stats["ceiling_min_ft"] is not None else "-")


            with tab_taf:
                # ══════════════════════════════════════════
                # DETEKSI PERUBAHAN — BAHAN PERTIMBANGAN TAF
                # ══════════════════════════════════════════
                st.markdown('<div style="height:22px"></div>', unsafe_allow_html=True)
                st.markdown("""
                <div class="feature-card">
                    <div class="feature-card-header">
                        <div class="fc-dot"></div>
                        <span class="fc-label">⚠️ Deteksi Perubahan Kondisi Meteorologi — Bahan Pertimbangan TAF</span>
                    </div>
                </div>
                """, unsafe_allow_html=True)
                st.caption(
                    "Kriteria deteksi: perubahan **arah angin ≥ 60°**, kecepatan angin **melewati ambang "
                    "10/15/20 KT** (naik maupun turun), **gust mulai terdeteksi**, **visibility turun** "
                    "signifikan, **ceiling naik/turun** kategori, **tutupan awan melewati BKN**, serta "
                    "**presipitasi mulai/berhenti**."
                )

                col_thr1, col_thr2 = st.columns(2)
                with col_thr1:
                    threshold_wind_dir = st.slider(
                        "Ambang Perubahan Arah Angin (°)", min_value=20, max_value=180, value=60,
                        step=10, key="metar_thr_wind_dir",
                    )
                with col_thr2:
                    threshold_vis = st.slider(
                        "Ambang Penurunan Visibility (meter)", min_value=500, max_value=8000, value=3000,
                        step=500, key="metar_thr_vis",
                    )

                events = metar.detect_hourly_changes(
                    observations,
                    threshold_wind_dir_deg=threshold_wind_dir,
                    threshold_vis_drop_m=threshold_vis,
                )

                taf_summary = metar.summarize_for_taf(observations, stats, events)

                if taf_summary:
                    st.markdown('<div style="height:6px"></div>', unsafe_allow_html=True)
                    tsum1, tsum2, tsum3, tsum4 = st.columns(4)
                    tsum1.metric("Total Kejadian Signifikan", taf_summary["total_kejadian_signifikan"])
                    tsum2.metric("Prioritas Tinggi", taf_summary["total_kejadian_prioritas_tinggi"])
                    tsum3.metric("Angin Maks.", f'{taf_summary["angin_maksimum_kt"]:.0f} KT' if taf_summary["angin_maksimum_kt"] else "-")
                    tsum4.metric("Ceiling Min.", f'{taf_summary["ceiling_minimum_ft"]} ft' if taf_summary["ceiling_minimum_ft"] is not None else "-")

                    with st.expander("📝 Ringkasan Naratif untuk Bahan TAF", expanded=True):
                        baris_ringkasan = [
                            f"- **Periode data:** {taf_summary['periode']}",
                            f"- **Kecepatan angin maksimum:** {taf_summary['angin_maksimum_kt']:.0f} KT "
                            f"pada {taf_summary['waktu_angin_maksimum']}" if taf_summary["angin_maksimum_kt"] else None,
                            f"- **Visibility minimum:** {taf_summary['visibility_minimum_m']} m "
                            f"pada {taf_summary['waktu_visibility_minimum']}" if taf_summary["visibility_minimum_m"] is not None else None,
                            f"- **Ceiling minimum:** {taf_summary['ceiling_minimum_ft']} ft "
                            f"pada {taf_summary['waktu_ceiling_minimum']}" if taf_summary["ceiling_minimum_ft"] is not None else None,
                            f"- **Persentase observasi dengan gust:** {taf_summary['persentase_gust']:.1f}%",
                        ]
                        for b in baris_ringkasan:
                            if b:
                                st.markdown(b)

                        if taf_summary["jumlah_per_jenis"]:
                            st.markdown("**Jumlah kejadian per jenis perubahan:**")
                            df_jumlah = pd.DataFrame(
                                [{"Jenis Perubahan": k, "Jumlah Kejadian": v}
                                 for k, v in sorted(taf_summary["jumlah_per_jenis"].items(),
                                                     key=lambda x: -x[1])]
                            )
                            st.dataframe(df_jumlah, use_container_width=True, hide_index=True)

                if events:
                    df_events = pd.DataFrame(events)[["waktu", "jenis", "deskripsi", "level"]]
                    df_events.columns = ["Waktu", "Jenis Perubahan", "Deskripsi", "Prioritas"]

                    def _highlight_prioritas(row):
                        warna = "background-color: #fee2e2" if row["Prioritas"] == "tinggi" else ""
                        return [warna] * len(row)

                    st.markdown("##### 📋 Daftar Lengkap Kejadian (terurut kronologis)")
                    st.dataframe(
                        df_events.style.apply(_highlight_prioritas, axis=1),
                        use_container_width=True,
                        hide_index=True,
                        height=min(70 + 35 * len(df_events), 500),
                    )
                    csv_events = df_events.to_csv(index=False).encode("utf-8")
                    st.download_button(
                        "⬇️ Unduh Daftar Kejadian (.csv)",
                        data=csv_events,
                        file_name=f"metar_kejadian_{kode_bandara_metar}_{tgl_mulai_metar}_{tgl_akhir_metar}.csv",
                        mime="text/csv",
                        key="metar_download_events_csv",
                    )
                else:
                    st.info("✅ Tidak terdeteksi perubahan signifikan pada rentang waktu & ambang batas ini.")
    else:
        st.info("ℹ️ Ambil data secara otomatis atau tempel data METAR manual untuk mulai menghitung statistik.")

# ══════════════════════════════════════════════════
# TAB 6 — TAF VALIDATOR
# Logika pemeriksaan ada di taf_validator.py (berdasarkan SOP/024/DM/X/2025).
# ══════════════════════════════════════════════════
def _tafv_muat(contoh):
    st.session_state["tafv_input"] = contoh


with page_tafval:

    _TAFV_JAM_KIRIM = (23, 5, 11, 17)  # UTC, validitas 00/06/12/18 (SOP butir 15.c.4)

    with kartu("Konfigurasi Stasiun", "⚙️", "tafv_cfg", badge="SOP Bagian 22"):
        c1, c2, c3 = st.columns(3)
        with c1:
            tafv_icao = st.text_input("Indikator lokasi (CCCC)", value="WATO", max_chars=4, key="tafv_icao")
        with c2:
            tafv_heading = st.text_input("Heading TAC (T1T2A1A2ii)", value="FTID40", max_chars=6, key="tafv_heading")
        with c3:
            tafv_durasi = st.selectbox("Periode validitas (jam)", [24, 12, 30], index=0, key="tafv_durasi")
        tafv_vfr = st.checkbox(
            "Penerbangan VFR signifikan (ambang tambahan visibilitas 5.000 m & dasar awan 1.500 ft)",
            value=True, key="tafv_vfr",
        )
        st.caption(
            "Jadwal kirim TAF reguler: **23, 05, 11, 17 UTC** (validitas 00, 06, 12, 18 UTC); "
            "paling cepat 1 jam dan paling lambat 45 menit sebelum validitas."
        )

    with kartu("Pembuat Header Otomatis", "🧾", "tafv_hdr", badge="FTID40 WATO DDHHMM"):
        h1, h2, h3 = st.columns([2, 1, 1])
        with h1:
            tafv_tgl = st.date_input("Tanggal terbit (UTC)", datetime.now(timezone.utc).date(), key="tafv_tgl")
        with h2:
            tafv_jam = st.selectbox("Jam kirim (UTC)", _TAFV_JAM_KIRIM, index=3, format_func=lambda x: f"{x:02d}", key="tafv_jam")
        with h3:
            tafv_mnt = st.number_input("Menit", min_value=0, max_value=59, value=0, step=1, key="tafv_mnt")
        _ddhhmm = f"{tafv_tgl.day:02d}{tafv_jam:02d}{int(tafv_mnt):02d}"
        _awal = datetime(tafv_tgl.year, tafv_tgl.month, tafv_tgl.day, tafv_jam) + timedelta(hours=1)
        _akhir = _awal + timedelta(hours=int(tafv_durasi))
        _valid = f"{_awal.day:02d}{_awal.hour:02d}/{_akhir.day:02d}{_akhir.hour:02d}"
        _icao = (tafv_icao or "WATO").strip().upper()
        _head = (tafv_heading or "FTID40").strip().upper()
        st.code(f"{_head} {_icao} {_ddhhmm}\nTAF {_icao} {_ddhhmm}Z {_valid} ", language="text")
        st.caption("Heading = jenis buletin + lokasi + tanggal-jam-menit terbit. Validitas dihitung otomatis dari jam kirim.")

    with kartu("Input Sandi TAF", "📝", "tafv_in"):
        b1, b2, b3, b4 = st.columns(4)
        b1.button("Contoh benar", on_click=_tafv_muat, args=(tafv.CONTOH_BENAR,), key="tafv_b1", use_container_width=True)
        b2.button("Contoh AMD", on_click=_tafv_muat, args=(tafv.CONTOH_AMD,), key="tafv_b2", use_container_width=True)
        b3.button("Contoh salah", on_click=_tafv_muat, args=(tafv.CONTOH_SALAH,), key="tafv_b3", use_container_width=True)
        b4.button("Kosongkan", on_click=_tafv_muat, args=("",), key="tafv_b4", use_container_width=True)

        tafv_teks = st.text_area(
            "Tempel header + sandi TAF (baris pertama: header, diakhiri tanda sama dengan '=')",
            height=220, key="tafv_input",
            placeholder="FTID40 WATO 101700\nTAF WATO 101700Z 1018/1118 12006KT 9999 FEW020\nBECMG 1021/1023 ... =",
        )
        tafv_jalan = st.button("✅  Validasi TAF", type="primary", key="tafv_run")

    if tafv_jalan or st.session_state.get("tafv_sudah"):
        st.session_state["tafv_sudah"] = True
        _cfg = tafv.StationConfig(
            icao=tafv_icao or "WATO", heading=tafv_heading or "FTID40",
            validity_hours=int(tafv_durasi), vfr_significant=bool(tafv_vfr),
        )
        hasil = tafv.validate_taf(tafv_teks, _cfg)

        with kartu("Hasil Validasi", "🔎", "tafv_out"):
            if hasil.is_valid:
                st.success(
                    "✅ **TAF BENAR** — sandi sesuai ketentuan SOP/024/DM/X/2025."
                    + (f" Terdapat {len(hasil.warnings)} peringatan untuk ditinjau." if hasil.warnings else "")
                )
            else:
                st.error(f"❌ **TAF BELUM SESUAI** — ditemukan {len(hasil.errors)} kesalahan. Lihat koreksi & rekomendasi di bawah.")

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Kesalahan", len(hasil.errors))
            m2.metric("Peringatan", len(hasil.warnings))
            m3.metric("Saran", len(hasil.infos))
            m4.metric("Kelompok perubahan", hasil.ringkasan.get("Kelompok perubahan", "0"))

            if hasil.ringkasan:
                st.caption(" · ".join(f"**{k}:** {v}" for k, v in hasil.ringkasan.items()))

            def _tampil(daftar, ikon, judul):
                if not daftar:
                    return
                st.markdown(f"##### {ikon} {judul} ({len(daftar)})")
                for i, f in enumerate(daftar, 1):
                    lokasi = f" · `{f.lokasi}`" if f.lokasi else ""
                    ref = f" · _{f.ref}_" if f.ref else ""
                    st.markdown(f"**{i}. [{f.bagian}]**{lokasi}{ref}  \n{f.pesan}")
                    if f.rekomendasi:
                        st.markdown(f"&nbsp;&nbsp;&nbsp;↳ **Rekomendasi:** {f.rekomendasi}")

            _tampil(hasil.errors, "❌", "Kesalahan (harus diperbaiki)")
            _tampil(hasil.warnings, "⚠️", "Peringatan (perlu ditinjau)")
            if hasil.infos:
                with st.expander(f"💡 Catatan & saran ({len(hasil.infos)})"):
                    _tampil(hasil.infos, "💡", "Catatan")

            if hasil.header_saran:
                st.markdown("##### 🧾 Header & baris identifikasi sesuai waktu terbit")
                st.code(hasil.header_saran, language="text")
            if hasil.normalized:
                with st.expander("Sandi TAF setelah dinormalisasi"):
                    st.code(hasil.normalized, language="text")
            if hasil.decoded:
                with st.expander("📖 Terjemahan sandi (decode)", expanded=hasil.is_valid):
                    st.dataframe(pd.DataFrame(hasil.decoded), use_container_width=True, hide_index=True)

        st.caption(
            "Validator memeriksa sintaks & ketentuan formal SOP. Kelayakan fisis prakiraan dan ambang operasional lokal "
            "(runway, crosswind, minima aerodrome — SOP 12.i.1.d & 12.i.4.d) tetap menjadi tanggung jawab forecaster/senior forecaster."
        )


# ══════════════════════════════════════════════════
# TAB 7 — SIARAN RADIO (Narasi siaran RRI Labuan Bajo → Word)
# ══════════════════════════════════════════════════
with page_siaran:

    OPSI_CUACA = siaran.LABEL_CUACA
    OPSI_ARAH = siaran.ARAH_ID

    col_in, col_out = st.columns([2, 3], gap="large")

    with col_in:
        with kartu("Berkas Sumber", "📥", "sr_berkas"):
            sr_img = st.file_uploader(
                "Gambar Prakiraan Cuaca Kab. Manggarai Barat",
                type=["png", "jpg", "jpeg"], key="siaran_img_uploader",
                help="Gambar asli produk (1080×1350 px), jangan dipotong.",
            )
            sr_pdf = st.file_uploader(
                "PDF Prakiraan Cuaca Maritim (BMKG Stamet Maritim Tenau)",
                type=["pdf"], key="siaran_pdf_uploader",
            )
            sr_arah_tujuan = st.checkbox(
                "Ujung jarum kompas = arah TUJUAN angin (arah asal = kebalikannya)",
                value=True, key="siaran_arah_tujuan",
                help="Konvensi meteorologi 'angin dari arah X' = arah asal. Matikan bila jarum pada "
                     "produk Anda menunjukkan arah asal angin.",
            )
            if st.button("🔍 Ekstrak Data", key="siaran_extract_btn",
                         disabled=(sr_img is None or sr_pdf is None)):
                try:
                    with st.spinner("Membaca gambar & PDF…"):
                        hasil_gbr = siaran.ekstrak_gambar(sr_img.getvalue(), arah_ujung_adalah_tujuan=sr_arah_tujuan)
                        cfg_wil = st.session_state.get("maritim_wilayah_config") or maritim.DEFAULT_WILAYAH_CONFIG
                        seri_pdf = siaran.baca_pdf_maritim(io.BytesIO(sr_pdf.getvalue()), cfg_wil)
                    st.session_state["siaran_df_cuaca"] = pd.DataFrame([
                        {
                            "Lokasi": b["lokasi"].title(), "Pagi": b["pagi"], "Siang": b["siang"],
                            "Malam": b["malam"], "Dini Hari": b["dini"],
                            "Suhu Min (°C)": b["suhu_min"], "Suhu Max (°C)": b["suhu_max"],
                            "Angin (km/jam)": b["angin_kmh"], "Arah Angin (dari)": b["arah"],
                        } for b in hasil_gbr.baris
                    ])
                    # Data mentah PDF disimpan utuh; pemilihan kolom per TANGGAL dilakukan di sisi
                    # tampilan, sehingga mengganti "Tanggal Prakiraan" otomatis membaca ulang PDF.
                    st.session_state["siaran_seri_pdf"] = seri_pdf
                    st.session_state["siaran_tanggal"] = hasil_gbr.tanggal
                    if hasil_gbr.tanggal:
                        st.session_state["siaran_tgl"] = hasil_gbr.tanggal
                    st.session_state["siaran_catatan"] = hasil_gbr.catatan
                    # reset editor agar menampilkan hasil ekstraksi terbaru
                    for k in [k for k in st.session_state if str(k).startswith(("siaran_editor_cuaca", "siaran_editor_laut"))]:
                        st.session_state.pop(k, None)
                except siaran.SiaranError as exc:
                    st.error(f"❌ {exc}")
                except Exception as exc:  # noqa: BLE001
                    st.error(f"❌ Gagal mengekstrak data: {exc}")

        with kartu("Identitas & Opsi Siaran", "🎙️", "sr_identitas"):
            sr_nama = st.text_input("Nama Prakirawan", value="Dewangga Palguna", key="siaran_nama")
            sr_sesi = st.selectbox("Sesi Siaran", siaran.SESI_OPSI, index=1, key="siaran_sesi")
            _tgl_def = st.session_state.get("siaran_tanggal") or (datetime.now(timezone.utc) + timedelta(hours=8)).date()
            sr_tgl = st.date_input("Tanggal Prakiraan (hari 'Berikutnya')", value=_tgl_def, key="siaran_tgl")
            sr_mode_label = st.radio(
                "Cara memilih cuaca antar-lokasi",
                ["Rentang (terendah – tertinggi)", "Hanya yang tertinggi"],
                key="siaran_mode", horizontal=True,
            )
            sr_arah = st.text_input("Arah angin Kab. Manggarai Barat (kosongkan = otomatis)", key="siaran_arah_override")

        # ── Isian WAJIB sesi Sore ───────────────────────────────
        sr_now, sr_mal, sr_din = [], [], []
        if sr_sesi == "Sore":
            with kartu("WAJIB DIISI — Sesi Sore", "⚠️", "sr_sore"):
                st.caption(
                    "Cuaca saat ini, malam hari, dan dini hari nanti ditentukan forecaster. Pilih satu atau lebih "
                    "kondisi; bila lebih dari satu, narasi memakai rentang terendah – tertinggi."
                )
                sr_now = st.multiselect("Cuaca saat ini *", OPSI_CUACA, key="siaran_now")
                sr_mal = st.multiselect("Cuaca malam hari *", OPSI_CUACA, key="siaran_mal")
                sr_din = st.multiselect("Cuaca dini hari nanti *", OPSI_CUACA, key="siaran_din")

    with col_out:
        if "siaran_df_cuaca" not in st.session_state or "siaran_seri_pdf" not in st.session_state:
            st.info("ℹ️ Unggah gambar prakiraan Kab. Manggarai Barat dan PDF maritim, lalu klik Ekstrak Data.")
        else:
            for c in st.session_state.get("siaran_catatan", []):
                st.warning(c)

            st.markdown("#### 🌤️ Data Cuaca per Lokasi (dapat diedit)")
            df_cuaca = st.data_editor(
                st.session_state["siaran_df_cuaca"], key="siaran_editor_cuaca",
                use_container_width=True, hide_index=True, num_rows="fixed",
                column_config={
                    "Pagi": st.column_config.SelectboxColumn(options=OPSI_CUACA, required=True),
                    "Siang": st.column_config.SelectboxColumn(options=OPSI_CUACA, required=True),
                    "Malam": st.column_config.SelectboxColumn(options=OPSI_CUACA, required=True),
                    "Dini Hari": st.column_config.SelectboxColumn(options=OPSI_CUACA, required=True),
                    "Arah Angin (dari)": st.column_config.SelectboxColumn(options=OPSI_ARAH),
                    "Suhu Min (°C)": st.column_config.NumberColumn(min_value=0, max_value=45, step=1),
                    "Suhu Max (°C)": st.column_config.NumberColumn(min_value=0, max_value=45, step=1),
                    "Angin (km/jam)": st.column_config.NumberColumn(min_value=0, max_value=150, step=1),
                },
            )

            st.markdown("#### 🌊 Data Perairan (dapat diedit)")
            # Alur: judul PDF -> tanggal siaran -> sandi arah angin (N/NE/E/...) -> mata angin Indonesia
            perairan_pdf = [siaran.ringkas_perairan(sr_, sr_tgl) for sr_ in st.session_state["siaran_seri_pdf"]]
            df_laut_awal = pd.DataFrame([
                {
                    "Perairan": p.nama, "Gelombang Min (m)": p.gel_min, "Gelombang Max (m)": p.gel_max,
                    "Angin Min (km/jam)": p.angin_min_kmh, "Angin Max (km/jam)": p.angin_max_kmh,
                    "Arah Angin (dari)": p.arah,
                } for p in perairan_pdf
            ])
            for p_ in perairan_pdf:
                for c_ in p_.catatan:
                    st.warning(f"⚠️ {p_.nama}: {c_}")
            df_laut = st.data_editor(
                df_laut_awal, key=f"siaran_editor_laut_{sr_tgl.isoformat()}",
                use_container_width=True, hide_index=True, num_rows="fixed",
                column_config={
                    "Gelombang Min (m)": st.column_config.NumberColumn(min_value=0.0, max_value=15.0, step=0.1, format="%.1f"),
                    "Gelombang Max (m)": st.column_config.NumberColumn(min_value=0.0, max_value=15.0, step=0.1, format="%.1f"),
                    "Angin Min (km/jam)": st.column_config.NumberColumn(min_value=0, max_value=200, step=1),
                    "Angin Max (km/jam)": st.column_config.NumberColumn(min_value=0, max_value=200, step=1),
                },
            )

            with st.expander("🔎 Verifikasi pembacaan PDF maritim (judul → tanggal → sandi arah angin)"):
                st.caption(
                    f"Tanggal siaran: **{sr_tgl:%d-%m-%Y}** (WITA). Sandi arah dibaca persis dari baris 'Arah Angin' PDF "
                    "(N, NE, E, SE, S, SW, W, NW = arah ASAL angin) lalu dipetakan ke mata angin Indonesia."
                )
                st.dataframe(pd.DataFrame([
                    {"Perairan": p.nama, "Judul di PDF": p.judul_pdf or "—", "Kolom": len(p.detail),
                     "Sandi arah (berurutan)": p.arah_mentah or "—", "Arah ringkas": p.arah or "—"}
                    for p in perairan_pdf
                ]), use_container_width=True, hide_index=True)
                for p in perairan_pdf:
                    if p.detail:
                        with st.expander(f"{p.nama} — {p.sumber}"):
                            st.dataframe(pd.DataFrame(p.detail), use_container_width=True, hide_index=True)

            def _nilai(v):
                return None if pd.isna(v) else v

            baris_cuaca = [
                {
                    "lokasi": r["Lokasi"], "pagi": r["Pagi"], "siang": r["Siang"], "malam": r["Malam"],
                    "dini": r["Dini Hari"],
                    "suhu_min": None if _nilai(r["Suhu Min (°C)"]) is None else int(r["Suhu Min (°C)"]),
                    "suhu_max": None if _nilai(r["Suhu Max (°C)"]) is None else int(r["Suhu Max (°C)"]),
                    "angin_kmh": None if _nilai(r["Angin (km/jam)"]) is None else int(r["Angin (km/jam)"]),
                    "arah": _nilai(r["Arah Angin (dari)"]),
                } for _, r in df_cuaca.iterrows()
            ]
            daftar_perairan = [
                siaran.Perairan(
                    nama=r["Perairan"],
                    gel_min=_nilai(r["Gelombang Min (m)"]), gel_max=_nilai(r["Gelombang Max (m)"]),
                    angin_min_kmh=None if _nilai(r["Angin Min (km/jam)"]) is None else int(r["Angin Min (km/jam)"]),
                    angin_max_kmh=None if _nilai(r["Angin Max (km/jam)"]) is None else int(r["Angin Max (km/jam)"]),
                    arah=r["Arah Angin (dari)"] or "",
                ) for _, r in df_laut.iterrows()
            ]

            kurang = [b["lokasi"] for b in baris_cuaca if b["suhu_min"] is None or b["suhu_max"] is None or b["angin_kmh"] is None]
            if kurang:
                st.warning("⚠️ Suhu/kecepatan angin belum terisi untuk: " + ", ".join(kurang) +
                           ". Lengkapi pada tabel agar rentang suhu & angin akurat.")

            # ── Peringatan dini ─────────────────────────────────────
            st.markdown("#### 🚨 Peringatan Dini")
            sr_pil = st.multiselect(
                "Potensi cuaca signifikan (dapat dipilih bersamaan)",
                siaran.OPSI_PERINGATAN_CUACA, key="siaran_pil_peringatan",
                help="Contoh: Hujan Ringan + Hujan Sedang + Petir + Angin Kencang → "
                     "'Waspadai Potensi Hujan Ringan – Sedang yang dapat disertai Petir dan Angin Kencang'.",
            )
            gel_maks, gel_lokasi = siaran.deteksi_gelombang_tinggi(daftar_perairan)
            if gel_lokasi:
                sr_gel = st.checkbox(
                    f"Sertakan peringatan gelombang tinggi — terdeteksi > {siaran.GELOMBANG_AMBANG} m "
                    f"(maks {gel_maks:.1f} m di {', '.join(gel_lokasi)})",
                    value=True, key="siaran_gel_cb",
                )
            else:
                sr_gel = False
                st.caption(f"✅ Tidak ada gelombang > {siaran.GELOMBANG_AMBANG} m pada PDF maritim.")
            sr_tambahan = st.text_input("Peringatan dini tambahan (opsional)", key="siaran_peringatan_tambahan")

            cfg_siaran = siaran.KonfigSiaran(
                nama=sr_nama, sesi=sr_sesi, tanggal=sr_tgl,
                mode_rentang="tertinggi" if sr_mode_label.startswith("Hanya") else "rentang",
                saat_ini=sr_now, malam_ini=sr_mal, dini_nanti=sr_din,
                peringatan_cuaca=sr_pil, gelombang_tinggi=sr_gel, peringatan_tambahan=sr_tambahan,
                arah_angin=sr_arah,
            )

            kurang_sore = siaran.validasi_sore(cfg_siaran)
            if kurang_sore:
                st.error("❌ Isian wajib sesi Sore belum lengkap: " + ", ".join(kurang_sore) +
                         ". Lengkapi pada bagian 'WAJIB DIISI — Sesi Sore' di sisi kiri.")
            else:
                ringkas_sr = siaran.ringkas_cuaca(baris_cuaca, cfg_siaran.mode_rentang)
                paragraf_sr = siaran.susun_narasi(ringkas_sr, daftar_perairan, cfg_siaran)
                docx_bytes = siaran.buat_docx(paragraf_sr)

                st.markdown("#### 📝 Pratinjau Narasi")
                st.text_area("Pratinjau teks (dokumen Word memuat dua versi narasi)",
                             siaran.teks_pratinjau(paragraf_sr), height=360, disabled=True)

                st.download_button(
                    "⬇️ Unduh Dokumen Word (.docx)", data=docx_bytes,
                    file_name=siaran.nama_berkas(cfg_siaran),
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    key="siaran_download_docx",
                )
                st.caption(
                    "Bagian bertanda hijau di dokumen = data yang sebaiknya diverifikasi, sama seperti contoh. "
                    "Arah angin darat dibaca dari jarum kompas gambar."
                )