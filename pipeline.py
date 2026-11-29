"""Executa os dois coletores na mesma janela e emite o relatório de verificação."""

import argparse
import subprocess
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from verificar_coleta import FONTES, RAIZ, relatar


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inicio", nargs="?", type=date.fromisoformat)
    parser.add_argument("fim", nargs="?", type=date.fromisoformat)
    args = parser.parse_args()
    if (args.inicio is None) != (args.fim is None):
        parser.error("Informe as duas datas ou execute sem argumentos.")
    fim = args.fim or datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    inicio = args.inicio or fim - timedelta(days=59)
    if inicio > fim:
        parser.error("A data inicial deve ser anterior ou igual à final.")

    print(f"Coleta de {inicio} a {fim}", flush=True)
    # Uma falha em um município ainda permite coletar e verificar o outro.
    concluidas = []
    falhas = {}
    for fonte, pacote in FONTES.items():
        resultado = subprocess.run([
            sys.executable, "-m", f"{pacote}.coletor_{fonte}", inicio.isoformat(), fim.isoformat(),
        ], cwd=RAIZ, check=False)
        if resultado.returncode == 0:
            concluidas.append(fonte)
        else:
            falhas[fonte] = resultado.returncode

    print("\nRelatório da execução")
    for fonte, codigo in falhas.items():
        print(f"{FONTES[fonte]} | ERRO na coleta (código {codigo}) | verificação da rodada indisponível")
    aprovado = relatar(concluidas, (inicio, fim))
    return 0 if aprovado and not falhas else 1


if __name__ == "__main__":
    raise SystemExit(main())
