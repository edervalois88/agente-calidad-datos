"""Generación de SQL a partir de una intención ya validada.

Todo el SQL que sale de aquí se arma con texto declarado en `semantica.py` más
marcadores de parámetro. Los valores que vinieron del modelo o del usuario
**nunca** se concatenan a la consulta: viajan aparte, como parámetros de la
ejecución.

Esa separación es la defensa real contra inyección. No depende de escapar
comillas ni de detectar patrones sospechosos: el valor no puede convertirse en
sintaxis porque nunca pasa por el analizador como texto de la consulta.
"""

from __future__ import annotations

from typing import Any

from agente.intencion import Intencion
from agente.semantica import DIMENSIONES, FROM_ESTRELLA, METRICAS, OPERADORES


def construir(intencion: Intencion) -> tuple[str, list[Any]]:
    """Devuelve el SQL con marcadores y la lista de parámetros, en ese orden."""
    metrica = METRICAS[intencion.metrica]
    parametros: list[Any] = []

    seleccion = [
        f"{DIMENSIONES[d].expresion} as {d}" for d in intencion.dimensiones
    ]
    seleccion.append(f"{metrica.expresion} as {metrica.nombre}")

    condiciones: list[str] = []

    # El recorte propio de la métrica se aplica siempre y no es negociable por
    # quien pregunta: es parte de la definición, no un filtro del usuario. Si
    # se pudiera quitar, "inflación promedio" dejaría de significar lo mismo
    # entre dos consultas y volveríamos al problema que la capa resuelve.
    if metrica.filtro_indicador:
        condiciones.append("i.indicador_codigo = ?")
        parametros.append(metrica.filtro_indicador)

    for filtro in intencion.filtros:
        expresion = DIMENSIONES[filtro.dimension].expresion
        operador = OPERADORES[filtro.operador]

        if filtro.operador == "en":
            marcadores = ", ".join("?" for _ in filtro.valores)
            condiciones.append(f"{expresion} in ({marcadores})")
            parametros.extend(filtro.valores)
        elif filtro.operador == "entre":
            condiciones.append(f"{expresion} between ? and ?")
            parametros.extend(filtro.valores)
        else:
            condiciones.append(f"{expresion} {operador} ?")
            parametros.append(filtro.valores[0])

    partes = ["select", "    " + ",\n    ".join(seleccion), FROM_ESTRELLA]

    if condiciones:
        partes.append("where " + "\n  and ".join(condiciones))

    if intencion.dimensiones:
        agrupacion = ", ".join(DIMENSIONES[d].expresion for d in intencion.dimensiones)
        partes.append(f"group by {agrupacion}")
        sentido = "desc" if intencion.orden_descendente else "asc"
        # Se ordena por la métrica cuando hay agrupamiento: es lo que se quiere
        # casi siempre —el mayor primero— y hace la respuesta legible sin que
        # el modelo tenga que pedirlo.
        partes.append(f"order by {metrica.nombre} {sentido}")

    partes.append(f"limit {int(intencion.limite)}")

    return "\n".join(partes), parametros
