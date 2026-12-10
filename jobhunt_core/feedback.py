"""Explicit feedback mutation shared by vacancy and school-observation APIs.

Caller holds the profile lock. Related marks change in the same transaction,
without taking a corpus or monitor lock in the opposite order of ingestion.
"""

import sqlalchemy as sa


def _feedback_intents_sql(profile, vacancy=None):
    """Shared explicit-intent relation for point lookups and complete history.

    Arguments are internal SQL expressions, NEVER request values. Evaluation,
    draft edits and implicit events do not advance this clock. Existing marks
    without a clock remain valid but precede newly recorded user intent.
    """
    state_filter = f" AND _fs.vacancy_id={vacancy}" if vacancy is not None else ""
    school_filter = f" AND _fj.vacancy_id={vacancy}" if vacancy is not None else ""
    return f"""
        SELECT _fs.vacancy_id,CASE WHEN _fs.dismissed_at IS NOT NULL THEN 'dismissed'
                    WHEN _fs.feedback IN ('thumbs_up','applied') THEN _fs.feedback
                    ELSE NULL END AS feedback,
               COALESCE(GREATEST(_fs.feedback_recorded_at,_fs.dismissed_at),
                        '-infinity'::timestamptz) AS stamp, 0 AS priority
        FROM profile_vacancy_state _fs
        WHERE _fs.profile_id={profile}{state_filter}
        UNION ALL
        SELECT _fj.vacancy_id,_fa.feedback,COALESCE(_fa.feedback_recorded_at,'-infinity'::timestamptz),1
        FROM school_applications _fa JOIN school_job_details _fj ON _fj.id=_fa.school_job_id
        WHERE _fa.profile_id={profile}{school_filter}
          AND (_fa.feedback_recorded_at IS NOT NULL OR _fa.feedback IS NOT NULL)
    """


_INTENT_ORDER = "intent.stamp DESC,intent.priority,intent.feedback NULLS FIRST"


def effective_feedback_sql(vacancy, profile):
    """Latest explicit intent for one vacancy, including clears and late links."""
    return (
        f"SELECT intent.feedback FROM ({_feedback_intents_sql(profile, vacancy)}) intent "
        f"ORDER BY {_INTENT_ORDER} LIMIT 1"
    )


def effective_feedback_batch_sql(profile):
    """Same decision, computed once per vacancy rather than N correlated lookups."""
    return (
        f"SELECT DISTINCT ON (vacancy_id) vacancy_id,intent.feedback "
        f"FROM ({_feedback_intents_sql(profile)}) intent "
        f"ORDER BY vacancy_id,{_INTENT_ORDER}"
    )


async def set_vacancy_feedback(session, profile_id, vacancy_id, feedback):
    await set_vacancies_feedback(session, profile_id, [vacancy_id], feedback)


async def set_vacancies_feedback(session, profile_id, vacancy_ids, feedback):
    """Misma escritura que una a una, en DOS sentencias para todo el lote.

    El descarte en lote (#103-#104) llega con hasta 500 vacantes: una sentencia
    por vacante serían mil viajes a la base dentro de la transacción que
    retiene el bloqueo del perfil.
    """
    params = {
        "p": profile_id,
        "vs": [str(v) for v in vacancy_ids],
        "feedback": feedback,
        "negative": feedback in {"thumbs_down", "dismissed"},
    }
    await session.execute(
        sa.text(
            "INSERT INTO profile_vacancy_state (profile_id,vacancy_id,feedback,dismissed_at,updated_at,feedback_recorded_at) "
            "SELECT :p,v,:feedback,CASE WHEN :negative THEN clock_timestamp() END,clock_timestamp(),clock_timestamp() "
            "FROM unnest(CAST(:vs AS uuid[])) AS v "
            "ON CONFLICT (profile_id,vacancy_id) DO UPDATE SET feedback=excluded.feedback, "
            "dismissed_at=excluded.dismissed_at, "
            "feedback_recorded_at=excluded.feedback_recorded_at, "
            "updated_at=GREATEST(profile_vacancy_state.updated_at,clock_timestamp())"
        ),
        params,
    )
    # A canonical clear/like must not leave a contradictory school rejection.
    # No row is fabricated: historical observations retain their own identity.
    await session.execute(
        sa.text(
            "UPDATE school_applications a SET feedback=:feedback,version=a.version+1,"
            "feedback_recorded_at=clock_timestamp(),"
            "updated_at=GREATEST(a.updated_at,clock_timestamp()) FROM school_job_details j "
            "WHERE j.id=a.school_job_id AND j.vacancy_id = ANY(CAST(:vs AS uuid[])) "
            "AND a.profile_id=:p "
            "AND (a.feedback IS DISTINCT FROM :feedback OR a.feedback_recorded_at IS NULL)"
        ),
        {k: params[k] for k in ("p", "vs", "feedback")},
    )
