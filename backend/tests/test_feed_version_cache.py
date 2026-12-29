"""El recorrido completo del feed se reutiliza SÓLO si el core dice que no cambió.

Medido en el NAS (2026-09-23): recorrer el feed es el **87-89 %** del coste de
servir la pantalla principal — 47,5 s en frío y 11,5 s en caliente, en 18
páginas de 100 para 1.800 ofertas. Caliente sigue costando porque un
`If-None-Match` no ahorra trabajo: el ETag se deriva del payload, así que el
core construye la página igual para contestar 304.

Lo que estas pruebas protegen NO es el ahorro —eso se mide—, sino que el ahorro
no pueda servir un feed rancio:

- la caché se usa sólo con la versión EXACTA;
- si la versión cambia, se vuelve a recorrer;
- si el core no sabe dar versión, se recorre como siempre (degradar el
  rendimiento es aceptable; devolver datos viejos, no);
- un recorrido CORTADO por `needed` no se cachea nunca, porque no puede
  responder a quien pida más.
"""

import time
import uuid

import pytest

from services.matching import core_client
from services.matching.core_client import CoreMatching


@pytest.fixture(autouse=True)
def _cache_limpia():
    core_client._feed_cache.clear()
    yield
    core_client._feed_cache.clear()


class _Cliente:
    """Core de mentira que CUENTA lo que se le pide."""

    def __init__(self, paginas, version="v1"):
        self.paginas = paginas
        self.version = version
        self.peticiones_pagina = 0
        self.peticiones_version = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None):
        if url.endswith("/version"):
            self.peticiones_version += 1
            if self.version is None:
                return _Resp(503, {})
            return _Resp(200, {"version": self.version, "total": self._total()})
        self.peticiones_pagina += 1
        cursor = (params or {}).get("cursor")
        indice = 0 if cursor is None else int(cursor)
        return _Resp(200, self.paginas[indice])

    def _total(self):
        return sum(len(p["items"]) for p in self.paginas)


class _Resp:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.headers = {}
        self.text = str(body)

    def json(self):
        return self._body


def _item(n):
    return {
        "vacancy": {
            "id": str(uuid.uuid4()),
            "title": f"Oferta {n}",
            "primary_listing": {
                "source": "core",
                "external_id": str(n),
                "url": f"https://e.com/{n}",
            },
            "listings": [],
        },
        "evaluation": {
            "eval_key": f"k{n}",
            "score_final": 50.0,
            "scores": {},
            "model": {"name": "m", "version": "1"},
            "policy": {"name": "p", "prompt_version": "1"},
        },
        "state": {"saved": False, "dismissed": False, "feedback": None},
    }


def _paginas(n_paginas, por_pagina, total):
    paginas = []
    for i in range(n_paginas):
        ultima = i == n_paginas - 1
        paginas.append(
            {
                "items": [_item(i * por_pagina + j) for j in range(por_pagina)],
                "next_cursor": None if ultima else str(i + 1),
                "total": total,
            }
        )
    return paginas


def _matching(cliente):
    m = CoreMatching.__new__(CoreMatching)
    m._client_factory = lambda: cliente
    return m


async def test_la_segunda_lectura_no_recorre_si_la_version_no_cambio():
    cliente = _Cliente(_paginas(3, 10, 30))
    m = _matching(cliente)
    pid = uuid.uuid4()

    primeros, total = await m._fetch_full_feed(pid)
    assert (len(primeros), total) == (30, 30)
    assert cliente.peticiones_pagina == 3

    segundos, total2 = await m._fetch_full_feed(pid)
    assert cliente.peticiones_pagina == 3, "recorrió otra vez teniendo la misma versión"
    assert [i["evaluation"]["eval_key"] for i in segundos] == [
        i["evaluation"]["eval_key"] for i in primeros
    ]
    assert total2 == total


async def test_si_la_version_cambia_se_recorre_otra_vez():
    cliente = _Cliente(_paginas(3, 10, 30))
    m = _matching(cliente)
    pid = uuid.uuid4()

    await m._fetch_full_feed(pid)
    cliente.version = "v2"
    cliente.paginas = _paginas(3, 10, 30)  # contenido nuevo

    nuevos, _ = await m._fetch_full_feed(pid)
    assert cliente.peticiones_pagina == 6, "sirvió el feed viejo con otra versión"
    assert nuevos[0]["vacancy"]["id"] != "" and len(nuevos) == 30


