"""Contrato de `fetch_new` sobre TODO el registro de productores (#36, A-04..A-07).

La auditoría del 2026-11-02 encontró el mismo defecto en cuatro sitios: cada
productor decidía a su manera qué es un bloqueo, un fallo y un barrido completo,
y se arreglaba productor a productor. Este test recorre el registro, así que
el productor 42 lo cumple o el CI lo dice.

Lo que se puede probar sin conocer el formato de cada portal es la respuesta a
un portal que nos lo NIEGA TODO:

- 403/429/503 en cada petición: el bloqueo tiene que llegar al kill-switch —o
  sube como excepción de la que `blocking_status` lee el estatus, o vuelve un
  `FetchResult` con `blocked_with`—. Nunca una cosecha vacía en verde.
- 500 en cada petición: o sube, o vuelve como parcial CON `error`.
- Y cualquier `FetchResult` respeta las invariantes de `harvest/types.py`.

El bloqueo a partir de la página 2 (A-07) depende del formato de cada portal y
sigue en los tests de cada productor.
"""

import asyncio
import importlib

import httpx
import pytest

from jobhunt_core.config import settings
from jobhunt_core.harvest.provider import ProviderConfigError, blocking_status
from jobhunt_core.harvest.providers import _PROVIDERS

# Productores sin `provision_<fuente>.py` que no aceptan un scope vacío.
SCOPE_PARAMS: dict[str, dict] = {"nav_arbeidsplassen": {"remote": "Kun hjemmekontor"}}

# Credenciales de mentira: sin ellas adzuna y jsearch se niegan antes de pedir.
FAKE_CREDENTIALS = {
    "CORE_ADZUNA_APP_ID": "contract-id",
    "CORE_ADZUNA_APP_KEY": "contract-key",
    "CORE_JSEARCH_RAPIDAPI_KEY": "contract-key",
}


def _params(name: str) -> dict:
    """El primer scope que provisiona producción; si no hay provisionador, el
    de SCOPE_PARAMS o un scope vacío."""
    try:
        module = importlib.import_module(f"jobhunt_core.provision_{name}")
    except ModuleNotFoundError:
        return SCOPE_PARAMS.get(name, {})
    return dict(module.SCOPE_PARAMS[0])


# Productores que rechazan la configuración ANTES de pedir nada (p. ej. sin
# credencial). Explícito a propósito: uno nuevo que se salte el contrato así
# tiene que aparecer aquí, en un diff, y no en silencio.
REJECTS_CONFIG_BEFORE_ANY_REQUEST: frozenset[str] = frozenset()


def _sweep(name: str, status: int, monkeypatch):
    async def no_wait(*_args, **_kwargs):
        return None

    # Pausas de cortesía y esperas de reintento: el contrato no depende de ellas.
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    for key, value in FAKE_CREDENTIALS.items():
        monkeypatch.setattr(settings, key, value)
    requests: list[httpx.Request] = []

    def deny(request):
        requests.append(request)
        return httpx.Response(status, text="denied")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(deny)) as http:
            return await _PROVIDERS[name].fetch_new(_params(name), None, http)

    try:
        return asyncio.run(run()), None, requests
    except Exception as exc:  # noqa: BLE001 — clasificarla ES el contrato
        return None, exc, requests


def _assert_invariants(result):
    if result.error is not None:
        assert result.complete is False, "error ⇒ complete=False"
    if result.blocked_with is not None:
        assert result.error is not None, "blocked_with ⇒ error"
    if result.exhaustive:
        assert result.complete, "exhaustive ⇒ complete"


def _skip_if_config_rejected(name, exc, requests):
    if isinstance(exc, ProviderConfigError) and not requests:
        assert name in REJECTS_CONFIG_BEFORE_ANY_REQUEST, (
            f"{name} rechaza un scope vacío sin pedir nada: añade sus "
            f"parámetros a SCOPE_PARAMS ({exc})"
        )
        pytest.skip(f"{name}: configuración rechazada antes de pedir")


@pytest.mark.parametrize("status", [403, 429, 503])
@pytest.mark.parametrize("name", sorted(_PROVIDERS))
def test_a_block_reaches_the_kill_switch(name, status, monkeypatch):
    result, exc, requests = _sweep(name, status, monkeypatch)
    _skip_if_config_rejected(name, exc, requests)
    assert requests, f"{name} no hizo ninguna petición"

    if exc is not None:
        assert blocking_status(exc) == status, (
            f"{name} sube {type(exc).__name__} sin el {status} en la cadena: "
            "el kill-switch no lo verá"
        )
        return
    _assert_invariants(result)
    assert result.blocked_with == status, (
        f"{name} devuelve {status} en todo como "
        f"(complete={result.complete}, error={result.error!r}, "
        f"blocked_with={result.blocked_with}, listings={len(result.listings)})"
    )


@pytest.mark.parametrize("name", sorted(_PROVIDERS))
def test_a_server_error_is_never_a_green_sweep(name, monkeypatch):
    result, exc, requests = _sweep(name, 500, monkeypatch)
    _skip_if_config_rejected(name, exc, requests)
    assert requests, f"{name} no hizo ninguna petición"

    if exc is not None:
        return
    _assert_invariants(result)
    assert result.error is not None and result.complete is False, (
        f"{name} devuelve 500 en todo como cosecha sana "
        f"(complete={result.complete}, listings={len(result.listings)})"
    )


def test_the_contract_covers_the_whole_registry():
    """El número sólo sirve para ver en un diff que el registro cambió."""
    assert len(_PROVIDERS) == 41
