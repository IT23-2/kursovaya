# -*- coding: utf-8 -*-
"""Веб-приложение «Система выбора алгоритма сжатия для медиаархива телерадиокомпании».

Запуск:  python app.py   →   http://127.0.0.1:5000
"""
import csv
import io
import json
import re
from datetime import datetime
from pathlib import Path

from flask import (Flask, Response, abort, flash, redirect, render_template, request, url_for)
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from flask_wtf.csrf import CSRFError, CSRFProtect
from sqlalchemy import or_
from werkzeug.security import check_password_hash, generate_password_hash

import backup as backup_mod
import compression
import inventory
import lifecycle
import metrics
import nosql
from config import DB_PATH, DEFAULT_SETTINGS, PER_PAGE, flask_secret_key
from models import (ROLES, STATUSES, AuditLog, Backup, Category, Experiment, MediaFile, MetricSnapshot,
                    Setting, User, db)
from security import decrypt_text, encrypt_text, log_action, role_required

app = Flask(__name__)
app.config.update(SQLALCHEMY_DATABASE_URI=f"sqlite:///{DB_PATH}", SECRET_KEY=flask_secret_key(),
                  SQLALCHEMY_TRACK_MODIFICATIONS=False,
                  WTF_CSRF_TIME_LIMIT=None)  # токен CSRF действует, пока действует сессия
db.init_app(app)
csrf = CSRFProtect(app)  # каждая POST-форма передаёт скрытый токен csrf_token

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Войдите в систему, чтобы продолжить."


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ---------- фильтры шаблонов ----------
@app.template_filter("mb")
def f_mb(n):
    return "—" if n is None else f"{n / 1024 ** 2:,.2f}".replace(",", " ").replace(".", ",")


@app.template_filter("num")
def f_num(x, digits=2):
    return "—" if x is None else f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


@app.template_filter("dt")
def f_dt(d):
    return d.strftime("%d.%m.%Y %H:%M") if d else "—"


@app.context_processor
def inject_globals():
    return {"ROLES": ROLES, "STATUSES": STATUSES, "CODECS": compression.CODECS}


# ---------- обработка ошибок ----------
@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, message="Недостаточно прав для этого действия."), 403


@app.errorhandler(CSRFError)
def csrf_error(e):
    return render_template("error.html", code=400, message="Форма устарела или отправлена не со страницы системы "
                                                            "(не прошла проверку CSRF). Обновите страницу и повторите."), 400


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, message="Страница или запись не найдена."), 404


@app.errorhandler(500)
def server_error(e):
    db.session.rollback()
    return render_template("error.html", code=500, message="Внутренняя ошибка. Действие не выполнено, "
                                                            "данные не изменены. Подробности — в консоли."), 500


def get_or_404(model, ident):
    obj = db.session.get(model, ident)
    if obj is None:
        abort(404)
    return obj


# ---------- вход, выход, «Об авторе» ----------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = User.query.filter_by(login=request.form.get("login", "").strip()).first()
        if user and check_password_hash(user.password_hash, request.form.get("password", "")):
            if not user.is_active:
                flash("Учётная запись заблокирована администратором.", "error")
            else:
                login_user(user)
                log_action("login", "users", user.id, "успешный вход")
                return redirect(request.args.get("next") or url_for("dashboard"))
        else:
            log_action("login_failed", "users", None, f"логин: {request.form.get('login', '')[:50]}", user_id=None)
            flash("Неверный логин или пароль.", "error")
    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    """Самостоятельная регистрация. Новый пользователь получает роль «Аудитор» (только просмотр);
    более широкие права назначает администратор на странице «Пользователи»."""
    if request.method == "POST":
        f = request.form
        login_ = f.get("login", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,50}", login_):
            flash("Логин: 3–50 латинских букв, цифр или символов _ . -", "error")
        elif len(f.get("password", "")) < 6:
            flash("Пароль должен быть не короче 6 символов.", "error")
        elif f.get("password") != f.get("password2"):
            flash("Пароли не совпадают.", "error")
        elif User.query.filter_by(login=login_).first():
            flash("Такой логин уже занят.", "error")
        else:
            u = User(login=login_, password_hash=generate_password_hash(f["password"]),
                     full_name=f.get("full_name", "").strip()[:100] or login_, role="auditor",
                     email_enc=encrypt_text(f.get("email", "").strip()) if f.get("email") else None)
            db.session.add(u)
            db.session.commit()
            log_action("register", "users", u.id, f"самостоятельная регистрация: {login_} (роль auditor)", user_id=u.id)
            flash("Регистрация выполнена. Войдите в систему; права расширяет администратор.", "ok")
            return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/logout")
