"""CLI de la auditoría.

    uv run python -m agente.cli --db ruta/warehouse.duckdb
    uv run python -m agente.cli --db ruta/warehouse.duckdb --proveedor claude
    uv run python -m agente.cli --db ruta/warehouse.duckdb --formato md > reporte.md

El código de salida es 1 cuando hay hallazgos críticos o altos, para que el
comando sirva como paso de un pipeline y no solo como reporte de lectura.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agente.auditoria import Auditoria, auditar
from agente.proveedores import crear

ORDEN_SEVERIDAD = {"critica": 0, "alta": 1, "media": 2, "baja": 3}


def _ordenados(auditoria: Auditoria):
    return sorted(auditoria.confirmados, key=lambda h: ORDEN_SEVERIDAD.get(h.severidad, 9))


def _texto(auditoria: Auditoria) -> str:
    lineas = [
        "",
        "=" * 66,
        f"Auditoría de calidad de datos · proveedor: {auditoria.proveedor}",
        "=" * 66,
        f"  Tablas perfiladas   {auditoria.tablas_perfiladas}",
        f"  Hallazgos           {len(auditoria.confirmados)}",
        f"  Descartados         {len(auditoria.descartados)} "
        f"(tasa {auditoria.tasa_descarte:.0%})",
        "",
    ]

    for hallazgo in _ordenados(auditoria):
        objetivo = f"{hallazgo.tabla}.{hallazgo.columna}" if hallazgo.columna else hallazgo.tabla
        lineas += [
            f"  [{hallazgo.severidad.upper()}] {objetivo} · {hallazgo.tipo}",
            f"    {hallazgo.descripcion}",
            f"    Verificación: {hallazgo.sql_verificacion}",
            f"    Prueba dbt:   {hallazgo.prueba_dbt_sugerida}",
            "",
        ]

    if auditoria.descartados:
        lineas.append("  Descartados por las guardas:")
        for descarte in auditoria.descartados:
            lineas.append(f"    ({descarte.motivo}) {descarte.detalle}")
        lineas.append("")

    return "\n".join(lineas)


def _markdown(auditoria: Auditoria) -> str:
    lineas = [
        "# Auditoría de calidad de datos",
        "",
        f"- Proveedor: `{auditoria.proveedor}`",
        f"- Tablas perfiladas: {auditoria.tablas_perfiladas}",
        f"- Hallazgos confirmados: {len(auditoria.confirmados)}",
        f"- Propuestas descartadas: {len(auditoria.descartados)} "
        f"(tasa de descarte {auditoria.tasa_descarte:.0%})",
        "",
    ]

    if not auditoria.confirmados:
        lineas += ["Sin hallazgos que sobrevivieran a la verificación.", ""]

    for hallazgo in _ordenados(auditoria):
        objetivo = f"{hallazgo.tabla}.{hallazgo.columna}" if hallazgo.columna else hallazgo.tabla
        lineas += [
            f"## {hallazgo.severidad.upper()} · {objetivo}",
            "",
            f"**Tipo:** `{hallazgo.tipo}`",
            "",
            hallazgo.descripcion,
            "",
            "SQL de verificación (devuelve cero filas cuando el dato está sano):",
            "",
            "```sql",
            hallazgo.sql_verificacion,
            "```",
            "",
            f"**Prueba sugerida:** {hallazgo.prueba_dbt_sugerida}",
            "",
        ]

    if auditoria.descartados:
        lineas += ["## Propuestas descartadas", ""]
        lineas += [f"- `{d.motivo}` — {d.detalle}" for d in auditoria.descartados]
        lineas.append("")

    return "\n".join(lineas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audita la calidad de datos de un warehouse DuckDB."
    )
    parser.add_argument("--db", required=True, type=Path, help="Ruta al archivo DuckDB")
    parser.add_argument(
        "--proveedor", default="heuristico", choices=["heuristico", "claude"],
        help="Motor de análisis (predeterminado: heuristico)",
    )
    parser.add_argument("--formato", default="texto", choices=["texto", "md"])
    args = parser.parse_args(argv)

    if not args.db.exists():
        print(f"No existe el warehouse: {args.db}", file=sys.stderr)
        return 2

    try:
        auditoria = auditar(args.db, crear(args.proveedor))
    except RuntimeError as error:
        print(f"El proveedor falló: {error}", file=sys.stderr)
        return 2

    print(_markdown(auditoria) if args.formato == "md" else _texto(auditoria))

    graves = [h for h in auditoria.confirmados if h.severidad in ("critica", "alta")]
    return 1 if graves else 0


if __name__ == "__main__":
    raise SystemExit(main())
