# Agente de calidad de datos

Un agente audita un warehouse, detecta anomalías, propone el SQL que las
verifica y sugiere la prueba de dbt que evita la reincidencia. Nada de lo que
propone se acepta por confianza: cada hallazgo pasa por guardas y por una
ejecución real contra el esquema antes de llegar a un humano.

```bash
uv sync
uv run python -m evals.evaluar                 # evalúa contra anomalías conocidas
uv run python -m agente.cli --db tu.duckdb     # audita tu propio warehouse
```

## El problema

Un LLM que escribe SQL sobre tu warehouse tiene dos formas de hacer daño y una
de perder tu tiempo:

1. **Ejecutar algo destructivo.** Un `DROP` escondido detrás de un `SELECT`.
2. **Leer lo que no debe.** `read_csv('/etc/passwd')` es un SELECT válido.
3. **Alucinar con buena sintaxis.** Una consulta impecable sobre una columna
   que no existe, o un hallazgo real en apariencia que no encuentra nada.

Las tres se resuelven con arquitectura, no con un prompt mejor.

## Arquitectura

```mermaid
flowchart TD
    A[(Warehouse<br/>solo lectura)] --> B[Perfilado<br/>estadísticas, sin datos crudos]
    B --> C{Proveedor}
    C -->|claude| D[API de Anthropic]
    C -->|heuristico| E[Umbrales deterministas<br/>línea base]
    D --> F[Contrato<br/>esquema estricto]
    E --> F
    F --> G[Guarda estática<br/>solo SELECT]
    G --> H[Guarda de ejecución<br/>corre en solo lectura]
    H --> I[Hallazgos confirmados<br/>+ tasa de descarte]
    F -.rechazo.-> J[Descartados<br/>con motivo]
    G -.rechazo.-> J
    H -.rechazo.-> J
```

**El agente nunca toca la base.** Recibe un perfil estadístico —conteos, tasas
de nulos, cardinalidad, mínimos y máximos— y nada más. La superficie de entrada
es un diccionario, así que el costo por corrida es predecible y el modelo no
puede leer datos que no debería ver.

## Las cuatro barreras

**1. Contrato de salida.** El agente devuelve objetos que cumplen un esquema o
la corrida falla. Una tabla que no estaba en el perfil, un tipo de anomalía
inventado o una severidad fuera de escala se rechazan en la frontera. Es la
diferencia entre un asistente y un componente de pipeline: un componente tiene
un contrato verificable.

**2. Guarda estática.** Solo `SELECT` y `WITH`. Lista de rechazo explícito para
verbos de escritura, rechazo de sentencias múltiples, y bloqueo de las
funciones de DuckDB que leen del sistema de archivos o de la red. Los
comentarios se retiran antes de revisar, porque un verbo escondido tras `--`
sigue ejecutándose.

**3. Guarda de ejecución.** La consulta corre contra el esquema real en una
conexión `read_only`. Una propuesta que no compila es una alucinación con buena
sintaxis, y solo la ejecución la distingue de una detección legítima.

**4. Evidencia obligatoria.** Si el SQL corre pero devuelve cero filas, el
hallazgo se descarta: el agente describió un problema que los datos no tienen.
Este es el modo de falla más difícil de ver a simple vista, porque el texto
suena perfectamente razonable.

Lo descartado no se oculta. La **tasa de descarte** es el termómetro de
alucinación del agente, y sube antes de que un humano note hallazgos raros.

## La línea base no es un simulacro

`ProveedorHeuristico` aplica umbrales fijos sobre el perfil. No usa red ni
credenciales, y **es el control del experimento**.

Sin él, "el agente detectó 8 de 10 anomalías" no significa nada, porque no se
sabe cuántas detectaría un puñado de `if`. Con él, la comparación es directa y
el costo del modelo se justifica o no se justifica con números.

En el warehouse de evaluación la línea base obtiene:

```
Recall          67%   (mínimo 60%)
Precisión       80%   (mínimo 50%)
Tasa descarte    0%   (máximo 40%)
```

Encuentra las cuatro anomalías estadísticas —tabla vacía, nulos masivos,
cardinalidad de uno— y **falla exactamente en las dos que requieren entender
qué significa la columna**: importes negativos en un campo que no admite
devoluciones, e identificadores duplicados en una supuesta llave primaria.

Ese hueco es el argumento del proyecto. Hay una prueba que lo fija
explícitamente, de modo que si algún día la heurística los atrapa, CI avisa de
que el experimento cambió y las comparaciones históricas ya no valen.

## Evaluación con umbral

```bash
uv run python -m evals.evaluar --proveedor heuristico
uv run python -m evals.evaluar --proveedor claude      # requiere ANTHROPIC_API_KEY
uv run python -m evals.evaluar --proveedor ambos       # comparativa
```

El warehouse de prueba se genera con seis anomalías etiquetadas y una semilla
fija, más una **tabla sana de control**: un agente que reporta algo ahí está
produciendo un falso positivo, y eso se mide.

Tres métricas, cada una con umbral que corta el build:

| Métrica | Qué mide | Por qué importa |
|---|---|---|
| Recall | De las sembradas, cuántas encontró | Una que se escapa es un dato malo en producción |
| Precisión | De lo reportado, cuánto era real | Un agente ruidoso se ignora en dos semanas |
| Tasa de descarte | Cuánto no sobrevivió a las guardas | Termómetro de alucinación |

El umbral corta CI. Sin eso, una evaluación es un reporte que nadie lee.

## Uso sobre tu propio warehouse

```bash
uv run python -m agente.cli --db ruta/warehouse.duckdb
uv run python -m agente.cli --db ruta/warehouse.duckdb --proveedor claude
uv run python -m agente.cli --db ruta/warehouse.duckdb --formato md > reporte.md
```

El código de salida es 1 cuando hay hallazgos críticos o altos, para que el
comando sea un paso de pipeline y no solo un reporte de lectura.

Funciona contra el warehouse de
[elt-indicadores-financieros-mx](https://github.com/edervalois88/elt-indicadores-financieros-mx),
que es de donde salió la idea: ahí las pruebas de datos las escribí a mano, y
la pregunta era si un agente puede proponerlas mirando solo el perfil.

## Pruebas

```bash
uv run pytest        # 34 pruebas
uv run ruff check .  # lint
```

La mayor parte cubre las guardas, porque ahí es donde se decide si el SQL de un
modelo puede tocar el warehouse. Cada caso corresponde a una forma real de
colar una escritura detrás de algo que parece un `SELECT`.

## Estado honesto

La ruta de `ProveedorClaude` está implementada y contemplada en las
evaluaciones, pero **no se ha ejecutado contra la API real**: no tuve
credencial a la mano al construirlo. Los números publicados arriba son los de
la línea base determinista. La comparativa contra el modelo está a un
`--proveedor ambos` con `ANTHROPIC_API_KEY` de distancia, y el resultado, sea
cual sea, se publica aquí.

Temperatura cero en el proveedor real, a propósito: dos corridas sobre el mismo
perfil deben dar el mismo resultado, o las métricas no comparan nada estable
entre commits.

## Sin dependencias más allá de DuckDB

La llamada a la API es una petición HTTP con `urllib`. Un SDK para una sola
llamada arrastra su propio árbol de versiones sin dar nada a cambio.
