# -*- coding: utf-8 -*-
"""Сценарий эксперимента и демонстрации, выполняемый через веб-приложение (тестовый клиент Flask).

Этапы:
  prepare     — разметка записей реестра (категория, владелец, описание) и снимок метрик №1;
  experiment  — сжатие уникальных файлов кодеками H.264 и H.265, снимок метрик №2;
  lifecycle   — подтверждение дубликата, запрос и подтверждение удаления, проверка сроков, снимок №3;
  backup      — полная и инкрементальная копии, «потеря» файла, восстановление, проверка;
  errors      — проверка обработки нештатных ситуаций.

Запуск:  python tools/demo_scenario.py <этап> [каталог_архива]
Результаты каждого этапа дописываются в results/<этап>.json."""
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import app  # noqa: E402
app.config["WTF_CSRF_ENABLED"] = False  # тестовый клиент отправляет формы без токена CSRF
from models import Backup, Experiment, MediaFile, MetricSnapshot, db  # noqa: E402

RESULTS = Path(__file__).resolve().parent.parent / "results"
RESULTS.mkdir(exist_ok=True)

MARKUP = {  # имя файла: (категория, владелец, описание)
    "efir_novosti_2026-03-14_master.mov": ("Эфирный выпуск", "Редакция новостей", "Вечерние новости 14.03.2026, мастер-копия"),
    "zastavka_titry.mpg": ("Заставки и графика", "Служба оформления эфира", "Заставка и титры (XDCAM, MPEG-2 50 Мбит/с)"),
    "sport_match_highlights.mp4": ("Исходный материал", "Спортивная редакция", "Обзор матча, исходник с камеры"),
    "sport_match_highlights_v2.mp4": ("Исходный материал", "Спортивная редакция", None),
    "reportazh_smartfon.mp4": ("Исходный материал", "Редакция новостей", "Репортаж корреспондента, съёмка на смартфон"),
    "reportazh_smartfon_kopiya.mp4": ("Исходный материал", "Редакция новостей", "Репортаж (копия)"),
    "intervyu_hevc.mp4": ("Эфирный выпуск", "Редакция новостей", "Интервью, выпуск в H.265"),
    "arhiv_1998_ocifrovka.avi": ("Архивный фонд", "Отдел архивного фонда", "Оцифровка эфира 1998 г. (SD)"),
    "promo_letnyaya_kampaniya_2019.mp4": ("Промо-ролик", "Промо-отдел", "Анонс летней кампании 2019"),
    "povrezhdennyi_fail.mp4": (None, None, None),
}


def client(login, password):
    c = app.test_client()
    r = c.post("/login", data={"login": login, "password": password})
    assert r.status_code == 302, f"вход {login} не удался"
    return c


def flashes(html):
    return [re.sub(r"\s+", " ", m).strip() for m in re.findall(r'<div class="flash \w+">(.*?)</div>', html, re.S)]


