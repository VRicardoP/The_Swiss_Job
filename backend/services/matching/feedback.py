"""Synchronous core feedback writer, the only feedback writer of the BFF.

No fallback or local dual-write: the local writer over `match_results` was
retired (A-21). Old upstream aliases resolve in the core, not jobs.
"""

import re
import uuid
from datetime import datetime
from typing import Literal

import httpx
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, FiniteFloat, ValidationError

from config import settings
from services.matching.identity import resolve_core_profile_id
from services.matching.port import CoreUnavailableError
from services.matching.core_client import (
    _FeedItemDTO,
    _job_view,
    _match_view,
    default_client_factory,
)


async def block_feedback_writes(request: Request):
    if settings.FEEDBACK_WRITES_FROZEN and request.method not in {
        "GET",
        "HEAD",
        "OPTIONS",
    }:
        raise HTTPException(
            status_code=503, detail="Feedback writes are frozen for cutover"
        )


def feedback_writer(db):
    # A-21: el core es el UNICO escritor de feedback. La rama local que
    # escribia en `match_results` (archivo de solo lectura) se retiro.
    return CoreFeedback(db)


class _SavedItem(BaseModel):
    vacancy_id: uuid.UUID | None
    school_job_id: uuid.UUID | None = None
    job_ref: str | None = None
    feedback: Literal["thumbs_up", "applied"]
    updated_at: datetime
    score_final: FiniteFloat
    scores: dict[str, FiniteFloat]
    explanation: str | None
    content: dict | None
    source: str | None
    url: str | None


class _SavedPage(BaseModel):
    items: list[_SavedItem]
    total: int = Field(ge=0, strict=True)


class _ContextItem(BaseModel):
    identity: str
    title: str
    company: str
    tags: list[str]
    feedback: Literal["thumbs_up", "applied", "thumbs_down", "dismissed"] | None


class _FeedbackContext(BaseModel):
    items: list[_ContextItem] = Field(max_length=50000)


