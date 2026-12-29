"""Cliente HTTP de la cosecha: sólo habla con direcciones públicas.

Las URLs que se piden salen en parte del propio portal (sitemaps, enlaces de
detalle, redirecciones). httpx ejecuta el hook de petición en CADA salto, así
que un único cliente cubre a todos los productores, sigan redirecciones o no.
"""

import asyncio
import ipaddress
import socket

import httpx

from jobhunt_core.harvest.provider import ProviderResponseError


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return (getattr(ip, "ipv4_mapped", None) or ip).is_global


async def _refuse_internal_host(request: httpx.Request) -> None:
    # yagni: resuelve y comprueba ANTES de conectar, y httpx vuelve a resolver al
    # conectar: un DNS que cambie de respuesta entre las dos (rebinding) pasa.
    # Cerrarlo exige un transporte que conecte a la IP ya comprobada.
    host = request.url.host
    try:
        found = await asyncio.get_running_loop().getaddrinfo(
            host, None, type=socket.SOCK_STREAM
        )
    except OSError:
        return  # no resuelve: la petición falla sola, con el error de httpx
    if not all(_is_public(sockaddr[0]) for *_rest, sockaddr in found):
        raise ProviderResponseError(f"petición a un destino interno rechazada: {host}")


def harvest_client(**kwargs) -> httpx.AsyncClient:
    return httpx.AsyncClient(event_hooks={"request": [_refuse_internal_host]}, **kwargs)
