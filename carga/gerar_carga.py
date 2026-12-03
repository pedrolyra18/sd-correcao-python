#!/usr/bin/env python3
"""Gerador de carga de teste: 50 programas Python x 10 casos de teste.

Comandos:
  gerar        grava os 50 programas e os 5 exercicios em carga/saida/ (inspecao)
  executar     cria os exercicios, envia os 50 programas, aguarda a correcao e
               imprime tempo total, notas e distribuicao por trabalhador
  demo-falha   cria 1 submissao lenta (10 casos x 3,5 s = ~35 s) para o teste de falha

Os 50 programas = 5 exercicios x 10 variantes:
  5 corretos (3 implementacoes + 2 variantes), 1 correto-lento (sleep 0,3 s/caso),
  1 com bug (nota parcial), 1 loop infinito (TIMEOUT), 1 com erro de execucao,
  1 que imprime constante.
"""
import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests

# ------------------------------------------------------------------ exercicios
def _casos(entradas, ref):
    return [{"entrada": e + "\n", "saida": str(ref(e)) + "\n"} for e in entradas]


def _fat(n):
    r = 1
    for i in range(2, n + 1):
        r *= i
    return r


EXERCICIOS = {
    "soma": {
        "casos": _casos(["1 2", "0 0", "-5 3", "100 200", "-7 -8", "12345 54321",
                         "0 9", "-1 1", "999 1", "7 -20"],
                        lambda e: sum(map(int, e.split()))),
        "corretos": [
            "a, b = map(int, input().split())\nprint(a + b)\n",
            "import sys\nx = sys.stdin.read().split()\nprint(int(x[0]) + int(x[1]))\n",
            "print(sum(map(int, input().split())))\n"],
        "bug": "a, b = map(int, input().split())\nprint(abs(a) + abs(b))\n",
        "erro": "a, b = map(int, input().split())\nprint(a // (b - b))\n"},
    "paridade": {
        "casos": _casos(["0", "1", "2", "3", "10", "15", "100", "101", "-4", "-3"],
                        lambda e: "par" if int(e) % 2 == 0 else "impar"),
        "corretos": [
            "n = int(input())\nprint('par' if n % 2 == 0 else 'impar')\n",
            "print(['par', 'impar'][int(input()) % 2])\n",
            "n = int(input())\nprint('impar' if n & 1 else 'par')\n"],
        "bug": "n = int(input())\nprint('par' if n % 2 == 0 and n != 0 else 'impar')\n",
        "erro": "n = int(input())\nprint(lista[n])\n"},
    "fatorial": {
        "casos": _casos(["0", "1", "2", "3", "4", "5", "6", "7", "8", "10"],
                        lambda e: _fat(int(e))),
        "corretos": [
            "n = int(input())\nr = 1\nfor i in range(2, n + 1):\n    r *= i\nprint(r)\n",
            "import math\nprint(math.factorial(int(input())))\n",
            "def f(n):\n    return 1 if n < 2 else n * f(n - 1)\nprint(f(int(input())))\n"],
        "bug": "n = int(input())\nr = 1\nfor i in range(1, n):\n    r *= i\nprint(r)\n",
        "erro": "print(int(input()) / 0)\n"},
    "inverter": {
        "casos": _casos(["abc", "Python", "A", "racecar", "Ola Mundo", "12345",
                         "SistemasDistribuidos", "ab", "xY z", "CESUPA"],
                        lambda e: e[::-1]),
        "corretos": [
            "print(input()[::-1])\n",
            "s = input()\nprint(''.join(reversed(s)))\n",
            "s = input()\nr = ''\nfor c in s:\n    r = c + r\nprint(r)\n"],
        "bug": "print(input()[::-1].lower())\n",
        "erro": "print(input()[100])\n"},
    "maximo": {
        "casos": _casos(["3 1 2", "-5 -2 -9", "10", "7 7 7", "100 20 3", "0 -1",
                         "5 12 9 30 2", "-100 50", "8 15", "1 2 3 4 5 6 7 8 9 10"],
                        lambda e: max(map(int, e.split()))),
        "corretos": [
            "print(max(map(int, input().split())))\n",
            "v = list(map(int, input().split()))\nm = v[0]\nfor x in v:\n    if x > m:\n        m = x\nprint(m)\n",
            "print(sorted(map(int, input().split()))[-1])\n"],
        "bug": "print(max(input().split()))\n",
        "erro": "v = list(map(int, input().split()))\nprint(v[len(v)])\n"},
}

