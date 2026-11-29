"""Coleta edições e texto integral do Diário Oficial de Macapá."""

import argparse
import logging
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, build_opener
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

RAIZ_PROJETO = Path(__file__).resolve().parents[1]

if __package__:
    from .checar_portal_macapa import FAIXA, PORTAL, PaginaOficial, enviar
else:
    sys.path.insert(0, str(RAIZ_PROJETO))
    from checar_portal_macapa import FAIXA, PORTAL, PaginaOficial, enviar

from engines.metadados import gravar_observabilidade, salvar_inventario
from engines.reaproveitamento import EdicoesAnteriores
from engines.motor_processamento import ESQUEMA, classificar_edicao, extrair_pdf, legivel, registrar_metricas

LOG = logging.getLogger(__name__)
FUSO = ZoneInfo("America/Sao_Paulo")
PASTA = Path(__file__).resolve().parent
SAIDA = PASTA / "dados_extraidos" / "diarios_macapa.parquet"
OBSERVABILIDADE = PASTA / "metadados" / "observabilidade.parquet"
INVENTARIO = OBSERVABILIDADE.with_name("inventario_macapa.parquet")


def listar_edicoes(sessao, inicio, fim):
    with sessao.open(PORTAL, timeout=30) as resposta:
        pagina = PaginaOficial(resposta.read().decode("utf-8"))
    if not pagina.token or not pagina.snapshot:
        raise ValueError("O catálogo não forneceu o estado inicial da busca.")

    # O portal devolve um snapshot atualizado a cada ação de busca ou paginação.
    token = pagina.token
    filtros = {"number": None, "initialDate": inicio.isoformat(), "finalDate": fim.isoformat()}
    snapshot, estado, pagina = enviar(sessao, token, pagina.snapshot, "search", filtros, [])
    total_paginas = int(estado["totalPages"])
    edicoes = {}
    for numero in range(1, max(1, total_paginas) + 1):
        if (
            int(estado["page"]) != numero
            or int(estado["totalPages"]) != total_paginas
            or (estado["initialDate"], estado["finalDate"]) != (inicio.isoformat(), fim.isoformat())
        ):
            raise ValueError(f"O catálogo mudou de página, contagem ou filtro inesperadamente em {numero}.")

        resultados = [item for item, _ in estado["searchResults"][0]]
        if not resultados and total_paginas > 1:
            raise ValueError(f"O catálogo retornou a página {numero} vazia.")
        for item in resultados:
            data = datetime.strptime(item["date"], "%d/%m/%Y").date()
            url = urljoin(PORTAL, item["link"])
            if not inicio <= data <= fim or not item["id"] or not item["link"]:
                raise ValueError(f"Edição fora do intervalo ou sem identificação na página {numero}.")
            if url in edicoes:
                raise ValueError(f"URL duplicada no catálogo: {url}")
            edicoes[url] = {
                "data_publicacao": data,
                "numero_edicao": str(item["id"]),
                "tipo": classificar_edicao(item["title"], url, item.get("type") or item.get("tipo")),
            }

        faixas = set(FAIXA.findall(" ".join(pagina.textos)))
        if faixas:
            faixa, = faixas
            primeiro, ultimo, _ = (int(valor.replace(".", "")) for valor in faixa)
            if (primeiro, ultimo) != (len(edicoes) - len(resultados) + 1, len(edicoes)):
                raise ValueError(f"A faixa exibida não confere com a contagem na página {numero}.")
        if numero < total_paginas:
            metodos = {metodo for metodo, destino in pagina.acoes if destino == numero + 1}
            if len(metodos) != 1:
                raise ValueError(f"Não foi possível identificar a ação para a página {numero + 1}.")
            snapshot, estado, pagina = enviar(sessao, token, snapshot, metodos.pop(), {}, [numero + 1])
    return edicoes


