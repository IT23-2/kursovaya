# -*- coding: utf-8 -*-
"""Автоматические тесты на контрольных примерах с заранее известным ответом.

Запуск:  python -m pytest -q
Протокол JUnit XML:  python -m pytest -q --junitxml=results/tests.xml"""
import hashlib
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from werkzeug.security import check_password_hash

import backup
import compression
import inventory
import metrics
from conftest import login
from config import DATA_DIR
from models import Experiment, MediaFile, User, db


def make_file(name, sha="a" * 64, size=1000, **kw):
    f = MediaFile(file_path=str(DATA_DIR / "media" / name), file_name=name, extension=Path(name).suffix[1:],
                  size_bytes=size, sha256=sha, status="active", scanned_at=datetime.now(), **kw)
    db.session.add(f)
    db.session.flush()
    return f


def add_run(f, codec, savings, psnr):
    db.session.add(Experiment(media_id=f.id, codec=codec, crf=23, preset="medium", status="ok", run_by=1,
                              output_size_bytes=int(f.size_bytes * (1 - savings / 100)),
                              savings_pct=savings, psnr_db=psnr, ssim=0.98, encode_time_s=1.0))
    db.session.flush()
    db.session.refresh(f)


# ---------- безопасность и роли ----------
def test_password_stored_as_salted_hash(app):
    with app.app_context():
        u = User.query.filter_by(login="admin").first()
        assert "secret1" not in u.password_hash and u.password_hash.startswith("scrypt:")
        assert check_password_hash(u.password_hash, "secret1")


def test_anonymous_redirected_to_login(app):
    r = app.test_client().get("/files")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_roles_enforced_on_server(app):
    aud, arch = login(app, "auditor"), login(app, "archivist")
    assert aud.post("/scan", data={"root": "."}).status_code == 403      # аудитор не изменяет данные
    assert arch.get("/users").status_code == 403                         # пользователи — только администратор
    assert login(app, "admin").get("/users").status_code == 200


def test_registration_gives_read_only_role(app):
    c = app.test_client()
    r = c.post("/register", data={"login": "newuser", "full_name": "Новый", "password": "secret1",
                                  "password2": "secret1"})
    assert r.status_code == 302
    with app.app_context():
        assert User.query.filter_by(login="newuser").first().role == "auditor"


def test_csrf_blocks_form_without_token(app):
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        r = app.test_client().post("/login", data={"login": "admin", "password": "secret1"})
        assert r.status_code == 400
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


def test_xss_is_escaped_and_sql_injection_harmless(app):
    with app.app_context():
        fid = make_file("xss.mp4", sha="x" * 64).id
        db.session.commit()
    c = login(app, "archivist")
    c.post(f"/files/{fid}/edit", data={"title": "<script>alert(1)</script>", "owner": "", "category_id": ""})
    page = c.get(f"/files/{fid}").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page
    r = c.get("/files?q=%27%20OR%201%3D1%20--")
    assert r.status_code == 200 and "Найдено записей: 0" in r.get_data(as_text=True)


# ---------- избыточность ----------
def test_duplicates_versions_and_dark(app):
    with app.app_context():
        files = [make_file("news.mp4", sha="1" * 64, size=500, width=1280, height=720),
                 make_file("news_kopiya.mp4", sha="1" * 64, size=500, width=1280, height=720),
                 make_file("sport.mp4", sha="2" * 64, size=900, width=1280, height=720),
                 make_file("sport_v2.mp4", sha="3" * 64, size=800, width=1280, height=720,
                           fs_accessed_at=datetime.now() - timedelta(days=400))]
        dups = inventory.find_duplicates(files)
        assert len(dups) == 1 and dups[0]["redundant_bytes"] == 500
        assert inventory.normalize_name("Sport_V2.mp4") == inventory.normalize_name("sport_final (1).mov") == "sport"
        vers = inventory.find_versions(files)
        assert len(vers) == 1 and {f.file_name for f in vers[0]["files"]} == {"sport.mp4", "sport_v2.mp4"}
        assert [f.file_name for f in inventory.find_dark(365, files)] == ["sport_v2.mp4"]
        db.session.rollback()


