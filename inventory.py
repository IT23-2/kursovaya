# -*- coding: utf-8 -*-
"""Инвентаризация видеофайлов и поиск избыточности (дубликаты, версии, «тёмные» данные)."""
import getpass
import hashlib
import json
import os
import re
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import nosql
from config import ARCHIVE_DIR, BACKUP_DIR, FFPROBE, OUTPUT_DIR, VIDEO_EXTENSIONS
from models import MediaFile, db

SKIP_DIRS = {OUTPUT_DIR.resolve(), BACKUP_DIR.resolve()}


def sha256_file(path, block_size=1024 * 1024) -> str:
    """Контрольная сумма SHA-256; файл читается блоками по 1 МБ, поэтому память не расходуется."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(block_size), b""):
            h.update(chunk)
    return h.hexdigest()


def ffprobe(path):
    """Возвращает (успех, словарь JSON или текст ошибки)."""
    cmd = [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return False, "FFprobe не найден. Установите FFmpeg и добавьте его в PATH."
    except subprocess.TimeoutExpired:
        return False, "FFprobe не ответил за 60 с"
    if r.returncode != 0:
        return False, (r.stderr.strip() or "FFprobe не смог прочитать файл")[:500]
    try:
        return True, json.loads(r.stdout)
    except json.JSONDecodeError:
        return False, "Некорректный ответ FFprobe"


def _parse_fps(rate: str):
    try:
        num, den = rate.split("/")
        return round(float(num) / float(den), 3) if float(den) else None
    except (ValueError, AttributeError):
        return None


def probe_fields(info: dict) -> dict:
    """Извлекает из ответа FFprobe поля, которые хранятся в реляционной таблице."""
    fmt = info.get("format", {})
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None:
        return {"is_valid": False}
    duration = float(fmt.get("duration") or video.get("duration") or 0)
    bitrate = int(fmt["bit_rate"]) // 1000 if fmt.get("bit_rate") else None
    return {
        "container": (fmt.get("format_name") or "")[:50],
        "video_codec": video.get("codec_name"),
        "width": video.get("width") or None,
        "height": video.get("height") or None,
        "duration_s": round(duration, 3),
        "bitrate_kbps": bitrate,
        "fps": _parse_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        "is_valid": duration > 0,
    }


def scan_directory(root: str) -> dict:
    """Обходит каталог, собирает метаданные и сохраняет их в БД. Возвращает статистику."""
    root_path = Path(root).expanduser()
    if not root_path.is_dir():
        raise ValueError(f"Каталог не найден или недоступен: {root}")
    stats = {"found": 0, "added": 0, "updated": 0, "invalid": 0, "errors": []}
    for path in sorted(root_path.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        if any(parent.resolve() in SKIP_DIRS for parent in path.parents):
            continue
        stats["found"] += 1
        try:
            _scan_one(path, stats)
        except OSError as e:  # нет доступа, файл занят и т. п. — переходим к следующему
            stats["errors"].append(f"{path.name}: {e}")
    db.session.commit()
    return stats


def _scan_one(path: Path, stats: dict):
    st = path.stat()  # даты читаются ДО чтения содержимого
    digest = sha256_file(path)
    ok, info = ffprobe(path)
    # чтение файла могло обновить дату последнего обращения — возвращаем исходную
    try:
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass

    key = str(path.resolve())
    rec = MediaFile.query.filter_by(file_path=key).first()
    is_new = rec is None
    if is_new:
        rec = MediaFile(file_path=key, owner=getpass.getuser(), status="active")
        db.session.add(rec)
    rec.file_name = path.name
    rec.extension = path.suffix.lower().lstrip(".")
    rec.size_bytes = st.st_size
    rec.sha256 = digest
    # в Windows st_ctime — дата создания; в Linux — дата изменения метаданных
    rec.fs_created_at = datetime.fromtimestamp(getattr(st, "st_birthtime", st.st_ctime))
    rec.fs_modified_at = datetime.fromtimestamp(st.st_mtime)
    rec.fs_accessed_at = datetime.fromtimestamp(st.st_atime)
    rec.scanned_at = datetime.now()
    if ok:
        for k, v in probe_fields(info).items():
            setattr(rec, k, v)
    else:
        rec.is_valid = False
        rec.container = rec.video_codec = None
        rec.width = rec.height = rec.duration_s = rec.bitrate_kbps = rec.fps = None
    if not rec.is_valid:
        stats["invalid"] += 1
    db.session.flush()  # получаем rec.id
    nosql.upsert("probe_raw", {"media_id": rec.id, "sha256": digest, "ok": ok,
                               "probe": info if ok else {"error": info},
                               "scanned_at": rec.scanned_at.isoformat(timespec="seconds")}, key="media_id")
    stats["added" if is_new else "updated"] += 1


# ---------- Поиск избыточности ----------
STORED = ("active", "archived", "pending_delete")  # файлы, которые физически хранятся


def stored_files():
    return MediaFile.query.filter(MediaFile.status.in_(STORED)).order_by(MediaFile.id).all()


def find_duplicates(files=None):
    """Группы файлов с одинаковой SHA-256. Первый файл группы считается оригиналом,
    остальные — избыточными копиями."""
    groups = defaultdict(list)
    for f in files or stored_files():
        groups[f.sha256].append(f)
    result = []
    for digest, items in groups.items():
        if len(items) > 1:
            items.sort(key=lambda f: (f.duplicate_of_id is not None, f.fs_modified_at or datetime.max, f.id))
            result.append({"sha256": digest, "original": items[0], "copies": items[1:],
                           "redundant_bytes": sum(f.size_bytes for f in items[1:])})
    return result


_VERSION_SUFFIX = re.compile(r"([ _\-.]*(v\d+|ver\d+|final|copy|kopiya|копия|\(\d+\)))$", re.IGNORECASE)


def normalize_name(file_name: str) -> str:
    """Имя без расширения и без «версионных» суффиксов: _v2, _final, copy, (1)…"""
    stem = Path(file_name).stem.lower()
    while True:
        new = _VERSION_SUFFIX.sub("", stem)
        if new == stem or not new:
            return stem
        stem = new


def find_versions(files=None):
    """Версии: одинаковое нормализованное имя и разрешение кадра при разных контрольных суммах."""
    groups = defaultdict(list)
    for f in files or stored_files():
        groups[(normalize_name(f.file_name), f.width, f.height)].append(f)
    result = []
    for (name, w, h), items in groups.items():
        distinct = {}
        for f in items:
            distinct.setdefault(f.sha256, f)  # точные дубликаты не считаются версиями
        if len(distinct) > 1:
            versions = sorted(distinct.values(), key=lambda f: (f.fs_modified_at or datetime.min, f.id))
            result.append({"name": name, "files": versions,
                           "older_bytes": sum(f.size_bytes for f in versions[:-1])})
    return result


def find_dark(days: int, files=None):
    """«Тёмные» данные в оперативном хранилище: к активному файлу не обращались дольше заданного числа дней."""
    border = datetime.now() - timedelta(days=days)
    return [f for f in (files or stored_files())
            if f.status == "active" and f.fs_accessed_at and f.fs_accessed_at < border]


def find_expired(files=None):
    """Активные файлы, возраст которых (по дате изменения) превышает срок хранения их категории."""
    now = datetime.now()
    res = []
    for f in files or stored_files():
        if f.status != "active":  # файлы в архиве или ожидающие удаления уже обработаны
            continue
        if f.category and f.fs_modified_at and (now - f.fs_modified_at).days > f.category.retention_days:
            res.append(f)
    return res


def quality_issues(f: MediaFile) -> list:
    """Проблемы качества записи: незаполненные поля, непрочитанный файл, аномальные значения."""
    issues = []
    if not f.owner:
        issues.append("не указан владелец")
    if not f.category_id:
        issues.append("не указана категория")
    if not f.title:
        issues.append("нет описания")
    if not f.is_valid:
        issues.append("файл не прочитан FFprobe")
    else:
        if f.size_bytes == 0:
            issues.append("нулевой объём")
        if not f.width or not f.height:
            issues.append("нет разрешения кадра")
        if f.bitrate_kbps is not None and not (100 <= f.bitrate_kbps <= 300_000):
            issues.append("битрейт вне диапазона 0,1–300 Мбит/с")
    return issues