class PaginaDocumento(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.regiao = None
        self.ignorar = False
        self.textos = []
        self.pdfs = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag in {"article", "main"} and self.regiao is None:
            self.regiao = tag
        if tag in {"script", "style", "nav"} and self.regiao:
            self.ignorar = True
        if self.regiao and tag in {"a", "iframe", "embed", "object"}:
            atributos = dict(attrs)
            link = atributos.get("href") or atributos.get("src") or atributos.get("data")
            if link and urlsplit(link).path.lower().endswith(".pdf"):
                self.pdfs.append(link)

    def handle_endtag(self, tag):
        if tag in {"script", "style", "nav"}:
            self.ignorar = False
        if tag == self.regiao:
            self.regiao = None

    def handle_data(self, data):
        if self.regiao and not self.ignorar and data.strip():
            self.textos.append(data.strip())


@dataclass
class Downloads:
    arquivos: int = 0
    bytes: int = 0
    segundos: float = 0.0


def baixar(sessao, url, downloads):
    destino = urlsplit(url)
    if destino.scheme != "https" or destino.hostname != "macapa.ap.gov.br":
        raise ValueError(f"URL fora do domínio oficial verificado: {url}")
    time.sleep(1)
    inicio = time.perf_counter()
    with sessao.open(url, timeout=45) as resposta:
        conteudo = resposta.read()
        tipo = resposta.headers.get_content_type()
        encoding = resposta.headers.get_content_charset()
    duracao = time.perf_counter() - inicio
    tamanho = len(conteudo)
    downloads.arquivos += 1
    downloads.bytes += tamanho
    downloads.segundos += duracao
    LOG.info("Download concluído em %.2f s | %d bytes | %s", duracao, tamanho, url)
    return conteudo, tipo, encoding


def documento(sessao, url, downloads, observar):
    conteudo, tipo, encoding = baixar(sessao, url, downloads)
    if conteudo.startswith(b"%PDF-"):
        return url, "PDF", extrair_pdf(conteudo, partial(observar, url))
    if tipo != "text/html" or urlsplit(url).path.lower().endswith(".pdf"):
        raise ValueError("O link não retornou o documento esperado.")
    pagina = PaginaDocumento(conteudo.decode(encoding or "utf-8"))
    pdfs = {urljoin(url, link) for link in pagina.pdfs}
    # Uma página intermediária pode indicar o PDF que contém o texto integral.
    if len(pdfs) == 1:
        pdf, = pdfs
        conteudo, _, _ = baixar(sessao, pdf, downloads)
        if not conteudo.startswith(b"%PDF-"):
            raise ValueError("O PDF vinculado na página não retornou um PDF.")
        return pdf, "PDF", extrair_pdf(conteudo, partial(observar, pdf))
    texto = "\n".join(pagina.textos)
    if pdfs or not legivel(texto):
        raise ValueError("A página não forneceu um documento inequívoco com texto legível.")
    observar(url, registrar_metricas(conteudo, texto, 0, 0, 0, [], [], [], 0, 0))
    return url, "pagina", texto


def gravar_inventario(edicoes, inicio, fim):
    linhas = [
        {**registro, "data_publicacao": registro["data_publicacao"].isoformat(), "url_listada": url}
        for url, registro in edicoes.items()
    ]
    salvar_inventario(INVENTARIO, linhas, "Diário Oficial de Macapá", PORTAL,
                     inicio, fim, datetime.now(FUSO))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inicio", nargs="?", type=date.fromisoformat)
    parser.add_argument("fim", nargs="?", type=date.fromisoformat)
    parser.add_argument("--so-inventario", action="store_true", help="Salva a listagem sem baixar documentos.")
    args = parser.parse_args()
    if (args.inicio is None) != (args.fim is None):
        parser.error("Informe ambas as datas ou execute sem argumentos.")
    fim = args.fim or datetime.now(FUSO).date()
    inicio = args.inicio or fim - timedelta(days=59)
    if inicio > fim:
        parser.error("A data inicial deve ser anterior ou igual à final.")
    saida = SAIDA

    inicio_execucao = time.perf_counter()
    downloads = Downloads()
    encontrados = 0
    processados = 0
    reutilizadas = 0
    linhas_observabilidade = []
    codigo = 0
    status = "interrompida"
    sessao = build_opener(HTTPCookieProcessor(CookieJar()))
    urls = set()
    try:
        LOG.info("Consultando catálogo oficial de Macapá de %s a %s", inicio, fim)
        inicio_catalogo = time.perf_counter()
        edicoes = listar_edicoes(sessao, inicio, fim)
        LOG.info("Catálogo consultado em %.2f s | %d edições encontradas",
                 time.perf_counter() - inicio_catalogo, len(edicoes))
        encontrados = len(edicoes)
        gravar_inventario(edicoes, inicio, fim)
        if args.so_inventario:
            status = "inventário concluído"
            return 0
        anteriores = EdicoesAnteriores(saida, OBSERVABILIDADE)
        saida.parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=saida.parent) as pasta:
            temporario = Path(pasta) / saida.name
            with pq.ParquetWriter(
                temporario, ESQUEMA,
                write_statistics=[campo for campo in ESQUEMA.names if campo != "texto_completo"],
            ) as writer:
                for indice, (url, registro) in enumerate(edicoes.items(), start=1):
                    numero = registro["numero_edicao"]
                    LOG.info("[%d/%d] Processando edição %s", indice, encontrados, numero)
                    # A URL do catálogo pode apontar para uma página intermediária.
                    anterior = anteriores.buscar_listada(
                        url, numero, registro["data_publicacao"], registro["tipo"],
                    )
                    if anterior is not None:
                        tabela, metricas = anterior
                        original = metricas["url_documento_original"]
                        if original in urls:
                            raise ValueError(f"Mais de uma entrada aponta para o documento {original}.")
                        urls.add(original)
                        writer.write_table(tabela.cast(ESQUEMA))
                        linhas_observabilidade.append({**metricas, "url_listada": url})
                        reutilizadas += 1
                        processados += 1
                        continue

                    def observar(original, metricas):
                        linhas_observabilidade.append({
                            "numero_edicao": numero,
                            "url_documento_original": original,
                            "url_listada": url,
                            **metricas,
                        })

                    try:
                        original, tipo_url, texto = documento(sessao, url, downloads, observar)
                    except (ValueError, OSError, subprocess.SubprocessError) as erro:
                        raise ValueError(f"Edição {numero} ({url}): {erro}") from erro
                    if original in urls:
                        raise ValueError(f"Mais de uma entrada aponta para o documento {original}.")
                    urls.add(original)
                    writer.write_table(pa.Table.from_pylist([{
                        **registro,
                        "url_documento_original": original,
                        "tipo_URL": tipo_url,
                        "texto_completo": texto,
                        "data_coleta": datetime.now(FUSO).isoformat(timespec="seconds"),
                    }], schema=ESQUEMA))
                    processados += 1
                    del texto
            temporario.replace(saida)
        status = "concluída"
        LOG.info("Parquet gravado em %s", saida)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as erro:
        status = "falhou"
        LOG.error("Falha na coleta de Macapá: %s", erro)
        codigo = 1
    except KeyboardInterrupt:
        LOG.warning("Coleta interrompida pelo usuário")
        codigo = 130
    finally:
        if codigo == 0 and not args.so_inventario:
            try:
                gravar_observabilidade(linhas_observabilidade, OBSERVABILIDADE)
            except (OSError, ValueError, TypeError) as erro:
                LOG.error("Falha ao gravar observabilidade: %s", erro)
                if codigo == 0:
                    codigo = 1
                    status = "falhou"
        LOG.info(
            "Resumo da coleta (%s) | %d/%d edições processadas | %d reutilizadas | %d downloads concluídos "
            "| %d bytes recebidos | %.2f s em downloads | %.2f s no total",
            status, processados, encontrados, reutilizadas, downloads.arquivos, downloads.bytes,
            downloads.segundos, time.perf_counter() - inicio_execucao,
        )
    return codigo


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(main())
