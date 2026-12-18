# -*- coding: utf-8 -*-
"""Настройки путей и констант приложения."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
# Каталог рабочих данных; переменная MEDIA_ECO_DATA позволяет автотестам работать с временной папкой
DATA_DIR = Path(os.environ.get("MEDIA_ECO_DATA", BASE_DIR))
INSTANCE_DIR = DATA_DIR / "instance"      # файлы БД и ключи (не попадают в Git)
OUTPUT_DIR = DATA_DIR / "outputs"         # результаты экспериментального сжатия
BACKUP_DIR = DATA_DIR / "backups"         # резервные копии
ARCHIVE_DIR = DATA_DIR / "archive"        # файлы, переведённые в архив по сроку хранения

for d in (INSTANCE_DIR, OUTPUT_DIR, BACKUP_DIR, ARCHIVE_DIR):
    d.mkdir(parents=True, exist_ok=True)

DB_PATH = INSTANCE_DIR / "media_eco.sqlite3"
NOSQL_PATH = INSTANCE_DIR / "nosql.json"
FERNET_KEY_PATH = INSTANCE_DIR / "secret.key"
FLASK_KEY_PATH = INSTANCE_DIR / "flask_secret.txt"

# Программы FFmpeg: по умолчанию ищутся в PATH, можно задать полный путь переменной окружения
FFMPEG = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE_BIN", "ffprobe")
FFMPEG_TIMEOUT = 900  # предельное время одного запуска FFmpeg, с

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".mxf", ".mpg", ".mpeg", ".ts", ".m4v", ".wmv", ".y4m"}
PER_PAGE = 25


def flask_secret_key() -> str:
    """Секретный ключ сессий хранится в файле, а не в коде."""
    if not FLASK_KEY_PATH.exists():
        FLASK_KEY_PATH.write_text(secrets.token_hex(32), encoding="utf-8")
    return FLASK_KEY_PATH.read_text(encoding="utf-8").strip()


# Параметры по умолчанию (таблица settings). Значения можно изменить на странице «Параметры».
DEFAULT_SETTINGS = {
    "crf_h264": ("23", "CRF для H.264 (значение по умолчанию libx264)"),
    "crf_h265": ("28", "CRF для H.265 (значение по умолчанию libx265)"),
    "preset": ("medium", "Пресет скорости кодирования FFmpeg"),
    "psnr_min": ("38", "Q_min: минимальное среднее PSNR, дБ"),
    "savings_min": ("10", "Э_min: минимальная экономия объёма, %"),
    "savings_gap": ("10", "ΔЭ: разница экономии H.265 и H.264, при которой выбирается H.265, п. п."),
    "dark_days": ("365", "Период «тёмных» данных: нет обращений дольше, дней"),
    "cost_gb_month": ("2.376", "Стоимость хранения 1 ГБ в месяц, руб. (Yandex Object Storage, стандартное хранилище, с НДС)"),
    "copies": ("2", "Число хранимых копий (основная + резервная)"),
    "disk_power_w": ("5.7", "Средняя мощность диска, Вт (Seagate Exos X18: 49,8 кВт·ч/год)"),
    "disk_capacity_tb": ("18", "Ёмкость диска, ТБ (Seagate Exos X18)"),
    "pue": ("1.52", "PUE центра обработки данных (Uptime Institute, 2026)"),
    "cpu_power_w": ("65", "Мощность процессора при кодировании, Вт (принято условно)"),
    "w_opt": ("0.4", "Вес w1: оптимальность кодирования"),
    "w_red": ("0.3", "Вес w2: избыточность"),
    "w_act": ("0.2", "Вес w3: актуальность"),
    "w_qual": ("0.1", "Вес w4: качество данных"),
}