INFINITO = "input()\nwhile True:\n    pass\n"
CONSTANTE = "input()\nprint(0)\n"


def montar_programas():
    """Devolve lista de dicts {n, aluno, exercicio, categoria, codigo}."""
    progs, n = [], 0
    for ex, d in EXERCICIOS.items():
        c = d["corretos"]
        variantes = [
            ("correto", c[0]), ("correto", c[1]), ("correto", c[2]),
            ("correto", f"# solucao alternativa\n{c[0]}"),
            ("correto", f"# versao final\n{c[1]}"),
            ("lento", "import time\ntime.sleep(0.3)\n" + c[2]),
            ("bug", d["bug"]), ("infinito", INFINITO),
            ("erro", d["erro"]), ("constante", CONSTANTE)]
        for cat, codigo in variantes:
            n += 1
            progs.append({"n": n, "aluno": f"aluno{n:02d}", "exercicio": ex,
                          "categoria": cat, "codigo": codigo})
    assert len(progs) == 50 and all(len(d["casos"]) == 10 for d in EXERCICIOS.values())
    return progs


# ------------------------------------------------------------------ HTTP (R3)
def chamar(metodo, url, tentativas=4, **kw):
    """timeout + retry com backoff 0.5*2**t; 5xx e erros de rede sao repetidos."""
    ultimo = None
    for t in range(tentativas):
        try:
            r = requests.request(metodo, url, timeout=(3, 10), **kw)
            if r.status_code < 500:
                return r
            ultimo = RuntimeError(f"HTTP {r.status_code}")
        except requests.RequestException as e:
            ultimo = e
        if t < tentativas - 1:
            time.sleep(0.5 * 2 ** t)
    raise ultimo


def criar_exercicio(api, ex, casos, timeout_s=2):
    r = chamar("POST", f"{api}/exercicios", json={"id": ex, "casos": casos, "timeout_s": timeout_s})
    r.raise_for_status()


def enviar(api, chave, aluno, ex, codigo):
    r = chamar("POST", f"{api}/submissoes", headers={"Idempotency-Key": chave},
               json={"aluno": aluno, "exercicio_id": ex, "codigo": codigo})
    if r.status_code not in (200, 202):
        raise RuntimeError(f"{r.status_code}: {r.text}")
    return r.status_code, r.json()["submissao_id"]


# ------------------------------------------------------------------- comandos
def cmd_gerar(args):
    saida = os.path.join(os.path.dirname(os.path.abspath(__file__)), "saida")
    os.makedirs(os.path.join(saida, "programas"), exist_ok=True)
    for p in montar_programas():
        nome = f"{p['n']:02d}_{p['exercicio']}_{p['categoria']}.py"
        with open(os.path.join(saida, "programas", nome), "w") as f:
            f.write(p["codigo"])
    for ex, d in EXERCICIOS.items():
        with open(os.path.join(saida, f"{ex}.casos.json"), "w") as f:
            json.dump({"id": ex, "timeout_s": 2, "casos": d["casos"]}, f, indent=2)
    print(f"50 programas e 5 exercicios gravados em {saida}")


