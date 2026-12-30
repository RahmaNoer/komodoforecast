import io
import geopandas as gpd
import matplotlib
matplotlib.use("Agg")  # server tanpa layar
import matplotlib.pyplot as plt
from PIL import Image, ImageDraw, ImageFont
from datetime import datetime, timedelta
import textwrap
import config

# =============================
# LABEL FENOMENA
# Ubah di sini bila redaksi resmi berubah — dipakai serentak oleh
# narasi kanvas (PNG) maupun teks web/WhatsApp, sehingga keduanya
# mustahil berbeda bunyi.
# =============================
LABEL_HUJAN = "Hujan Sedang-Lebat"
LABEL_PETIR = "Petir"
LABEL_ANGIN = "Angin Kencang"
LABEL_TANPA_FENOMENA = "Cuaca Signifikan"


def gabung_frasa(items):
    """['A', 'B', 'C'] -> 'A, B dan C' (kaidah penulisan narasi BMKG)."""
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " dan " + items[-1]


def susun_frasa_potensi(potensi_hujan, potensi_petir, potensi_angin):
    """Rangkai frasa potensi cuaca dari tiga fenomena yang berdiri sendiri.

    Hujan diperlakukan sebagai fenomena utama; petir dan angin kencang
    sebagai fenomena penyerta ("yang dapat disertai ..."). Bila hujan
    tidak dipilih, penyerta naik menjadi fenomena utama.

        hujan                    -> "Hujan Sedang-Lebat"
        petir                    -> "Petir"
        angin                    -> "Angin Kencang"
        petir + angin            -> "Petir dan Angin Kencang"
        hujan + petir            -> "Hujan Sedang-Lebat yang dapat disertai Petir"
        hujan + petir + angin    -> "Hujan Sedang-Lebat yang dapat disertai
                                     Petir dan Angin Kencang"
        (tidak ada)              -> "Cuaca Signifikan"
    """
    penyerta = []
    if potensi_petir:
        penyerta.append(LABEL_PETIR)
    if potensi_angin:
        penyerta.append(LABEL_ANGIN)

    if potensi_hujan and penyerta:
        return f"{LABEL_HUJAN} yang dapat disertai {gabung_frasa(penyerta)}"
    if potensi_hujan:
        return LABEL_HUJAN
    if penyerta:
        return gabung_frasa(penyerta)
    return LABEL_TANPA_FENOMENA


