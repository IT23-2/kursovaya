# -*- coding: utf-8 -*-
"""Каждый запуск тестов работает во временной папке: рабочая база и архив не затрагиваются."""
import os
import sys
import tempfile
from pathlib import Path

os.environ["MEDIA_ECO_DATA"] = tempfile.mkdtemp(prefix="media_eco_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

from app import app as flask_app  # noqa: E402
from models import Category, User, db  # noqa: E402


@pytest.fixture(scope="session")
def app():
    flask_app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with flask_app.app_context():
        for login, role in (("admin", "admin"), ("archivist", "archivist"), ("auditor", "auditor")):
            if not User.query.filter_by(login=login).first():
                db.session.add(User(login=login, password_hash=generate_password_hash("secret1"),
                                    full_name=login, role=role))
        if not Category.query.first():
            db.session.add(Category(name="Промо-ролик", retention_days=365, expiry_action="delete"))
        db.session.commit()
    yield flask_app


def login(app, name):
    c = app.test_client()
    assert c.post("/login", data={"login": name, "password": "secret1"}).status_code == 302
    return c
