# -*- coding: utf-8 -*-
"""Модели реляционной базы данных SQLite (ORM SQLAlchemy)."""
from datetime import datetime

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint

db = SQLAlchemy()

ROLES = {"admin": "Администратор", "archivist": "Сотрудник медиаархива", "auditor": "Аудитор"}
STATUSES = {"active": "Активен", "archived": "В архиве", "pending_delete": "Ожидает удаления", "deleted": "Удалён"}


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin','archivist','auditor')", name="ck_users_role"),)

    id = db.Column(db.Integer, primary_key=True)
    login = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    full_name = db.Column(db.String(100), nullable=False)
    email_enc = db.Column(db.Text)  # e-mail, зашифрованный Fernet
    role = db.Column(db.String(20), nullable=False)
    is_active_flag = db.Column("is_active", db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    @property
    def is_active(self):  # используется Flask-Login: заблокированный пользователь не войдёт
        return bool(self.is_active_flag)

    @property
    def role_name(self):
        return ROLES.get(self.role, self.role)


class Category(db.Model):
    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint("retention_days > 0", name="ck_cat_days"),
        CheckConstraint("expiry_action IN ('archive','delete')", name="ck_cat_action"),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    retention_days = db.Column(db.Integer, nullable=False)
    expiry_action = db.Column(db.String(10), nullable=False)
    description = db.Column(db.Text)


class MediaFile(db.Model):
    __tablename__ = "media_files"
    __table_args__ = (
        CheckConstraint("size_bytes >= 0", name="ck_mf_size"),
        CheckConstraint("width IS NULL OR width > 0", name="ck_mf_w"),
        CheckConstraint("height IS NULL OR height > 0", name="ck_mf_h"),
        CheckConstraint("duration_s IS NULL OR duration_s >= 0", name="ck_mf_dur"),
        CheckConstraint("status IN ('active','archived','pending_delete','deleted')", name="ck_mf_status"),
        CheckConstraint("recommendation IS NULL OR recommendation IN ('h264','h265','keep')", name="ck_mf_rec"),
    )

    id = db.Column(db.Integer, primary_key=True)
    file_path = db.Column(db.String(500), unique=True, nullable=False)
    file_name = db.Column(db.String(255), nullable=False)
    extension = db.Column(db.String(10), nullable=False)
    size_bytes = db.Column(db.BigInteger, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False, index=True)
    owner = db.Column(db.String(100))
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"))
    title = db.Column(db.String(255))
    fs_created_at = db.Column(db.DateTime)
    fs_modified_at = db.Column(db.DateTime)
    fs_accessed_at = db.Column(db.DateTime)
    container = db.Column(db.String(50))
    video_codec = db.Column(db.String(30))
    width = db.Column(db.Integer)
    height = db.Column(db.Integer)
    duration_s = db.Column(db.Float)
    bitrate_kbps = db.Column(db.Integer)
    fps = db.Column(db.Float)
    is_valid = db.Column(db.Boolean, nullable=False, default=True)
    status = db.Column(db.String(20), nullable=False, default="active")
    duplicate_of_id = db.Column(db.Integer, db.ForeignKey("media_files.id"))
    recommendation = db.Column(db.String(10))
    recommendation_note = db.Column(db.Text)
    scanned_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    category = db.relationship("Category")
    duplicate_of = db.relationship("MediaFile", remote_side=[id])
    experiments = db.relationship("Experiment", back_populates="media", cascade="all, delete-orphan",
                                  order_by="Experiment.id")

    @property
    def size_mb(self):
        return self.size_bytes / 1024 ** 2

    @property
    def resolution(self):
        return f"{self.width}×{self.height}" if self.width and self.height else "—"


class Experiment(db.Model):
    __tablename__ = "experiments"
    __table_args__ = (
        CheckConstraint("codec IN ('h264','h265')", name="ck_ex_codec"),
        CheckConstraint("crf BETWEEN 0 AND 51", name="ck_ex_crf"),
        CheckConstraint("encode_time_s IS NULL OR encode_time_s >= 0", name="ck_ex_time"),
        CheckConstraint("ssim IS NULL OR (ssim BETWEEN 0 AND 1)", name="ck_ex_ssim"),
        CheckConstraint("status IN ('ok','error')", name="ck_ex_status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    media_id = db.Column(db.Integer, db.ForeignKey("media_files.id", ondelete="CASCADE"), nullable=False)
    codec = db.Column(db.String(10), nullable=False)
    crf = db.Column(db.Integer, nullable=False)
    preset = db.Column(db.String(20), nullable=False, default="medium")
    output_path = db.Column(db.String(500))
    output_size_bytes = db.Column(db.BigInteger)
    encode_time_s = db.Column(db.Float)
    savings_pct = db.Column(db.Float)
    psnr_db = db.Column(db.Float)
    ssim = db.Column(db.Float)
    status = db.Column(db.String(10), nullable=False)
    error_message = db.Column(db.Text)
    run_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    media = db.relationship("MediaFile", back_populates="experiments")
    user = db.relationship("User")


class MetricSnapshot(db.Model):
    __tablename__ = "metric_snapshots"
    __table_args__ = (
        CheckConstraint("s_opt BETWEEN 0 AND 1", name="ck_ms_opt"),
        CheckConstraint("s_red BETWEEN 0 AND 1", name="ck_ms_red"),
        CheckConstraint("s_act BETWEEN 0 AND 1", name="ck_ms_act"),
        CheckConstraint("s_qual BETWEEN 0 AND 1", name="ck_ms_qual"),
        CheckConstraint("eco_index BETWEEN 0 AND 100", name="ck_ms_idx"),
    )

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    files_count = db.Column(db.Integer, nullable=False)
    total_bytes = db.Column(db.BigInteger, nullable=False)
    duplicate_bytes = db.Column(db.BigInteger, nullable=False)
    dark_bytes = db.Column(db.BigInteger, nullable=False)
    expired_bytes = db.Column(db.BigInteger, nullable=False)
    potential_savings_bytes = db.Column(db.BigInteger, nullable=False)
    quality_issue_share = db.Column(db.Float, nullable=False)
    s_opt = db.Column(db.Float)
    s_red = db.Column(db.Float)
    s_act = db.Column(db.Float)
    s_qual = db.Column(db.Float)
    eco_index = db.Column(db.Float)
    cost_month_rub = db.Column(db.Float)
    energy_kwh_year = db.Column(db.Float)


class Backup(db.Model):
    __tablename__ = "backups"
    __table_args__ = (CheckConstraint("backup_type IN ('full','incremental')", name="ck_bk_type"),)

    id = db.Column(db.Integer, primary_key=True)
    backup_type = db.Column(db.String(12), nullable=False)
    base_id = db.Column(db.Integer, db.ForeignKey("backups.id"))
    folder_path = db.Column(db.String(500), nullable=False)
    files_count = db.Column(db.Integer, nullable=False)
    total_bytes = db.Column(db.BigInteger, nullable=False)
    is_encrypted = db.Column(db.Boolean, nullable=False, default=True)
    verified_ok = db.Column(db.Boolean)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    base = db.relationship("Backup", remote_side=[id])


class AuditLog(db.Model):
    __tablename__ = "audit_log"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(50), nullable=False)
    entity = db.Column(db.String(50))
    entity_id = db.Column(db.Integer)
    details = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    user = db.relationship("User")


class Setting(db.Model):
    __tablename__ = "settings"

    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.String(255), nullable=False)
    description = db.Column(db.String(255))
