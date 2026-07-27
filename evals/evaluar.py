"""Evaluación del agente contra anomalías conocidas, con umbral que corta CI.

Métricas:

- **Recall**: de las anomalías sembradas, cuántas encontró. Es la métrica
  principal: una que se escapa es un dato malo que llega a producción.
- **Precisión**: de lo que reportó, cuánto era real. Un agente ruidoso se
  ignora a las dos semanas, así que un falso positivo también cuesta.
- **Tasa de descarte**: cuántas propuestas no sobrevivieron a las guardas. Es
  el termómetro de alucinación.

El umbral corta el build. Sin eso, la evaluación es un reporte que nadie lee.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agente.auditoria import auditar  # noqa: E402
from agente.proveedores import crear  # noqa: E402
from evals.casos.warehouse import ESPERADAS, construir  # noqa: E402

RECALL_MINIMO = 0.60
PRECISION_MINIMA = 0.50
DESCARTE_MAXIMO = 0.40


@dataclass
class Resultado:
    proveedor: str
    encontradas: list[str]
    perdidas: list[str]
    falsos_positivos: list[str]
    tasa_descarte: float

    @property
    def recall(self) -> float:
        total = len(self.encontradas) + len(self.perdidas)
        return 0.0 if total == 0 else round(len(self.encontradas) / total, 4)

    @property
    def precision(self) -> float:
        total = len(self.encontradas) + len(self.falsos_positivos)
        return 0.0 if total == 0 else round(len(self.encontradas) / total, 4)

    def aprueba(self) -> bool:
        return (
            self.recall >= RECALL_MINIMO
            and self.precision >= PRECISION_MINIMA
            and self.tasa_descarte <= DESCARTE_MAXIMO
        )


def evaluar(nombre_proveedor: str, ruta_db: Path) -> Resultado:
    auditoria = auditar(ruta_db, crear(nombre_proveedor))

    detectadas = {h.clave() for h in auditoria.confirmados}
    esperadas = {a.clave() for a in ESPERADAS}

    def etiqueta(clave: tuple) -> str:
        tabla, columna, tipo = clave
        return f"{tabla}.{columna or '*'} [{tipo}]"

    return Resultado(
        proveedor=auditoria.proveedor,
        encontradas=sorted(etiqueta(c) for c in detectadas & esperadas),
        perdidas=sorted(etiqueta(c) for c in esperadas - detectadas),
        falsos_positivos=sorted(etiqueta(c) for c in detectadas - esperadas),
        tasa_descarte=auditoria.tasa_descarte,
    )


def _imprimir(resultado: Resultado) -> None:
    print(f"\n{'=' * 62}\nProveedor: {resultado.proveedor}\n{'=' * 62}")
    print(f"  Recall          {resultado.recall:.0%}   (mínimo {RECALL_MINIMO:.0%})")
    print(f"  Precisión       {resultado.precision:.0%}   (mínimo {PRECISION_MINIMA:.0%})")
    print(f"  Tasa descarte   {resultado.tasa_descarte:.0%}   (máximo {DESCARTE_MAXIMO:.0%})")

    if resultado.encontradas:
        print("\n  Detectadas:")
        for item in resultado.encontradas:
            print(f"    + {item}")
    if resultado.perdidas:
        print("\n  No detectadas:")
        for item in resultado.perdidas:
            print(f"    - {item}")
    if resultado.falsos_positivos:
        print("\n  Falsos positivos:")
        for item in resultado.falsos_positivos:
            print(f"    ! {item}")

    print(f"\n  {'APRUEBA' if resultado.aprueba() else 'NO APRUEBA'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evalúa el agente de calidad de datos.")
    parser.add_argument(
        "--proveedor",
        default="heuristico",
        choices=["heuristico", "claude", "ambos"],
        help="Proveedor a evaluar (predeterminado: heuristico)",
    )
    parser.add_argument("--json", action="store_true", help="Salida en JSON")
    args = parser.parse_args(argv)

    ruta_db = Path(__file__).resolve().parent / "warehouse_evals.duckdb"
    construir(ruta_db)

    nombres = ["heuristico", "claude"] if args.proveedor == "ambos" else [args.proveedor]
    resultados = []
    for nombre in nombres:
        try:
            resultados.append(evaluar(nombre, ruta_db))
        except RuntimeError as error:
            # El proveedor real requiere credencial; sin ella se omite en vez de
            # tumbar la corrida, igual que cualquier fuente opcional.
            print(f"\n[omitido] {nombre}: {error}", file=sys.stderr)

    if not resultados:
        print("Ningún proveedor pudo evaluarse.", file=sys.stderr)
        return 1

    if args.json:
        serializados = [
            r.__dict__ | {"recall": r.recall, "precision": r.precision} for r in resultados
        ]
        print(json.dumps(serializados, ensure_ascii=False, indent=2))
    else:
        for resultado in resultados:
            _imprimir(resultado)

    return 0 if all(r.aprueba() for r in resultados) else 1


if __name__ == "__main__":
    raise SystemExit(main())
