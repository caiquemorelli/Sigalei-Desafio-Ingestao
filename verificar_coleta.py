"""Verifica o inventário, os textos e a observabilidade dos diários coletados."""

import argparse
import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import pyarrow.parquet as pq

from engines.motor_processamento import legivel

RAIZ = Path(__file__).resolve().parent
FONTES = {"macapa": "Macapa", "fortaleza": "Fortaleza"}
TIPOS = {"normal", "extra", "suplemento"}


def verificar(fonte, intervalo=None):
    pasta = RAIZ / FONTES[fonte]
    metadados = pasta / "metadados"
    inventario = pq.read_table(metadados / f"inventario_{fonte}.parquet")
    cabecalho = json.loads(inventario.schema.metadata[b"inventario"])
    inicio = date.fromisoformat(cabecalho["data_inicial"])
    fim = date.fromisoformat(cabecalho["data_final"])
    erros = []
    revisao = []
    if inicio > fim or (intervalo is not None and (inicio, fim) != intervalo):
        erros.append(f"Intervalo inesperado no inventário: {inicio} a {fim}.")

    esperadas = Counter(
        (r["url_listada"], r["numero_edicao"], r["data_publicacao"], r["tipo"])
        for r in inventario.to_pylist()
    )
    if cabecalho["quantidade_edicoes"] != inventario.num_rows:
        erros.append("A contagem do inventário diverge das linhas gravadas.")
    if len(esperadas) != inventario.num_rows:
        erros.append("O inventário contém entradas repetidas.")

    metricas = {}
    for linha in pq.read_table(metadados / "observabilidade.parquet").to_pylist():
        chave = (linha["url_documento_original"], linha["numero_edicao"])
        if chave in metricas:
            erros.append(f"Métricas repetidas para a edição {chave[1]}.")
        metricas[chave] = linha

    dados = pq.ParquetFile(pasta / "dados_extraidos" / f"diarios_{fonte}.parquet")
    coletadas = Counter()
    urls = Counter()
    hashes = {}
    usadas = set()
    documentos = {}
    copias = []
    for lote in dados.iter_batches(batch_size=1):
        linha, = lote.to_pylist()
        numero = linha["numero_edicao"]
        url = linha["url_documento_original"]
        data = linha["data_publicacao"]
        tipo = linha["tipo"]
        chave = (url, numero)
        urls[url] += 1
        usadas.add(chave)
        metrica = metricas.get(chave)
        url_listada = (metrica or {}).get("url_listada") or url
        coletadas[(url_listada, numero, data, tipo)] += 1
        if not numero or not url or tipo not in TIPOS or data is None or not inicio <= data <= fim:
            erros.append(f"Edição {numero}: metadados inválidos ou data fora do intervalo.")
        try:
            if datetime.fromisoformat(linha["data_coleta"]).utcoffset() is None:
                raise ValueError
        except (ValueError, TypeError):
            erros.append(f"Edição {numero}: data de coleta inválida ou sem fuso.")

        texto = linha["texto_completo"]
        if not texto or not legivel(texto):
            erros.append(f"Edição {numero}: texto vazio ou com sinais de ilegibilidade.")
        if metrica is None:
            erros.append(f"Edição {numero}: métricas de extração ausentes.")
            continue
        if metrica.get("url_canonica"):
            erros.append(f"Edição {numero}: uma cópia foi gravada no Parquet de diários.")
        if metrica["status_extracao"] != "SUCCESS" or metrica["paginas_com_erro"]:
            erros.append(f"Edição {numero}: extração incompleta.")
        if metrica["quantidade_caracteres"] != len((texto or "").strip()):
            erros.append(f"Edição {numero}: tamanho do texto diverge da observabilidade.")
        if metrica["requer_reprocessamento"]:
            revisao.append(str(numero))
        hash_pdf = metrica["hash_documento"]
        if not hash_pdf:
            erros.append(f"Edição {numero}: hash do documento ausente.")
        elif hash_pdf in hashes:
            anterior = hashes[hash_pdf]
            erros.append(f"PDF duplicado por SHA-256: edições {anterior} e {numero}.")
        else:
            hashes[hash_pdf] = numero
            if metrica["status_extracao"] == "SUCCESS" and not metrica["paginas_com_erro"]:
                documentos[chave] = (data, tipo, hash_pdf)

    # Uma cópia cobre uma entrada do catálogo se o documento guardado tem o mesmo hash.
    for chave, metrica in metricas.items():
        url, numero = chave
        referencia = metrica.get("url_canonica")
        if chave in usadas or not referencia or fonte != "fortaleza":
            continue
        original = documentos.get((referencia, numero))
        if original is None:
            continue
        data, tipo, hash_pdf = original
        entrada = (metrica.get("url_listada") or url, numero, data, tipo)
        if (entrada in esperadas and not coletadas[entrada]
                and metrica["status_extracao"] == "SUCCESS"
                and not metrica["paginas_com_erro"]
                and metrica["hash_documento"] == hash_pdf):
            coletadas[entrada] += 1
            usadas.add(chave)
            copias.append(numero)

    for url, quantidade in urls.items():
        if quantidade > 1:
            erros.append(f"URL repetida {quantidade} vezes: {url}")
    for chaves, mensagem in ((esperadas - coletadas, "Ausente"), (coletadas - esperadas, "Inesperada")):
        for url, numero, data, _ in chaves:
            erros.append(f"{mensagem}: edição {numero} de {data} ({url}).")
    for _, numero in set(metricas) - usadas:
        erros.append(f"Edição {numero}: métricas sem linha correspondente no Parquet de diários.")

    print(f"{FONTES[fonte]} | {inicio} a {fim} | {inventario.num_rows} no catálogo | "
          f"{dados.metadata.num_rows} coletadas | {len(hashes)} documentos distintos por hash")
    if copias:
        print(f"  CÓPIAS  {len(copias)} registros cobertos por PDFs idênticos (SHA-256)"
              f" nas edições {', '.join(dict.fromkeys(copias))}.")
    for erro in erros:
        print(f"  ERRO  {erro}")
    if revisao:
        print(f"  REVISÃO  OCR sinalizou as edições {', '.join(dict.fromkeys(revisao))}.")
    return not erros


def relatar(fontes, intervalo=None):
    aprovado = True
    for fonte in fontes:
        try:
            aprovado = verificar(fonte, intervalo) and aprovado
        except (OSError, ValueError, KeyError, TypeError) as erro:
            print(f"{FONTES[fonte]} | ERRO ao verificar: {erro}")
            aprovado = False
    return aprovado


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fonte", choices=FONTES, help="Verifica apenas o município informado.")
    args = parser.parse_args()
    return 0 if relatar([args.fonte] if args.fonte else FONTES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
