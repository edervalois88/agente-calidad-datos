"""CLI del autoservicio de datos.

    uv run python -m agente.cli_consulta --pregunta "inflación promedio en México"
    uv run python -m agente.cli_consulta --db mi.duckdb --pregunta "..." --proveedor claude
    uv run python -m agente.cli_consulta --catalogo

Sin `--db` se construye un warehouse de demostración con el esquema estrella,
para que el comando corra recién clonado el repositorio y sin credenciales.

El código de salida es 2 cuando el sistema se abstiene. Una abstención no es un
error del programa, pero sí es un desenlace que un pipeline debe poder
distinguir de una respuesta.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from agente.consulta import Respuesta, responder
from agente.proveedores_consulta import crear
from agente.semantica import MODELO


def _formatear(respuesta: Respuesta) -> str:
    lineas = ["", "=" * 66, f"Pregunta: {respuesta.pregunta}", "=" * 66]

    if respuesta.abstenida:
        lineas += ["", "  SIN RESPUESTA", f"  {respuesta.motivo}", ""]
        return "\n".join(lineas)

    lineas += ["", f"  {respuesta.motivo}", ""]

    anchos = [len(c) for c in respuesta.columnas]
    for fila in respuesta.filas:
        for i, celda in enumerate(fila):
            anchos[i] = max(anchos[i], len(_celda(celda)))

    encabezado = "  " + "  ".join(c.ljust(anchos[i]) for i, c in enumerate(respuesta.columnas))
    lineas += [encabezado, "  " + "  ".join("-" * a for a in anchos)]
    for fila in respuesta.filas[:25]:
        lineas.append("  " + "  ".join(_celda(c).ljust(anchos[i]) for i, c in enumerate(fila)))

    if len(respuesta.filas) > 25:
        lineas.append(f"  ... {len(respuesta.filas) - 25} filas más")

    # La evidencia no es opcional: quien decide con este número tiene que poder
    # ver de dónde salió sin pedirle explicaciones a nadie.
    lineas += ["", "  SQL que produjo este resultado:", ""]
    lineas += ["    " + linea for linea in respuesta.sql_evidencia.splitlines()]
    lineas.append("")
    return "\n".join(lineas)


def _celda(valor) -> str:
    if valor is None:
        return "—"
    if isinstance(valor, float):
        return f"{valor:,.4f}"
    return str(valor)


def main() -> int:
    parser = argparse.ArgumentParser(description="Autoservicio de datos sobre marts validados.")
    parser.add_argument("--pregunta", help="Pregunta en lenguaje natural")
    parser.add_argument("--db", type=Path, help="Warehouse DuckDB (por omisión, uno de demo)")
    parser.add_argument("--proveedor", default="lexico", choices=("lexico", "claude"))
    parser.add_argument("--catalogo", action="store_true", help="Muestra la capa semántica")
    args = parser.parse_args()

    if args.catalogo:
        print()
        print(MODELO.describir())
        return 0

    if not args.pregunta:
        parser.error("se requiere --pregunta (o --catalogo)")

    proveedor = crear(args.proveedor)

    if args.db:
        respuesta = responder(args.pregunta, proveedor, args.db)
    else:
        # Import perezoso: el fixture vive en `evals` y no debe ser dependencia
        # del paquete cuando se usa contra un warehouse real.
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from evals.casos.estrella import construir

        with TemporaryDirectory() as tmp:
            ruta = construir(Path(tmp) / "demo.duckdb")
            respuesta = responder(args.pregunta, proveedor, ruta)

    print(_formatear(respuesta))
    return 2 if respuesta.abstenida else 0


if __name__ == "__main__":
    raise SystemExit(main())
