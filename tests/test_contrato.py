"""Pruebas del contrato de salida.

El contrato es la frontera donde se detecta la alucinación estructural: una
tabla que el agente nunca vio, un tipo de anomalía inventado, una severidad que
no existe en la escala.
"""

from __future__ import annotations

import pytest

from agente.contrato import ContratoError, validar_hallazgo, validar_respuesta

CONOCIDAS = {"marts.mart_ventas", "staging.stg_transacciones"}


def _valido(**cambios):
    base = {
        "tabla": "marts.mart_ventas",
        "columna": "monto",
        "tipo": "nulos_inesperados",
        "severidad": "alta",
        "descripcion": "35% de nulos.",
        "sql_verificacion": "SELECT * FROM marts.mart_ventas WHERE monto IS NULL",
        "prueba_dbt_sugerida": "not_null sobre monto",
    }
    return base | cambios


def test_acepta_un_hallazgo_bien_formado():
    hallazgo = validar_hallazgo(_valido(), CONOCIDAS)
    assert hallazgo.tabla == "marts.mart_ventas"
    assert hallazgo.clave() == ("marts.mart_ventas", "monto", "nulos_inesperados")


def test_rechaza_una_tabla_que_no_estaba_en_el_perfil():
    # El caso central de alucinación: el agente solo vio las tablas del perfil.
    with pytest.raises(ContratoError, match="no está en el perfil"):
        validar_hallazgo(_valido(tabla="marts.tabla_inventada"), CONOCIDAS)


def test_rechaza_un_tipo_de_anomalia_inventado():
    with pytest.raises(ContratoError, match="Tipo de anomalía desconocido"):
        validar_hallazgo(_valido(tipo="vibra_rara"), CONOCIDAS)


def test_rechaza_una_severidad_fuera_de_escala():
    with pytest.raises(ContratoError, match="Severidad desconocida"):
        validar_hallazgo(_valido(severidad="catastrofica"), CONOCIDAS)


def test_rechaza_campos_obligatorios_vacios():
    with pytest.raises(ContratoError, match="sql_verificacion"):
        validar_hallazgo(_valido(sql_verificacion="   "), CONOCIDAS)


def test_la_columna_puede_ser_nula_para_hallazgos_de_tabla():
    hallazgo = validar_hallazgo(
        _valido(columna=None, tipo="tabla_vacia"), CONOCIDAS
    )
    assert hallazgo.columna is None


def test_cero_hallazgos_es_una_respuesta_valida():
    # Reportar algo dudoso para parecer útil es peor que no reportar nada.
    assert validar_respuesta({"hallazgos": []}, CONOCIDAS) == []
    assert validar_respuesta([], CONOCIDAS) == []


def test_deduplica_el_mismo_hallazgo_repetido():
    # Un modelo que repite el hallazgo con otras palabras inflaría el conteo y
    # falsearía la precisión medida en las evaluaciones.
    respuesta = {
        "hallazgos": [
            _valido(descripcion="35% de nulos."),
            _valido(descripcion="La columna monto tiene muchos nulos."),
        ]
    }
    assert len(validar_respuesta(respuesta, CONOCIDAS)) == 1


def test_rechaza_una_respuesta_que_no_es_lista():
    with pytest.raises(ContratoError, match="lista de hallazgos"):
        validar_respuesta("todo bien por aquí", CONOCIDAS)