def cmd_executar(args):
    api, run = args.api.rstrip("/"), args.run or str(int(time.time()))
    progs = montar_programas()
    for ex, d in EXERCICIOS.items():
        criar_exercicio(api, ex, d["casos"], timeout_s=2)
    print(f"[{run}] enviando {len(progs)} programas (10 casos cada) para {api}")
    t0 = time.time()
    with ThreadPoolExecutor(10) as pool:
        envios = list(pool.map(
            lambda p: enviar(api, f"carga-{run}-{p['n']:03d}", p["aluno"], p["exercicio"], p["codigo"]),
            progs))
    ids = {p["n"]: sid for p, (_, sid) in zip(progs, envios)}
    print(f"envio concluido em {time.time() - t0:.1f}s")

    # idempotencia: reenviar a MESMA chave devolve o MESMO pedido (HTTP 200)
    for p in progs[:3]:
        cod, sid = enviar(api, f"carga-{run}-{p['n']:03d}", p["aluno"], p["exercicio"], p["codigo"])
        assert sid == ids[p["n"]] and cod == 200, "idempotencia violada!"
    print("idempotencia OK: reenvio com a mesma Idempotency-Key devolveu o pedido original")

    pendentes, resultados = dict(ids), {}
    limite = time.time() + args.espera
    while pendentes and time.time() < limite:
        for n, sid in list(pendentes.items()):
            r = chamar("GET", f"{api}/submissoes/{sid}").json()
            if r.get("status") == "CORRIGIDA":
                resultados[n] = r
                del pendentes[n]
        if pendentes:
            time.sleep(1)
    total = time.time() - t0
    print(f"\n=== {len(resultados)}/{len(progs)} corrigidos em {total:.1f}s "
          f"(do primeiro envio ao ultimo resultado) ===")

    por_cat = defaultdict(list)
    for p in progs:
        r = resultados.get(p["n"])
        if r:
            por_cat[p["categoria"]].append(r)
    esperado = {"correto": lambda r: r["acertos"] == 10, "lento": lambda r: r["acertos"] == 10,
                "infinito": lambda r: r["acertos"] == 0 and all(c["status"] == "TIMEOUT" for c in r["casos"]),
                "erro": lambda r: r["acertos"] == 0 and all(c["status"] == "ERRO_EXECUCAO" for c in r["casos"]),
                "bug": lambda r: 0 < r["acertos"] < 10, "constante": lambda r: r["acertos"] < 10}
    ok = len(resultados) == len(progs)
    print(f"{'categoria':10} {'qtd':>3} {'nota media':>10} {'tempo medio':>12}  validacao")
    for cat, rs in por_cat.items():
        v = all(esperado[cat](r) for r in rs)
        ok &= v
        print(f"{cat:10} {len(rs):3} {sum(r['acertos'] for r in rs) / len(rs):10.1f} "
              f"{sum(r['tempo_ms'] for r in rs) / len(rs) / 1000:11.2f}s  {'OK' if v else 'FALHOU'}")
    print("\nprogramas por trabalhador:", dict(Counter(r["worker_id"] for r in resultados.values())))
    rk = chamar("GET", f"{api}/ranking?forte=1").json()
    print("ranking (top 5):", [(l["posicao"], l["aluno"], l["nota_media"]) for l in rk["ranking"][:5]])
    print("RESULTADO DA CARGA:", "OK" if ok else "FALHOU")
    print(f"TEMPO_TOTAL_S={total:.1f}")
    return 0 if ok else 1


def cmd_demo_falha(args):
    api = args.api.rstrip("/")
    casos = [{"entrada": "1\n", "saida": "ok\n"}] * 10
    criar_exercicio(api, "lento35", casos, timeout_s=10)
    codigo = "import time\ninput()\ntime.sleep(3.5)\nprint('ok')\n"
    _, sid = enviar(api, f"falha-{int(time.time())}", "aluno-falha", "lento35", codigo)
    print(f"submissao lenta enviada (10 casos x 3,5 s = ~35 s)")
    print(f"SID={sid}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gerar").set_defaults(f=cmd_gerar)
    for nome, f in (("executar", cmd_executar), ("demo-falha", cmd_demo_falha)):
        s = sub.add_parser(nome)
        s.add_argument("--api", default=os.environ.get("API"), required=not os.environ.get("API"))
        s.add_argument("--run", help="identificador da rodada (muda as Idempotency-Keys)")
        s.add_argument("--espera", type=int, default=600, help="segundos aguardando resultados")
        s.set_defaults(f=f)
    a = ap.parse_args()
    sys.exit(a.f(a) or 0)
