from PIL import Image, ImageDraw, ImageFont
from datetime import datetime, timedelta
import textwrap
import config

SCRIPT_VERSION = "2026-09-09-01"

# =====================================================
# DASAR HUKUM
# =====================================================
# Modul ini mengimplementasikan format sandi Wind Shear Warning (WS WRNG)
# sesuai Lampiran A, Peraturan Kepala BMKG Nomor 18 Tahun 2015 tentang
# Perubahan atas Perka BMKG Nomor 13 Tahun 2015, yang merujuk pada:
#   - ICAO Annex 3 to the Convention on International Civil Aviation,
#     Meteorological Service for International Air Navigation, Ed. 18 (2013)
#   - WMO Technical Regulations, Volume II: Meteorological Service for
#     International Air Navigation (2011)
#
# CATATAN PENTING: Contoh sandi pada Lampiran A TIDAK diakhiri tanda "=".
# Tanda "=" pada keluaran modul ini adalah KONVENSI INTERNAL kantor
# (mengikuti pola yang sudah dipakai pada generate_adwrng.py), BUKAN
# ketentuan wajib dari Perka 18/2015. Jika suatu saat konvensi ini ingin
# dihapus, cukup ubah fungsi finalize_sandi() di bawah.
#
# KONVENSI OPERASIONAL LOKAL (di luar teks literal Lampiran A, atas
# permintaan eksplisit Stamet Komodo -- didokumentasikan di sini demi
# ketertelusuran/audit):
#   1) Jarak LOSS/GAIN headwind SELALU tetap 1 Nautical Mile (NM) dari
#      threshold runway (final approach). Lampiran A sendiri tidak
#      menetapkan jarak baku -- kolom "rr" pada "ffKT LOSS/GAIN rrKM FNA
#      RWYnn" dibiarkan terbuka (variable) oleh regulasi. Nilai 1 NM
#      dikonversi ke KM untuk memenuhi satuan yang diwajibkan sandi
#      (lihat konstanta LG_DISTANCE_NM/LG_DISTANCE_KM di bawah).
#   2) Kelompok "hhhFT-WIND: dhdhdh/fhfhKT" (angin pada ketinggian
#      tertentu) dibuat OPSIONAL melalui parameter include_level_wind.
#      Lampiran A menuliskan kelompok SFC WIND dan hhhFT-WIND sebagai
#      satu kesatuan tanpa tanda kurung opsional -- namun dalam praktik
#      operasional, data angin pada ketinggian tertentu tidak selalu
#      tersedia/teramati, sehingga opsi ini disediakan agar forecaster
#      tidak dipaksa mengisi data yang tidak ada.
#   3) Kata "BERPOTENSI" ditambahkan sebelum "TERJADI" pada narasi
#      Bahasa Indonesia (murni redaksional narasi, TIDAK memengaruhi
#      sandi resmi WS WRNG) untuk secara eksplisit menandai bahwa
#      fenomena bersifat prakiraan/potensi, bukan kepastian mutlak.


# =====================================================
# KONSTANTA POSISI KANVAS
# =====================================================
# Kanvas WS WRNG kini SAMA PERSIS dengan kanvas AD WRNG (AD_WRNG_CANVAS.png).
# Karena itu SELURUH konstanta posisi di bawah ini adalah SALINAN PERSIS
# dari generate_adwrng.py -- tidak ada modifikasi nilai. Modul ini hanya
# menggambar 4 elemen ke kanvas, sama seperti generate_adwrng.py:
#   1) Baris BERLAKU UTC   (POS_X_TIME, POS_Y_UTC)
#   2) Baris BERLAKU WITA  (POS_X_TIME, POS_Y_WITA)
#   3) Kotak SANDI         (POS_SANDI_X, POS_SANDI_Y, SANDI_BOX_WIDTH, SANDI_WRAP_WIDTH)
#   4) Kotak NARASI        (POS_NARASI_X, POS_NARASI_Y, NARASI_MAX_WIDTH)
#
# Nomor kejadian WS WRNG TIDAK digambar sebagai kotak terpisah -- sama
# seperti AD WRNG, nomor kejadian sudah otomatis muncul di dalam teks
# SANDI dan NARASI.

POS_X_TIME = 2350       # posisi X untuk baris UTC & WITA (geser di sini)
POS_Y_UTC = 1550        # posisi Y baris UTC
POS_Y_WITA = 1860      # posisi Y baris WITA

POS_SANDI_X = 400
POS_SANDI_Y = 2150
SANDI_BOX_WIDTH = 4100  # lebar kotak sandi pada canvas (px).
                        # SESUAIKAN nilai ini dengan lebar kotak sandi
                        # yang sebenarnya di gambar template Anda, agar
                        # hasil center benar-benar center di dalam kotak.
