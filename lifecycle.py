# -*- coding: utf-8 -*-
"""Управление жизненным циклом: сроки хранения (retention), перевод в архив,
запросы на удаление и их подтверждение администратором."""
import os
import shutil
from pathlib import Path

import inventory
from config import ARCHIVE_DIR
from models import MediaFile, db
from security import log_action


def check_retention() -> dict:
    """Проверка сроков хранения (запускается кнопкой).
    Категория с действием 'archive' — файл автоматически переносится в папку archive/;
    категория с действием 'delete' — создаётся запрос на удаление (статус pending_delete)."""
    result = {"archived": [], "requested": [], "errors": []}
    for f in inventory.find_expired():
        if f.status != "active":
            continue
        if f.category.expiry_action == "archive":
            try:
                archive_file(f, reason="истёк срок хранения категории «%s»" % f.category.name)
                result["archived"].append(f)
            except OSError as e:
                result["errors"].append(f"{f.file_name}: {e}")
        else:
            request_delete(f, reason="истёк срок хранения категории «%s»" % f.category.name)
            result["requested"].append(f)
    db.session.commit()
    return result


def archive_file(f: MediaFile, reason: str):
    src = Path(f.file_path)
    dest = ARCHIVE_DIR / src.name
    if dest.exists():
        dest = ARCHIVE_DIR / f"{f.id}_{src.name}"
    shutil.move(str(src), str(dest))
    old = f.file_path
    f.file_path, f.status = str(dest.resolve()), "archived"
    log_action("archive", "media_files", f.id, f"{reason}; {old} → {f.file_path}", commit=False)


def request_delete(f: MediaFile, reason: str):
    f.status = "pending_delete"
    log_action("request_delete", "media_files", f.id, reason, commit=False)


def confirm_delete(f: MediaFile):
    """Физическое удаление файла — только после подтверждения администратором."""
    try:
        os.remove(f.file_path)
        note = "файл удалён с диска"
    except FileNotFoundError:
        note = "файл уже отсутствовал на диске"
    f.status = "deleted"
    log_action("confirm_delete", "media_files", f.id, f"{f.file_name}: {note}", commit=False)
    db.session.commit()


def reject_delete(f: MediaFile):
    f.status = "active"
    log_action("reject_delete", "media_files", f.id, f.file_name, commit=False)
    db.session.commit()
