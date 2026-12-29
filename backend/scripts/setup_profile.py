"""Configura el perfil y las búsquedas guardadas de un usuario desde un JSON.

Los datos son personales y no viven en el repositorio: van en `scripts/cv.json`,
que git ignora. La forma es la de `scripts/setup_profile.example.json`.

Uso:
    docker compose exec backend python scripts/setup_profile.py --email <email>
    docker compose exec backend python scripts/setup_profile.py --email <email> --dry-run
"""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, "/app")

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_DATA = Path(__file__).with_name("cv.json")


async def _update_profile(user_id: str, db, data: dict) -> None:
    """Actualiza el perfil del usuario con los datos del JSON."""
    from sqlalchemy import select
    from models.user_profile import UserProfile

    result = await db.execute(select(UserProfile).where(UserProfile.user_id == user_id))
    profile = result.scalar_one_or_none()

    if profile is None:
        profile = UserProfile(user_id=user_id)
        db.add(profile)
        logger.info("Creando perfil nuevo para user_id=%s", user_id)
    else:
        logger.info("Actualizando perfil existente para user_id=%s", user_id)

    profile.title = data["title"]
    profile.skills = data["skills"]
    profile.languages = data["languages"]
    profile.locations = data["locations"]
    profile.salary_min = data["salary_min"]
    profile.salary_max = data["salary_max"]
    profile.remote_pref = data["remote_pref"]
    profile.score_weights = data["score_weights"]

    await db.flush()
    logger.info(
        "Perfil configurado: %d skills, %d idiomas",
        len(profile.skills),
        len(profile.languages),
    )


async def _create_saved_searches(user_id: str, db, searches: list[dict]) -> None:
    """Crea las búsquedas guardadas del JSON."""
    from sqlalchemy import select, delete
    from models.saved_search import SavedSearch

    # Eliminar búsquedas anteriores del script (identificadas por prefijo conocido)
    existing = await db.execute(
        select(SavedSearch).where(SavedSearch.user_id == user_id)
    )
    count_existing = len(existing.scalars().all())
    if count_existing > 0:
        logger.info("Eliminando %d búsquedas guardadas existentes", count_existing)
        await db.execute(delete(SavedSearch).where(SavedSearch.user_id == user_id))

    for search_data in searches:
        search = SavedSearch(
            user_id=user_id,
            name=search_data["name"],
            filters=search_data["filters"],
            min_score=search_data["min_score"],
            notify_frequency=search_data["notify_frequency"],
            notify_push=True,
            is_active=True,
        )
        db.add(search)
        logger.info("  + Búsqueda: %s", search_data["name"])

    await db.flush()
    logger.info("%d búsquedas guardadas creadas", len(searches))


async def run(email: str, data: dict, dry_run: bool = False) -> None:
    """Ejecuta la configuración del perfil."""
    from database import task_session
    from sqlalchemy import select
    from models.user import User

    profile, searches = data["profile"], data["saved_searches"]
    async with task_session() as db:
        result = await db.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()

        if user is None:
            logger.error("Usuario no encontrado con email: %s", email)
            sys.exit(1)

        logger.info("Usuario encontrado: %s (id=%s)", user.email, user.id)

        if dry_run:
            logger.info("--- DRY RUN — no se realizarán cambios ---")
            logger.info("Perfil a configurar:")
            logger.info("  title: %s", profile["title"])
            logger.info(
                "  skills (%d): %s",
                len(profile["skills"]),
                ", ".join(profile["skills"][:5]) + "...",
            )
            logger.info("  languages: %s", profile["languages"])
            logger.info("  locations: %s", profile["locations"])
            logger.info(
                "  salary: %s–%s CHF/year",
                profile["salary_min"],
                profile["salary_max"],
            )
            logger.info("  remote_pref: %s", profile["remote_pref"])
            logger.info("  score_weights: %s", json.dumps(profile["score_weights"]))
            logger.info("Búsquedas a crear: %d", len(searches))
            for s in searches:
                logger.info(
                    "  - %s (min_score=%s, freq=%s)",
                    s["name"],
                    s["min_score"],
                    s["notify_frequency"],
                )
            return

        await _update_profile(str(user.id), db, profile)
        await _create_saved_searches(str(user.id), db, searches)
        await db.commit()
        logger.info("✓ Configuración completada.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Configurar perfil de búsqueda de empleo desde un JSON"
    )
    parser.add_argument("--email", required=True, help="Email del usuario a configurar")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Mostrar qué se haría sin aplicar cambios",
    )
    parser.add_argument(
        "--data", type=Path, default=DEFAULT_DATA, help="JSON con el perfil"
    )
    args = parser.parse_args()
    if not args.data.is_file():
        parser.error(f"no existe {args.data}; copia setup_profile.example.json")
    data = json.loads(args.data.read_text(encoding="utf-8"))

    asyncio.run(run(email=args.email, data=data, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
