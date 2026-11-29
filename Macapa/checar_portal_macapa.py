"""Grava as contagens exibidas pelo catálogo oficial de Macapá em Parquet."""

import argparse
import json
import re
import time
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from zoneinfo import ZoneInfo

PORTAL = "https://macapa.ap.gov.br/diarios-oficiais/"
LIVEWIRE = "https://macapa.ap.gov.br/livewire/update"
SAIDA = Path(__file__).resolve().parent / "metadados" / "metadados_teste_macapa.parquet"
FAIXA = re.compile(
    r"Exibindo\s+([\d.]+)\s+a\s+([\d.]+)\s+de\s+([\d.]+)\s+resultados?",
    re.IGNORECASE,
)
ACAO_PAGINA = re.compile(r"(\w+)\(\s*([1-9]\d*)\s*\)")


class PaginaOficial(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.token = None
        self.snapshot = None
        self.textos = []
        self.acoes = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("name") == "csrf-token":
            self.token = attrs.get("content")
        if "data-csrf" in attrs and not self.token:
            self.token = attrs["data-csrf"]
        snapshot = attrs.get("wire:snapshot")
        if snapshot and json.loads(snapshot).get("memo", {}).get("name") == "official-diaries":
            self.snapshot = snapshot
        acao = ACAO_PAGINA.fullmatch((attrs.get("wire:click") or "").strip())
        if acao:
            self.acoes.append((acao[1], int(acao[2])))

    def handle_data(self, data):
        if data.strip():
            self.textos.append(data.strip())


def enviar(sessao, token, snapshot, metodo, atualizacoes, parametros):
    corpo = {
        "_token": token,
        "components": [{
            "snapshot": snapshot,
            "updates": atualizacoes,
            "calls": [{"path": "", "method": metodo, "params": parametros}],
        }],
    }
    pedido = Request(LIVEWIRE, data=json.dumps(corpo).encode(), headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Livewire": "",
    })
    time.sleep(1)
    with sessao.open(pedido, timeout=30) as resposta:
        componente = json.load(resposta)["components"][0]
    snapshot = componente["snapshot"]
    estado = json.loads(snapshot)["data"]
    return snapshot, estado, PaginaOficial(componente["effects"]["html"])


def contar(sessao, token, snapshot, inicio=None, fim=None):
    """Conta as edições no estado da busca, com filtro de datas opcional."""
    filtros = {
        "number": None,
        "initialDate": inicio.isoformat() if inicio else None,
        "finalDate": fim.isoformat() if fim else None,
    }
    snapshot, estado, pagina = enviar(sessao, token, snapshot, "search", filtros, [])
    ultima = int(estado["totalPages"])
    if ultima > 1:
        metodos = {metodo for metodo, destino in pagina.acoes if destino == ultima}
        if len(metodos) != 1:
            raise ValueError(f"O HTML não identificou uma ação única para a última página ({ultima}).")
        snapshot, estado, pagina = enviar(sessao, token, snapshot, metodos.pop(), {}, [ultima])

    if any(estado[campo] not in (valor, "" if valor is None else valor)
           for campo, valor in filtros.items()):
        raise ValueError("O portal retornou filtros diferentes dos solicitados.")

    resultados = estado["searchResults"][0]
    if not resultados and ultima <= 1:
        return 0
    if int(estado["page"]) != ultima or int(estado["totalPages"]) != ultima:
        raise ValueError("O portal não confirmou a última página da consulta.")
    faixas = set(FAIXA.findall(" ".join(pagina.textos)))
    if len(faixas) != 1:
        raise ValueError("A última página não trouxe uma faixa única de resultados.")
    primeiro, ultimo, anunciado = (int(n.replace(".", "")) for n in faixas.pop())
    if not 1 <= primeiro <= ultimo <= anunciado or ultimo - primeiro + 1 != len(resultados):
        raise ValueError("A faixa exibida diverge dos registros da última página.")
    if ultimo != anunciado:
        print(f"Portal anuncia {anunciado}, mas a listagem termina em {ultimo}.")
    return ultimo


def gravar(checagem, total, recentes):
    import pyarrow as pa
    import pyarrow.parquet as pq

    esquema = pa.schema([
        ("data_checagem", pa.timestamp("us", tz="America/Sao_Paulo")),
        ("fonte", pa.string()),
        ("url", pa.string()),
        ("arquivos_encontrados", pa.int64()),
        ("ultimos_60_dias", pa.int64()),
    ])
    SAIDA.parent.mkdir(exist_ok=True)
    tabela = pa.Table.from_pylist([{
        "data_checagem": checagem,
        "fonte": "Diário Oficial de Macapá",
        "url": PORTAL,
        "arquivos_encontrados": total,
        "ultimos_60_dias": recentes,
    }], schema=esquema)
    temporario = SAIDA.with_suffix(".parquet.tmp")
    pq.write_table(tabela, temporario)
    temporario.replace(SAIDA)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inicio", type=date.fromisoformat, nargs="?")
    parser.add_argument("fim", type=date.fromisoformat, nargs="?")
    args = parser.parse_args()
    checagem = datetime.now(ZoneInfo("America/Sao_Paulo"))
    fim = args.fim or checagem.date()
    inicio = args.inicio or fim - timedelta(days=59)
    if (args.inicio is None) != (args.fim is None) or fim - inicio != timedelta(days=59):
        parser.error("Informe duas datas que cubram exatamente 60 dias ou execute sem argumentos.")
    try:
        sessao = build_opener(HTTPCookieProcessor(CookieJar()))
        with sessao.open(PORTAL, timeout=30) as resposta:
            pagina = PaginaOficial(resposta.read().decode("utf-8"))
        if not pagina.token or not pagina.snapshot:
            raise ValueError("O HTML inicial não trouxe o token ou o componente official-diaries.")
        total = contar(sessao, pagina.token, pagina.snapshot)
        recentes = contar(sessao, pagina.token, pagina.snapshot, inicio, fim)
        if recentes > total:
            raise ValueError("O total filtrado supera o total sem filtro.")
        gravar(checagem, total, recentes)
    except (URLError, OSError, ValueError, KeyError, IndexError, TypeError, ImportError) as erro:
        parser.exit(1, f"Falha na consulta ao portal oficial: {erro}\n")
    print(f"{SAIDA.name} | sem filtro: {total} | {inicio} a {fim}: {recentes}")


if __name__ == "__main__":
    main()