SANDI_WRAP_WIDTH = 50   # lebar wrap kalimat sandi (karakter). Dikecilkan dari 57
                        # agar baris terakhir (termasuk tanda '=') tidak
                        # terpotong keluar dari kotak pada canvas.

POS_NARASI_X = 350
POS_NARASI_Y = 2700
NARASI_MAX_WIDTH = 4000

# --- Ukuran font
FONT_PATH_BOLD = config.font(bold=True)
FONT_SIZE_TIME = 130
FONT_SIZE_SANDI = 105
FONT_SIZE_NARASI = 105

# --- Konstanta layout-safety (BARU) ---
# Root cause layout berantakan pada WS WRNG: teks baris waktu WS ("... | S.D
# HH.MM UTC") secara karakter LEBIH PANJANG daripada teks AD WRNG ("... |
# HH.MM UTC"), padahal POS_X_TIME & FONT_SIZE_TIME disalin mentah dari
# generate_adwrng.py. Hasilnya teks berjalan melewati tepi kanan kanvas.
# Konstanta & helper di bawah membuat baris waktu (dan sandi/narasi sebagai
# jaring pengaman) SELALU menyesuaikan diri ke lebar kanvas yang sebenarnya,
# alih-alih mengandalkan asumsi statis yang mudah basi jika teks atau kanvas
# berubah.
CANVAS_MARGIN_RIGHT = 60   # jarak aman dari tepi kanan kanvas (px)
TIME_FONT_MIN_SIZE = 70    # batas bawah ukuran font waktu sebelum dianggap tidak layak baca
CANVAS_REF_SIZE = (4800, 4800)  # ukuran kanvas referensi saat POS_* dikalibrasi


# =====================================================
# TABEL BULAN INDONESIA (disamakan dengan generate_adwrng.py)
# =====================================================
BULAN_INDO = [
    "JANUARI", "FEBRUARI", "MARET", "APRIL", "MEI", "JUNI",
    "JULI", "AGUSTUS", "SEPTEMBER", "OKTOBER", "NOVEMBER", "DESEMBER"
]

# Pemetaan lokasi kejadian sesuai Lampiran A. Key adalah kode internal
# yang dipakai form Streamlit; value adalah (teks_sandi_builder, teks_narasi)
LOKASI_OPSI = {
    "IN_APCH": "IN APCH",
    "APCH_RWY": "APCH_RWY",          # perlu nomor runway -> [APCH] RWYnn
    "IN_CLIMBOUT": "IN CLIMB-OUT",
    "CLIMBOUT_RWY": "CLIMB-OUT_RWY",  # perlu nomor runway -> CLIMB-OUT RWYnn
}

INTENSITAS_NARASI = {
    "MOD": "SEDANG (MODERATE)",
    "SEV": "KUAT (SEVERE)",
}


LG_DISTANCE_NM = 1
LG_DISTANCE_KM = round(LG_DISTANCE_NM)


# =====================================================
# HELPER: JUSTIFY TEXT 
# =====================================================
def draw_justify_text(draw, text, x, y, max_width, font, fill="black", line_spacing=25):

    words = text.split()
    lines = []
    current_line = []

    for word in words:
        test_line = current_line + [word]
        test_text = " ".join(test_line)
        bbox = draw.textbbox((0, 0), test_text, font=font)
        width = bbox[2] - bbox[0]

        if width <= max_width:
            current_line.append(word)
        else:
            lines.append(current_line)
            current_line = [word]

    if current_line:
        lines.append(current_line)

    for i, line in enumerate(lines):
        last_line = i == len(lines) - 1

        if len(line) == 1 or last_line:
            draw.text((x, y), " ".join(line), font=font, fill=fill)
        else:
            total_word_width = 0
            for word in line:
                bbox = draw.textbbox((0, 0), word, font=font)
                total_word_width += (bbox[2] - bbox[0])

            total_space = max_width - total_word_width
            gap = total_space / (len(line) - 1)
            cursor_x = x

            for word in line:
                draw.text((cursor_x, y), word, font=font, fill=fill)
                bbox = draw.textbbox((0, 0), word, font=font)
                cursor_x += (bbox[2] - bbox[0]) + gap

        y += font.size + line_spacing


# =====================================================
# HELPER: AUTO-FIT FONT (BARU)
# =====================================================
def _fit_font_size(draw, texts, font_path, start_size, max_width, min_size=70, step=5):
    """
    Cari SATU ukuran font yang dipakai bersama untuk seluruh string di
    `texts`, sedemikian sehingga string TERLEBAR tetap <= max_width.

    Kenapa satu ukuran untuk semua baris (bukan di-fit per baris)?
    Karena baris UTC & WITA berada dalam satu blok visual -- kalau ukurannya
    berbeda-beda antar baris, hasilnya malah terlihat lebih berantakan
    daripada overflow itu sendiri.

    Return: (font, lebar_px_string_terlebar, ukuran_terpakai)
    Jika sampai min_size masih overflow, tetap kembalikan font di min_size
    -- caller WAJIB menampilkan warning (lihat generate_windshear()), karena
    ini artinya box/kanvas sudah tidak cukup dan perlu campur tangan manual
    (perbesar kanvas / pendekkan format teks), bukan sesuatu yang boleh
    senyap-senyap saja.
    """
    size = start_size
    while size >= min_size:
        font = ImageFont.truetype(font_path, size)
        widest = max(draw.textbbox((0, 0), t, font=font)[2] for t in texts)
        if widest <= max_width:
            return font, widest, size
        size -= step

    font = ImageFont.truetype(font_path, min_size)
    widest = max(draw.textbbox((0, 0), t, font=font)[2] for t in texts)
    return font, widest, min_size


