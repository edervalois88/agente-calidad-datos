"""Construye un warehouse con el esquema estrella que consume el autoservicio.

Replica la estructura que produce el pipeline público
`elt-indicadores-financieros-mx`: un hecho con grano declarado —una fila por
país, indicador y año— y tres dimensiones conformadas, con el indicador
historizado en SCD Tipo 2.

Los datos son sintéticos y con semilla fija: dos corridas del mismo commit dan
el mismo número. Lo que importa aquí no es el realismo de los valores sino que
la forma del esquema sea la real, porque es contra esa forma que se valida la
capa semántica.
"""

from __future__ import annotations

import random
from pathlib import Path

import duckdb

SEMILLA = 20260805

PAISES = (
    ("MEX", "México"),
    ("USA", "Estados Unidos"),
    ("BRA", "Brasil"),
    ("CHL", "Chile"),
    ("COL", "Colombia"),
)

# (código, nombre, categoría, valido_desde, valido_hasta, vigente)
# FP.CPI.TOTL.ZG cambia de nombre en 2019: es la versión Tipo 2 que permite
# comprobar que una consulta agrupada por categoría respeta la clasificación
# vigente en cada año, y no la de hoy.
VERSIONES_INDICADOR = (
    ("FP.CPI.TOTL.ZG|v1", "FP.CPI.TOTL.ZG", "Inflación, precios al consumidor",
     "Precios", "2000-01-01", "2018-12-31", False),
    ("FP.CPI.TOTL.ZG|v2", "FP.CPI.TOTL.ZG", "Inflación anual",
     "Precios", "2019-01-01", "9999-12-31", True),
    ("FR.INR.LEND|v1", "FR.INR.LEND", "Tasa de interés activa",
     "Tasas de interés", "2000-01-01", "9999-12-31", True),
    ("NY.GDP.MKTP.KD.ZG|v1", "NY.GDP.MKTP.KD.ZG", "Crecimiento del PIB",
     "Actividad económica", "2000-01-01", "9999-12-31", True),
)

# Rango de valores plausible por indicador, para que las respuestas tengan
# sentido al leerlas.
RANGOS = {
    "FP.CPI.TOTL.ZG": (2.0, 12.0),
    "FR.INR.LEND": (5.0, 25.0),
    "NY.GDP.MKTP.KD.ZG": (-6.0, 7.0),
}

ANIO_INICIAL = 2000
ANIO_FINAL = 2024


def construir(destino: Path) -> Path:
    """Crea el warehouse en `destino` y devuelve la ruta."""
    aleatorio = random.Random(SEMILLA)
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.exists():
        destino.unlink()

    conexion = duckdb.connect(str(destino))
    try:
        conexion.execute("create schema if not exists marts")

        conexion.execute("""
            create table marts.dim_indicador (
                indicador_key varchar,
                indicador_codigo varchar,
                indicador_nombre varchar,
                categoria varchar,
                valido_desde date,
                valido_hasta date,
                es_vigente boolean
            )
        """)
        conexion.executemany(
            "insert into marts.dim_indicador values (?, ?, ?, ?, ?, ?, ?)",
            [list(v) for v in VERSIONES_INDICADOR],
        )

        conexion.execute("""
            create table marts.dim_pais (
                pais_key varchar, pais_iso3 varchar, pais_nombre varchar
            )
        """)
        conexion.executemany(
            "insert into marts.dim_pais values (?, ?, ?)",
            [[iso, iso, nombre] for iso, nombre in PAISES],
        )

        conexion.execute("""
            create table marts.dim_anio (
                anio_key integer, anio integer, decada integer
            )
        """)
        conexion.executemany(
            "insert into marts.dim_anio values (?, ?, ?)",
            [[a, a, (a // 10) * 10] for a in range(ANIO_INICIAL, ANIO_FINAL + 1)],
        )

        conexion.execute("""
            create table marts.fct_indicador_anual (
                observacion_id varchar,
                indicador_key varchar,
                pais_key varchar,
                anio_key integer,
                pais_iso3 varchar,
                indicador_codigo varchar,
                anio integer,
                valor double
            )
        """)

        filas = []
        for codigo in RANGOS:
            minimo, maximo = RANGOS[codigo]
            for iso, _ in PAISES:
                for anio in range(ANIO_INICIAL, ANIO_FINAL + 1):
                    # Resolución as-of: se elige la versión de la dimensión
                    # vigente en el cierre del año, igual que hace el hecho
                    # real con un `between`.
                    clave = next(
                        v[0] for v in VERSIONES_INDICADOR
                        if v[1] == codigo
                        and v[4][:4] <= str(anio)
                        and str(anio) <= v[5][:4]
                    )
                    filas.append([
                        f"{iso}|{codigo}|{anio}", clave, iso, anio,
                        iso, codigo, anio,
                        round(aleatorio.uniform(minimo, maximo), 4),
                    ])

        conexion.executemany(
            "insert into marts.fct_indicador_anual values (?, ?, ?, ?, ?, ?, ?, ?)", filas
        )
    finally:
        conexion.close()

    return destino