# ---------- правила выбора кодека (Q_min = 38 дБ, Э_min = 10 %, ΔЭ = 10 п. п.) ----------
@pytest.mark.parametrize("h264,h265,expected,rule", [
    ((7.3, 41.3), (89.4, 34.8), "keep", "Правило 2"),   # H.264 мало экономит, H.265 ниже порога качества
    ((-24.1, 46.2), (45.5, 41.9), "h265", "Правило 3"),  # перекодирование в H.264 увеличивает файл
    ((86.8, 40.3), (98.6, 37.9), "h264", "Правило 3"),   # H.265 ниже порога качества
    ((32.8, 44.5), (80.7, 40.7), "h265", "Правило 4"),   # H.265 экономит существенно больше
    ((99.7, 56.2), (99.7, 55.8), "h264", "Правило 4"),   # экономия одинакова — выбирается H.264
])
def test_recommendation_rules(app, h264, h265, expected, rule):
    with app.app_context():
        f = make_file(f"r_{expected}_{h264[0]}.mp4", sha=hashlib.sha256(str(h264).encode()).hexdigest())
        add_run(f, "h264", *h264)
        add_run(f, "h265", *h265)
        rec, note = compression.recommend(f)
        assert rec == expected and note.startswith(rule)
        db.session.rollback()


# ---------- формулы ----------
def test_index_and_storage_formulas(app):
    with app.app_context():
        w = metrics.weights()
        assert metrics.index_value({"opt": 1, "red": 1, "act": 1, "qual": 1}, w) == pytest.approx(100)
        # контрольный пример из эксперимента: s = (0,3485; 0,9643; 0,9550; 0,8) → I = 69,97
        assert metrics.index_value({"opt": 0.3485, "red": 0.9643, "act": 0.9550, "qual": 0.8}, w) == pytest.approx(69.97, abs=0.01)
        assert metrics.cost_rub_month(1024 ** 3) == pytest.approx(2 * 2.376)            # 1 ГБ, 2 копии
        assert metrics.energy_per_tb_year() == pytest.approx(5.7 * 8760 / 1000 / 18)
        assert metrics.energy_kwh_year(10 ** 12) == pytest.approx(2 * 5.7 * 8.76 / 18 * 1.52)
        assert compression.encode_energy_kwh(3600) == pytest.approx(0.065)              # 65 Вт · 1 ч


# ---------- резервное копирование ----------
def test_full_and_incremental_backup_restore(app):
    media = DATA_DIR / "media"
    media.mkdir(exist_ok=True)
    a, b = media / "a.mp4", media / "b.mp4"
    a.write_bytes(os.urandom(50_000))
    b.write_bytes(os.urandom(30_000))
    with app.app_context():
        for p in (a, b):
            MediaFile.query.filter_by(file_name=p.name).delete()
            make_file(p.name, sha=inventory.sha256_file(p), size=p.stat().st_size).file_path = str(p)
        db.session.commit()
        full = backup.create_backup("full", 1)
        b.write_bytes(os.urandom(30_000))                   # файл b изменился
        rec = MediaFile.query.filter_by(file_name="b.mp4").first()
        rec.sha256 = inventory.sha256_file(b)
        db.session.commit()
        inc = backup.create_backup("incremental", 1)
        media_in_inc = [p for p in Path(inc.folder_path).rglob("*.mp4")]
        assert [p.name.split("_", 1)[1] for p in media_in_inc] == ["b.mp4"]   # в инкремент попал только b
        sha_a = inventory.sha256_file(a)
        a.unlink()                                          # «авария»
        res = backup.restore(inc)
        assert "a.mp4" in " ".join(res["restored"]) and inventory.sha256_file(a) == sha_a
        assert backup.verify(inc)["bad"] == [] and inc.verified_ok
        # повреждение файла копии обнаруживается проверкой
        victim = next(Path(full.folder_path).rglob("*a.mp4"))
        victim.write_bytes(b"broken")
        assert backup.verify(full)["bad"]