# =====================================================
# HELPER: WAKTU
# =====================================================
def _parse_jam(jam_str):
    """Parse string 'HH.MM' atau 'HH:MM' menjadi (jam, menit) int."""
    jam_str = jam_str.replace(":", ".")
    jam, menit = jam_str.split(".")
    return int(jam), int(menit)


def _buat_datetime(tanggal, jam_str):
    jam, menit = _parse_jam(jam_str)
    return datetime(tanggal.year, tanggal.month, tanggal.day, jam, menit)


def _ddhhmm(dt):
    """Format 6-digit ddHHMM sesuai notasi YYGGgg / YYGeGegege pada Lampiran A."""
    return dt.strftime("%d%H%M")


def _hhmm(dt):
    """Format 4-digit HHMM (dipakai untuk GRGRgRgR / GoGogogo / GGgg pengamatan)."""
    return dt.strftime("%H%M")


# =====================================================
# VALIDASI INPUT (mencegah kombinasi yang tidak sesuai Lampiran A)
# =====================================================
def _validasi_input(
    valid_mode,
    fenomena_type,
    intensitas_ws,
    lokasi,
    runway,
    sumber_data,
    tipe_pesawat,
    wind_mode,
    include_level_wind,
    level_height,
    level_dir,
    level_speed,
):
    if valid_mode not in ("TL", "RANGE"):
        raise ValueError("valid_mode harus 'TL' (dari REP/OBS) atau 'RANGE' (dari FCST).")

    if fenomena_type not in ("WS", "MBST"):
        raise ValueError("fenomena_type harus 'WS' atau 'MBST'.")

    if fenomena_type == "WS" and intensitas_ws not in (None, "", "MOD", "SEV"):
        raise ValueError("intensitas_ws harus salah satu dari None/'MOD'/'SEV' untuk fenomena WS.")

    if fenomena_type == "MBST" and intensitas_ws:
        # Lampiran A: MBST tidak memiliki kelompok intensitas MOD/SEV.
        raise ValueError("MBST tidak memiliki derajat intensitas (MOD/SEV tidak berlaku untuk MBST).")

    if lokasi not in LOKASI_OPSI:
        raise ValueError(f"lokasi tidak dikenal. Pilihan valid: {list(LOKASI_OPSI.keys())}")

    if lokasi in ("APCH_RWY", "CLIMBOUT_RWY") and not runway:
        raise ValueError("Nomor runway wajib diisi untuk lokasi berbasis RWYnn.")

    if sumber_data not in ("REP", "OBS", "FCST"):
        raise ValueError("sumber_data harus 'REP', 'OBS', atau 'FCST'.")

    if sumber_data == "REP" and not tipe_pesawat:
        raise ValueError("tipe_pesawat (FFFFF) wajib diisi untuk sumber data REP AT.")

    if wind_mode not in ("PROFILE", "LOSS_GAIN"):
        raise ValueError("wind_mode harus 'PROFILE' atau 'LOSS_GAIN'.")

    # BARU (Poin 2): kelompok WIND pada ketinggian (hhhFT-WIND) kini opsional.
    # Wajib diisi HANYA jika forecaster memilih include_level_wind=True.
    if wind_mode == "PROFILE" and include_level_wind:
        if level_height is None or level_dir is None or level_speed is None:
            raise ValueError(
                "level_height, level_dir, dan level_speed wajib diisi ketika "
                "include_level_wind=True."
            )


# =====================================================
# BUILDER: BLOK VALIDITAS (VALID TL ... / VALID .../...)
# =====================================================
def _build_validity_block(valid_mode, tanggal, waktu_valid_akhir, waktu_valid_awal, waktu_valid_akhir_range):
    """
    valid_mode == "TL"    -> dari laporan pilot / pengamatan otomatis, hanya
                              waktu berakhir yang diketahui.
                              Format: VALID TL ddHHMM
    valid_mode == "RANGE" -> dari hasil prakiraan (FCST), rentang penuh.
                              Format: VALID ddHHMM/ddHHMM
    """
    if valid_mode == "TL":
        dt_akhir = _buat_datetime(tanggal, waktu_valid_akhir)
        return f"VALID TL {_ddhhmm(dt_akhir)}", None, dt_akhir

    dt_awal = _buat_datetime(tanggal, waktu_valid_awal)
    dt_akhir = _buat_datetime(tanggal, waktu_valid_akhir_range)
    return f"VALID {_ddhhmm(dt_awal)}/{_ddhhmm(dt_akhir)}", dt_awal, dt_akhir


