"""Capa semántica: la definición única de cada métrica y cada dimensión.

Esta es la pieza que hace confiable el autoservicio. El problema que resuelve
no es técnico sino organizacional: dos áreas reportan cifras distintas del
mismo indicador porque cada una lo calculó a su manera. Mientras la definición
viva en el tablero, hay tantas verdades como tableros.

Aquí la definición vive una sola vez. Todo lo que consulte el warehouse
—un tablero, un agente, una hoja de cálculo— pasa por estas expresiones.

Consecuencia de diseño, y es la decisión central del módulo: el modelo de
lenguaje **no escribe SQL**. Elige entre las métricas y dimensiones declaradas
abajo, y el SQL lo genera el código a partir de esa elección. Un modelo que no
escribe SQL no puede inventar una columna, no puede cambiar el grano y no puede
inyectar nada.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Alias de las tablas de la estrella. El hecho y sus dimensiones conformadas.
FROM_ESTRELLA = """\
from marts.fct_indicador_anual f
join marts.dim_indicador i on f.indicador_key = i.indicador_key
join marts.dim_pais p on f.pais_key = p.pais_key
join marts.dim_anio a on f.anio_key = a.anio_key"""


@dataclass(frozen=True)
class Metrica:
    """Una medida agregable, con su definición canónica."""

    nombre: str
    descripcion: str
    # Expresión de agregación. Se inserta tal cual en el SELECT: es texto
    # declarado en este archivo, nunca texto que venga del modelo.
    expresion: str
    unidad: str
    # Filtro implícito de la métrica. Es lo que distingue "inflación promedio"
    # de "valor promedio": la métrica trae su propio recorte, y así nadie la
    # calcula sobre el conjunto equivocado.
    filtro_indicador: str | None = None
    sinonimos: tuple[str, ...] = ()


@dataclass(frozen=True)
class Dimension:
    """Un eje por el que se puede agrupar o filtrar."""

    nombre: str
    descripcion: str
    expresion: str
    # Tipo del valor que aceptan sus filtros. Se usa para rechazar en la
    # frontera un filtro con el tipo equivocado.
    tipo: str = "texto"
    sinonimos: tuple[str, ...] = ()


METRICAS: dict[str, Metrica] = {
    m.nombre: m
    for m in (
        Metrica(
            "valor_promedio",
            "Promedio del valor observado del indicador.",
            "avg(f.valor)",
            "según el indicador",
            sinonimos=("promedio", "media", "valor medio"),
        ),
        Metrica(
            "valor_maximo",
            "Valor más alto observado.",
            "max(f.valor)",
            "según el indicador",
            sinonimos=("máximo", "maximo", "mayor", "pico"),
        ),
        Metrica(
            "valor_minimo",
            "Valor más bajo observado.",
            "min(f.valor)",
            "según el indicador",
            sinonimos=("mínimo", "minimo", "menor"),
        ),
        Metrica(
            "observaciones",
            "Cuántas observaciones hay. Útil para verificar cobertura.",
            "count(*)",
            "conteo",
            sinonimos=("cuántas", "cuantas", "conteo", "número de", "numero de"),
        ),
        # Métricas con recorte propio. Aquí se ve el valor de la capa: quien
        # pregunta por inflación no tiene que acordarse del código del
        # indicador ni arriesgarse a promediar peras con manzanas.
        Metrica(
            "inflacion_promedio",
            "Inflación anual promedio, en por ciento.",
            "avg(f.valor)",
            "porcentaje",
            filtro_indicador="FP.CPI.TOTL.ZG",
            sinonimos=("inflación", "inflacion", "precios"),
        ),
        Metrica(
            "tasa_activa_promedio",
            "Tasa de interés activa promedio, en por ciento.",
            "avg(f.valor)",
            "porcentaje",
            filtro_indicador="FR.INR.LEND",
            sinonimos=("tasa activa", "tasa de interés activa", "tasa de interes activa"),
        ),
        Metrica(
            "crecimiento_pib_promedio",
            "Crecimiento anual del PIB promedio, en por ciento.",
            "avg(f.valor)",
            "porcentaje",
            filtro_indicador="NY.GDP.MKTP.KD.ZG",
            sinonimos=("pib", "crecimiento", "producto interno bruto"),
        ),
    )
}


DIMENSIONES: dict[str, Dimension] = {
    d.nombre: d
    for d in (
        Dimension("pais", "País, en código ISO alfa-3.", "p.pais_iso3",
                  sinonimos=("país", "pais", "por país", "por pais")),
        Dimension("pais_nombre", "Nombre del país.", "p.pais_nombre"),
        Dimension("anio", "Año de la observación.", "a.anio", tipo="entero",
                  sinonimos=("año", "anio", "por año", "por anio", "anual")),
        Dimension("decada", "Década de la observación.", "a.decada", tipo="entero",
                  sinonimos=("década", "decada")),
        # La categoría sale de la dimensión Tipo 2, así que respeta la
        # clasificación vigente en la fecha de cada observación y no la de hoy.
        Dimension("categoria", "Categoría del indicador, según la vigente ese año.",
                  "i.categoria", sinonimos=("categoría", "categoria", "familia")),
        Dimension("indicador", "Código del indicador.", "i.indicador_codigo",
                  sinonimos=("indicador",)),
        Dimension("indicador_nombre", "Nombre del indicador vigente ese año.",
                  "i.indicador_nombre"),
    )
}

OPERADORES: dict[str, str] = {
    "igual": "=",
    "distinto": "<>",
    "mayor_igual": ">=",
    "menor_igual": "<=",
    "en": "in",
    "entre": "between",
}


@dataclass(frozen=True)
class ModeloSemantico:
    """El catálogo completo, listo para describirse a un modelo o a un humano."""

    metricas: dict[str, Metrica] = field(default_factory=lambda: METRICAS)
    dimensiones: dict[str, Dimension] = field(default_factory=lambda: DIMENSIONES)

    def describir(self) -> str:
        """Descripción en texto para el prompt. Es el único catálogo que ve el modelo."""
        lineas = ["MÉTRICAS DISPONIBLES:"]
        for m in self.metricas.values():
            recorte = f" [solo {m.filtro_indicador}]" if m.filtro_indicador else ""
            lineas.append(f"- {m.nombre}: {m.descripcion}{recorte}")
        lineas.append("")
        lineas.append("DIMENSIONES DISPONIBLES (para agrupar o filtrar):")
        for d in self.dimensiones.values():
            lineas.append(f"- {d.nombre} ({d.tipo}): {d.descripcion}")
        lineas.append("")
        lineas.append(f"OPERADORES DE FILTRO: {', '.join(OPERADORES)}")
        return "\n".join(lineas)


MODELO = ModeloSemantico()
