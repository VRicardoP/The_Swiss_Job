"""A-67: `CELERY_MAX_TASKS_PER_CHILD` vive en `Settings`.

Antes se leía con `os.getenv` en `celery_app.py`: el `.env.prod.example`
generado no lo listaba aunque `worker-ai` lo fija a 0 en el compose.
"""

import pytest
from pydantic import ValidationError

from config import Settings


def test_conserva_su_variable_y_su_defecto(monkeypatch):
    monkeypatch.delenv("CELERY_MAX_TASKS_PER_CHILD", raising=False)
    assert Settings().CELERY_MAX_TASKS_PER_CHILD == 200
    monkeypatch.setenv("CELERY_MAX_TASKS_PER_CHILD", "0")
    assert Settings().CELERY_MAX_TASKS_PER_CHILD == 0


def test_rechaza_un_negativo():
    with pytest.raises(ValidationError):
        Settings(CELERY_MAX_TASKS_PER_CHILD=-1)
