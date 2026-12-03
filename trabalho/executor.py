"""Execucao isolada de programas de alunos (R2).

Cada caso de teste roda em um SUBPROCESSO proprio do interpretador Python:
  * `python -I -B` (modo isolado: ignora variaveis de ambiente e site do usuario);
  * novo grupo de processos (start_session) para matar filhos em caso de timeout;
  * usuario sem privilegios (`sandbox`) quando o trabalhador roda como root;
    na instancia, o iptables bloqueia TODA saida de rede desse usuario
    (inclusive o endpoint de metadados 169.254.169.254 => credenciais do LabRole);
  * limites de CPU, memoria, tamanho de arquivo, processos e descritores;
  * stdout/stderr vao para ARQUIVOS (nao pipes) com RLIMIT_FSIZE => print infinito
    nao consome a memoria do trabalhador;
  * timeout por caso (padrao do exercicio) com SIGKILL no grupo inteiro.
"""
import math
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time

MEM_MB = int(os.environ.get("LIMITE_MEM_MB", "256"))
MAX_TIMEOUTS_SEGUIDOS = int(os.environ.get("MAX_TIMEOUTS_SEGUIDOS", "3"))
MAX_LEITURA = 64 * 1024


def _limites(timeout_s):
    cpu = int(math.ceil(timeout_s)) + 1

    def aplicar():  # roda no filho, antes do exec
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_AS, (MEM_MB << 20, MEM_MB << 20))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return aplicar


def _normalizar(txt):
    linhas = txt.replace("\r\n", "\n").rstrip().split("\n")
    return "\n".join(l.rstrip() for l in linhas)


def _matar_grupo(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _ler(caminho):
    with open(caminho, "rb") as f:
        return f.read(MAX_LEITURA).decode("utf-8", errors="replace")


def rodar_caso(prog, base, entrada, esperado, timeout_s, usuario):
    d = tempfile.mkdtemp(prefix="c_", dir=base)
    os.chmod(d, 0o777)
    f_in, f_out, f_err = (os.path.join(d, n) for n in ("in", "out", "err"))
    with open(f_in, "w", encoding="utf-8") as fh:
        fh.write(entrada)
    t0 = time.monotonic()
    rc = None
    with open(f_in, "rb") as fin, open(f_out, "wb") as fout, open(f_err, "wb") as ferr:
        p = subprocess.Popen(
            [sys.executable, "-I", "-B", prog],
            stdin=fin, stdout=fout, stderr=ferr, cwd=d, close_fds=True,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                 "PYTHONIOENCODING": "utf-8"},
            start_new_session=True, preexec_fn=_limites(timeout_s),
            user=usuario or None)
        try:
            rc = p.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            rc = None
        finally:
            _matar_grupo(p.pid)
            if rc is None:
                p.wait()
    ms = int((time.monotonic() - t0) * 1000)
    if rc is None or rc == -signal.SIGXCPU:
        return {"status": "TIMEOUT", "ms": ms}
    if rc != 0:
        return {"status": "ERRO_EXECUCAO", "ms": ms,
                "detalhe": _ler(f_err).strip()[-160:]}
    ok = _normalizar(_ler(f_out)) == _normalizar(esperado)
    return {"status": "OK" if ok else "ERRADO", "ms": ms}


def corrigir_programa(codigo, casos, timeout_s, usuario=None):
    """Roda os N casos de UM programa (executado em um processo do pool)."""
    base = tempfile.mkdtemp(prefix="prog_")
    os.chmod(base, 0o755)
    prog = os.path.join(base, "programa.py")
    with open(prog, "w", encoding="utf-8") as f:
        f.write(codigo)
    os.chmod(prog, 0o644)
    t0 = time.monotonic()
    resultados, seguidos = [], 0
    try:
        for i, c in enumerate(casos, 1):
            if seguidos >= MAX_TIMEOUTS_SEGUIDOS:
                # disjuntor: programa que estoura o tempo N vezes seguidas e
                # provavelmente um loop infinito; nao gasta mais CPU da turma
                r = {"status": "TIMEOUT", "ms": 0, "pulado": True}
            else:
                r = rodar_caso(prog, base, c["entrada"], c["saida"], timeout_s, usuario)
            r["caso"] = i
            seguidos = seguidos + 1 if r["status"] == "TIMEOUT" else 0
            resultados.append(r)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return {"acertos": sum(1 for r in resultados if r["status"] == "OK"),
            "total": len(casos), "casos": resultados,
            "tempo_ms": int((time.monotonic() - t0) * 1000)}
