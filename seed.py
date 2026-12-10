# -*- coding: utf-8 -*-
"""Начальная настройка: таблицы, параметры, учётные записи и категории.

Запуск:  python seed.py
После первого входа смените пароли на странице «Пользователи»."""
from werkzeug.security import generate_password_hash

from app import app, init_db
from models import Category, User, db
from security import encrypt_text

USERS = [
    ("admin", "admin123", "Администратор системы", "admin", "admin@tv-archive.local"),
    ("archivist", "arch123", "Сотрудник медиаархива", "archivist", "archive@tv-archive.local"),
    ("auditor", "audit123", "Аудитор", "auditor", "audit@tv-archive.local"),
]

CATEGORIES = [
    ("Эфирный выпуск", 3650, "archive", "Мастер-копии вышедших в эфир программ; хранятся 10 лет, затем — в архивный фонд"),
    ("Исходный материал", 730, "archive", "Съёмочные исходники и рабочие материалы"),
    ("Заставки и графика", 1825, "archive", "Оформление эфира: заставки, титры, отбивки"),
    ("Промо-ролик", 365, "delete", "Анонсы и рекламные ролики; после окончания кампании удаляются"),
    ("Архивный фонд", 36500, "archive", "Оцифрованные исторические материалы; бессрочное хранение"),
]


def main():
    with app.app_context():
        init_db()
        for login, pwd, name, role, email in USERS:
            if not User.query.filter_by(login=login).first():
                db.session.add(User(login=login, password_hash=generate_password_hash(pwd), full_name=name,
                                    role=role, email_enc=encrypt_text(email)))
        for name, days, action, desc in CATEGORIES:
            if not Category.query.filter_by(name=name).first():
                db.session.add(Category(name=name, retention_days=days, expiry_action=action, description=desc))
        db.session.commit()
        print("Готово. Учётные записи: admin/admin123, archivist/arch123, auditor/audit123")


if __name__ == "__main__":
    main()