async def test_sin_version_del_core_se_recorre_siempre():
    """Degradar el rendimiento es aceptable; servir datos viejos, no."""
    cliente = _Cliente(_paginas(3, 10, 30), version=None)
    m = _matching(cliente)
    pid = uuid.uuid4()

    await m._fetch_full_feed(pid)
    await m._fetch_full_feed(pid)
    assert cliente.peticiones_pagina == 6
    assert core_client._feed_cache == {}


async def test_un_recorrido_cortado_no_se_cachea():
    """Con `needed` pequeño se corta antes; ese trozo no puede servir a otro."""
    cliente = _Cliente(_paginas(3, 10, 30))
    m = _matching(cliente)
    pid = uuid.uuid4()

    items, _ = await m._fetch_full_feed(pid, needed=5)
    assert len(items) == 10  # la primera página entera
    assert core_client._feed_cache == {}


async def test_una_pagina_pequena_no_pregunta_la_version():
    """El corte temprano ya resuelve ese caso en UNA petición: preguntar la
    versión lo convertiría en dos, y la consulta no es gratis."""
    cliente = _Cliente(_paginas(3, 10, 30))
    m = _matching(cliente)

    await m._fetch_full_feed(uuid.uuid4(), needed=20)
    assert cliente.peticiones_version == 0


async def test_la_cache_por_perfil_no_se_cruza():
    cliente = _Cliente(_paginas(2, 10, 20))
    m = _matching(cliente)

    a, _ = await m._fetch_full_feed(uuid.uuid4())
    b, _ = await m._fetch_full_feed(uuid.uuid4())
    assert cliente.peticiones_pagina == 4, "reutilizó el feed de OTRO perfil"
    assert len(a) == len(b) == 20


async def test_borrar_un_perfil_tira_su_feed_cacheado():
    cliente = _Cliente(_paginas(2, 10, 20))
    m = _matching(cliente)
    pid = uuid.uuid4()

    await m._fetch_full_feed(pid)
    core_client.clear_feed_cache(pid)
    await m._fetch_full_feed(pid)
    assert cliente.peticiones_pagina == 4


async def test_no_se_cachea_si_el_total_no_cuadra_con_lo_recorrido():
    """Cachear una discrepancia la perpetuaría en todas las lecturas."""
    paginas = _paginas(2, 10, 999)  # el core dice 999 y entrega 20
    cliente = _Cliente(paginas)
    m = _matching(cliente)

    await m._fetch_full_feed(uuid.uuid4())
    assert core_client._feed_cache == {}


async def test_el_llamante_no_puede_corromper_la_cache():
    """Devolver la lista interna dejaría que un mutador de fuera la pisara."""
    cliente = _Cliente(_paginas(2, 10, 20))
    m = _matching(cliente)
    pid = uuid.uuid4()

    items, _ = await m._fetch_full_feed(pid)
    items.clear()
    otra_vez, total = await m._fetch_full_feed(pid)
    assert (len(otra_vez), total) == (20, 20)


@pytest.mark.parametrize("cuerpo", [[], "v1", 7, None, {"version": 7}, {"version": ""}])
async def test_una_version_con_forma_rara_degrada_a_recorrido(cuerpo):
    """Un 200 con otra forma es payload inválido, no una excepción que escape
    del fallback. Un cuerpo no-objeto reventaba con AttributeError."""
    cliente = _Cliente(_paginas(2, 10, 20))

    class _Raro(_Cliente):
        async def get(self, url, params=None, headers=None):
            if url.endswith("/version"):
                self.peticiones_version += 1
                return _Resp(200, cuerpo)
            return await _Cliente.get(self, url, params, headers)

    raro = _Raro(_paginas(2, 10, 20))
    m = _matching(raro)
    pid = uuid.uuid4()

    await m._fetch_full_feed(pid)
    await m._fetch_full_feed(pid)
    assert raro.peticiones_pagina == 4, "reutilizó caché con una versión no fiable"
    assert core_client._feed_cache == {}
    assert cliente.peticiones_pagina == 0


# --- Huecos encontrados por la auditoría del 2026-09-23 --------------------


