<<<<<<< HEAD
# Coleta de diários oficiais municipais

O projeto coleta e verifica as edições de Macapá (AP) e Fortaleza (CE). A janela padrão inclui o dia da execução e os 59 dias anteriores, no horário de Brasília. A coleta entregue cobre **01/10/2026 a 29/11/2026**, com 37 documentos distintos em Macapá e 38 em Fortaleza. As datas exatas constam no inventário e no relatório.

## Como executar

1. Na raiz do projeto, prepare as dependências. Exemplo para Debian ou Ubuntu com Python 3.12.

   ```bash
   sudo apt install python3-venv poppler-utils tesseract-ocr tesseract-ocr-por
   python3 -m venv .venv
   .venv/bin/python -m pip install pyarrow
   ```

2. Execute os dois coletores e a verificação com um comando.

   ```bash
   .venv/bin/python pipeline.py
   ```

   Para repetir uma janela exata, passe as duas datas em ISO 8601, por exemplo `.venv/bin/python pipeline.py 2026-10-01 2026-11-29`.

3. Para conferir os arquivos já gerados, execute `.venv/bin/python verificar_coleta.py`. Use `--fonte macapa` ou `--fonte fortaleza` para conferir um município. O pipeline termina com código diferente de zero se uma coleta ou verificação falhar. Sinalizações de OCR aparecem como revisão.

## Como cada script participa

| Script | Função |
| --- | --- |
| [pipeline.py](pipeline.py) | Define uma janela comum, executa os coletores em sequência e imprime o relatório. |
| [Macapa/coletor_macapa.py](Macapa/coletor_macapa.py) | Percorre o catálogo Livewire com o filtro de datas e confere as páginas e as faixas exibidas. Resolve o PDF ou extrai o texto da página oficial. |
| [Macapa/checar_portal_macapa.py](Macapa/checar_portal_macapa.py) | Compartilha a leitura do estado Livewire com o coletor. Como script, compara as contagens do catálogo com e sem filtro. |
| [Fortaleza/checar_portal_fortaleza.py](Fortaleza/checar_portal_fortaleza.py) | Consulta por mês, solicita 30 registros por página, confere a paginação e filtra pelas datas exatas. Respeita o intervalo do portal e interrompe a consulta se houver exigência de CAPTCHA. |
| [Fortaleza/coletor_fortaleza.py](Fortaleza/coletor_fortaleza.py) | Usa esse inventário, baixa os PDFs e reconhece cópias da mesma edição por SHA-256. |
| [engines/motor_processamento.py](engines/motor_processamento.py) | Extrai texto nativo com Poppler e usa Tesseract em português nas páginas cujo texto nativo falha na checagem de legibilidade. |
| [engines/metadados.py](engines/metadados.py) | Define os esquemas e grava os inventários e as métricas. |
| [engines/reaproveitamento.py](engines/reaproveitamento.py) | Localiza edições já processadas com sucesso para reutilizar texto e métricas. |
| [verificar_coleta.py](verificar_coleta.py) | Confronta inventário, textos e observabilidade, apontando ausências, duplicatas e problemas de extração. |

## Dados e evidência de completude

Cada município gera `metadados/inventario_*.parquet`, `metadados/observabilidade.parquet` e `dados_extraidos/diarios_*.parquet`. Parquet oferece colunas tipadas, compressão do texto e leitura seletiva. Os diários incluem data, número, tipo, URL original, texto integral e horário da coleta com fuso. O tipo segue o rótulo da fonte, o título e o nome do arquivo, nessa ordem. Os marcadores “extra” e “suplemento” têm tipos próprios. “Ordinária” e a ausência de marcador resultam em `normal`.

A cobertura é aferida contra o catálogo oficial paginado. Em Fortaleza, 40 entradas corresponderam a 38 documentos. As edições 18438 e 18434 tinham uma cópia idêntica cada, registrada na observabilidade com referência ao documento guardado. Em Macapá, foram 37 de 37, com 14 edições sinalizadas para revisão de OCR.

## Limites e uso de IA

O estado Livewire de Macapá é a dependência mais frágil. Mudanças nos filtros ou nas ações de paginação podem interromper a coleta. Em Fortaleza, mudanças no contrato da busca podem invalidar as contagens. A revisão de OCR foi amostral. Com mais tempo, compararia as páginas sinalizadas com os PDFs originais para medir erros de transcrição.

Usei IA para implementar e revisar coletores, extração e verificação. Durante a revisão, ajustei a organização dos arquivos, removi o filtro fixo de teste e conferi os logs e as duplicatas contra os metadados.
=======
# Sigalei-Desafio-Ingestao
>>>>>>> 1fed0f8c855cf7555bf00c754fc753b87a9a1e87
