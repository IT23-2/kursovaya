# -*- coding: utf-8 -*-
"""Нереляционное хранилище документов TinyDB (файл instance/nosql.json).

Коллекции:
  probe_raw         — полный JSON-ответ FFprobe по каждому файлу;
  encode_logs       — команда FFmpeg и хвост его вывода по каждому прогону сжатия;
  backup_manifests  — список файлов резервной копии с их SHA-256.

TinyDB не рассчитана на одновременную запись из нескольких потоков, поэтому
все обращения выполняются под общей блокировкой, а файл открывается на время операции.
"""
import threading

from tinydb import Query, TinyDB

from config import NOSQL_PATH

_lock = threading.Lock()
Q = Query()


def _open():
    return TinyDB(NOSQL_PATH, ensure_ascii=False, indent=1, encoding="utf-8")


def insert(collection: str, document: dict) -> int:
    with _lock, _open() as db:
        return db.table(collection).insert(document)


def upsert(collection: str, document: dict, key: str):
    """Вставить или заменить документ с тем же значением поля key."""
    with _lock, _open() as db:
        db.table(collection).upsert(document, Q[key] == document[key])


def find_one(collection: str, key: str, value):
    with _lock, _open() as db:
        return db.table(collection).get(Q[key] == value)


def find_all(collection: str, key: str = None, value=None) -> list:
    with _lock, _open() as db:
        table = db.table(collection)
        return table.all() if key is None else table.search(Q[key] == value)


def count(collection: str) -> int:
    with _lock, _open() as db:
        return len(db.table(collection))
