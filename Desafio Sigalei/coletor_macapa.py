"""Coleta edições e texto integral do Diário Oficial de Macapá."""

import argparse
import csv
import json
import logging
import re
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from hashlib import sha256
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, build_opener
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from checar_portal_macapa import FAIXA, PORTAL, PaginaOficial, enviar

LOG = logging.getLogger(__name__)
FUSO = ZoneInfo("America/Sao_Paulo")
SAIDA = Path(__file__).parent / "dados_macapa" / "diarios_macapa.parquet"
EDICAO_TESTE = "5420"
OBSERVABILIDADE = Path(__file__).parent / "metadados" / "observabilidade.parquet"
ESQUEMA = pa.schema([
    ("data_publicacao", pa.date32()),
    ("numero_edicao", pa.string()),
    ("tipo", pa.string()),
    ("url_documento_original", pa.string()),
    ("tipo_URL", pa.string()),
    ("texto_completo", pa.string()),
    ("data_coleta", pa.string()),
])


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
])


def listar_edicoes(sessao, inicio, fim):
    with sessao.open(PORTAL, timeout=30) as resposta:
        pagina = PaginaOficial(resposta.read().decode("utf-8"))
    if not pagina.token or not pagina.snapshot:
        raise ValueError("O catálogo não forneceu o estado inicial da busca.")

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
                # O snapshot observado fornece o título, sem campo separado para tipo.
                "tipo": item.get("type") or item.get("tipo") or item["title"],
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


def legivel(texto):
    caracteres = [letra for letra in texto if not letra.isspace()]
    return bool(caracteres) and any(letra.isalpha() for letra in caracteres) and (
        sum(letra == "\ufffd" or unicodedata.category(letra) == "Co" for letra in caracteres)
        / len(caracteres) < 0.02
    )


def executar(*comando, entrada=None):
    return subprocess.run(
        comando, input=entrada, check=True, capture_output=True, timeout=120
    ).stdout


def registrar_metricas(conteudo, texto, total, nativas, tentativas_ocr, palavras, erros, revisar, render, ocr):
    if nativas == total:
        metodo = "html" if total == 0 else "nativo"
    else:
        metodo = "hibrido" if nativas else "ocr"
    status = "PARTIAL_SUCCESS" if erros and texto else "FAILED" if erros else "SUCCESS"
    metricas = {
        "hash_documento": sha256(conteudo).hexdigest(),
        "quantidade_paginas": total or None,
        "quantidade_caracteres": len(texto),
        "metodo_extracao": metodo,
        "confianca_ocr": round(sum(palavras) / len(palavras), 2) if palavras else None,
        "paginas_com_erro": erros,
        "paginas_para_revisao": revisar,
        "status_extracao": status,
        "requer_reprocessamento": bool(erros or revisar),
        "paginas_ocr": tentativas_ocr,
        "tempo_renderizacao_s": round(render, 3),
        "tempo_ocr_s": round(ocr, 3),
    }
    LOG.info("Métricas de extração | %s", json.dumps(metricas, ensure_ascii=False))
    return metricas


def girar_pgm(imagem, graus):
    formato, dimensoes, nivel, pixels = imagem.split(b"\n", 3)
    largura, altura = map(int, dimensoes.split())
    if formato != b"P5" or nivel != b"255" or len(pixels) != largura * altura:
        raise ValueError("Imagem PGM inválida para rotação.")
    if graus == 180:
        return imagem[:-len(pixels)] + pixels[::-1]

    girada = bytearray(len(pixels))
    for y in range(altura):
        linha = pixels[y * largura:(y + 1) * largura]
        if graus == 90:
            girada[altura - y - 1::altura] = linha
        else:
            girada[y::altura] = linha[::-1]
    return f"P5\n{altura} {largura}\n255\n".encode() + girada


def ler_ocr(imagem, pasta, modo):
    saida = Path(pasta) / "pagina"
    executar(
        "tesseract", "stdin", str(saida), "-l", "por", "--dpi", "300",
        "--psm", str(modo), "txt", "tsv", entrada=imagem,
    )
    texto = saida.with_suffix(".txt").read_text(encoding="utf-8")
    with saida.with_suffix(".tsv").open(encoding="utf-8", newline="") as arquivo:
        palavras = [
            (linha["text"], float(linha["conf"]))
            for linha in csv.DictReader(arquivo, delimiter="\t", quoting=csv.QUOTE_NONE)
            if linha["level"] == "5" and linha["text"] and float(linha["conf"]) >= 0
        ]
    return texto, palavras


def pontuar_orientacao(palavras):
    pontos = 0.0
    for palavra, confianca in palavras:
        letras = "".join(letra for letra in palavra.upper() if letra.isalpha())
        pistas = set(letras) & set("AREM")
        if len(letras) >= 3 and pistas & {"A", "E"} and pistas & {"R", "M"}:
            pontos += max(confianca - 60, 0) * len(pistas)
    return pontos


def ocr_pagina(imagem, pasta):
    texto, palavras = ler_ocr(imagem, pasta, modo=1)
    media = sum(conf for _, conf in palavras) / len(palavras) if palavras else 0
    if media >= 75 and pontuar_orientacao(palavras) > 0 and legivel(texto):
        return texto, [conf for _, conf in palavras]

    melhor = pontuar_orientacao(palavras)
    angulo = 0
    pontuacoes = {0: round(melhor, 1)}
    for graus in (90, 180, 270):
        candidato, reconhecidas = ler_ocr(girar_pgm(imagem, graus), pasta, modo=3)
        pontos = pontuar_orientacao(reconhecidas)
        pontuacoes[graus] = round(pontos, 1)
        if pontos > melhor and legivel(candidato):
            texto, palavras, melhor, angulo = candidato, reconhecidas, pontos, graus
    LOG.info("Orientação OCR | rotação horária adicional: %d° | pontuação A/R/E/M: %s",
             angulo, pontuacoes)
    confiancas = [conf for _, conf in palavras]
    return texto, confiancas


