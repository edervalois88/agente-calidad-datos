"""Contrato de la intención de consulta y su validación.

El modelo no devuelve SQL ni prosa: devuelve una intención estructurada —qué
métrica, por qué dimensiones, con qué filtros— y esa intención se valida contra
la capa semántica antes de que nada toque el warehouse.

La validación es la frontera. Todo lo que no esté declarado se rechaza aquí:
una métrica inventada, una dimensión que no existe, un operador fuera de la
lista, un valor del tipo equivocado. Un rechazo no es un error del sistema, es
el sistema funcionando — y se convierte en abstención, no en una respuesta
aproximada.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agente.semantica import DIMENSIONES, METRICAS, OPERADORES

LIMITE_MAXIMO = 500
LIMITE_POR_DEFECTO = 50
MAX_DIMENSIONES = 3


class IntencionError(ValueError):
    """La intención no cumple el contrato de la capa semántica."""


@dataclass(frozen=True)
class Filtro:
    dimension: str
    operador: str
    valores: tuple[Any, ...]


@dataclass(frozen=True)
class Intencion:
    metrica: str
    dimensiones: tuple[str, ...] = ()
    filtros: tuple[Filtro, ...] = ()
    orden_descendente: bool = True
    limite: int = LIMITE_POR_DEFECTO


def _lista(bruto: dict, campo: str) -> list:
    valor = bruto.get(campo) or []
    if not isinstance(valor, list):
        raise IntencionError(f"'{campo}' debe ser una lista, llegó {type(valor).__name__}.")
    return valor


def _validar_valores(dimension: str, operador: str, valores: list) -> tuple[Any, ...]:
    if not valores:
        raise IntencionError(f"El filtro sobre '{dimension}' no trae valores.")

    esperados = {"entre": 2}.get(operador)
    if esperados and len(valores) != esperados:
        raise IntencionError(
            f"El operador 'entre' sobre '{dimension}' requiere exactamente 2 valores, "
            f"llegaron {len(valores)}."
        )
    if operador not in ("en", "entre") and len(valores) != 1:
        raise IntencionError(
            f"El operador '{operador}' sobre '{dimension}' admite un solo valor."
        )

    tipo = DIMENSIONES[dimension].tipo
    limpios: list[Any] = []
    for valor in valores:
        if tipo == "entero":
            # `bool` es subclase de `int` en Python y colarse aquí produciría
            # un filtro sin sentido; se descarta explícitamente.
            if isinstance(valor, bool) or not isinstance(valor, int):
                raise IntencionError(
                    f"La dimensión '{dimension}' espera enteros, llegó {valor!r}."
                )
        elif not isinstance(valor, str) or not valor.strip():
            raise IntencionError(
                f"La dimensión '{dimension}' espera texto no vacío, llegó {valor!r}."
            )
        limpios.append(valor.strip() if isinstance(valor, str) else valor)
    return tuple(limpios)


def validar(bruto: Any) -> Intencion:
    """Convierte la respuesta cruda del proveedor en una intención válida."""
    if not isinstance(bruto, dict):
        raise IntencionError(f"La intención debe ser un objeto, llegó {type(bruto).__name__}.")

    metrica = bruto.get("metrica")
    if not isinstance(metrica, str) or metrica not in METRICAS:
        # Señal de alucinación: el modelo solo vio el catálogo declarado.
        raise IntencionError(f"Métrica desconocida: {metrica!r}.")

    dimensiones: list[str] = []
    for dim in _lista(bruto, "dimensiones"):
        if not isinstance(dim, str) or dim not in DIMENSIONES:
            raise IntencionError(f"Dimensión desconocida: {dim!r}.")
        if dim not in dimensiones:
            dimensiones.append(dim)

    if len(dimensiones) > MAX_DIMENSIONES:
        # Un agrupamiento por cinco ejes no responde una pregunta de negocio,
        # devuelve un volcado que nadie lee y que además es caro de calcular.
        raise IntencionError(
            f"Demasiadas dimensiones ({len(dimensiones)}); el máximo es {MAX_DIMENSIONES}."
        )

    filtros: list[Filtro] = []
    for bruto_filtro in _lista(bruto, "filtros"):
        if not isinstance(bruto_filtro, dict):
            raise IntencionError("Cada filtro debe ser un objeto.")

        dimension = bruto_filtro.get("dimension")
        if not isinstance(dimension, str) or dimension not in DIMENSIONES:
            raise IntencionError(f"Filtro sobre dimensión desconocida: {dimension!r}.")

        operador = bruto_filtro.get("operador")
        if not isinstance(operador, str) or operador not in OPERADORES:
            raise IntencionError(f"Operador desconocido: {operador!r}.")

        valores = _validar_valores(dimension, operador, _lista(bruto_filtro, "valores"))
        filtros.append(Filtro(dimension, operador, valores))

    limite = bruto.get("limite", LIMITE_POR_DEFECTO)
    if isinstance(limite, bool) or not isinstance(limite, int) or limite < 1:
        raise IntencionError(f"El límite debe ser un entero positivo, llegó {limite!r}.")
    limite = min(limite, LIMITE_MAXIMO)

    return Intencion(
        metrica=metrica,
        dimensiones=tuple(dimensiones),
        filtros=tuple(filtros),
        orden_descendente=bool(bruto.get("orden_descendente", True)),
        limite=limite,
    )
