"""Coleta as edições do Diário Oficial de Fortaleza e extrai os textos."""

import argparse
import logging
import subprocess
import time
from datetime import date, datetime, timedelta
from http.cookiejar import CookieJar
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from urllib.request import HTTPCookieProcessor, build_opener

import pyarrow as pa
import pyarrow.parquet as pq

from engines.metadados import gravar_observabilidade
from engines.motor_processamento import ESQUEMA, extrair_pdf
from engines.reaproveitamento import EdicoesAnteriores

from .checar_portal_fortaleza import FUSO, PORTAL, gravar_inventario, listar

PASTA = Path(__file__).resolve().parent
SAIDA = PASTA / "dados_extraidos" / "diarios_fortaleza.parquet"
OBSERVABILIDADE = PASTA / "metadados" / "observabilidade.parquet"


def baixar_pdf(sessao, url):
    time.sleep(1)
    inicio = time.monotonic()
    with sessao.open(url, timeout=60) as resposta:
        if not resposta.geturl().startswith(PORTAL + "/"):
            raise ValueError("O download redirecionou para fora do portal oficial.")
        conteudo = resposta.read()
    if not conteudo.startswith(b"%PDF-"):
        raise ValueError("O portal não retornou um PDF para este documento.")
    logging.info("PDF baixado | %d bytes | %.2f s", len(conteudo), time.monotonic() - inicio)
    return conteudo


def coletar(sessao, edicoes):
    SAIDA.parent.mkdir(exist_ok=True)
    anteriores = EdicoesAnteriores(SAIDA, OBSERVABILIDADE)
    observacoes = []
    documentos = {}
    downloads = reutilizadas = copias = 0
    with TemporaryDirectory(dir=SAIDA.parent) as pasta:
        temporario = Path(pasta) / SAIDA.name
        with pq.ParquetWriter(
            temporario, ESQUEMA,
            write_statistics=[campo for campo in ESQUEMA.names if campo != "texto_completo"],
        ) as writer:
            for indice, edicao in enumerate(edicoes, 1):
                numero = edicao["numero_edicao"]
                url = edicao["url_listada"]
                data = date.fromisoformat(edicao["data_publicacao"])
                tipo = edicao["tipo"]
                logging.info("[%d/%d] Edição %s | %s", indice, len(edicoes), numero, url)
                anterior = anteriores.buscar(url, numero, data, tipo)
                # Uma cópia registrada pode reaproveitar o texto do documento guardado.
                alias = anteriores.metricas.get((url, numero), {})
                referencia = alias.get("url_canonica")
                if anterior is None and referencia:
                    canonica = anteriores.buscar(referencia, numero, data, tipo)
                    if canonica and canonica[1]["hash_documento"] == alias["hash_documento"]:
                        tabela, _ = canonica
                        coluna = tabela.schema.get_field_index("url_documento_original")
                        anterior = tabela.set_column(coluna, "url_documento_original", pa.array([url])), alias

                if anterior is not None:
                    tabela, metricas = anterior
                    hash_pdf = metricas["hash_documento"]
                    reutilizadas += 1
                else:
                    try:
                        conteudo = baixar_pdf(sessao, url)
                        downloads += 1
                        # Calcule o hash antes de extrair o texto para poupar OCR nas cópias.
                        hash_pdf = sha256(conteudo).hexdigest()
                        chave = (numero, data, tipo, hash_pdf)
                        if chave in documentos:
                            metricas = documentos[chave]
                        else:
                            medidas = []
                            texto = extrair_pdf(conteudo, medidas.append)
                            metricas = medidas[0]
                            tabela = pa.Table.from_pylist([{
                                "data_publicacao": data,
                                "numero_edicao": numero,
                                "tipo": tipo,
                                "url_documento_original": url,
                                "tipo_URL": "PDF",
                                "texto_completo": texto,
                                "data_coleta": datetime.now(FUSO).isoformat(timespec="seconds"),
                            }], schema=ESQUEMA)
                    except (OSError, ValueError, subprocess.SubprocessError) as erro:
                        raise ValueError(f"Edição {numero}: {erro}") from erro

                chave = (numero, data, tipo, hash_pdf)
                original = documentos.get(chave)
                registro = {
                    **metricas,
                    "numero_edicao": numero,
                    "url_documento_original": url,
                    "url_listada": url,
                    "url_canonica": original["url_documento_original"] if original else None,
                }
                observacoes.append(registro)
                if original:
                    copias += 1
                    continue
                writer.write_table(tabela.cast(ESQUEMA))
                documentos[chave] = registro
        temporario.replace(SAIDA)
    gravar_observabilidade(observacoes, OBSERVABILIDADE)
    logging.info("Fortaleza | %d downloads | %d reutilizadas | %d cópias idênticas",
                 downloads, reutilizadas, copias)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inicio", nargs="?", type=date.fromisoformat)
    parser.add_argument("fim", nargs="?", type=date.fromisoformat)
    args = parser.parse_args()
    if (args.inicio is None) != (args.fim is None):
        parser.error("Informe as duas datas ou execute sem argumentos.")
    fim = args.fim or datetime.now(FUSO).date()
    inicio = args.inicio or fim - timedelta(days=59)
    if inicio > fim:
        parser.error("A data inicial deve ser anterior ou igual à final.")
    logging.info("Fortaleza | período %s a %s", inicio, fim)
    try:
        sessao = build_opener(HTTPCookieProcessor(CookieJar()))
        edicoes, contagens = listar(sessao, inicio, fim)
        gravar_inventario(edicoes, contagens, inicio, fim)
        logging.info("%d edições dentro do intervalo", len(edicoes))
        coletar(sessao, edicoes)
    except (OSError, ValueError, KeyError, TypeError) as erro:
        parser.exit(1, f"Falha na coleta de Fortaleza: {erro}\n")
    logging.info("Parquet gravado em %s", SAIDA)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
