"""Autoservicio de datos: pregunta en lenguaje natural sobre marts validados.

El recorrido completo, y cada paso puede terminar en abstención:

    pregunta -> intención estructurada -> validación contra la capa semántica
             -> SQL parametrizado -> guardas -> ejecución en solo lectura
             -> respuesta CON el SQL como evidencia

Dos decisiones sostienen todo lo demás:

**El modelo no escribe SQL.** Elige entre métricas y dimensiones declaradas, y
el código construye la consulta. Por eso no puede inventar una columna, cambiar
el grano ni inyectar nada.

**Se consulta la estrella, no las tablas crudas.** El autoservicio es confiable
porque lo que se agrega ya pasó por el modelado: el grano está declarado, la
métrica tiene una sola definición y las dimensiones respetan su historización.
Un texto-a-SQL suelto sobre el esquema crudo devuelve números plausibles y
equivocados, que es la peor combinación posible.

Y una regla de honestidad: **la respuesta siempre muestra el SQL**. Quien decide
puede verificar en vez de creer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from agente import sql as generador
from agente.guardas import revisar_ejecucion, revisar_estatico, revisar_pregunta
from agente.intencion import Intencion, IntencionError, validar
from agente.semantica import METRICAS

LIMITE_FILAS_RESPUESTA = 200


@dataclass
class Respuesta:
    """Resultado de una pregunta. `abstenida` es un desenlace válido, no un fallo."""

    pregunta: str
    abstenida: bool
    motivo: str
    intencion: Intencion | None = None
    sql: str | None = None
    parametros: list[Any] = field(default_factory=list)
    columnas: tuple[str, ...] = ()
    filas: list[tuple] = field(default_factory=list)

    @property
    def sql_evidencia(self) -> str:
        """El SQL con los valores incrustados, solo para mostrarlo a un humano.

        No se ejecuta nunca: la ejecución usa parámetros. Existe porque un SQL
        lleno de signos de interrogación no le sirve a quien quiere verificar
        de dónde salió el número.
        """
        if not self.sql:
            return ""
        texto = self.sql
        for valor in self.parametros:
            literal = f"'{valor}'" if isinstance(valor, str) else str(valor)
            texto = texto.replace("?", literal, 1)
        return texto


def _abstener(pregunta: str, motivo: str) -> Respuesta:
    return Respuesta(pregunta=pregunta, abstenida=True, motivo=motivo)


def responder(pregunta: str, proveedor, ruta_db: Path) -> Respuesta:
    """Responde una pregunta de negocio, o se abstiene explicando por qué."""
    # 0. Guarda de entrada. Va antes que todo lo demás porque su propósito no
    #    es impedir la explotación —la capa semántica ya la impide— sino dejar
    #    constancia del intento en vez de absorberlo callando.
    entrada = revisar_pregunta(pregunta)
    if not entrada.aprobado:
        return _abstener(pregunta, entrada.motivo)

    # 1. Interpretación. El proveedor devuelve una intención cruda, o None si
    #    no reconoce la pregunta dentro del catálogo.
    bruto = proveedor.interpretar(pregunta)
    if bruto is None:
        return _abstener(
            pregunta,
            "La pregunta no corresponde a ninguna métrica del catálogo. "
            "Reformúlala o pide que se agregue la métrica.",
        )

    # 2. Validación contra la capa semántica. Aquí mueren las alucinaciones:
    #    una métrica que no existe no llega a convertirse en SQL.
    try:
        intencion = validar(bruto)
    except IntencionError as error:
        return _abstener(pregunta, f"La interpretación no es válida: {error}")

    # 3. Construcción determinista del SQL.
    consulta, parametros = generador.construir(intencion)

    # 4. Guardas. Redundantes por diseño: el SQL lo generó el código y no
    #    debería poder violarlas. Se corren igual porque una defensa que solo
    #    sirve cuando todo lo demás funciona no es una defensa.
    estatico = revisar_estatico(consulta)
    if not estatico.aprobado:
        return _abstener(pregunta, f"El SQL generado no pasó la guarda estática: {estatico.motivo}")

    ejecucion = revisar_ejecucion(consulta, ruta_db, parametros=parametros)
    if not ejecucion.aprobado:
        return _abstener(pregunta, f"El SQL generado no se ejecuta: {ejecucion.motivo}")

    # 5. Ejecución real, en una conexión de solo lectura. Es garantía del motor
    #    y no una lista de patrones prohibidos.
    conexion = duckdb.connect(str(ruta_db), read_only=True)
    try:
        cursor = conexion.execute(consulta, parametros)
        columnas = tuple(descripcion[0] for descripcion in cursor.description or ())
        filas = cursor.fetchmany(LIMITE_FILAS_RESPUESTA)
    except duckdb.Error as error:
        return _abstener(pregunta, f"Falló la ejecución: {error}")
    finally:
        conexion.close()

    # 6. Evidencia obligatoria. Una agregación sin filas no es un cero: es una
    #    pregunta cuyo recorte no encontró datos, y decir "cero" sería inventar
    #    un resultado donde no hay observación.
    if not filas or all(fila[-1] is None for fila in filas):
        return _abstener(
            pregunta,
            "La consulta es válida pero no encontró observaciones para ese recorte.",
        )

    return Respuesta(
        pregunta=pregunta,
        abstenida=False,
        motivo=(
            f"Respondida con la métrica '{intencion.metrica}' "
            f"({METRICAS[intencion.metrica].unidad})."
        ),
        intencion=intencion,
        sql=consulta,
        parametros=parametros,
        columnas=columnas,
        filas=list(filas),
    )