def extrair_pdf(conteudo, observar=None):
    texto = executar("pdftotext", "-enc", "UTF-8", "-", "-", entrada=conteudo).decode()
    paginas = texto.removesuffix("\f").split("\f")
    nativas = tentativas_ocr = 0
    erros = {}
    revisar = []
    palavras = []
    tempo_render = tempo_ocr = 0.0

    with TemporaryDirectory() as pasta:
        for indice, pagina in enumerate(paginas, start=1):
            if legivel(pagina):
                nativas += 1
                continue
            tentativas_ocr += 1
            paginas[indice - 1] = ""
            LOG.info("OCR na página %d/%d", indice, len(paginas))
            try:
                inicio = time.perf_counter()
                imagem = executar(
                    "pdftoppm", "-r", "300", "-f", str(indice), "-l", str(indice),
                    "-singlefile", "-gray", "-", entrada=conteudo,
                )
                render = time.perf_counter() - inicio
                tempo_render += render
                inicio = time.perf_counter()
                extraido, confiancas = ocr_pagina(imagem, pasta)
                duracao = time.perf_counter() - inicio
                tempo_ocr += duracao
                if not legivel(extraido):
                    raise ValueError("Texto sem conteúdo aproveitável após OCR.")
                media = sum(confiancas) / len(confiancas) if confiancas else None
                if media is None or media < 75:
                    revisar.append(indice)
                palavras.extend(confiancas)
                paginas[indice - 1] = extraido
                LOG.info(
                    "Página %d/%d | render %.2f s | OCR %.2f s | %d caracteres | confiança %s",
                    indice, len(paginas), render, duracao, len(extraido),
                    f"{media:.1f}" if media is not None else "indisponível",
                )
            except FileNotFoundError as erro:
                erros[indice] = f"Executável ou saída ausente: {erro.filename}."
                paginas[indice:] = [""] * (len(paginas) - indice)
                break
            except subprocess.CalledProcessError as erro:
                detalhe = erro.stderr.decode(errors="replace").strip()
                erros[indice] = f"{erro.cmd[0]} falhou. {detalhe}"
            except (OSError, subprocess.TimeoutExpired, ValueError) as erro:
                erros[indice] = str(erro)
            if indice in erros:
                LOG.warning("Falha na página %d: %s", indice, erros[indice])

    texto = "\n\n".join(pagina.strip() for pagina in paginas)
    metricas = registrar_metricas(
        conteudo, texto.strip(), len(paginas), nativas, tentativas_ocr, palavras,
        list(erros), revisar, tempo_render, tempo_ocr,
    )
    if observar is not None:
        observar(metricas)
    if erros:
        detalhes = "; ".join(f"página {numero}: {erro}" for numero, erro in erros.items())
        raise ValueError(f"Extração incompleta ({detalhes}).")
    return texto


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


def gravar_observabilidade(linhas):
    tabela = pa.Table.from_pylist(linhas, schema=ESQUEMA_OBSERVABILIDADE)
    OBSERVABILIDADE.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=OBSERVABILIDADE.parent) as pasta:
        temporario = Path(pasta) / OBSERVABILIDADE.name
        pq.write_table(tabela, temporario)
        temporario.replace(OBSERVABILIDADE)
    LOG.info("Observabilidade gravada em %s | %d edições", OBSERVABILIDADE, len(linhas))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inicio", nargs="?", type=date.fromisoformat)
    parser.add_argument("fim", nargs="?", type=date.fromisoformat)
    parser.add_argument("--todas", action="store_true", help="Coleta todas as edições do intervalo.")
    args = parser.parse_args()
    if (args.inicio is None) != (args.fim is None):
        parser.error("Informe ambas as datas ou execute sem argumentos.")
    fim = args.fim or datetime.now(FUSO).date()
    inicio = args.inicio or fim - timedelta(days=59)
    if inicio > fim:
        parser.error("A data inicial deve ser anterior ou igual à final.")
    saida = SAIDA if args.todas else SAIDA.with_name(f"{SAIDA.stem}_{EDICAO_TESTE}{SAIDA.suffix}")

    inicio_execucao = time.perf_counter()
    downloads = Downloads()
    encontrados = 0
    processados = 0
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
        if not args.todas:
            edicoes = {
                url: registro for url, registro in edicoes.items()
                if registro["numero_edicao"] == EDICAO_TESTE
            }
            if len(edicoes) != 1:
                raise ValueError(
                    f"Esperava uma entrada para a edição {EDICAO_TESTE} no catálogo, "
                    f"encontrei {len(edicoes)}."
                )
            LOG.info("Modo de teste | edição %s selecionada no catálogo", EDICAO_TESTE)
        encontrados = len(edicoes)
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
                    def observar(original, metricas):
                        linhas_observabilidade.append({
                            "numero_edicao": numero,
                            "url_documento_original": original,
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
        if linhas_observabilidade or codigo == 0:
            try:
                gravar_observabilidade(linhas_observabilidade)
            except (OSError, ValueError, TypeError) as erro:
                LOG.error("Falha ao gravar observabilidade: %s", erro)
                if codigo == 0:
                    codigo = 1
                    status = "falhou"
        LOG.info(
            "Resumo da coleta (%s) | %d/%d edições processadas | %d downloads concluídos "
            "| %d bytes recebidos | %.2f s em downloads | %.2f s no total",
            status, processados, encontrados, downloads.arquivos, downloads.bytes,
            downloads.segundos, time.perf_counter() - inicio_execucao,
        )
    return codigo


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(main())