class _ClienteCambiante(_Cliente):
    """Cambia de versión justo DESPUÉS de servir la última página: es el feed
    que se mueve a mitad de un recorrido de 18 páginas."""

    def __init__(self, paginas, version="v1", version_final="v2"):
        super().__init__(paginas, version)
        self.version_final = version_final

    async def get(self, url, params=None, headers=None):
        resp = await super().get(url, params, headers)
        if not url.endswith("/version"):
            cursor = (params or {}).get("cursor")
            indice = 0 if cursor is None else int(cursor)
            if indice == len(self.paginas) - 1:
                self.version = self.version_final
        return resp


async def test_si_la_version_cambia_durante_el_recorrido_no_se_cachea():
    """Lectura desgarrada: las páginas cosidas no corresponden a ningún estado
    real. Cachearlas bajo la versión ANTERIOR las serviría como si sí."""
    cliente = _ClienteCambiante(_paginas(3, 10, 30))
    m = _matching(cliente)
    pid = uuid.uuid4()

    await m._fetch_full_feed(pid)
    assert core_client._feed_cache == {}, (
        "cacheó un recorrido cosido bajo la versión vieja"
    )


async def test_un_descuadre_entre_total_y_recorrido_se_registra(caplog):
    """Antes el descarte era un `return` mudo: la optimización se apagaba
    para ese perfil sin dejar rastro."""
    import logging

    cliente = _Cliente(_paginas(2, 10, 999))  # el core dice 999 y entrega 20
    m = _matching(cliente)
    with caplog.at_level(logging.WARNING, logger="services.matching.core_client"):
        await m._fetch_full_feed(uuid.uuid4())
    assert core_client._feed_cache == {}
    assert any("no se cachea" in r.getMessage() for r in caplog.records)


async def test_una_escritura_de_feedback_invalida_el_recorrido_cacheado(
    db_session, monkeypatch
):
    """El `state.feedback` del core viaja en el payload
    cacheado. Tras un ACK del core ese payload ya no describe lo que el core
    sirve: la entrada del perfil debe desaparecer."""
    import json

    import httpx

    from services.matching import feedback as fb

    pid = uuid.uuid4()
    vid = uuid.uuid4()
    core_client._feed_cache[str(pid)] = ("v1", [_item(0)], 1)

    async def perfil(self, user_id):
        return pid

    monkeypatch.setattr(fb.CoreFeedback, "_profile", perfil)

    def handler(request):
        if request.url.path == "/v1/school-jobs":
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        data = json.loads(request.content)
        return httpx.Response(
            200, json={"profile_id": str(pid), "vacancy_id": str(vid), **data}
        )

    core = fb.CoreFeedback(
        db_session,
        client_factory=lambda: httpx.AsyncClient(
            base_url="http://core.test/v1", transport=httpx.MockTransport(handler)
        ),
    )

    assert await core.submit_feedback(uuid.uuid4(), str(vid), "thumbs_up")
    assert str(pid) not in core_client._feed_cache, (
        "el feed cacheado sobrevivió al ACK del feedback"
    )


async def test_un_evento_implicito_no_invalida_el_recorrido_cacheado(
    db_session, monkeypatch
):
    """R14: el feedback implícito sólo inserta en `profile_vacancy_events`; no
    toca `profile_vacancy_state`, que es lo que cubre la versión del feed, ni
    el reloj de intención explícita (`jobhunt_core/feedback.py`). Vaciar la
    caché y avisar al otro worker por cada «opened» forzaba recorridos en
    balde. El explícito SÍ invalida (caso de arriba)."""
    import json
    from unittest.mock import AsyncMock

    import httpx

    from services.matching import cache_bus
    from services.matching import feedback as fb

    pid = uuid.uuid4()
    vid = uuid.uuid4()
    core_client._feed_cache[str(pid)] = ("v1", [_item(0)], 1)
    aviso = AsyncMock()
    monkeypatch.setattr(cache_bus, "publicar", aviso)

    async def perfil(self, user_id):
        return pid

    monkeypatch.setattr(fb.CoreFeedback, "_profile", perfil)

    def handler(request):
        if request.url.path == "/v1/school-jobs":
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        data = json.loads(request.content)
        return httpx.Response(
            200, json={"profile_id": str(pid), "vacancy_id": str(vid), **data}
        )

    core = fb.CoreFeedback(
        db_session,
        client_factory=lambda: httpx.AsyncClient(
            base_url="http://core.test/v1", transport=httpx.MockTransport(handler)
        ),
    )

    assert await core.record_implicit_feedback(uuid.uuid4(), str(vid), "opened")
    assert str(pid) in core_client._feed_cache, "un evento implícito vació la caché"
    aviso.assert_not_awaited()


