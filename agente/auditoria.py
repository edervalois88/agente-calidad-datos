"""Orquestación de la auditoría: perfilar, consultar al agente, verificar.

El agente propone; las guardas disponen. Un hallazgo solo llega al reporte si
cumple el contrato y su SQL se ejecuta contra el esquema real. Los descartados
no se ocultan: se reportan aparte, porque la tasa de descarte es la métrica que
dice si el agente está alucinando.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from agente.contrato import ContratoError, Hallazgo, validar_respuesta
from agente.guardas import Veredicto, revisar_ejecucion
from agente.perfilado import a_dict, perfilar
from agente.proveedores import Proveedor


@dataclass
class Descartado:
    motivo: str
    detalle: str


@dataclass
class Auditoria:
    proveedor: str
    tablas_perfiladas: int
    confirmados: list[Hallazgo] = field(default_factory=list)
    descartados: list[Descartado] = field(default_factory=list)

    @property
    def tasa_descarte(self) -> float:
        """Proporción de propuestas que no sobrevivieron a la verificación.

        Es el indicador de salud del agente. Una tasa que sube entre corridas
        avisa de degradación antes de que un humano note hallazgos raros.
        """
        total = len(self.confirmados) + len(self.descartados)
        return 0.0 if total == 0 else round(len(self.descartados) / total, 4)


def auditar(ruta_db: Path, proveedor: Proveedor) -> Auditoria:
    perfiles = perfilar(ruta_db)
    perfil_serializable = a_dict(perfiles)
    conocidas = {p.ruta for p in perfiles}

    resultado = Auditoria(proveedor=proveedor.nombre, tablas_perfiladas=len(perfiles))

    try:
        bruto = proveedor.analizar(perfil_serializable)
        propuestas = validar_respuesta(bruto, conocidas)
    except ContratoError as error:
        # Una respuesta que no cumple el contrato no se intenta rescatar: se
        # registra como descarte completo y la corrida sigue siendo legible.
        resultado.descartados.append(Descartado("contrato", str(error)))
        return resultado

    for propuesta in propuestas:
        veredicto: Veredicto = revisar_ejecucion(propuesta.sql_verificacion, ruta_db)
        if not veredicto.aprobado:
            resultado.descartados.append(
                Descartado("guarda", f"{propuesta.tabla}/{propuesta.tipo}: {veredicto.motivo}")
            )
            continue

        if veredicto.filas_devueltas == 0:
            # El SQL corre pero no encuentra el problema que describe: la
            # anomalía no existe en los datos. Es alucinación con buena
            # sintaxis, el modo de falla más difícil de ver a simple vista.
            resultado.descartados.append(
                Descartado(
                    "sin_evidencia",
                    f"{propuesta.tabla}/{propuesta.tipo}: la verificación devuelve cero filas.",
                )
            )
            continue

        resultado.confirmados.append(propuesta)

    return resultado