# =====================================================
# BUILDER: BLOK FENOMENA
# =====================================================
def _build_phenomenon_block(fenomena_type, intensitas_ws, lokasi, runway):
    prefix = f"{intensitas_ws} " if (fenomena_type == "WS" and intensitas_ws) else ""
    inti = "WS" if fenomena_type == "WS" else "MBST"

    if lokasi == "IN_APCH":
        return f"{prefix}{inti} IN APCH"
    if lokasi == "APCH_RWY":
        # PERBAIKAN: sebelumnya kata "APCH" hilang di sini, sehingga sandi
        # jadi "WS RWY17" -- tidak bisa dibedakan dari CLIMBOUT_RWY secara
        # sekilas dan tidak eksplisit menyebut fase APCH. Sekarang konsisten
        # dengan pola CLIMBOUT_RWY di bawah -> "WS APCH RWY17".
        return f"{prefix}{inti} APCH RWY{runway}"
    if lokasi == "IN_CLIMBOUT":
        return f"{prefix}{inti} IN CLIMB-OUT"
    if lokasi == "CLIMBOUT_RWY":
        return f"{prefix}{inti} CLIMB-OUT RWY{runway}"

    raise ValueError("Kombinasi lokasi tidak valid.")


def _lokasi_narasi(lokasi, runway):
    mapping = {
        "IN_APCH": "DI DAERAH APPROACH",
        "APCH_RWY": f"DI APPROACH RUNWAY {runway}",
        "IN_CLIMBOUT": "DI DAERAH CLIMB-OUT",
        "CLIMBOUT_RWY": f"DI CLIMB-OUT RUNWAY {runway}",
    }
    return mapping[lokasi]


# =====================================================
# BUILDER: BLOK SUMBER DATA
# =====================================================
def _build_source_block(sumber_data, tanggal, jam_sumber, tipe_pesawat):
    if sumber_data == "REP":
        dt = _buat_datetime(tanggal, jam_sumber)
        return f"REP AT {_hhmm(dt)} {tipe_pesawat}", dt

    if sumber_data == "OBS":
        if jam_sumber:
            dt = _buat_datetime(tanggal, jam_sumber)
            return f"OBS AT {_hhmm(dt)}", dt
        return "OBS", None

    # FCST
    return "FCST", None


def _sumber_narasi(sumber_data, dt_sumber_wita, tipe_pesawat):
    if sumber_data == "REP":
        return f"BERDASARKAN LAPORAN PILOT PESAWAT {tipe_pesawat} PUKUL {dt_sumber_wita.strftime('%H.%M')} WITA"
    if sumber_data == "OBS":
        if dt_sumber_wita:
            return f"BERDASARKAN HASIL PENGAMATAN PERALATAN OTOMATIS PUKUL {dt_sumber_wita.strftime('%H.%M')} WITA"
        return "BERDASARKAN HASIL PENGAMATAN PERALATAN OTOMATIS"
    return "BERDASARKAN HASIL PRAKIRAAN (FORECAST)"


# =====================================================
# BUILDER: BLOK ANGIN
# =====================================================
def _build_wind_block(
    wind_mode,
    sfc_dir, sfc_speed, level_height, level_dir, level_speed, include_level_wind,
    lg_type, lg_speed, lg_runway,
):
    if wind_mode == "PROFILE":
        ddd = f"{int(sfc_dir):03d}"
        ff = f"{int(sfc_speed):02d}"

        # BARU (Poin 2): kelompok "hhhFT-WIND: dhdhdh/fhfhKT" kini opsional.
        # Jika forecaster memilih TIDAK menyertakan angin pada ketinggian
        # tertentu, sandi cukup berhenti di kelompok SFC WIND saja.
        if not include_level_wind:
            return f"SFC WIND: {ddd}/{ff}KT"

        hhh = f"{int(level_height):03d}"
        dh = f"{int(level_dir):03d}"
        fh = f"{int(level_speed):02d}"
        return f"SFC WIND: {ddd}/{ff}KT {hhh}FT-WIND: {dh}/{fh}KT"

    # LOSS_GAIN
    if lg_type not in ("LOSS", "GAIN"):
        raise ValueError("lg_type harus 'LOSS' atau 'GAIN'.")
    ff = f"{int(lg_speed):02d}"
    # BARU (Poin 1): jarak SELALU memakai konstanta baku LG_DISTANCE_KM
    # (konversi dari 1 NM), forecaster tidak lagi menginput jarak manual.
    rr = f"1"
    # rr = f"{LG_DISTANCE_KM:02d}"
    return f"{ff}KT {lg_type} {rr}NM FNA RWY{lg_runway}"