@login_required
def logout():
    log_action("logout", "users", current_user.id)
    logout_user()
    return redirect(url_for("login"))


@app.route("/about")
def about():
    return render_template("about.html")


# ---------- дашборд ----------
@app.route("/")
@login_required
def dashboard():
    r = metrics.compute()
    snaps = MetricSnapshot.query.order_by(MetricSnapshot.created_at).all()
    return render_template("dashboard.html", r=r, snaps=snaps, users_count=User.query.count(),
                           exp_count=Experiment.query.count(), ffmpeg_ok=compression.ffmpeg_available())


# ---------- реестр: просмотр, поиск, сортировка ----------
SORTABLE = {"id": MediaFile.id, "name": MediaFile.file_name, "size": MediaFile.size_bytes,
            "codec": MediaFile.video_codec, "duration": MediaFile.duration_s, "modified": MediaFile.fs_modified_at,
            "accessed": MediaFile.fs_accessed_at, "owner": MediaFile.owner, "status": MediaFile.status}


def _parse_date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d") if s else None
    except ValueError:
        flash(f"Неверная дата: {s}", "error")
        return None


def _parse_float(s, name):
    try:
        return float(s.replace(",", ".")) if s else None
    except ValueError:
        flash(f"Поле «{name}» должно быть числом.", "error")
        return None


def filtered_files():
    a = request.args
    q = MediaFile.query
    if a.get("q"):
        like = f"%{a['q'].strip()}%"
        q = q.filter(or_(MediaFile.file_name.ilike(like), MediaFile.title.ilike(like)))
    if a.get("ext"):
        q = q.filter(MediaFile.extension == a["ext"].lower().lstrip("."))
    if a.get("codec"):
        q = q.filter(MediaFile.video_codec == a["codec"])
    if a.get("category"):
        q = q.filter(MediaFile.category_id == int(a["category"]) if a["category"].isdigit() else MediaFile.category_id.is_(None))
    if a.get("owner"):
        q = q.filter(MediaFile.owner.ilike(f"%{a['owner']}%"))
    if a.get("status"):
        q = q.filter(MediaFile.status == a["status"])
    if a.get("rec"):
        q = q.filter(MediaFile.recommendation == a["rec"])
    smin, smax = _parse_float(a.get("size_min"), "Объём от"), _parse_float(a.get("size_max"), "Объём до")
    if smin is not None:
        q = q.filter(MediaFile.size_bytes >= smin * 1024 ** 2)
    if smax is not None:
        q = q.filter(MediaFile.size_bytes <= smax * 1024 ** 2)
    d1, d2 = _parse_date(a.get("accessed_after")), _parse_date(a.get("accessed_before"))
    if d1:
        q = q.filter(MediaFile.fs_accessed_at >= d1)
    if d2:
        q = q.filter(MediaFile.fs_accessed_at <= d2)
    sort = a.get("sort", "id")
    col = SORTABLE.get(sort, MediaFile.id)  # имя столбца проверяется по белому списку
    q = q.order_by(col.desc() if a.get("order") == "desc" else col.asc())
    return q


@app.route("/files")
@login_required
def files():
    page = filtered_files().paginate(page=request.args.get("page", 1, type=int), per_page=PER_PAGE, error_out=False)
    codecs = [c for (c,) in db.session.query(MediaFile.video_codec).distinct() if c]
    exts = [e for (e,) in db.session.query(MediaFile.extension).distinct() if e]
    return render_template("files.html", page=page, categories=Category.query.order_by(Category.name).all(),
                           codecs=sorted(codecs), exts=sorted(exts))


