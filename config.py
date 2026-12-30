"""Konfigurasi path lintas-platform (Windows lokal & server Linux)."""
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ASSET_DIR = BASE_DIR / "assets"

# Folder sementara server. Isinya BOLEH hilang saat aplikasi restart:
# arsip permanen dilakukan lewat tombol unduh.
OUTPUT_DIR = Path(tempfile.gettempdir()) / "komodo_output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

WAJIB = [
    "logo-bmkg.webp", "Kabupaten_MABAR.jpeg", "UJI2.jpg",
    "AD_WRNG_CANVAS.png", "WS_WRNG_CANVAS.png",
    *[f"shp/WADM_KEC_MANGGARAIBARAT.{e}" for e in ("shp", "shx", "dbf", "prj")],
]


def asset(nama: str) -> str:
    return str(ASSET_DIR / nama)


def aset_hilang() -> list:
    return [n for n in WAJIB if not (ASSET_DIR / n).is_file()]


def font(bold: bool = False) -> str:
    """Urutan: assets/fonts -> Liberation Sans (metrik setara Arial) -> Arial Windows."""
    arial = "arialbd.ttf" if bold else "arial.ttf"
    lib = f"LiberationSans-{'Bold' if bold else 'Regular'}.ttf"
    kandidat = [
        ASSET_DIR / "fonts" / arial,
        Path("/usr/share/fonts/truetype/liberation") / lib,
        Path("/usr/share/fonts/truetype/liberation2") / lib,
        Path("C:/Windows/Fonts") / arial,
    ]
    for p in kandidat:
        if p.is_file():
            return str(p)
    raise FileNotFoundError(f"Font tidak ditemukan: {arial} / {lib}")


def output_path(prefix: str) -> str:
    """Nama unik agar hasil antar-pengguna tidak saling menimpa."""
    return str(OUTPUT_DIR / f"{prefix}_{uuid.uuid4().hex}.png")


def nama_aman(nama: str) -> str:
    """Buang karakter yang tidak sah pada nama berkas."""
    return re.sub(r'[\\/:*?"<>|]+', "-", nama).strip()


def hari_ini_wita():
    """Server memakai UTC; tanggal operasional lokal harus WITA (UTC+8)."""
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date()


def hari_ini_utc():
    return datetime.now(timezone.utc).date()
