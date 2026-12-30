from PIL import Image, ImageDraw, ImageFont
from datetime import datetime, timedelta
import textwrap
import os

# =====================================================
# VERSION MARKER — untuk debugging.
# Kalau di terminal saat "Generate" ditekan TIDAK muncul
# baris "[generate_adwrng] VERSION 2026-08-06-01 ..." maka
# file yang Anda edit BUKAN file yang sedang dijalankan.
# =====================================================
SCRIPT_VERSION = "2026-08-06-01"


# =====================================================
# LAYOUT CONFIG
# Ubah nilai di sini untuk menggeser posisi elemen pada
# canvas tanpa perlu mencari-cari di dalam fungsi.
# =====================================================
POS_X_TIME = 2350       # posisi X untuk baris UTC & WITA (geser di sini)
POS_Y_UTC = 1825        # posisi Y baris UTC
POS_Y_WITA = 2150       # posisi Y baris WITA

POS_SANDI_X = 450
POS_SANDI_Y = 2490
SANDI_BOX_WIDTH = 4100  # lebar kotak sandi pada canvas (px).
                        # SESUAIKAN nilai ini dengan lebar kotak sandi
                        # yang sebenarnya di gambar template Anda, agar
                        # hasil center benar-benar center di dalam kotak.
SANDI_WRAP_WIDTH = 50   # lebar wrap kalimat sandi (karakter). Dikecilkan dari 57
                        # agar baris terakhir (termasuk tanda '=') tidak
                        # terpotong keluar dari kotak pada canvas.

POS_NARASI_X = 400
POS_NARASI_Y = 3000
NARASI_MAX_WIDTH = 4000


# =====================================================
# JUSTIFY TEXT
# =====================================================
def draw_justify_text(
    draw,
    text,
    x,
    y,
    max_width,
    font,
    fill="black",
    line_spacing=25
):

    words = text.split()

    lines = []
    current_line = []

    for word in words:

        test_line = current_line + [word]
        test_text = " ".join(test_line)

        bbox = draw.textbbox(
            (0, 0),
            test_text,
            font=font
        )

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

            draw.text(
                (x, y),
                " ".join(line),
                font=font,
                fill=fill
            )

        else:

            total_word_width = 0

            for word in line:

                bbox = draw.textbbox(
                    (0, 0),
                    word,
                    font=font
                )

                total_word_width += (
                    bbox[2] - bbox[0]
                )

            total_space = (
                max_width -
                total_word_width
            )

            gap = total_space / (len(line) - 1)

            cursor_x = x

            for word in line:

                draw.text(
                    (cursor_x, y),
                    word,
                    font=font,
                    fill=fill
                )

                bbox = draw.textbbox(
                    (0, 0),
                    word,
                    font=font
                )

                cursor_x += (
                    bbox[2] - bbox[0]
                ) + gap

        y += font.size + line_spacing


