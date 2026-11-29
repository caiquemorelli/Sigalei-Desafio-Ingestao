"""Enumera as edições no catálogo oficial de Fortaleza e grava o inventário."""

import argparse
import json
import logging
import math
import sys
import time
from datetime import date, datetime, timedelta
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener
from zoneinfo import ZoneInfo

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engines.metadados import salvar_inventario
from engines.motor_processamento import classificar_edicao

PORTAL = "https://diariooficial.fortaleza.ce.gov.br"
SAIDA = Path(__file__).resolve().parent / "metadados" / "inventario_fortaleza.parquet"
FUSO = ZoneInfo("America/Sao_Paulo")


def meses(inicio, fim):
    for indice in range(inicio.year * 12 + inicio.month - 1, fim.year * 12 + fim.month):
        ano, mes = divmod(indice, 12)
        yield str(ano), f"{mes + 1:02d}"


def consultar(sessao, caminho, corpo=None):
    headers = {"Accept": "application/json"}
    dados = None
    if corpo is not None:
        headers.update({"Content-Type": "application/json", "Origin": PORTAL, "Referer": PORTAL + "/"})
        dados = json.dumps(corpo).encode()
    with sessao.open(Request(PORTAL + caminho, data=dados, headers=headers), timeout=30) as resposta:
        if resposta.headers.get_content_type() != "application/json":
            raise ValueError(f"{caminho} não retornou JSON. Verifique se o portal bloqueou o acesso.")
        return json.load(resposta)


def listar(sessao, inicio, fim):
    edicoes = {}
    contagens = {}
    intervalo = 5.0
    ultima_busca = None
    # A busca oficial recebe mês e ano. O filtro de dias é aplicado às entradas recebidas.
    for ano, mes in meses(inicio, fim):
        pagina = 1
        tamanho = 30
        total = None
        vistos = set()
        while True:
            if ultima_busca is not None:
                time.sleep(max(0, intervalo + 1 - (time.monotonic() - ultima_busca)))
            acesso = consultar(sessao, "/api/captcha-required")
            if acesso.get("required") is not False:
                raise ValueError(f"Pesquisa {mes}/{ano}, página {pagina}: acesso sem CAPTCHA não confirmado.")
            informado = float(acesso["intervalSeconds"])
            if not math.isfinite(informado) or informado < 0:
                raise ValueError("Intervalo de pesquisa inválido no portal.")
            intervalo = max(5.0, informado)
            if ultima_busca is not None:
                time.sleep(max(0, intervalo + 1 - (time.monotonic() - ultima_busca)))

            tamanho_solicitado = tamanho
            resposta = consultar(sessao, "/api/search", {
                "ano": ano, "mes": mes, "nrDom": None, "conteudo": None,
                "captcha": "", "page": pagina, "pageSize": tamanho,
            })
            ultima_busca = time.monotonic()
            if resposta.get("requiresCaptcha") or resposta.get("_fallbackSearch"):
                raise ValueError(f"Pesquisa {mes}/{ano}: CAPTCHA ou fallback sem garantia do filtro.")
            lista = resposta["list"]
            entradas = lista["entries"]
            pag = lista["pagination"]
            quantidade = pag["totalItems"]
            if (
                pag["page"] != pagina or pag["count"] != len(entradas)
                or pag["skipCount"] != len(vistos) or quantidade < 0
                or (total is not None and quantidade != total)
            ):
                raise ValueError(f"Paginação inconsistente em {mes}/{ano}, página {pagina}.")
            total = quantidade
            # A página seguinte usa o tamanho confirmado pelo servidor.
            tamanho = pag["pageSize"]
            if tamanho < 1:
                raise ValueError(f"Tamanho de página inválido em {mes}/{ano}.")
            logging.info(
                "%s/%s | página %d | pageSize pedido %d / retornado %d | %d registros | total %d",
                mes, ano, pagina, tamanho_solicitado, tamanho, len(entradas), total,
            )
            for entrada in entradas:
                item = entrada.get("entry", entrada)
                ident = item["id"]
                if not ident or ident in vistos or ident in edicoes:
                    raise ValueError(f"ID ausente ou repetido em {mes}/{ano}: {ident!r}.")
                vistos.add(ident)
                data = datetime.fromisoformat(item.get("dataPublicacao") or item["data_publicacao"]).date()
                if (str(data.year), f"{data.month:02d}") != (ano, mes):
                    raise ValueError(f"Edição {ident} retornada fora do mês solicitado.")
                if inicio <= data <= fim:
                    numero = item.get("nrDiarioOficial") or item.get("nr_diario_oficial")
                    if not numero or not item["name"]:
                        raise ValueError(f"Edição {ident} sem número ou nome do documento.")
                    url = f"{PORTAL}/api/nodes/{quote(ident, safe='')}/content"
                    titulo = item.get("tituloDescricao", item.get("titulo_descricao"))
                    edicoes[ident] = {
                        "numero_edicao": str(numero),
                        "data_publicacao": data.isoformat(),
                        "titulo_catalogo": titulo,
                        "tipo": classificar_edicao(titulo, quote(item["name"], safe="")),
                        "nome_arquivo": item["name"],
                        "url_listada": f"{url}?{urlencode({'name': item['name']}, quote_via=quote)}",
                    }
            if pag["hasMoreItems"] != (len(vistos) < total) or len(vistos) > total:
                raise ValueError(f"Contagem inconsistente em {mes}/{ano}, página {pagina}.")
            if not pag["hasMoreItems"]:
                contagens[f"{ano}-{mes}"] = total
                logging.info("%s/%s | %d registros conferidos", mes, ano, total)
                break
            if not entradas:
                raise ValueError(f"Página vazia antes do fim em {mes}/{ano}.")
            pagina += 1
    return list(edicoes.values()), contagens


def gravar_inventario(edicoes, contagens, inicio, fim):
    salvar_inventario(
        SAIDA, edicoes, "Diário Oficial de Fortaleza", PORTAL + "/",
        inicio, fim, datetime.now(FUSO), contagens,
    )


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
    try:
        sessao = build_opener(HTTPCookieProcessor(CookieJar()))
        edicoes, contagens = listar(sessao, inicio, fim)
        gravar_inventario(edicoes, contagens, inicio, fim)
    except (OSError, ValueError, KeyError, TypeError) as erro:
        parser.exit(1, f"Falha ao listar Fortaleza: {erro}\n")
    print(f"{inicio} a {fim} | {len(edicoes)} edições | {SAIDA}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