def _wind_narasi(
    wind_mode,
    sfc_dir, sfc_speed, level_height, level_dir, level_speed, include_level_wind,
    lg_type, lg_speed, lg_runway,
):
    if wind_mode == "PROFILE":
        narasi_dasar = (
            f"DENGAN ANGIN PERMUKAAN DARI ARAH {int(sfc_dir)} DERAJAT "
            f"KECEPATAN {int(sfc_speed)} KNOT"
        )

        # BARU (Poin 2): jika angin pada ketinggian tidak disertakan,
        # narasi berhenti di angin permukaan saja (tanpa klausa "DAN ANGIN
        # PADA KETINGGIAN ...").
        if not include_level_wind:
            return narasi_dasar

        return (
            f"{narasi_dasar}, DAN ANGIN PADA KETINGGIAN {int(level_height)} FEET "
            f"DARI ARAH {int(level_dir)} DERAJAT KECEPATAN {int(level_speed)} KNOT"
        )

    # BARU (Poin 1): frasa disesuaikan dengan contoh yang diberikan --
    # jarak SELALU "1 NAUTICAL MILE" dan lokasi acuan "FINAL APPROACH
    # RUNWAY nn" (bukan lagi "RUNWAY nn KM DARI ..." dengan jarak variabel).
    aksi = "PENGURANGAN" if lg_type == "LOSS" else "PENAMBAHAN"
    return (
        f"DENGAN {aksi} KECEPATAN ANGIN SEBESAR {int(lg_speed)} KNOT PADA JARAK "
        f"{LG_DISTANCE_NM} NAUTICAL MILE DARI FINAL APPROACH RUNWAY {lg_runway}"
    )


# =====================================================
# FINALISASI SANDI (konvensi internal kantor, lihat catatan di atas)
# =====================================================
def finalize_sandi(sandi_raw):
    return sandi_raw.rstrip("=").strip() + "="


