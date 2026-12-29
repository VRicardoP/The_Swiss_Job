"""Tests for the APScheduler integration."""

from unittest.mock import patch

from services.scheduler import scheduler, setup_schedules


def _base_settings(mock) -> None:
    """Rellena el mock de settings con los valores que lee setup_schedules."""
    mock.SCHEDULER_ENABLED = True


class TestScheduler:
    def test_registers_product_jobs_without_local_harvest(self):
        with patch("services.scheduler.settings") as mock_settings:
            _base_settings(mock_settings)

            scheduler.remove_all_jobs()
            setup_schedules()

            job_ids = [j.id for j in scheduler.get_jobs()]
            assert "daily_harvest" not in job_ids
            assert "fetch_providers" not in job_ids
            assert "fetch_scrapers" not in job_ids
            # DT-148: las dos tareas sobre la tabla legacy `jobs` se retiraron.
            assert "check_job_urls" not in job_ids
            assert "cleanup_stale_jobs" not in job_ids
            assert "daily_digest" not in job_ids
            assert "resolve_pending_languages" in job_ids
            assert "watchlist_health" in job_ids
            # A-10: el digest leía `match_results`, sin escritor.
            assert "watchlist_digest" not in job_ids
            assert "teacher_alert" in job_ids
            # DT-148 A3: `purgar_caducados` existía desde T9 y no la llamaba
            # nadie — `refresh_tokens` crecía una fila por rotación.
            assert "purge_refresh_tokens" in job_ids

            scheduler.remove_all_jobs()

    def test_las_citas_de_seis_horas_van_por_reloj(self):
        """R-18: el arranque no puede mover la siguiente ejecución. Se pide la
        próxima cita desde dos arranques distintos de la misma ventana."""
        from datetime import datetime
        from zoneinfo import ZoneInfo

        zurich = ZoneInfo("Europe/Zurich")
        arranques = [
            datetime(2026, 12, 29, 1, 0, tzinfo=zurich),
            datetime(2026, 12, 29, 5, 0, tzinfo=zurich),
        ]
        with patch("services.scheduler.settings") as mock_settings:
            _base_settings(mock_settings)
            scheduler.remove_all_jobs()
            setup_schedules()
            citas = {
                nombre: {
                    scheduler.get_job(nombre).trigger.get_next_fire_time(None, inicio)
                    for inicio in arranques
                }
                for nombre in ("watchlist_health", "teacher_alert")
            }
            scheduler.remove_all_jobs()

        assert citas == {
            "watchlist_health": {datetime(2026, 12, 29, 6, 15, tzinfo=zurich)},
            "teacher_alert": {datetime(2026, 12, 29, 6, 35, tzinfo=zurich)},
        }

    def test_cada_nombre_despachado_existe_en_el_registro(self):
        """El scheduler despacha por NOMBRE: una errata no falla al registrar,
        falla en silencio en el broker. Se comprueban los ocho de una vez."""
        import re
        from pathlib import Path

        import tasks.alert_tasks  # noqa: F401
        import tasks.language_tasks  # noqa: F401
        import tasks.maintenance_tasks  # noqa: F401
        import tasks.watchlist_tasks  # noqa: F401
        from celery_app import celery_app

        fuente = Path(__file__).resolve().parents[1] / "services" / "scheduler.py"
        nombres = set(re.findall(r'send_task\("([^"]+)"', fuente.read_text()))
        assert nombres, "no se encontró ningún send_task en el scheduler"
        assert nombres <= set(celery_app.tasks), sorted(nombres - set(celery_app.tasks))

    def test_scheduler_disabled(self):
        """When SCHEDULER_ENABLED=False, no jobs are registered."""
        with patch("services.scheduler.settings") as mock_settings:
            mock_settings.SCHEDULER_ENABLED = False

            scheduler.remove_all_jobs()
            setup_schedules()

            assert len(scheduler.get_jobs()) == 0

            scheduler.remove_all_jobs()