def generate_image(
    shp_path,
    canvas_path,
    wilayah_orange,
    wilayah_kuning,
    tanggal,
    jam,
    jam_narasi,
    is_update,
    potensi_hujan,
    potensi_petir,
    potensi_angin=None
):

    # Kompatibilitas mundur: pemanggil versi lama hanya mengirim
    # potensi_petir yang dulu bermakna "Petir DAN Angin Kencang".
    # Bila potensi_angin tidak dikirim, warisi nilai tersebut agar
    # perilaku skrip lama tidak berubah.
    if potensi_angin is None:
        potensi_angin = potensi_petir
    
    # =============================
    # BACA SHP
    # =============================
    gdf = gpd.read_file(shp_path)

    # =============================
    # LOAD CANVAS
    # =============================
    canvas = Image.open(canvas_path).convert("RGBA")
    canvas_width, canvas_height = canvas.size

    # =============================
    # PLOT PETA (IDENTIK COLAB)
    # =============================
    scale = 0.8

    fig, ax = plt.subplots(
        figsize=((canvas_width/100)*scale,
                 (canvas_height/100)*scale),
        dpi=100
    )

    minx, miny, maxx, maxy = gdf.total_bounds
    ax.set_xlim(minx, maxx)
    ax.set_ylim(miny, maxy)

    gdf.plot(ax=ax, color="#8BC34A", edgecolor="black")

    if wilayah_orange:
        gdf[gdf["WADMKC"].isin(wilayah_orange)].plot(
            ax=ax, color="orange", edgecolor="black"
        )

    if wilayah_kuning:
        gdf[gdf["WADMKC"].isin(wilayah_kuning)].plot(
            ax=ax, color="yellow", edgecolor="black"
        )

    ax.axis("off")
    plt.subplots_adjust(left=0, right=1, top=1, bottom=0)

    buf = io.BytesIO()  # peta disimpan di memori, bukan di disk bersama
    fig.savefig(buf, format="png", transparent=True)
    plt.close(fig)
    buf.seek(0)

    peta = Image.open(buf).convert("RGBA")

    # =============================
    # POSISI 
    canvas.paste(peta, (275,325), peta)
    # =============================

    # =============================
    # DRAW TEXT
    # =============================
    draw = ImageDraw.Draw(canvas)

    # FONT 
    font_jam = ImageFont.truetype(
        config.font(bold=True), 160
    )

    font_tanggal = ImageFont.truetype(
        config.font(bold=True), 140
    )

    font_normal = ImageFont.truetype(
        config.font(), 75
    )

    font_bold = ImageFont.truetype(
        config.font(bold=True), 75
    )

    # =============================
    # TANGGAL
    # =============================
    draw.text(
        (1550, 875),
        tanggal,
        font=font_tanggal,
        fill="white"
    )

    # =============================
    # JAM
    # =============================
    bbox = draw.textbbox((0,0), jam, font=font_jam)
    text_width = bbox[2] - bbox[0]

    green_left = 500
    green_right = 2200
    green_center_x = green_left + ((green_right - green_left) / 2)

    x_jam = green_center_x - (text_width / 2)
    y_jam = 1150

    draw.text((x_jam, y_jam), jam, font=font_jam, fill="black")

    # =============================
    # BOX NARASI
    # =============================
    box_left = 300
    box_top = 2600
    box_right = 4500

    margin_x = 50
    margin_y = 1100  

    max_width = (box_right - box_left) - (2 * margin_x)

    x_start = box_left + margin_x
    y_start = box_top + margin_y

    line_spacing = 110

    # =============================
    # PARSING WAKTU
    # =============================
    jam_awal_str = jam.split("–")[0].strip()
    jam_akhir_str = jam.split("–")[1].replace("WITA","").strip()

    jam_awal_dt = datetime.strptime(jam_awal_str, "%H.%M")
    jam_akhir_dt = datetime.strptime(jam_akhir_str, "%H.%M")

    jam_awal_str = jam_awal_dt.strftime("%H.%M")
    jam_akhir_str = jam_akhir_dt.strftime("%H.%M")

    # =============================
    # FORMAT WILAYAH
    # =============================
    def format_wilayah(lst):
        if not lst:
            return "-"
        if len(lst) == 1:
            return lst[0]
        return ", ".join(lst[:-1]) + " dan " + lst[-1]

    text_orange = format_wilayah(wilayah_orange)
    text_kuning = format_wilayah(wilayah_kuning)

    # =============================
    # WRAP + JUSTIFY 
    # =============================
    def draw_wrapped_text_justify(segments, x, y):

        lines = []
        current_line = []
        current_width = 0

        for text, font in segments:
            words = text.split(" ")

            for word in words:
                word_with_space = word + " "

                bbox = draw.textbbox((0,0), word_with_space, font=font)
                word_width = bbox[2] - bbox[0]

                if current_width + word_width > max_width:
                    lines.append(current_line)
                    current_line = []
                    current_width = 0

                current_line.append((word, font))
                current_width += word_width

        if current_line:
            lines.append(current_line)

        for i, line in enumerate(lines):

            if not line:
                y += line_spacing
                continue

            is_last_line = (i == len(lines) - 1)

            total_words_width = sum(
                draw.textbbox((0,0), word, font=font)[2]
                for word, font in line
            )

            spaces = len(line) - 1

            if is_last_line or spaces <= 2:
                x_cursor = x

                for word, font in line:
                    draw.text((x_cursor, y), word, font=font, fill="black")
                    word_width = draw.textbbox((0,0), word, font=font)[2]
                    x_cursor += word_width + 10

            else:
                space_width = (max_width - total_words_width) / spaces

                x_cursor = x

                for j, (word, font) in enumerate(line):

                    draw.text((x_cursor, y), word, font=font, fill="black")

                    word_width = draw.textbbox((0,0), word, font=font)[2]
                    x_cursor += word_width

                    if j < spaces:
                        x_cursor += space_width

            y += line_spacing


    # =========================
    # UPDATE FLAG
    # =========================
    prefix_update = "Update " if is_update else ""
    kata_masih = "masih " if is_update else ""

    # =========================
    # SEGMENT NARASI
    # =========================
    segments = [

        (f"{prefix_update}Peringatan Dini Cuaca Manggarai Barat ", font_bold),
        (f"tgl {tanggal} pukul {jam_narasi} WITA ", font_normal),
        (f"{kata_masih}berpotensi terjadi ", font_normal),

    ]

    # Frasa potensi dihitung SEKALI di sini, lalu dipakai ulang oleh
    # narasi kanvas dan teks web di bawah.
    potensi_text = susun_frasa_potensi(
        potensi_hujan, potensi_petir, potensi_angin
    )

    segments.append((f"{potensi_text} ", font_normal))

    segments += [
        ("pada pkl. ", font_normal),
        (f"{jam_awal_str} WITA ", font_normal),
        ("di ", font_normal),
        ("Kabupaten Manggarai Barat: ", font_bold),
        (f"{text_orange} dan sekitarnya. ", font_normal),
        ("Dan dapat meluas ke wilayah ", font_bold),
        ("Kabupaten Manggarai Barat: ", font_bold),
        (f"{text_kuning} dan sekitarnya. ", font_normal),
        ("Kondisi ini diperkirakan masih akan berlangsung hingga pukul ", font_bold),
        (f"{jam_akhir_str} WITA. ", font_normal),
        (f"Prakirawan BMKG Nusa Tenggara Timur. https://nowcasting.bmkg.go.id", font_normal),
    ]

    # TEXT WEB
    text_web = textwrap.dedent(f"""
    *{prefix_update}Peringatan Dini Cuaca Nusa Tenggara Timur* tgl {tanggal} pkl {jam_narasi} WITA {kata_masih} berpotensi terjadi {potensi_text} pada pkl {jam_awal_str} WITA di 
    *Kabupaten Manggarai Barat*: {text_orange} dan sekitarnya.

    *Dan dapat meluas ke* wilayah  
    *Kabupaten Manggarai Barat*: {text_kuning} dan sekitarnya.
    *Kondisi ini diperkirakan masih akan berlangsung* hingga pkl {jam_akhir_str} WITA

    Prakirawan BMKG Nusa Tenggara Timur  
    https://nowcasting.bmkg.go.id
    """).strip()
    
    draw_wrapped_text_justify(segments, x_start, y_start)

    # =============================
    # SAVE
    # =============================
    output_path = config.output_path("HASIL_PERINGATAN_DINI")
    canvas.save(output_path)

    return output_path, text_web