# =====================================================
# GENERATE WS WRNG (fungsi utama)
# =====================================================
def generate_windshear(
    canvas_path,
    urutan_kejadian,
    tanggal,
    waktu_pembuatan_utc,          # "HH.MM" -- waktu terbit berita (GGgg)
    valid_mode,                   # "TL" atau "RANGE"
    waktu_valid_akhir=None,       # dipakai jika valid_mode == "TL"
    waktu_valid_awal=None,        # dipakai jika valid_mode == "RANGE"
    waktu_valid_akhir_range=None, # dipakai jika valid_mode == "RANGE"
    fenomena_type="WS",           # "WS" atau "MBST"
    intensitas_ws=None,           # "MOD" / "SEV" / None (hanya untuk WS)
    lokasi="IN_APCH",             # lihat LOKASI_OPSI
    runway=None,                  # wajib jika lokasi *_RWY
    sumber_data="FCST",           # "REP" / "OBS" / "FCST"
    jam_sumber=None,              # "HH.MM" -- wajib utk REP, opsional utk OBS
    tipe_pesawat=None,            # FFFFF -- wajib jika sumber_data == "REP"
    wind_mode="PROFILE",          # "PROFILE" atau "LOSS_GAIN"
    include_level_wind=True,      # BARU (Poin 2): sertakan hhhFT-WIND atau tidak
    sfc_dir=None, sfc_speed=None, level_height=None, level_dir=None, level_speed=None,
    lg_type=None, lg_speed=None, lg_runway=None,
    # lg_distance DIHAPUS (Poin 1) -- jarak kini SELALU LG_DISTANCE_NM/LG_DISTANCE_KM,
    # tidak lagi diisi forecaster.
    forecaster_on_duty=None,
):
    """
    Menghasilkan infografis Wind Shear Warning (WS WRNG) sesuai format
    Lampiran A, Perka BMKG No. 18 Tahun 2015, dan mengembalikan path
    file PNG hasil generate.
    """

    # ---------------------------------------------------
    # 1) VALIDASI
    # ---------------------------------------------------
    _validasi_input(
        valid_mode, fenomena_type, intensitas_ws, lokasi, runway,
        sumber_data, tipe_pesawat, wind_mode,
        include_level_wind, level_height, level_dir, level_speed,
    )

    # ---------------------------------------------------
    # 2) LOAD CANVAS & FONT
    # ---------------------------------------------------
    canvas = Image.open(canvas_path).convert("RGBA")
    draw = ImageDraw.Draw(canvas)
    canvas_w, canvas_h = canvas.size

    if (canvas_w, canvas_h) != CANVAS_REF_SIZE:
        print(
            f"[WARNING] Ukuran kanvas {canvas_w}x{canvas_h} berbeda dari "
            f"referensi {CANVAS_REF_SIZE[0]}x{CANVAS_REF_SIZE[1]} yang dipakai "
            f"saat kalibrasi POS_X_TIME/POS_SANDI_*/POS_NARASI_*. Posisi "
            f"elemen berpotensi meleset -- kalibrasi ulang konstanta POS_* "
            f"jika file canvas_path memang sudah diganti."
        )

    # Lebar aman efektif untuk sandi & narasi (jaring pengaman): tidak pernah
    # melebihi tepi kanan kanvas yang sesungguhnya, berapa pun nilai statis
    # SANDI_BOX_WIDTH / NARASI_MAX_WIDTH di atas.
    sandi_box_width_eff = min(SANDI_BOX_WIDTH, canvas_w - POS_SANDI_X - CANVAS_MARGIN_RIGHT)
    narasi_max_width_eff = min(NARASI_MAX_WIDTH, canvas_w - POS_NARASI_X - CANVAS_MARGIN_RIGHT)
    if sandi_box_width_eff < SANDI_BOX_WIDTH:
        print(f"[WARNING] SANDI_BOX_WIDTH dipangkas {SANDI_BOX_WIDTH} -> {sandi_box_width_eff}px agar tidak keluar kanvas.")
    if narasi_max_width_eff < NARASI_MAX_WIDTH:
        print(f"[WARNING] NARASI_MAX_WIDTH dipangkas {NARASI_MAX_WIDTH} -> {narasi_max_width_eff}px agar tidak keluar kanvas.")

    font_sandi = ImageFont.truetype(FONT_PATH_BOLD, FONT_SIZE_SANDI)
    font_narasi = ImageFont.truetype(FONT_PATH_BOLD, FONT_SIZE_NARASI)

    # ---------------------------------------------------
    # 3) WAKTU DASAR
    # ---------------------------------------------------
    dt_buat_utc = _buat_datetime(tanggal, waktu_pembuatan_utc)
    dt_buat_wita = dt_buat_utc + timedelta(hours=8)

    tanggal_tampil = f"{tanggal.day:02d} {BULAN_INDO[tanggal.month - 1]} {tanggal.year}"

    # ---------------------------------------------------
    # 4) BLOK VALIDITAS
    # ---------------------------------------------------
    validity_sandi, dt_valid_awal, dt_valid_akhir = _build_validity_block(
        valid_mode, tanggal, waktu_valid_akhir, waktu_valid_awal, waktu_valid_akhir_range
    )

    dt_valid_akhir_wita = dt_valid_akhir + timedelta(hours=8)
    dt_valid_awal_wita = (dt_valid_awal + timedelta(hours=8)) if dt_valid_awal else None

    # ---------------------------------------------------
    # 5) BLOK FENOMENA
    # ---------------------------------------------------
    phenomenon_sandi = _build_phenomenon_block(fenomena_type, intensitas_ws, lokasi, runway)
    lokasi_text = _lokasi_narasi(lokasi, runway)

    # ---------------------------------------------------
    # 6) BLOK SUMBER DATA
    # ---------------------------------------------------
    source_sandi, dt_sumber_utc = _build_source_block(sumber_data, tanggal, jam_sumber, tipe_pesawat)
    dt_sumber_wita = (dt_sumber_utc + timedelta(hours=8)) if dt_sumber_utc else None
    source_narasi = _sumber_narasi(sumber_data, dt_sumber_wita, tipe_pesawat)

    # ---------------------------------------------------
    # 7) BLOK ANGIN
    # ---------------------------------------------------
    wind_sandi = _build_wind_block(
        wind_mode, sfc_dir, sfc_speed, level_height, level_dir, level_speed, include_level_wind,
        lg_type, lg_speed, lg_runway,
    )
    wind_narasi_text = _wind_narasi(
        wind_mode, sfc_dir, sfc_speed, level_height, level_dir, level_speed, include_level_wind,
        lg_type, lg_speed, lg_runway,
    )

    # ---------------------------------------------------
    # 8) RAKIT SANDI LENGKAP
    # ---------------------------------------------------
    sandi_raw = (
        f"WATO WS WRNG {urutan_kejadian} {_ddhhmm(dt_buat_utc)} "
        f"{validity_sandi} {phenomenon_sandi} {source_sandi} {wind_sandi}"
    )
    sandi = finalize_sandi(sandi_raw)

    # ---------------------------------------------------
    # 9) RAKIT NARASI BAHASA INDONESIA
    # ---------------------------------------------------
    fenomena_narasi_label = "WIND SHEAR" if fenomena_type == "WS" else "MICROBURST"
    intensitas_narasi_text = (
        f"DENGAN INTENSITAS {INTENSITAS_NARASI.get(intensitas_ws, intensitas_ws)} "
        if (fenomena_type == "WS" and intensitas_ws) else ""
    )

    if valid_mode == "TL":
        berlaku_text = (
            f"BERLAKU MULAI JAM {dt_buat_wita.strftime('%H.%M')} WITA SAMPAI DENGAN "
            f"JAM {dt_valid_akhir_wita.strftime('%H.%M')} WITA"
        )
    else:
        berlaku_text = (
            f"BERLAKU TANGGAL {tanggal_tampil} JAM {dt_valid_awal_wita.strftime('%H.%M')} WITA "
            f"SAMPAI DENGAN JAM {dt_valid_akhir_wita.strftime('%H.%M')} WITA"
        )

    narasi = (
        f"PERINGATAN DINI WIND SHEAR WILAYAH BANDAR UDARA KOMODO NOMOR "
        f"{urutan_kejadian}, {berlaku_text}. {source_narasi} BERPOTENSI TERJADI "
        f"{intensitas_narasi_text}{fenomena_narasi_label} {lokasi_text} "
        f"{wind_narasi_text}."
    )

    # ---------------------------------------------------
    # 10) GAMBAR KE KANVAS
    # ---------------------------------------------------
    # Hanya 4 elemen digambar -- persis pola generate_adwrng.py.
    # Nomor kejadian tidak digambar terpisah karena sudah otomatis
    # muncul di dalam teks SANDI dan NARASI di bawah.

    # -- BERLAKU UTC & WITA --
    # PERBAIKAN: format waktu WS WRNG ("... | S.D HH.MM UTC") lebih panjang
    # daripada format AD WRNG ("... | HH.MM UTC"), jadi font 150px fixed hasil
    # copy dari generate_adwrng.py bikin teks lari melewati tepi kanvas
    # (persis yang terlihat di screenshot bermasalah). Solusinya: satu ukuran
    # font dicari otomatis agar baris TERPANJANG (UTC atau WITA) tetap muat,
    # baru kedua baris digambar dengan ukuran yang sama supaya tetap sama
    # besar secara visual.
    if valid_mode == "TL":
        utc_display = f"{_ddhhmm(dt_buat_utc)[:2]} {BULAN_INDO[tanggal.month-1]} {tanggal.year} | {dt_valid_akhir.strftime('%H.%M')} UTC"
        local_display = f"{dt_buat_wita.day:02d} {BULAN_INDO[dt_buat_wita.month-1]} {dt_buat_wita.year} | {dt_valid_akhir_wita.strftime('%H.%M')} WITA"
    else:
        utc_display = f"{tanggal.day:02d} {BULAN_INDO[tanggal.month-1]} {tanggal.year} | {dt_valid_awal.strftime('%H.%M')}-{dt_valid_akhir.strftime('%H.%M')} UTC"
        local_display = f"{dt_valid_awal_wita.day:02d} {BULAN_INDO[dt_valid_awal_wita.month-1]} {dt_valid_awal_wita.year} | {dt_valid_awal_wita.strftime('%H.%M')}-{dt_valid_akhir_wita.strftime('%H.%M')} WITA"

    time_max_width = canvas_w - POS_X_TIME - CANVAS_MARGIN_RIGHT
    font_time_fit, widest_px, final_time_size = _fit_font_size(
        draw, [utc_display, local_display], FONT_PATH_BOLD,
        FONT_SIZE_TIME, time_max_width, min_size=TIME_FONT_MIN_SIZE,
    )
    if final_time_size < FONT_SIZE_TIME:
        longest = utc_display if len(utc_display) >= len(local_display) else local_display
        print(
            f"[WARNING] Font baris waktu diperkecil {FONT_SIZE_TIME}px -> "
            f"{final_time_size}px agar '{longest}' muat dalam lebar "
            f"{time_max_width}px (POS_X_TIME={POS_X_TIME}, canvas_w={canvas_w}). "
            f"Jika ukuran ini terlalu kecil untuk dibaca, geser POS_X_TIME "
            f"ke kiri atau perlebar kanvas/box waktu di template."
        )
        if final_time_size <= TIME_FONT_MIN_SIZE:
            print(
                f"[WARNING] Batas minimum font waktu ({TIME_FONT_MIN_SIZE}px) "
                f"tercapai dan teks KEMUNGKINAN MASIH overflow. Ini butuh "
                f"perbaikan manual (bukan sekadar auto-fit), cek layout kanvas."
            )

    draw.text((POS_X_TIME, POS_Y_UTC), utc_display, font=font_time_fit, fill="#0C7A24")
    draw.text((POS_X_TIME, POS_Y_WITA), local_display, font=font_time_fit, fill="#0C7A24")

    # -- SANDI (wrap + center, pola identik generate_adwrng.py) --
    sandi_wrap = textwrap.fill(sandi, width=SANDI_WRAP_WIDTH)
    sandi_center_x = POS_SANDI_X + (sandi_box_width_eff / 2)
    draw.multiline_text(
        (sandi_center_x, POS_SANDI_Y), sandi_wrap,
        font=font_sandi, fill="#0C7A24", spacing=10, align="center", anchor="ma",
    )

    # -- NARASI (justify, pola identik generate_adwrng.py) --
    draw_justify_text(
        draw=draw, text=narasi, x=POS_NARASI_X, y=POS_NARASI_Y,
        max_width=narasi_max_width_eff, font=font_narasi, fill="#0C7A24",
    )


    # ---------------------------------------------------
    # 11) SIMPAN
    # ---------------------------------------------------
    output_path = config.output_path("HASIL_WS_WRNG")
    canvas.save(output_path)

    return output_path, sandi, narasi


