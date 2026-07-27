"""Contrato de salida del agente y su validación.

El agente no devuelve prosa: devuelve objetos que cumplen este esquema o la
corrida falla. Esa es la diferencia entre un asistente y un componente de un
pipeline — un componente tiene un contrato verificable.

La validación es estricta a propósito. Un hallazgo con severidad inventada o
una tabla que no existe es un síntoma de alucinación, y conviene que reviente
en la frontera y no tres pasos más adelante.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SEVERIDADES = ("critica", "alta", "media", "baja")

TIPOS_ANOMALIA = (
    "nulos_inesperados",
    "cardinalidad_sospechosa",
    "rango_fuera_de_dominio",
    "tabla_vacia",
    "cobertura_insuficiente",
    "duplicados",
)


class ContratoError(ValueError):
    """La salida del agente no cumple el contrato."""


@dataclass(frozen=True)
class Hallazgo:
    """Una anomalía detectada, con su remediación propuesta."""

    tabla: str
    columna: str | None
    tipo: str
    severidad: str
    descripcion: str
    # SQL de verificación: debe devolver cero filas cuando el dato está sano.
    # Es la misma convención que una prueba singular de dbt, para que la
    # propuesta se pueda pegar en el proyecto sin traducirla.
    sql_verificacion: str
    prueba_dbt_sugerida: str

    def clave(self) -> tuple[str, str | None, str]:
        return (self.tabla, self.columna, self.tipo)


def _texto(bruto: dict, campo: str, obligatorio: bool = True) -> str | None:
    valor = bruto.get(campo)
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        if obligatorio:
            raise ContratoError(f"Falta el campo obligatorio '{campo}'.")
        return None
    if not isinstance(valor, str):
        raise ContratoError(f"El campo '{campo}' debe ser texto, llegó {type(valor).__name__}.")
    return valor.strip()


def validar_hallazgo(bruto: Any, tablas_conocidas: set[str]) -> Hallazgo:
    if not isinstance(bruto, dict):
        raise ContratoError(f"Cada hallazgo debe ser un objeto, llegó {type(bruto).__name__}.")

    tabla = _texto(bruto, "tabla")
    if tabla not in tablas_conocidas:
        # Señal de alucinación: el agente solo vio estas tablas en el perfil.
        raise ContratoError(f"La tabla '{tabla}' no está en el perfil entregado al agente.")

    tipo = _texto(bruto, "tipo")
    if tipo not in TIPOS_ANOMALIA:
        raise ContratoError(f"Tipo de anomalía desconocido: '{tipo}'.")

    severidad = _texto(bruto, "severidad")
    if severidad not in SEVERIDADES:
        raise ContratoError(f"Severidad desconocida: '{severidad}'.")

    return Hallazgo(
        tabla=tabla,
        columna=_texto(bruto, "columna", obligatorio=False),
        tipo=tipo,
        severidad=severidad,
        descripcion=_texto(bruto, "descripcion"),
        sql_verificacion=_texto(bruto, "sql_verificacion"),
        prueba_dbt_sugerida=_texto(bruto, "prueba_dbt_sugerida"),
    )


def validar_respuesta(bruto: Any, tablas_conocidas: set[str]) -> list[Hallazgo]:
    """Valida la respuesta completa. Cero hallazgos es una respuesta válida."""
    if isinstance(bruto, dict):
        bruto = bruto.get("hallazgos", [])
    if not isinstance(bruto, list):
        raise ContratoError("La respuesta debe ser una lista de hallazgos.")

    hallazgos = [validar_hallazgo(item, tablas_conocidas) for item in bruto]

    # Deduplicación por (tabla, columna, tipo): un modelo que repite el mismo
    # hallazgo con otras palabras inflaría el conteo y falsearía las métricas.
    vistos: dict[tuple, Hallazgo] = {}
    for hallazgo in hallazgos:
        vistos.setdefault(hallazgo.clave(), hallazgo)
    return list(vistos.values())