def save(stage, data):
    (RESULTS / f"{stage}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def snapshot(c, label):
    r = c.post("/metrics", follow_redirects=True)
    with app.app_context():
        s = MetricSnapshot.query.order_by(MetricSnapshot.id.desc()).first()
        return {"label": label, "id": s.id, "eco_index": s.eco_index, "s_opt": s.s_opt, "s_red": s.s_red,
                "s_act": s.s_act, "s_qual": s.s_qual, "total_bytes": s.total_bytes, "files": s.files_count,
                "cost": s.cost_month_rub, "energy": s.energy_kwh_year}


def stage_prepare():
    c = client("archivist", "arch123")
    with app.app_context():
        cats = {x.name: x.id for x in __import__("models").Category.query.all()}
        files = {f.file_name: f.id for f in MediaFile.query.all()}
    for name, (cat, owner, title) in MARKUP.items():
        c.post(f"/files/{files[name]}/edit", data={"category_id": cats.get(cat, ""), "owner": owner or "",
                                                   "title": title or ""})
    save("prepare", {"snapshot": snapshot(c, "после инвентаризации и разметки")})


def stage_experiment():
    c = client("archivist", "arch123")
    with app.app_context():
        ids = [f.id for f in MediaFile.query.order_by(MediaFile.id)
               if f.is_valid and not f.file_name.endswith("_kopiya.mp4")]
    log = []
    for i in ids:
        t0 = time.time()
        r = c.post(f"/files/{i}/compress", follow_redirects=True)
        log.append({"id": i, "seconds": round(time.time() - t0, 1), "flash": flashes(r.text)})
        print(log[-1], flush=True)
    data = {"runs": log, "snapshot": snapshot(c, "после экспериментального сжатия")}
    with app.app_context():
        data["experiments"] = [{"file": e.media.file_name, "src_codec": e.media.video_codec, "src_bytes": e.media.size_bytes,
                                "src_bitrate_kbps": e.media.bitrate_kbps, "resolution": e.media.resolution,
                                "codec": e.codec, "crf": e.crf, "out_bytes": e.output_size_bytes,
                                "savings_pct": e.savings_pct, "time_s": e.encode_time_s, "psnr": e.psnr_db,
                                "ssim": e.ssim, "status": e.status} for e in Experiment.query.order_by(Experiment.id)]
        data["recommendations"] = [{"file": f.file_name, "rec": f.recommendation, "note": f.recommendation_note}
                                   for f in MediaFile.query.order_by(MediaFile.id) if f.recommendation]
        import metrics
        r = metrics.compute()
        data["metrics"] = {k: r[k] for k in ("files_count", "total_bytes", "duplicate_bytes", "version_bytes",
                                             "dark_bytes", "expired_bytes", "inactive_bytes", "potential_savings_bytes",
                                             "K_dup", "K_ver", "K_dark", "K_exp", "K_comp", "quality_issue_share",
                                             "share_empty", "share_invalid", "share_anomaly", "problem_count",
                                             "s", "weights", "eco_index", "eco_index_equal", "cost_month",
                                             "energy_year", "e_tb_year", "waste_bytes", "waste_share",
                                             "waste_cost_month", "waste_energy_year", "age_avg_days", "age_max_days",
                                             "issue_counter", "distribution")}
        data["metrics"]["recommendations"] = [{k: v for k, v in x.items()} for x in r["recommendations"]]
        data["metrics"]["forecast"] = r["forecast"]
        data["metrics"]["opt_rows"] = [{"file": f.file_name, "codec": e.codec, "saved": s} for f, e, s in r["opt_rows"]]
        data["metrics"]["dark"] = [f.file_name for f in r["dark"]]
        data["metrics"]["expired"] = [f.file_name for f in r["expired"]]
        data["metrics"]["duplicates"] = [[g["original"].file_name, [x.file_name for x in g["copies"]], g["redundant_bytes"]] for g in r["duplicates"]]
        data["metrics"]["versions"] = [[g["name"], [x.file_name for x in g["files"]], g["older_bytes"]] for g in r["versions"]]
        data["metrics"]["issues"] = {by_id.file_name: lst for by_id in MediaFile.query.all()
                                     for i, lst in r["issues"].items() if i == by_id.id and lst}
    save("experiment", data)


def stage_lifecycle():
    arch = client("archivist", "arch123")
    admin = client("admin", "admin123")
    out = {}
    with app.app_context():
        dup = MediaFile.query.filter_by(file_name="reportazh_smartfon_kopiya.mp4").first()
        orig = MediaFile.query.filter_by(file_name="reportazh_smartfon.mp4").first()
        dup_id, orig_id = dup.id, orig.id
    r = arch.post(f"/files/{dup_id}/mark_duplicate", data={"original_id": orig_id}, follow_redirects=True)
    out["mark_duplicate"] = flashes(r.text)
    r = arch.post(f"/files/{dup_id}/request_delete", data={"reason": "подтверждённый дубликат"}, follow_redirects=True)
    out["request_delete_dup"] = flashes(r.text)
    r = arch.post("/lifecycle", follow_redirects=True)
    out["retention_check"] = re.sub(r"\s+", " ", re.search(r"Результат проверки</h3>(.*?)</div>", r.text, re.S).group(1))
    out["pending_before_confirm"] = re.findall(r'<td><a href="/files/\d+">([^<]+)</a></td><td class="num">', r.text)
    r = arch.post(f"/lifecycle/{dup_id}/confirm")
    out["archivist_confirm_status"] = r.status_code  # должно быть 403
    with app.app_context():
        pend = [f.id for f in MediaFile.query.filter_by(status="pending_delete")]
    for fid in pend:
        r = admin.post(f"/lifecycle/{fid}/confirm", follow_redirects=True)
        out.setdefault("admin_confirm", []).extend(flashes(r.text))
    out["snapshot"] = snapshot(admin, "после удаления дубликата и просроченного промо")
    save("lifecycle", out)


def stage_archive():
    """Автоматический перевод в архив: исходнику спортивного сюжета задаётся дата 2023 г.
    (срок категории «Исходный материал» — 730 дней), затем выполняется повторное сканирование
    и проверка сроков хранения."""
    arch = client("archivist", "arch123")
    with app.app_context():
        f = MediaFile.query.filter_by(file_name="sport_match_highlights.mp4").first()
        path = f.file_path
        root = str(Path(path).parent)
    old = time.mktime((2023, 9, 1, 12, 0, 0, 0, 0, -1))
    st = os.stat(path)
    os.utime(path, (st.st_atime, old))
    arch.post("/scan", data={"root": root})
    r = arch.post("/lifecycle", follow_redirects=True)
    out = {"retention_check": re.sub(r"\s+", " ", re.search(r"Результат проверки</h3>(.*?)</div>", r.text, re.S).group(1))}
    with app.app_context():
        f = MediaFile.query.filter_by(file_name="sport_match_highlights.mp4").first()
        out.update({"status": f.status, "new_path": f.file_path})
    out["snapshot"] = snapshot(arch, "после автоматического перевода исходника в архив")
    save("archive", out)
    print(out)


def stage_backup():
    admin = client("admin", "admin123")
    out = {}
    r = admin.post("/backups", data={"action": "incremental"}, follow_redirects=True)
    out["incremental_without_full"] = flashes(r.text)
    r = admin.post("/backups", data={"action": "full"}, follow_redirects=True)
    out["full"] = flashes(r.text)
    with app.app_context():
        full_id = Backup.query.order_by(Backup.id.desc()).first().id
    r = admin.post("/backups", data={"action": "verify", "id": full_id}, follow_redirects=True)
    out["verify_full"] = flashes(r.text)
    # изменение данных между копиями: правка описания и новый файл в архиве
    with app.app_context():
        f = MediaFile.query.filter_by(file_name="sport_match_highlights_v2.mp4").first()
        fid, victim = f.id, MediaFile.query.filter_by(file_name="zastavka_titry.mpg").first()
        victim_path, victim_sha = victim.file_path, victim.sha256
    admin.post(f"/files/{fid}/edit", data={"category_id": "2", "owner": "Спортивная редакция",
                                           "title": "Обзор матча, укороченная версия"})
    r = admin.post("/backups", data={"action": "incremental"}, follow_redirects=True)
    out["incremental"] = flashes(r.text)
    with app.app_context():
        inc_id = Backup.query.order_by(Backup.id.desc()).first().id
    # «авария»: файл заставки удалён с диска
    os.remove(victim_path)
    out["deleted_file"] = Path(victim_path).name
    r = admin.post("/backups", data={"action": "restore", "id": inc_id}, follow_redirects=True)
    out["restore"] = flashes(r.text)
    from inventory import sha256_file
    out["restored_sha_matches"] = Path(victim_path).exists() and sha256_file(victim_path) == victim_sha
    r = admin.post("/backups", data={"action": "verify", "id": inc_id}, follow_redirects=True)
    out["verify_incremental"] = flashes(r.text)
    with app.app_context():
        out["backups"] = [{"id": b.id, "type": b.backup_type, "base": b.base_id, "files": b.files_count,
                           "mb": round(b.total_bytes / 1024 ** 2, 2), "verified": b.verified_ok}
                          for b in Backup.query.order_by(Backup.id)]
    save("backup", out)


def stage_errors():
    admin = client("admin", "admin123")
    arch = client("archivist", "arch123")
    aud = client("auditor", "audit123")
    anon = app.test_client()
    out = []

    def check(name, resp, expect):
        out.append({"case": name, "status": resp.status_code, "messages": flashes(resp.text)[:2], "expected": expect})

    check("Вход с неверным паролем", anon.post("/login", data={"login": "admin", "password": "x"}), "сообщение об ошибке")
    check("Открытие реестра без входа", anon.get("/files"), "перенаправление на вход (302)")
    check("Сканирование несуществующего каталога", arch.post("/scan", data={"root": "Z:/нет/такого"}, follow_redirects=True), "сообщение")
    with app.app_context():
        broken = MediaFile.query.filter_by(file_name="povrezhdennyi_fail.mp4").first().id
    check("Сжатие повреждённого файла", arch.post(f"/files/{broken}/compress", follow_redirects=True), "пропуск с сообщением")
    check("Сжатие без выбора файлов", arch.post("/compress", data={}, follow_redirects=True), "сообщение")
    check("Поиск: нечисловой объём", arch.get("/files?size_min=abc"), "сообщение, поиск без фильтра")
    check("Поиск: неверная дата", arch.get("/files?accessed_after=31-02-2026"), "сообщение")
    check("Сортировка по недопустимому столбцу", arch.get("/files?sort=password_hash"), "сортировка по умолчанию")
    check("Параметры: сумма весов ≠ 1", admin.post("/settings", data={"w_opt": "0.5"}, follow_redirects=True), "отказ")
    check("Параметры: текст вместо числа", admin.post("/settings", data={"pue": "много"}, follow_redirects=True), "отказ")
    check("Аудитор: изменение записи", aud.post(f"/files/{broken}/edit", data={"title": "x"}), "403")
    check("Сотрудник: страница пользователей", arch.get("/users"), "403")
    check("Несуществующая запись", arch.get("/files/99999"), "404")
    check("Добавление несуществующего файла", arch.post("/files/new", data={"path": "C:/нет.mp4"}, follow_redirects=True), "сообщение")
    check("Пользователь с коротким паролем", admin.post("/users/new", data={"login": "u1", "password": "123", "role": "auditor"}), "сообщение")
    check("Повторная категория", admin.post("/categories", data={"name": "Промо-ролик", "retention_days": "10", "expiry_action": "delete"}, follow_redirects=True), "сообщение")
    check("XSS в описании", arch.post(f"/files/{broken}/edit", data={"title": "<script>alert(1)</script>"}, follow_redirects=True), "экранирование")
    out[-1]["escaped"] = "&lt;script&gt;alert(1)&lt;/script&gt;" in out and True or ("&lt;script&gt;" in arch.get(f"/files/{broken}").text)
    check("SQL-инъекция в поиске", arch.get("/files?q=%27%20OR%201%3D1%20--"), "0 найденных, без ошибки")
    out[-1]["found"] = re.search(r"Найдено записей: (\d+)", arch.get("/files?q=%27%20OR%201%3D1%20--").text).group(1)
    save("errors", out)
    for x in out:
        print(x)


if __name__ == "__main__":
    {"prepare": stage_prepare, "experiment": stage_experiment, "lifecycle": stage_lifecycle, "archive": stage_archive,
     "backup": stage_backup, "errors": stage_errors}[sys.argv[1]]()