# =====================================================
# GENERATE AD WRNG
# =====================================================
def generate_adwrng(
    canvas_path,
    urutan_kejadian,
    tanggal,
    waktu_mulai_utc,
    waktu_selesai_utc,
    waktu_pembuatan_utc,
    fenomena,
    obs_fct,
    intensitas,
    angin_teramati=None,
    angin_max=None
):

    # =====================================================
    # DEBUG PRINT — hapus setelah masalah caching selesai
    # =====================================================
    print(
        f"[generate_adwrng] VERSION {SCRIPT_VERSION} "
        f"| file: {os.path.abspath(__file__)} "
        f"| cwd: {os.getcwd()}"
    )

    # =====================================================
    # LOAD CANVAS
    # =====================================================
    canvas = Image.open(canvas_path).convert("RGBA")
    draw = ImageDraw.Draw(canvas)

    # =====================================================
    # FONT
    # =====================================================
    font_time = ImageFont.truetype(
        "C:/Windows/Fonts/arialbd.ttf",
        150
    )

    font_sandi = ImageFont.truetype(
        "C:/Windows/Fonts/arialbd.ttf",
        120
    )

    font_narasi = ImageFont.truetype(
        "C:/Windows/Fonts/arialbd.ttf",
        110
    )

    # =====================================================
    # TANGGAL
    # =====================================================
    hari = tanggal.day
    bulan_num = tanggal.month
    tahun = tanggal.year

    bulan_indo = [
        "JANUARI",
        "FEBRUARI",
        "MARET",
        "APRIL",
        "MEI",
        "JUNI",
        "JULI",
        "AGUSTUS",
        "SEPTEMBER",
        "OKTOBER",
        "NOVEMBER",
        "DESEMBER"
    ]

    tanggal_tampil = (
        f"{hari:02d} "
        f"{bulan_indo[bulan_num-1]} "
        f"{tahun}"
    )

    # =====================================================
    # UTC STRING -> DATETIME
    # =====================================================
    def utc_to_datetime(jam_str):

        jam = int(jam_str.split(".")[0])
        menit = int(jam_str.split(".")[1])

        return datetime(
            tahun,
            bulan_num,
            hari,
            jam,
            menit
        )

    dt_mulai_utc = utc_to_datetime(
        waktu_mulai_utc
    )

    dt_selesai_utc = utc_to_datetime(
        waktu_selesai_utc
    )

    dt_buat_utc = utc_to_datetime(
        waktu_pembuatan_utc
    )

    dt_mulai_wita = dt_mulai_utc + timedelta(hours=8)
    dt_selesai_wita = dt_selesai_utc + timedelta(hours=8)
    dt_buat_wita = dt_buat_utc + timedelta(hours=8)
    # =====================================================
    # UTC -> WITA
    # =====================================================
    dt_mulai_wita = (
        dt_mulai_utc +
        timedelta(hours=8)
    )

    dt_selesai_wita = (
        dt_selesai_utc +
        timedelta(hours=8)
    )

    dt_buat_wita = (
        dt_buat_utc +
        timedelta(hours=8)
    )

    # =====================================================
    # FORMAT UTC
    # =====================================================
    utc_mulai = dt_mulai_utc.strftime(
        "%d%H%M"
    )

    utc_selesai = dt_selesai_utc.strftime(
        "%d%H%M"
    )

    utc_buat = dt_buat_utc.strftime(
        "%H%M"
    )

    # =====================================================
    # FENOMENA SANDI
    # =====================================================
    fenomena_sandi = []

    for item in fenomena:

        if item != "SFC WSPD":
            fenomena_sandi.append(item)

    if "SFC WSPD" in fenomena:

        fenomena_sandi.append(
            f"SFC WSPD {angin_teramati}KT "
            f"MAX {angin_max}KT"
        )

    fenomena_sandi_text = (
        " ".join(fenomena_sandi)
    )

    # =====================================================
    # FENOMENA NARASI
    # =====================================================
    fenomena_narasi = []

    mapping = {
        "TS": "BADAI GUNTUR",
        "TSRA": "HUJAN SEDANG - LEBAT DISERTAI BADAI GUNTUR",
        "RA": "HUJAN SEDANG - LEBAT",
        "FG": "KABUT",
        "WS": "WIND SHEAR",
        "TURB": "TURBULENSI",
        "VA": "DEBU VULKANIK"
    }

    for item in fenomena:

        if item in mapping:
            fenomena_narasi.append(
                mapping[item]
            )

    if "SFC WSPD" in fenomena:

        fenomena_narasi.append(
            f"ANGIN KENCANG DENGAN KECEPATAN ANGIN PERMUKAAN "
            f"{angin_teramati} KT "
            f"DAN MAKSIMUM "
            f"{angin_max} KT"
        )

    fenomena_narasi_text = (
        " DAN ".join(fenomena_narasi)
    )

    # =====================================================
    # INTENSITAS
    # =====================================================
    intensitas_text = {
        "WKN": "MELEMAH",
        "NC": "TETAP",
        "INTSF": "MENINGKAT"
    }

    narasi_intensitas = (
        intensitas_text.get(
            intensitas,
            intensitas
        )
    )

    # =====================================================
    # BOX UTC
    # =====================================================
    utc_display = (
        f"{dt_mulai_utc.day:02d} "
        f"{bulan_indo[dt_mulai_utc.month-1]} "
        f"{dt_mulai_utc.year} | "
        f"{dt_mulai_utc.strftime('%H.%M')} UTC"
    )

    # =====================================================
    # BOX WITA
    # =====================================================
    local_display = (
        f"{dt_mulai_wita.day:02d} "
        f"{bulan_indo[dt_mulai_wita.month-1]} "
        f"{dt_mulai_wita.year} | "
        f"{dt_mulai_wita.strftime('%H.%M')} WITA"
    )
    # =====================================================
    # SANDI
    # =====================================================
    sandi = (
        f"WATO AD WRNG {urutan_kejadian} "
        f"VALID {utc_mulai}/{utc_selesai} "
        f"{fenomena_sandi_text} "
        f"{obs_fct} AT "
        f"{utc_buat} "
        f"{intensitas}"
    )

    # Jaminan sandi selalu ditutup dengan TEPAT SATU tanda '='
    # di akhir, apa pun isi/format intensitas atau perubahan
    # struktur sandi di atas.
    sandi = sandi.rstrip("=").strip() + "="

    # =====================================================
    # NARASI
    # =====================================================
    narasi = (
        f"PERINGATAN DINI CUACA WILAYAH "
        f"BANDAR UDARA KOMODO NOMOR "
        f"{urutan_kejadian}, BERLAKU "
        f"TANGGAL {tanggal_tampil} JAM "
        f"{dt_mulai_wita.strftime('%H.%M')} "
        f"WITA SAMPAI DENGAN "
        f"{tanggal_tampil} JAM "
        f"{dt_selesai_wita.strftime('%H.%M')} "
        f"WITA. BERDASARKAN PENGAMATAN "
        f"JAM {dt_buat_wita.strftime('%H.%M')} "
        f"WITA TERJADI "
        f"{fenomena_narasi_text}. "
        f"DIPRAKIRAKAN INTENSITAS "
        f"{narasi_intensitas}."
    )

    # =====================================================
    # DRAW UTC & WITA
    # =====================================================
    draw.text(
        (POS_X_TIME, POS_Y_UTC),
        utc_display,
        font=font_time,
        fill="#0B4EA2"
    )

    draw.text(
        (POS_X_TIME, POS_Y_WITA),
        local_display,
        font=font_time,
        fill="#1AA7EC"
    )

    # =====================================================
    # DRAW SANDI
    # =====================================================
    sandi_wrap = textwrap.fill(
        sandi,
        width=SANDI_WRAP_WIDTH
    )

    # Center horizontal: titik x diletakkan di TENGAH kotak sandi
    # (POS_SANDI_X + setengah lebar kotak), lalu anchor="ma" membuat
    # PIL menempatkan teks berdasarkan titik tengah-atas, bukan
    # kiri-atas seperti default. align="center" meratakan tiap baris
    # ke tengah relatif terhadap baris lain (untuk teks multi-baris).
    sandi_center_x = POS_SANDI_X + (SANDI_BOX_WIDTH / 2)

    draw.multiline_text(
        (sandi_center_x, POS_SANDI_Y),
        sandi_wrap,
        font=font_sandi,
        fill="black",
        spacing=10,
        align="center",
        anchor="ma"
    )

    # =====================================================
    # DRAW NARASI JUSTIFY
    # =====================================================
    draw_justify_text(
        draw=draw,
        text=narasi,
        x=POS_NARASI_X,
        y=POS_NARASI_Y,
        max_width=NARASI_MAX_WIDTH,
        font=font_narasi,
        fill="black"
    )

    # =====================================================
    # SAVE
    # =====================================================
    # Nama file dibuat unik per generate (timestamp) supaya
    # Streamlit/browser tidak menampilkan versi lama yang
    # ter-cache saat path file sama persis setiap kali generate.
    os.makedirs("output", exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = (
        f"output/HASIL_AD_WRNG_{timestamp}.png"
    )

    canvas.save(output_path)

    return output_path