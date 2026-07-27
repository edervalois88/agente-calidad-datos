"""Perfilado del warehouse: hechos medibles, sin interpretación.

El agente no consulta la base directamente. Recibe este perfil y nada más.

Esa separación es deliberada. Un agente con acceso libre a SQL puede leer datos
que no debería, agotar el warehouse con consultas mal formadas, o alucinar sobre
tablas que no miró. Al fijar el perfil como única entrada, la superficie de
ataque es un diccionario y el costo por corrida es predecible.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

import duckdb


@dataclass(frozen=True)
class PerfilColumna:
    nombre: str
    tipo: str
    nulos: int
    total: int
    distintos: int
    minimo: str | None = None
    maximo: str | None = None

    @property
    def tasa_nulos(self) -> float:
        return 0.0 if self.total == 0 else round(self.nulos / self.total, 4)


@dataclass(frozen=True)
class PerfilTabla:
    esquema: str
    nombre: str
    filas: int
    columnas: list[PerfilColumna] = field(default_factory=list)

    @property
    def ruta(self) -> str:
        return f"{self.esquema}.{self.nombre}"


def _escalar(conexion: duckdb.DuckDBPyConnection, sql: str):
    resultado = conexion.execute(sql).fetchone()
    return resultado[0] if resultado else None


def perfilar_tabla(
    conexion: duckdb.DuckDBPyConnection, esquema: str, tabla: str
) -> PerfilTabla:
    ruta = f'"{esquema}"."{tabla}"'
    filas = _escalar(conexion, f"SELECT count(*) FROM {ruta}") or 0

    columnas: list[PerfilColumna] = []
    for nombre, tipo, *_ in conexion.execute(f"DESCRIBE {ruta}").fetchall():
        citada = f'"{nombre}"'
        nulos = _escalar(conexion, f"SELECT count(*) FROM {ruta} WHERE {citada} IS NULL") or 0
        distintos = _escalar(conexion, f"SELECT count(DISTINCT {citada}) FROM {ruta}") or 0

        minimo = maximo = None
        # min/max solo tiene sentido en tipos ordenables; en texto libre genera
        # ruido y puede filtrar contenido sensible al prompt del agente.
        if any(t in tipo.upper() for t in ("INT", "DOUBLE", "DECIMAL", "DATE", "TIMESTAMP")):
            minimo = _escalar(conexion, f"SELECT cast(min({citada}) AS VARCHAR) FROM {ruta}")
            maximo = _escalar(conexion, f"SELECT cast(max({citada}) AS VARCHAR) FROM {ruta}")

        columnas.append(
            PerfilColumna(
                nombre=nombre,
                tipo=tipo,
                nulos=nulos,
                total=filas,
                distintos=distintos,
                minimo=minimo,
                maximo=maximo,
            )
        )

    return PerfilTabla(esquema=esquema, nombre=tabla, filas=filas, columnas=columnas)


def perfilar(ruta_db: Path, esquemas: tuple[str, ...] = ("marts", "staging")) -> list[PerfilTabla]:
    """Perfila cada tabla de los esquemas indicados."""
    conexion = duckdb.connect(str(ruta_db), read_only=True)
    try:
        marcadores = ", ".join(f"'{e}'" for e in esquemas)
        tablas = conexion.execute(
            f"""
            SELECT table_schema, table_name
            FROM information_schema.tables
            WHERE table_schema IN ({marcadores})
            ORDER BY table_schema, table_name
            """
        ).fetchall()
        return [perfilar_tabla(conexion, esquema, tabla) for esquema, tabla in tablas]
    finally:
        conexion.close()


def a_dict(perfiles: list[PerfilTabla]) -> list[dict]:
    """Forma serializable, que es lo que ve el agente."""
    salida = []
    for perfil in perfiles:
        registro = asdict(perfil)
        for columna, original in zip(registro["columnas"], perfil.columnas, strict=True):
            columna["tasa_nulos"] = original.tasa_nulos
        salida.append(registro)
    return salida