async def test_borrar_la_cache_mientras_se_recorre_no_deja_entrada_vieja():
    """Carrera: `clear_feed_cache(pid)` entre la última página y
    `_remember_feed`. La entrada purgada no debe reaparecer."""
    pid = uuid.uuid4()
    m = _matching(_Cliente(_paginas(2, 10, 20)))
    original = type(m)._remember_feed

    def borrar_y_recordar(self, *args, **kwargs):
        # La guarda de `_fetch_page` cubre un borrado DURANTE la petición;
        # la ventana real es después de la última página y antes de guardar.
        core_client.clear_feed_cache(pid)
        return original(self, *args, **kwargs)

    type(m)._remember_feed = borrar_y_recordar
    try:
        await m._fetch_full_feed(pid)
    finally:
        type(m)._remember_feed = original
    assert str(pid) not in core_client._feed_cache, "la entrada purgada reapareció"


async def test_el_total_de_la_version_debe_cuadrar_con_la_primera_pagina(caplog):
    """El endpoint de versión ya cuenta: si su total no coincide con el de la
    primera página, algo cambió entre las dos lecturas y no se cachea."""
    import logging

    class _ClienteTotalDistinto(_Cliente):
        def _total(self):
            return 21  # la versión dice 21; las páginas traen total=20

    m = _matching(_ClienteTotalDistinto(_paginas(2, 10, 20)))
    with caplog.at_level(logging.WARNING, logger="services.matching.core_client"):
        items, total = await m._fetch_full_feed(uuid.uuid4())
    assert (len(items), total) == (20, 20), (
        "el recorrido se sirve igual; sólo no se cachea"
    )
    assert core_client._feed_cache == {}


# --- A-03: el sello de "verificado" se gana, no se regala ------------------


def test_un_recorrido_que_NO_cuadra_no_queda_sellado(monkeypatch):
    """`_feed_verified_at` es el ÚNICO criterio de frescura del atajo por
    categoría, así que sellar sin haber confirmado sirve un recorrido rancio.

    El caso que NO es hipotético: `len(items) != total`. El feed no excluye
    vacantes sin canónica a propósito mientras recuento y versión sí, de modo
    que la discrepancia es el régimen esperado y `_remember_feed` declina.
    """
    from services.matching import core_client

    monkeypatch.setitem(core_client._feed_cache, "p1", ("v-vieja", [], 0))
    monkeypatch.setitem(core_client._feed_verified_at, "p1", 0.0)

    cliente = core_client.CoreMatching.__new__(core_client.CoreMatching)
    cliente._remember_feed("p1", "v-nueva", [{"x": 1}], 99)

    assert core_client._feed_verified_at["p1"] == 0.0, (
        "un recorrido que no cuadra no puede quedar sellado como fresco"
    )
    assert core_client._feed_cache["p1"][0] == "v-vieja", "ni sobrescribir la entrada"


@pytest.mark.asyncio
async def test_warm_feed_NO_sella_por_su_cuenta(monkeypatch):
    """Esto es lo que estaba roto: `warm_feed` refrescaba el sello por el mero
    hecho de que existiera una entrada en `_feed_cache`, no por haberla
    confirmado. Con el calentador cada 60 s el sello se renovaba
    indefinidamente sobre una entrada VIEJA.

    Control negativo: devolviendo las tres líneas a `warm_feed`, este caso
    encuentra el sello puesto.
    """
    from services.matching import core_client

    monkeypatch.setattr(core_client, "_feed_cache", {"p1": ("v-vieja", [], 0)})
    monkeypatch.setattr(core_client, "_feed_verified_at", {"p1": 0.0})
    monkeypatch.setattr(
        core_client, "resolve_core_profile_id", _AsyncRetorna("p1"), raising=False
    )

    cliente = core_client.CoreMatching.__new__(core_client.CoreMatching)
    cliente._db = object()
    cliente._client_factory = object()
    # El recorrido ocurre pero no confirma nada: `_remember_feed` no se llama.
    cliente._fetch_full_feed = _AsyncRetorna(([], 0))

    await cliente.warm_feed(uuid.uuid4())

    assert core_client._feed_verified_at["p1"] == 0.0, (
        "calentar no es confirmar: el sello no se toca aquí"
    )