class CoreFeedback:
    def __init__(self, db, client_factory=None):
        self._db = db
        self._client_factory = client_factory or default_client_factory

    async def _profile(self, user_id):
        pid = await resolve_core_profile_id(self._db, user_id)
        if pid is None:
            raise CoreUnavailableError("usuario sin vínculo core para feedback")
        if (
            self._client_factory is default_client_factory
            and not settings.CORE_CONSUMER_KEY
        ):
            raise CoreUnavailableError("CORE_CONSUMER_KEY no configurada")
        return pid

    async def _request(self, method, path, **kwargs):
        try:
            async with self._client_factory() as client:
                response = await client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise CoreUnavailableError("core inaccesible para feedback") from exc
        if response.status_code not in (200, 404):
            raise CoreUnavailableError(
                f"core devolvió {response.status_code} para feedback"
            )
        return response

    async def _target(self, job_hash):
        try:
            parsed = uuid.UUID(job_hash)
        except ValueError:
            return None
        if str(parsed) == job_hash.lower():
            return "vacancies", parsed
        if not re.fullmatch(r"[a-fA-F0-9]{32}", job_hash):
            return None
        # School marks remain actionable before a corpus vacancy exists. Use
        # the consumer-scoped observation identity, never fabricate a vacancy.
        response = await self._request(
            "GET", "/school-jobs", params={"dedup_key": job_hash, "limit": 2}
        )
        if response.status_code == 200:
            try:
                page = response.json()
                if (
                    not isinstance(page["items"], list)
                    or page.get("next_cursor") is not None
                ):
                    raise ValueError("ambiguous school identity")
                if len(page["items"]) > 1:
                    raise ValueError("ambiguous school identity")
                if page["items"]:
                    row = page["items"][0]
                    if row["source_ref"] != job_hash:
                        raise ValueError("unexpected school reference")
                    return "school-jobs", uuid.UUID(row["id"])
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise CoreUnavailableError("identidad escolar core inválida") from exc
        response = await self._request(
            "GET", "/listing-references", params={"external_id": job_hash}
        )
        if response.status_code == 404:
            return None
        try:
            return "vacancies", uuid.UUID(response.json()["vacancy_id"])
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise CoreUnavailableError("identidad core inválida") from exc

    async def _write(self, user_id, job_hash, kind, body):
        pid = await self._profile(user_id)
        target = await self._target(job_hash)
        if target is None:
            return None
        domain, vid = target
        response = await self._request(
            "PUT" if kind == "feedback" else "POST",
            f"/profiles/{pid}/{domain}/{vid}/{kind}",
            json=body,
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        # El recorrido cacheado por version lleva `state.feedback` dentro:
        # tras esta escritura ya no describe lo que el core sirve, y la
        # version del core (que cubre `updated_at`) cambiara igualmente. Se
        # invalida aqui ademas, para no depender de la siguiente consulta de
        # version — y tambien en el 404, que no prueba que nada cambiara.
        #
        # R14: SOLO el explicito. El implicito solo inserta en
        # `profile_vacancy_events`: no toca `profile_vacancy_state` (lo que
        # cubre la version) ni el reloj de intencion explicita
        # (`jobhunt_core/feedback.py`), asi que el recorrido cacheado sigue
        # describiendo lo que el core sirve.
        if kind == "feedback":
            # M3/T12: limpia la caché propia y avisa al OTRO worker de
            # gunicorn, cuya caché es suya.
            await self._invalidate(pid)
        if response.status_code == 404:
            return None
        try:
            ack = response.json()
            field = "feedback" if kind == "feedback" else "action"
            if uuid.UUID(ack["profile_id"]) != pid or ack[field] != body[field]:
                raise ValueError("unexpected feedback acknowledgement")
            identity = "school_job_id" if domain == "school-jobs" else "vacancy_id"
            acknowledged = uuid.UUID(ack[identity])
            if domain == "school-jobs" and acknowledged != vid:
                raise ValueError("unexpected school acknowledgement")
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise CoreUnavailableError("respuesta core inválida para feedback") from exc
        return ack

    async def _invalidate(self, pid):
        from services.matching.cache_bus import publicar
        from services.matching.core_client import clear_feed_cache

        clear_feed_cache(pid)
        await publicar(pid)

    async def dismissals(self, user_id, job_hashes, action):
        """Descarta o recupera varias ofertas (#102-#104).

        Las vacantes van al core en UNA petición idempotente; las de colegio
        (sin vacante en el corpus) siguen su camino de siempre, una a una.
        Devuelve qué referencias se aplicaron y cuáles no.
        """
        pid = await self._profile(user_id)
        vacancies: dict[str, str] = {}
        applied, skipped = [], []
        for ref in dict.fromkeys(job_hashes):
            target = await self._target(ref)
            if target is None:
                skipped.append(ref)
            elif target[0] == "vacancies":
                vacancies[str(target[1])] = ref
            else:
                feedback = "dismissed" if action == "dismiss" else None
                ack = await self._write(
                    user_id, ref, "feedback", {"feedback": feedback}
                )
                (applied if ack else skipped).append(ref)
        if vacancies:
            response = await self._request(
                "POST",
                f"/profiles/{pid}/dismissals",
                json={"vacancy_ids": list(vacancies), "action": action},
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
            # Como en `_write`: se invalida también ante un 404, que no prueba
            # que nada cambiara.
            await self._invalidate(pid)
            if response.status_code == 404:
                raise CoreUnavailableError("perfil core no disponible")
            try:
                ack = response.json()
                refused = {str(uuid.UUID(v)) for v in ack["skipped"]}
                if uuid.UUID(ack["profile_id"]) != pid or ack["action"] != action:
                    raise ValueError("unexpected dismissals acknowledgement")
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise CoreUnavailableError(
                    "respuesta core inválida para descartes"
                ) from exc
            for vid, ref in vacancies.items():
                (skipped if vid in refused else applied).append(ref)
        return {"applied": applied, "skipped": skipped}

    async def translate_titles(self, user_id, job_hashes):
        """Traduce al inglés, A PETICIÓN del usuario, los títulos de esas
        ofertas (2026-12-16): es el único camino que gasta cuota de Groq.

        Vive aquí porque reutiliza la resolución de identidad y la invalidación
        de la caché del feed, que no incluye `title_en` en su versión: sin
        invalidar, la próxima carga serviría el título sin traducir.
        yagni: invalida sólo la caché de QUIEN lo pide; los demás perfiles ven
        la traducción cuando cambie la versión de su feed (cada cosecha). Vía
        de mejora: `clear_feed_cache()` global y un aviso a todos los workers.
        """
        pid = await self._profile(user_id)
        vacancies: dict[str, str] = {}
        for ref in dict.fromkeys(job_hashes):
            target = await self._target(ref)
            if target is not None and target[0] == "vacancies":
                vacancies[str(target[1])] = ref
        if not vacancies:
            return {"translations": {}, "stopped": None}
        response = await self._request(
            "POST", "/title-translations", json={"vacancy_ids": list(vacancies)}
        )
        try:
            ack = response.json()
            translations = {
                vacancies[str(uuid.UUID(vid))]: title_en
                for vid, title_en in ack["translations"].items()
                if title_en is None or isinstance(title_en, str)
            }
            stopped = ack["stopped"]
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise CoreUnavailableError(
                "respuesta core inválida para traducción"
            ) from exc
        if ack.get("translated"):
            await self._invalidate(pid)
        return {"translations": translations, "stopped": stopped}

    async def trash(self, user_id):
        """Lo descartado en la ventana en que aún se puede recuperar."""
        pid = await self._profile(user_id)
        response = await self._request("GET", f"/profiles/{pid}/dismissals")
        if response.status_code == 404:
            raise CoreUnavailableError("perfil core no disponible")
        try:
            page = response.json()
            return {
                "undo_hours": int(page["undo_hours"]),
                "items": [
                    {
                        "job_hash": str(uuid.UUID(row["vacancy_id"])),
                        "title": row["title"],
                        "company": row["company"],
                        "source": row["source"],
                        "dismissed_at": row["dismissed_at"],
                    }
                    for row in page["items"]
                ],
            }
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise CoreUnavailableError("payload core inválido para papelera") from exc

    async def submit_feedback(self, user_id, job_hash, feedback):
        return await self._write(user_id, job_hash, "feedback", {"feedback": feedback})

    async def clear_feedback(self, user_id, job_hash):
        return await self._write(user_id, job_hash, "feedback", {"feedback": None})

    async def record_implicit_feedback(
        self, user_id, job_hash, action, duration_ms=None
    ):
        body = {"action": action}
        if duration_ms is not None:
            body["duration_ms"] = duration_ms
        return await self._write(user_id, job_hash, "implicit", body)

    async def context(self, user_id):
        """Complete, tenant-scoped evidence for the existing pattern analyzer."""
        pid = await self._profile(user_id)
        # Unlike a feed page this reads the complete history (12k measured on NAS).
        # Core bounds its SQL to 40 s; do not extend timeouts of interactive writes.
        response = await self._request(
            "GET",
            f"/profiles/{pid}/feedback-context",
            timeout=httpx.Timeout(45.0, connect=5.0),
        )
        if response.status_code == 404:
            raise CoreUnavailableError("perfil core no disponible")
        try:
            context = _FeedbackContext.model_validate(response.json())
            seen = set()
            for item in context.items:
                kind, identifier = item.identity.split(":", 1)
                if (
                    kind not in {"vacancy", "school"}
                    or str(uuid.UUID(identifier)) != identifier
                ):
                    raise ValueError("invalid context identity")
                if item.identity in seen:
                    raise ValueError("duplicate context identity")
                seen.add(item.identity)
            return [item.model_dump(exclude={"identity"}) for item in context.items]
        except (ValueError, TypeError, KeyError, ValidationError) as exc:
            raise CoreUnavailableError("payload core inválido para análisis") from exc

    async def saved(self, user_id, limit=100, offset=0):
        pid = await self._profile(user_id)
        response = await self._request(
            "GET",
            f"/profiles/{pid}/feedback",
            params={"limit": limit, "offset": offset},
        )
        if response.status_code == 404:
            raise CoreUnavailableError("perfil core no disponible")
        try:
            page = _SavedPage.model_validate(response.json())
            result = []
            for row in page.items:
                if row.school_job_id is not None:
                    if not row.job_ref or not re.fullmatch(
                        r"[a-fA-F0-9]{32}", row.job_ref
                    ):
                        raise ValueError("missing school reference")
                    job_ref = row.job_ref
                elif row.vacancy_id is not None:
                    job_ref = str(row.vacancy_id)
                else:
                    raise ValueError("saved item without identity")
                vacancy = {
                    **(row.content or {}),
                    "id": str(row.vacancy_id) if row.vacancy_id else None,
                    "primary_listing": {
                        "source": row.source,
                        "url": row.url,
                        "first_seen_at": row.updated_at.isoformat(),
                    },
                }
                item = {
                    "vacancy": vacancy,
                    "state": {"feedback": row.feedback},
                    "evaluation": {
                        "eval_key": f"saved:{pid}:{job_ref}",
                        "score_final": row.score_final,
                        "scores": row.scores,
                        "explanation": row.explanation,
                    },
                }
                _FeedItemDTO.model_validate(item)
                source = row.source.removeprefix("legacy:") if row.source else None
                result.append(
                    {
                        "match": _match_view(item, job_ref),
                        "job": _job_view(vacancy, source),
                    }
                )
            if len(result) > limit or len(result) > page.total:
                raise ValueError("invalid feedback page size")
        except (ValueError, TypeError, KeyError, ValidationError) as exc:
            raise CoreUnavailableError("payload core inválido para guardados") from exc
        return result, page.total