@app.route("/files.csv")
@login_required
def files_csv():
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["id", "Имя", "Путь", "Объём, байт", "SHA-256", "Владелец", "Категория", "Описание", "Кодек",
                "Разрешение", "Длительность, с", "Битрейт, кбит/с", "Изменён", "Обращение", "Статус", "Рекомендация"])
    for f in filtered_files().all():
        w.writerow([f.id, f.file_name, f.file_path, f.size_bytes, f.sha256, f.owner or "",
                    f.category.name if f.category else "", f.title or "", f.video_codec or "", f.resolution,
                    f.duration_s or "", f.bitrate_kbps or "", f_dt(f.fs_modified_at), f_dt(f.fs_accessed_at),
                    STATUSES[f.status], f.recommendation or ""])
    log_action("export_csv", "media_files", None, "выгрузка реестра")
    return Response("﻿" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=media_files.csv"})


@app.route("/files/<int:fid>")
@login_required
def file_detail(fid):
    f = get_or_404(MediaFile, fid)
    probe = nosql.find_one("probe_raw", "media_id", fid)
    dups = [g for g in inventory.find_duplicates() if f.sha256 == g["sha256"]]
    return render_template("file_detail.html", f=f, probe=json.dumps(probe, ensure_ascii=False, indent=1)[:6000] if probe else None,
                           issues=inventory.quality_issues(f), dup_group=dups[0] if dups else None,
                           energy=compression.encode_energy_kwh)


@app.route("/files/new", methods=["GET", "POST"])
@role_required("admin", "archivist")
def file_new():
    if request.method == "POST":
        path = Path(request.form.get("path", "").strip().strip('"'))
        if not path.is_file():
            flash("Файл не найден. Укажите полный путь к существующему файлу.", "error")
        elif MediaFile.query.filter_by(file_path=str(path.resolve())).first():
            flash("Этот файл уже есть в реестре.", "error")
        else:
            stats = {"found": 1, "added": 0, "updated": 0, "invalid": 0, "errors": []}
            try:
                inventory._scan_one(path, stats)
                f = MediaFile.query.filter_by(file_path=str(path.resolve())).first()
                f.title = request.form.get("title") or None
                f.owner = request.form.get("owner") or f.owner
                f.category_id = int(request.form["category_id"]) if request.form.get("category_id") else None
                db.session.commit()
                log_action("create", "media_files", f.id, f"добавлен вручную: {f.file_name}")
                flash("Файл добавлен в реестр.", "ok")
                return redirect(url_for("file_detail", fid=f.id))
            except OSError as e:
                db.session.rollback()
                flash(f"Не удалось прочитать файл: {e}", "error")
    return render_template("file_form.html", f=None, categories=Category.query.all())


@app.route("/files/<int:fid>/edit", methods=["GET", "POST"])
@role_required("admin", "archivist")
def file_edit(fid):
    f = get_or_404(MediaFile, fid)
    if request.method == "POST":
        changes = []
        for field in ("owner", "title"):
            new = request.form.get(field, "").strip()[:255] or None
            if new != getattr(f, field):
                changes.append(f"{field}: «{getattr(f, field) or ''}» → «{new or ''}»")
                setattr(f, field, new)
        cat = int(request.form["category_id"]) if request.form.get("category_id") else None
        if cat != f.category_id:
            changes.append(f"category_id: {f.category_id} → {cat}")
            f.category_id = cat
        db.session.commit()
        if changes:
            log_action("update", "media_files", f.id, "; ".join(changes))
        flash("Изменения сохранены." if changes else "Изменений нет.", "ok")
        return redirect(url_for("file_detail", fid=f.id))
    return render_template("file_form.html", f=f, categories=Category.query.order_by(Category.name).all())


@app.route("/files/<int:fid>/delete", methods=["POST"])
@role_required("admin", "archivist")
def file_delete(fid):
    """Удаление записи из реестра. Сам файл на диске не удаляется."""
    f = get_or_404(MediaFile, fid)
    MediaFile.query.filter_by(duplicate_of_id=f.id).update({"duplicate_of_id": None})
    name = f.file_name
    db.session.delete(f)
    log_action("delete", "media_files", fid, f"запись удалена из реестра: {name} (файл на диске сохранён)", commit=False)
    db.session.commit()
    flash(f"Запись «{name}» удалена из реестра. Файл на диске не тронут.", "ok")
    return redirect(url_for("files"))


@app.route("/files/<int:fid>/compress", methods=["POST"])
@role_required("admin", "archivist")
def file_compress(fid):
    f = get_or_404(MediaFile, fid)
    _compress_files([f])
    return redirect(url_for("file_detail", fid=fid))


@app.route("/compress", methods=["POST"])
@role_required("admin", "archivist")
def compress_batch():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    chosen = MediaFile.query.filter(MediaFile.id.in_(ids)).all()
    if not chosen:
        flash("Отметьте в таблице хотя бы один файл.", "error")
        return redirect(request.referrer or url_for("files"))
    _compress_files(chosen)
    return redirect(url_for("compare"))


def _compress_files(items):
    if not compression.ffmpeg_available():
        flash("FFmpeg не найден. Установите FFmpeg и добавьте папку bin в PATH.", "error")
        return
    for f in items:
        if not f.is_valid or f.status not in ("active", "archived") or not Path(f.file_path).exists():
            flash(f"{f.file_name}: файл недоступен или повреждён — сжатие пропущено.", "error")
            continue
        results = []
        for codec in compression.CODECS:
            e = compression.compress(f, codec, current_user.id)
            results.append(f"{codec}: " + (f"{e.savings_pct:.1f} %, {e.encode_time_s:.1f} с, PSNR {e.psnr_db or 0:.2f} дБ"
                                           if e.status == "ok" else f"ошибка — {e.error_message}"))
        rec = compression.apply_recommendation(f)
        log_action("compress", "media_files", f.id, "; ".join(results) + f"; рекомендация: {rec}")
        flash(f"{f.file_name}: " + "; ".join(results) + f". Рекомендация: {rec or '—'}.",
              "ok" if rec else "error")


@app.route("/files/<int:fid>/request_delete", methods=["POST"])
@role_required("admin", "archivist")
def file_request_delete(fid):
    f = get_or_404(MediaFile, fid)
    lifecycle.request_delete(f, request.form.get("reason") or "запрос пользователя")
    db.session.commit()
    flash("Запрос на удаление отправлен администратору.", "ok")
    return redirect(url_for("file_detail", fid=fid))


@app.route("/files/<int:fid>/archive", methods=["POST"])
@role_required("admin", "archivist")
def file_archive(fid):
    f = get_or_404(MediaFile, fid)
    try:
        lifecycle.archive_file(f, "перевод в архив вручную")
        db.session.commit()
        flash("Файл перенесён в архив.", "ok")
    except OSError as e:
        db.session.rollback()
        flash(f"Не удалось перенести файл: {e}", "error")
    return redirect(url_for("file_detail", fid=fid))


@app.route("/files/<int:fid>/mark_duplicate", methods=["POST"])
@role_required("admin", "archivist")
def file_mark_duplicate(fid):
    f = get_or_404(MediaFile, fid)
    orig = get_or_404(MediaFile, request.form.get("original_id", type=int))
    if orig.sha256 != f.sha256:
        flash("Контрольные суммы различаются — это не дубликат.", "error")
    else:
        f.duplicate_of_id = orig.id
        log_action("confirm_duplicate", "media_files", f.id, f"дубликат файла id={orig.id}")
        flash("Дубликат подтверждён.", "ok")
    return redirect(url_for("file_detail", fid=fid))


# ---------- сканирование ----------
@app.route("/scan", methods=["GET", "POST"])
@role_required("admin", "archivist")
def scan():
    stats = None
    if request.method == "POST":
        root = request.form.get("root", "").strip().strip('"')
        if not compression.ffmpeg_available():
            flash("FFprobe/FFmpeg не найден: метаданные видео не будут прочитаны.", "error")
        try:
            stats = inventory.scan_directory(root)
            log_action("scan", "media_files", None, f"{root}: найдено {stats['found']}, добавлено {stats['added']}, "
                                                    f"обновлено {stats['updated']}, не прочитано {stats['invalid']}")
            flash(f"Сканирование завершено: найдено {stats['found']}, добавлено {stats['added']}, "
                  f"обновлено {stats['updated']}.", "ok")
        except ValueError as e:
            flash(str(e), "error")
    return render_template("scan.html", stats=stats)


# ---------- сравнение кодеков ----------
@app.route("/compare")
@login_required
def compare():
    rows = metrics.experiment_table(MediaFile.query.order_by(MediaFile.id).all())
    return render_template("compare.html", rows=rows, energy=compression.encode_energy_kwh,
                           s={k: compression.setting(k) for k in ("psnr_min", "savings_min", "savings_gap")})


@app.route("/experiments.csv")
@login_required
def experiments_csv():
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["id", "Файл", "Исходный объём, байт", "Кодек", "CRF", "Пресет", "Объём после, байт",
                "Экономия, %", "Время, с", "PSNR, дБ", "SSIM", "Статус", "Ошибка", "Дата"])
    for e in Experiment.query.order_by(Experiment.id):
        w.writerow([e.id, e.media.file_name, e.media.size_bytes, e.codec, e.crf, e.preset, e.output_size_bytes or "",
                    e.savings_pct if e.savings_pct is not None else "", e.encode_time_s or "", e.psnr_db or "",
                    e.ssim or "", e.status, e.error_message or "", f_dt(e.created_at)])
    return Response("﻿" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=experiments.csv"})


# ---------- избыточность ----------
@app.route("/redundancy")
@login_required
def redundancy():
    r = metrics.compute()
    return render_template("redundancy.html", r=r, dark_days=int(compression.setting("dark_days")))


# ---------- метрики и индекс ----------
@app.route("/metrics", methods=["GET", "POST"])
@login_required
def metrics_page():
    r = metrics.compute()
    if request.method == "POST":
        if current_user.role not in ("admin", "archivist"):
            abort(403)
        snap = metrics.save_snapshot(r, current_user.id)
        log_action("metrics", "metric_snapshots", snap.id, f"индекс {snap.eco_index:.2f}")
        flash("Снимок метрик сохранён.", "ok")
        return redirect(url_for("metrics_page"))
    snaps = MetricSnapshot.query.order_by(MetricSnapshot.created_at).all()
    return render_template("metrics.html", r=r, snaps=snaps)


@app.route("/metrics.csv")
@login_required
def metrics_csv():
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Дата", "Файлов", "Объём, байт", "Дубликаты, байт", "Тёмные, байт", "Истёкший срок, байт",
                "Высвобождаемо сжатием, байт", "Доля проблем качества", "s_opt", "s_red", "s_act", "s_qual",
                "Индекс", "Стоимость, руб./мес.", "Энергия, кВт·ч/год"])
    for s in MetricSnapshot.query.order_by(MetricSnapshot.created_at):
        w.writerow([f_dt(s.created_at), s.files_count, s.total_bytes, s.duplicate_bytes, s.dark_bytes, s.expired_bytes,
                    s.potential_savings_bytes, s.quality_issue_share, s.s_opt, s.s_red, s.s_act, s.s_qual,
                    s.eco_index, s.cost_month_rub, s.energy_kwh_year])
    return Response("﻿" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=metrics.csv"})


# ---------- жизненный цикл ----------
@app.route("/lifecycle", methods=["GET", "POST"])
@login_required
def lifecycle_page():
    result = None
    if request.method == "POST":
        if current_user.role not in ("admin", "archivist"):
            abort(403)
        result = lifecycle.check_retention()
        log_action("retention_check", "media_files", None,
                   f"в архив: {len(result['archived'])}, запросов на удаление: {len(result['requested'])}")
    pending = MediaFile.query.filter_by(status="pending_delete").all()
    expired = inventory.find_expired()
    return render_template("lifecycle.html", result=result, pending=pending, expired=expired,
                           categories=Category.query.order_by(Category.name).all())


@app.route("/lifecycle/<int:fid>/<action>", methods=["POST"])
@role_required("admin")
def lifecycle_decide(fid, action):
    f = get_or_404(MediaFile, fid)
    if f.status != "pending_delete":
        flash("Для этого файла нет запроса на удаление.", "error")
    elif action == "confirm":
        lifecycle.confirm_delete(f)
        flash(f"Файл «{f.file_name}» удалён.", "ok")
    elif action == "reject":
        lifecycle.reject_delete(f)
        flash("Запрос отклонён, файл возвращён в активные.", "ok")
    else:
        abort(404)
    return redirect(url_for("lifecycle_page"))


# ---------- категории ----------
@app.route("/categories", methods=["GET", "POST"])
@role_required("admin")
def categories():
    if request.method == "POST":
        try:
            cid = request.form.get("id", type=int)
            c = db.session.get(Category, cid) if cid else Category()
            c.name = request.form["name"].strip()
            c.retention_days = int(request.form["retention_days"])
            c.expiry_action = request.form["expiry_action"]
            c.description = request.form.get("description") or None
            if not c.name or c.retention_days <= 0 or c.expiry_action not in ("archive", "delete"):
                raise ValueError
            db.session.add(c)
            db.session.commit()
            log_action("update" if cid else "create", "categories", c.id,
                       f"{c.name}: {c.retention_days} дн., {c.expiry_action}")
            flash("Категория сохранена.", "ok")
        except (ValueError, KeyError):
            db.session.rollback()
            flash("Проверьте поля: название, срок (целое > 0), действие.", "error")
        except Exception:
            db.session.rollback()
            flash("Категория с таким названием уже есть.", "error")
        return redirect(url_for("categories"))
    return render_template("categories.html", categories=Category.query.order_by(Category.name).all())


# ---------- параметры ----------
@app.route("/settings", methods=["GET", "POST"])
@role_required("admin")
def settings():
    rows = Setting.query.order_by(Setting.key).all()
    if request.method == "POST":
        changed = []
        for s in rows:
            new = request.form.get(s.key, s.value).strip().replace(",", ".")
            if s.key != "preset":
                try:
                    float(new)
                except ValueError:
                    flash(f"«{s.description}»: нужно число.", "error")
                    return redirect(url_for("settings"))
            if new != s.value:
                changed.append(f"{s.key}: {s.value} → {new}")
                s.value = new
        wsum = sum(float(db.session.get(Setting, k).value) for k in ("w_opt", "w_red", "w_act", "w_qual"))
        if abs(wsum - 1) > 1e-6:
            db.session.rollback()
            flash(f"Сумма весов индекса должна быть равна 1 (сейчас {wsum:g}).", "error")
            return redirect(url_for("settings"))
        db.session.commit()
        if changed:
            log_action("update", "settings", None, "; ".join(changed))
        flash("Параметры сохранены.", "ok")
        return redirect(url_for("settings"))
    return render_template("settings.html", rows=rows)


# ---------- пользователи и роли ----------
@app.route("/users")
@role_required("admin")
def users():
    return render_template("users.html", users=User.query.order_by(User.id).all(), decrypt=decrypt_text)


@app.route("/users/new", methods=["GET", "POST"])
@app.route("/users/<int:uid>/edit", methods=["GET", "POST"])
@role_required("admin")
def user_form(uid=None):
    u = get_or_404(User, uid) if uid else None
    if request.method == "POST":
        f = request.form
        role = f.get("role")
        if role not in ROLES:
            abort(400)
        if u is None:
            if not f.get("login") or len(f.get("password", "")) < 6:
                flash("Укажите логин и пароль не короче 6 символов.", "error")
                return render_template("user_form.html", u=None)
            if User.query.filter_by(login=f["login"].strip()).first():
                flash("Такой логин уже занят.", "error")
                return render_template("user_form.html", u=None)
            u = User(login=f["login"].strip(), password_hash=generate_password_hash(f["password"]),
                     full_name=f.get("full_name", "").strip() or f["login"], role=role)
            db.session.add(u)
            action, details = "create", f"пользователь {f['login']} ({role})"
        else:
            if u.id == current_user.id and (role != "admin" or not f.get("is_active")):
                flash("Нельзя снять с себя роль администратора или заблокировать себя.", "error")
                return redirect(url_for("user_form", uid=u.id))
            details = f"роль {u.role} → {role}; активен {u.is_active_flag} → {bool(f.get('is_active'))}"
            u.role, u.full_name = role, f.get("full_name", u.full_name).strip()
            u.is_active_flag = bool(f.get("is_active"))
            if f.get("password"):
                if len(f["password"]) < 6:
                    flash("Пароль не короче 6 символов.", "error")
                    return redirect(url_for("user_form", uid=u.id))
                u.password_hash = generate_password_hash(f["password"])
                details += "; пароль изменён"
            action = "update"
        u.email_enc = encrypt_text(f.get("email", "").strip()) if f.get("email") else u.email_enc
        db.session.commit()
        log_action(action, "users", u.id, details)
        flash("Пользователь сохранён.", "ok")
        return redirect(url_for("users"))
    return render_template("user_form.html", u=u, email=decrypt_text(u.email_enc) if u else "")


# ---------- резервные копии ----------
@app.route("/backups", methods=["GET", "POST"])
@role_required("admin")
def backups():
    if request.method == "POST":
        action = request.form.get("action")
        try:
            if action in ("full", "incremental"):
                bk = backup_mod.create_backup(action, current_user.id)
                flash(f"Создана {'полная' if action == 'full' else 'инкрементальная'} копия: "
                      f"файлов {bk.files_count}, {bk.total_bytes / 1024 ** 2:.1f} МБ.", "ok")
            elif action == "verify":
                bk = get_or_404(Backup, request.form.get("id", type=int))
                res = backup_mod.verify(bk)
                flash(f"Проверка копии №{bk.id}: совпало {res['ok']}, повреждено {len(res['bad'])}, "
                      f"отсутствует {len(res['missing'])}.", "ok" if bk.verified_ok else "error")
            elif action == "restore":
                bk = get_or_404(Backup, request.form.get("id", type=int))
                res = backup_mod.restore(bk)
                flash(f"Восстановление из копии №{bk.id}: восстановлено {len(res['restored'])} "
                      f"({', '.join(res['restored']) or '—'}), без изменений {res['skipped']}, "
                      f"ошибок {len(res['errors'])}.", "error" if res["errors"] else "ok")
        except (ValueError, OSError) as e:
            flash(f"Ошибка: {e}", "error")
        return redirect(url_for("backups"))
    return render_template("backups.html", items=Backup.query.order_by(Backup.id.desc()).all())


# ---------- журнал ----------
@app.route("/log")
@role_required("admin", "auditor")
def audit_log():
    q = AuditLog.query
    if request.args.get("user"):
        q = q.filter(AuditLog.user_id == request.args.get("user", type=int))
    if request.args.get("action"):
        q = q.filter(AuditLog.action == request.args["action"])
    if request.args.get("format") == "csv":
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(["id", "Дата", "Пользователь", "Действие", "Объект", "id объекта", "Подробности"])
        for x in q.order_by(AuditLog.id):
            w.writerow([x.id, f_dt(x.created_at), x.user.login if x.user else "система", x.action, x.entity or "",
                        x.entity_id or "", x.details or ""])
        return Response("﻿" + out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=audit_log.csv"})
    page = q.order_by(AuditLog.id.desc()).paginate(page=request.args.get("page", 1, type=int), per_page=50,
                                                   error_out=False)
    actions = [a for (a,) in db.session.query(AuditLog.action).distinct()]
    return render_template("log.html", page=page, users=User.query.all(), actions=sorted(actions))


# ---------- инициализация ----------
def init_db():
    """Создаёт таблицы и параметры по умолчанию (если их ещё нет)."""
    db.create_all()
    for key, (value, desc) in DEFAULT_SETTINGS.items():
        if not db.session.get(Setting, key):
            db.session.add(Setting(key=key, value=value, description=desc))
    db.session.commit()


with app.app_context():
    init_db()

if __name__ == "__main__":
    if not compression.ffmpeg_available():
        print("ВНИМАНИЕ: FFmpeg не найден в PATH — сканирование и сжатие работать не будут.")
    # threaded=False: TinyDB не рассчитана на параллельную запись
    app.run(debug=False, threaded=False)