class _AsyncRetorna:
    """Corrutina de pega que devuelve siempre lo mismo."""

    def __init__(self, valor):
        self._valor = valor

    async def __call__(self, *a, **k):
        return self._valor


def test_un_recorrido_CONFIRMADO_si_queda_sellado(monkeypatch):
    """La contraparte, que impide pasarse de celoso: si el recorrido cuadra, el
    atajo por categoría tiene que poder usarlo o la optimización se apaga."""
    from services.matching import core_client

    monkeypatch.setattr(core_client, "_feed_cache", {})
    monkeypatch.setattr(core_client, "_feed_verified_at", {})

    cliente = core_client.CoreMatching.__new__(core_client.CoreMatching)
    items = [{"vacancy": {"job_category": "A"}}]
    cliente._remember_feed("p1", "v1", items, len(items))

    assert core_client._feed_cache["p1"][0] == "v1"
    assert core_client._feed_verified_at["p1"] > 0, "debe quedar sellado"


async def test_una_coincidencia_de_version_renueva_el_sello(monkeypatch):
    """F7: la versión declarada que coincide con la cacheada ES una
    confirmación, igual que la de `_remember_feed`. Sin sellarla, el atajo por
    categoría caducaba a los 2 intervalos del calentador aunque cada pasada
    confirmase la versión, y `/match/results?category=X` volvía al core."""
    monkeypatch.setattr(core_client, "_feed_verified_at", {})
    cliente = _Cliente(_paginas(1, 3, 3))
    m = _matching(cliente)
    pid = uuid.uuid4()
    await m._fetch_full_feed(pid)  # recorrido completo, confirmado y sellado
    # Pasado el plazo de frescura. No vale 0.0: `time.monotonic()` cuenta desde
    # el arranque, y en un runner de CI recién arrancado 0.0 aún es «fresco».
    caducado = time.monotonic() - 10**6
    core_client._feed_verified_at[str(pid)] = caducado
    assert not core_client._warm_cache_is_fresh(caducado)

    await m._fetch_full_feed(pid)  # la versión coincide: sale de caché

    assert cliente.peticiones_pagina == 1
    assert core_client._warm_cache_is_fresh(core_client._feed_verified_at[str(pid)]), (
        "la coincidencia de versión no renovó el sello del atajo por categoría"
    )


class _ClienteInvalidado(_Cliente):
    """Invalida el perfil mientras viaja la página `en`, `veces` seguidas."""

    def __init__(self, paginas, pid, en, veces):
        super().__init__(paginas)
        self.pid, self.en, self.veces = pid, en, veces

    async def get(self, url, params=None, headers=None):
        resp = await super().get(url, params=params, headers=headers)
        if not url.endswith("/version") and self.peticiones_pagina >= self.en:
            if self.veces:
                self.veces -= 1
                core_client.clear_feed_cache(self.pid)
        return resp


async def test_una_invalidacion_a_mitad_repite_la_pagina_y_no_se_cachea():
    """R-21: un «me interesa» con el recorrido en vuelo daba un 503. Se repite
    la página, pero lo recorrido no pasa por confirmado."""
    pid = uuid.uuid4()
    cliente = _ClienteInvalidado(_paginas(3, 10, 30), pid, en=2, veces=1)

    items, total = await _matching(cliente)._fetch_full_feed(pid)

    assert (len(items), total) == (30, 30)
    assert cliente.peticiones_pagina == 4
    assert str(pid) not in core_client._feed_cache
    assert str(pid) not in core_client._feed_verified_at


async def test_dos_invalidaciones_seguidas_de_la_misma_pagina_fallan():
    """El reintento es UNO: no se persigue a un perfil que no para de cambiar."""
    pid = uuid.uuid4()
    cliente = _ClienteInvalidado(_paginas(3, 10, 30), pid, en=2, veces=2)
    with pytest.raises(core_client.CoreUnavailableError, match="invalidated"):
        await _matching(cliente)._fetch_full_feed(pid)
    assert cliente.peticiones_pagina == 3
