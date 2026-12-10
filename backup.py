# -*- coding: utf-8 -*-
"""Резервное копирование: полная и инкрементальная копии, проверка целостности
по SHA-256 и восстановление.

Что копируется: видеофайлы реестра, которые хранятся на диске, а также файлы баз данных
(SQLite и TinyDB). Файлы баз данных шифруются Fernet, потому что содержат персональные данные.
Манифест копии (путь, размер, SHA-256 каждого файла) хранится в TinyDB."""
import hashlib
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import inventory
import nosql
from config import BACKUP_DIR, DB_PATH, NOSQL_PATH
from models import Backup, db
from security import decrypt_bytes, encrypt_bytes, log_action

DB_FILES = {"db/media_eco.sqlite3": DB_PATH, "db/nosql.json": NOSQL_PATH}


def _sources() -> dict:
    """Что входит в копию: {путь внутри копии: путь на диске}."""
    src = {}
    for f in inventory.stored_files():
        p = Path(f.file_path)
        if p.exists():
            src[f"media/{f.id}_{p.name}"] = p
    return src


def _snapshot_sqlite(target: Path):
    """Согласованная копия работающей БД SQLite средствами sqlite3.backup()."""
    with sqlite3.connect(DB_PATH) as src, sqlite3.connect(target) as dst:
        src.backup(dst)


def last_manifest():
    last = Backup.query.order_by(Backup.id.desc()).first()
    if not last:
        return None, {}
    doc = nosql.find_one("backup_manifests", "backup_id", last.id) or {"files": []}
    return last, {x["path"]: x["sha256"] for x in doc["files"]}


def create_backup(kind: str, user_id: int) -> Backup:
    """kind = 'full' | 'incremental'. Инкрементальная копия содержит только файлы,
    SHA-256 которых изменилась по сравнению с манифестом предыдущей копии (любого вида)."""
    base, prev = last_manifest()
    if kind == "incremental" and base is None:
        raise ValueError("Сначала создайте полную копию")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = BACKUP_DIR / f"{kind}_{stamp}"
    folder.mkdir(parents=True)

    entries, copied_bytes = [], 0
    for rel, path in _sources().items():
        digest = inventory.sha256_file(path)
        entries.append({"path": rel, "size": path.stat().st_size, "sha256": digest, "encrypted": False})
        if kind == "full" or prev.get(rel) != digest:
            dest = folder / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            copied_bytes += path.stat().st_size
            entries[-1]["stored_in"] = folder.name
        else:
            entries[-1]["stored_in"] = None  # берётся из предыдущих копий цепочки

    # базы данных копируются всегда и шифруются
    tmp = folder / "_tmp.sqlite3"
    _snapshot_sqlite(tmp)
    for rel, path in DB_FILES.items():
        raw = tmp.read_bytes() if path == DB_PATH else (path.read_bytes() if path.exists() else b"[]")
        dest = folder / (rel + ".enc")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(encrypt_bytes(raw))
        entries.append({"path": rel, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                        "encrypted": True, "stored_in": folder.name})
        copied_bytes += dest.stat().st_size
    tmp.unlink()

    stored = [e for e in entries if e["stored_in"] == folder.name]
    bk = Backup(backup_type=kind, base_id=base.id if (kind == "incremental" and base) else None,
                folder_path=str(folder), files_count=len(stored), total_bytes=copied_bytes,
                is_encrypted=True, created_by=user_id)
    db.session.add(bk)
    db.session.commit()
    nosql.insert("backup_manifests", {"backup_id": bk.id, "type": kind, "folder": folder.name,
                                      "created_at": datetime.now().isoformat(timespec="seconds"),
                                      "files": entries})
    log_action("backup", "backups", bk.id, f"{kind}: скопировано файлов {len(stored)}, "
                                           f"{copied_bytes / 1024 ** 2:.1f} МБ")
    return bk


def _locate(entry: dict, chain: list) -> Path:
    """Где физически лежит файл копии: в папке, указанной в манифесте, иначе — в предыдущих копиях."""
    folders = [entry["stored_in"]] if entry.get("stored_in") else []
    folders += [Path(b.folder_path).name for b in chain]
    for name in folders:
        p = BACKUP_DIR / name / (entry["path"] + (".enc" if entry["encrypted"] else ""))
        if p.exists():
            return p
    return None


def chain_for(bk: Backup) -> list:
    """Цепочка копий от bk назад до полной."""
    chain, cur = [], bk
    while cur:
        chain.append(cur)
        if cur.backup_type == "full":
            break
        cur = cur.base
    return chain


def verify(bk: Backup, user_id=None) -> dict:
    """Проверка целостности: пересчёт SHA-256 всех файлов копии и сравнение с манифестом."""
    doc = nosql.find_one("backup_manifests", "backup_id", bk.id)
    chain = chain_for(bk)
    ok, bad, missing = 0, [], []
    for e in doc["files"]:
        p = _locate(e, chain)
        if p is None:
            missing.append(e["path"])
            continue
        data = decrypt_bytes(p.read_bytes()) if e["encrypted"] else None
        digest = hashlib.sha256(data).hexdigest() if data is not None else inventory.sha256_file(p)
        if digest == e["sha256"]:
            ok += 1
        else:
            bad.append(e["path"])
    bk.verified_ok = not bad and not missing
    db.session.commit()
    log_action("verify_backup", "backups", bk.id, f"совпало {ok}, ошибок {len(bad)}, нет файлов {len(missing)}",
               user_id=user_id)
    return {"ok": ok, "bad": bad, "missing": missing}


def restore(bk: Backup, target_dir: Path = None, user_id=None) -> dict:
    """Восстановление видеофайлов из копии (с учётом цепочки инкрементальных копий).
    По умолчанию файлы возвращаются на исходные места, если там их нет или они повреждены.
    Файлы баз данных расшифровываются в папку restored_db/ внутри копии (для ручной замены)."""
    from models import MediaFile
    doc = nosql.find_one("backup_manifests", "backup_id", bk.id)
    chain = chain_for(bk)
    restored, skipped, errors = [], 0, []
    for e in doc["files"]:
        src = _locate(e, chain)
        if src is None:
            errors.append(f"{e['path']}: нет в копии")
            continue
        if e["encrypted"]:
            out = Path(bk.folder_path) / "restored_db" / Path(e["path"]).name
            out.parent.mkdir(exist_ok=True)
            out.write_bytes(decrypt_bytes(src.read_bytes()))
            continue
        media_id = int(Path(e["path"]).name.split("_", 1)[0])
        mf = db.session.get(MediaFile, media_id)
        dest = Path(target_dir) / Path(e["path"]).name if target_dir else Path(mf.file_path)
        if dest.exists() and inventory.sha256_file(dest) == e["sha256"]:
            skipped += 1  # файл на месте и не повреждён
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        if inventory.sha256_file(dest) != e["sha256"]:
            errors.append(f"{dest.name}: контрольная сумма после восстановления не совпала")
        else:
            restored.append(dest.name)
    log_action("restore", "backups", bk.id, f"восстановлено {len(restored)}: {', '.join(restored)}; "
                                            f"без изменений {skipped}; ошибок {len(errors)}", user_id=user_id)
    return {"restored": restored, "skipped": skipped, "errors": errors}