# =====================================================
# GENERATE PEMBATALAN (CNL WS WRNG)
# =====================================================
def generate_windshear_cnl(
    canvas_path,
    urutan_kejadian_dibatalkan,
    urutan_kejadian_cnl,
    tanggal,
    waktu_pembuatan_utc,      # "HH.MM" -- waktu terbit CNL (GGgg)
    sisa_valid_akhir_utc,     # "HH.MM" -- sisa waktu akhir periode (GcGc gcgc)
    forecaster_on_duty=None,
):
    """
    Format sesuai Lampiran A:
        CNL WS WRNG [n]n YYGGgg/YYGcGcgcgc

    [n]n         : nomor urut berita CNL itu sendiri (bisa nomor urut baru
                   ATAU nomor WS WRNG yang sama yang membatalkan dirinya,
                   tergantung konvensi kantor -- lihat contoh Lampiran A
                   di mana CNL diterbitkan sebagai WS WRNG nomor baru).
    YYGGgg       : waktu penerbitan CNL (UTC).
    YYGcGcgcgc   : sisa waktu dari akhir periode validitas WS WRNG yang
                   dibatalkan.
    """
    canvas = Image.open(canvas_path).convert("RGBA")
    draw = ImageDraw.Draw(canvas)
    canvas_w, canvas_h = canvas.size

    sandi_box_width_eff = min(SANDI_BOX_WIDTH, canvas_w - POS_SANDI_X - CANVAS_MARGIN_RIGHT)
    narasi_max_width_eff = min(NARASI_MAX_WIDTH, canvas_w - POS_NARASI_X - CANVAS_MARGIN_RIGHT)

    font_sandi = ImageFont.truetype(FONT_PATH_BOLD, FONT_SIZE_SANDI)
    font_narasi = ImageFont.truetype(FONT_PATH_BOLD, FONT_SIZE_NARASI)

    dt_buat_utc = _buat_datetime(tanggal, waktu_pembuatan_utc)
    dt_sisa_utc = _buat_datetime(tanggal, sisa_valid_akhir_utc)
    dt_buat_wita = dt_buat_utc + timedelta(hours=8)
    dt_sisa_wita = dt_sisa_utc + timedelta(hours=8)

    sandi_raw = (
        f"WATO WS WRNG {urutan_kejadian_cnl} {_ddhhmm(dt_buat_utc)} "
        f"CNL WS WRNG {urutan_kejadian_dibatalkan} {_ddhhmm(dt_buat_utc)}/{_ddhhmm(dt_sisa_utc)}"
    )
    sandi = finalize_sandi(sandi_raw)

    narasi = (
        f"PEMBATALAN WIND SHEAR WARNING WILAYAH BANDAR UDARA KOMODO NOMOR "
        f"{urutan_kejadian_dibatalkan}. WIND SHEAR WARNING NOMOR "
        f"{urutan_kejadian_cnl} DITERBITKAN PADA TANGGAL "
        f"{tanggal.day:02d} {BULAN_INDO[tanggal.month-1]} {tanggal.year} JAM "
        f"{dt_buat_wita.strftime('%H.%M')} WITA SAMPAI DENGAN JAM "
        f"{dt_sisa_wita.strftime('%H.%M')} WITA, MENERANGKAN BAHWA WIND SHEAR "
        f"WARNING NOMOR {urutan_kejadian_dibatalkan} DIBATALKAN."
    )

    # Nomor kejadian yang dibatalkan sudah otomatis muncul di dalam
    # teks SANDI dan NARASI di bawah -- tidak digambar sebagai kotak
    # terpisah, persis pola generate_adwrng.py.

    sandi_wrap = textwrap.fill(sandi, width=SANDI_WRAP_WIDTH)
    sandi_center_x = POS_SANDI_X + (sandi_box_width_eff / 2)
    draw.multiline_text(
        (sandi_center_x, POS_SANDI_Y), sandi_wrap,
        font=font_sandi, fill="#0C7A24", spacing=10, align="center", anchor="ma",
    )

    draw_justify_text(
        draw=draw, text=narasi, x=POS_NARASI_X, y=POS_NARASI_Y,
        max_width=narasi_max_width_eff, font=font_narasi, fill="#0C7A24",
    )

    output_path = config.output_path("HASIL_CNL_WS_WRNG")
    canvas.save(output_path)

    return output_path, sandi, narasi