"""
Filtro "desde / hasta" de los listados (cobros de caja y pedidos).

Los dos listados aceptan `?desde=AAAA-MM-DD&hasta=AAAA-MM-DD`, cualquiera de
los dos opcional y ambos inclusive: `hasta=2026-12-14` incluye todo el 14.
El día se corta en la hora de Asunción (`TIME_ZONE`), no en UTC: la base
guarda UTC y un cobro de las 22:00 del 13 es, en UTC, del 14 a la 01:00.
Con `USE_TZ=True`, el lookup `__date` ya convierte a la zona actual.

Una fecha mal escrita es un 400 y no se ignora: ignorarla mostraría la lista
sin filtrar y la cajera creería que está viendo un solo día.
"""
from datetime import date


class FechaInvalida(ValueError):
    """El mensaje es para mostrarlo tal cual en pantalla."""


def _leer(query_params, clave):
    texto = (query_params.get(clave) or '').strip()
    if not texto:
        return None
    try:
        return date.fromisoformat(texto)
    except ValueError:
        raise FechaInvalida(
            f"La fecha '{clave}' no es válida ({texto}). Formato: AAAA-MM-DD.")


def rango_de_fechas(query_params):
    """(desde, hasta) como `date` o None. Lanza FechaInvalida."""
    desde = _leer(query_params, 'desde')
    hasta = _leer(query_params, 'hasta')
    if desde and hasta and desde > hasta:
        raise FechaInvalida("La fecha 'desde' es posterior a 'hasta'.")
    return desde, hasta


def filtrar_por_fecha(qs, campo, query_params):
    """Aplica `?desde=` / `?hasta=` sobre el DateTimeField `campo`."""
    desde, hasta = rango_de_fechas(query_params)
    if desde:
        qs = qs.filter(**{f'{campo}__date__gte': desde})
    if hasta:
        qs = qs.filter(**{f'{campo}__date__lte': hasta})
    return qs
