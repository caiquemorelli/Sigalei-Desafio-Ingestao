"""Grava os inventários e as métricas de extração em Parquet."""

import json
import logging
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

ESQUEMA_OBSERVABILIDADE = pa.schema([
    ("numero_edicao", pa.string()),
    ("url_documento_original", pa.string()),
    ("quantidade_paginas", pa.int32()),
    ("quantidade_caracteres", pa.int64()),
    ("metodo_extracao", pa.string()),
    ("confianca_ocr", pa.float64()),
    ("paginas_com_erro", pa.list_(pa.int32())),
    ("paginas_para_revisao", pa.list_(pa.int32())),
    ("status_extracao", pa.string()),
    ("requer_reprocessamento", pa.bool_()),
    ("hash_documento", pa.string()),
    ("paginas_ocr", pa.int32()),
    ("tempo_renderizacao_s", pa.float64()),
    ("tempo_ocr_s", pa.float64()),
    ("url_listada", pa.string()),
    ("url_canonica", pa.string()),
])


ESQUEMA_INVENTARIO = pa.schema([
    ("numero_edicao", pa.string()),
    ("data_publicacao", pa.date32()),
    ("url_listada", pa.string()),
    ("tipo", pa.string()),
    ("titulo_catalogo", pa.string()),
    ("nome_arquivo", pa.string()),
    ("fonte", pa.string()),
    ("url_catalogo", pa.string()),
    ("data_checagem", pa.string()),
    ("data_inicial", pa.date32()),
    ("data_final", pa.date32()),
])


def gravar_parquet(tabela, destino):
    destino.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destino.parent) as pasta:
        temporario = Path(pasta) / destino.name
        pq.write_table(tabela, temporario)
        # Só substitui o arquivo de destino depois de gravar o Parquet completo.
        temporario.replace(destino)


def gravar_observabilidade(linhas, destino):
    gravar_parquet(pa.Table.from_pylist(linhas, schema=ESQUEMA_OBSERVABILIDADE), destino)
    logging.info("Observabilidade gravada em %s | %d registros", destino, len(linhas))


def salvar_inventario(destino, edicoes, fonte, url_catalogo, inicio, fim, checagem, contagens=None):
    cabecalho = {
        "fonte": fonte,
        "url_catalogo": url_catalogo,
        "data_checagem": checagem.isoformat(timespec="seconds"),
        "data_inicial": inicio,
        "data_final": fim,
    }
    metadados = {
        **cabecalho,
        "quantidade_edicoes": len(edicoes),
        "contagens_por_mes_antes_do_filtro": contagens,
    }
    esquema = ESQUEMA_INVENTARIO.with_metadata({
        "inventario": json.dumps(metadados, ensure_ascii=False, default=str),
    })
    linhas = [
        {**edicao, **cabecalho, "data_publicacao": date.fromisoformat(edicao["data_publicacao"])}
        for edicao in edicoes
    ]
    gravar_parquet(pa.Table.from_pylist(linhas, schema=esquema), destino)
    logging.info("Inventário gravado em %s | %d edições", destino, len(linhas))
