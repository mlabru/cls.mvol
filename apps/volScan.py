# -*- coding: utf-8 -*-
"""
Centro Logístico de Simulação Meteorológica
Copyright (c) 1995-2026, Instituto de Controle do Espaço Aéreo

volScan
varre os diretórios de .mvol sincronizados (vol_sync.sh) e registra/atualiza
cada volume na tabela volumes do catalog.db compartilhado (vol_dbase).

fluxo (scan):
  1. lista os *.mvol de cada --raw-dir, já com caminho canônico e tamanho
     (list_mvol_files: os.scandir com o stat no meio da leitura do diretório);
  2. fase de LEITURA: para cada arquivo, extrai radar/alcance/timestamp do
     nome e compara com o registro atual no banco para decidir a ação
     (inserir, atualizar, pular ou ignorar -- _decide_action);
  3. fase SEM TRANSAÇÃO: calcula o SHA1 só dos arquivos novos/alterados
     (é a parte lenta: lê o arquivo inteiro) e confere se o .mvol é um
     HDF5 legível (check_mvol);
  4. fase de ESCRITA curta: reconfere a ação (o banco pode ter mudado desde
     a fase 2) e grava.

por que três fases: o catalog.db é compartilhado com o nwcConvert (nowcast),
que roda em paralelo.  Segurar o lock de escrita durante o SHA1 de muitos
arquivos fazia o nwcConvert morrer com "database is locked".

regras:
- o horário do nome é UTC; o timestamp gravado é o epoch desse instante;
- incremental: mesmo fullpath, mesmo filesize e has_mvol=1 = nada mudou,
  pula sem SHA1 (com has_mvol=0 o arquivo voltou: UPDATE, has_mvol=1);
- um segundo arquivo para um volume já registrado cujo arquivo ainda existe
  (ex.: cópia "(1)") é ignorado, em vez de alternar entre os dois;
- .mvol ilegível (vazio, sem assinatura HDF5, truncado) é registrado com
  status FAILED: o nowcast não gasta tentativas de conversão nele, a
  lacuna dele pode ser interpolada e a retenção não o espera.  Esses
  arquivos já chegam assim do servidor de origem (~0,4% dos volumes em
  2026, fechados no meio da gravação); um que depois volte legível (mesmo
  nome, outro tamanho) é revisto no UPDATE e volta a NEW.

uso:
    python volScan.py <catalog.db> --raw-dir <dir> [--raw-dir <dir>...] [--no-sha1]

2026.dez  mlabru  log no padrão .log/.err (configure_logging): tudo no stdout
                  (volScan.log), WARNING+ também no stderr (volScan.err).
                  Antes o basicConfig escrevia só no stderr: o volScan.log
                  ficava vazio e o .err recebia o log inteiro
2026.dez  mlabru  listagem por os.scandir com o stat durante a leitura de cada
                  diretório (list_mvol_files -> CMvolFile), no lugar de rglob
                  e depois lstat+stat por arquivo.  No NFS (/mnt/eql) o
                  cliente só traz os atributos em lote (READDIRPLUS) quando o
                  stat vem intercalado com a leitura do diretório; na ordem
                  antiga eram 2 idas ao servidor por arquivo: 272 mil
                  arquivos, fase 1 ~135 s e a rodada (~2m13s) maior que o
                  intervalo do cron (2 min), que pulava uma rodada sim, outra
                  não.  Medido: 40 mil arquivos, 20,4 s -> 1,5 s
2026.dez  mlabru  check_mvol: .mvol novo/alterado ilegível (vazio, sem
                  assinatura HDF5, truncado) é registrado FAILED, contado em
                  "invalid".  Antes entrava NEW e o nwcConvert gastava as 3
                  tentativas, deixando um FAILED que bloqueava a interpolação
                  daquele horário para sempre (516 casos em 2026.dez)
2026.nov  mlabru  sem os traces de entrada M_LOG.debug(">> função") (diretiva
                  comum dos projetos cls, 2026-11-25)
2026.nov  mlabru  escala: caminho rápido na fase 1 (índice fullpath -> tamanho
                  numa consulta; arquivo inalterado pulado sem parse_mvol nem
                  consulta), raiz resolvida uma vez e ordenação pela string --
                  com um ano de .mvol (210 mil, nada novo), ~27 s -> ~3,5 s
2026.nov  mlabru  imports cls_common.* (pacote do repo cls.common, via
                  CLS_PYLIB; antes symlinks de diretório)
2026.nov  mlabru  fix: arquivo presente com has_mvol=0 (marcado ausente pelo
                  volPurge e depois devolvido) era pulado e ficava com
                  has_mvol=0 para sempre -- fora da retenção e da view
                  cappi_pending; agora é UPDATE (has_mvol=1)
2026.out  mlabru  refatoração para legibilidade: scan() dividido em uma
                  função por fase; ações como constantes CS_ACTION_*;
                  candidatos como CVolumeCandidate (sem tuplas posicionais)
2026.out  mlabru  scan() em três fases (leitura / SHA1 sem transação / escrita
                  curta): a varredura inteira, com o SHA1 de cada .mvol novo,
                  rodava dentro de um BEGIN IMMEDIATE e, após um sync grande,
                  segurava o lock por mais que o busy_timeout (10 s) do
                  nwcConvert, que roda em paralelo e morria com "database is
                  locked" no plan()
2026.set  mlabru  initial version (Linux/Python) -- lógica portada de
                  apps/work/nc_scan_mvol.py, com correções:
                  - timestamp em UTC (nc_scan_mvol fazia strptime naive +
                    .timestamp(), interpretando o horário UTC do nome como
                    hora local: +3h no Brasil)
                  - parser único do nome (rd_mvol.parse_mvol, aceita o
                    sufixo "(1)")
                  - varredura incremental (antes recalculava o SHA1 de
                    todos os arquivos a cada execução)
"""
# < imports >──────────────────────────────────────────────────────────────────────────

# python library
import argparse
import hashlib
import logging
import os
import pathlib
import sqlite3
import sys
import time
import typing

# HDF5 (o .mvol GAMIC é um HDF5)
import h5py

# radar
import cls_common.radar.rd_mvol as mv

# locals
import cls_common.dbase.vol_dbase as vd

# < constants >────────────────────────────────────────────────────────────────────────

# bloco de leitura para o SHA1 (1 MB, evita carregar o arquivo inteiro)
MI_SHA1_BLOCK = 1024 * 1024

# assinatura de um arquivo HDF5 (no início, sem user block -- caso do GAMIC)
MB_HDF5_SIGNATURE = b"\x89HDF\r\n\x1a\n"

# ações possíveis para um arquivo encontrado (ver _decide_action)
CS_ACTION_INSERT = "insert"     # volume ainda não registrado
CS_ACTION_UPDATE = "update"     # volume registrado, arquivo mudou
CS_ACTION_SKIP = "skip"         # mesmo arquivo, mesmo tamanho: nada a fazer
CS_ACTION_IGNORE = "ignore"     # outra cópia de um volume já registrado

# < logging >──────────────────────────────────────────────────────────────────────────

# logger
M_LOG = logging.getLogger(__name__)
M_LOG.setLevel(logging.INFO)

# < CVolumeCandidate >─────────────────────────────────────────────────────────────────

class CVolumeCandidate(typing.NamedTuple):
    """
    um .mvol que precisa ser gravado (novo ou alterado)

    os três primeiros campos formam a chave única do volume na tabela
    volumes: (radar, alcance, timestamp)
    """
    # arquivo no disco
    file_path: pathlib.Path
    # sigla da estação (ex.: "CGU")
    radar: str
    # alcance em km (ex.: 250, 400)
    alcance: int
    # epoch UTC do horário do nome do arquivo
    timestamp: int
    # caminho absoluto resolvido, como é gravado no banco
    fullpath: str
    # tamanho em bytes
    filesize: int
    # SHA1 hexadecimal (preenchido na fase 2; None se --no-sha1)
    sha1: str | None = None
    # por que o .mvol é ilegível (check_mvol, fase 2); None = legível
    invalid_reason: str | None = None

# < CMvolFile >────────────────────────────────────────────────────────────────────────

class CMvolFile(typing.NamedTuple):
    """
    um *.mvol da listagem (list_mvol_files), com o que a fase 1 precisa,
    obtido sem nenhum stat além do feito durante a leitura do diretório
    """
    # caminho como listado (a partir da raiz resolvida)
    file_path: pathlib.Path
    # caminho canônico, como é gravado em volumes.fullpath (destino, se o
    # próprio arquivo é symlink)
    fullpath: str
    # tamanho em bytes (do destino, se symlink); None se o stat falhou
    filesize: int | None
    # erro do stat (ex.: symlink quebrado, arquivo que sumiu); None = ok
    error: OSError | None = None

# ─────────────────────────────────────────────────────────────────────────────────────
def arg_parse():
    """
    lê os argumentos da linha de comando

    :returns: argparse.Namespace com dbase, raw_dirs e sha1
    """
    # create parser
    lparser = argparse.ArgumentParser(
                 description="Registra os .mvol encontrados na tabela volumes do catalog.db.")

    # caminho do catalog.db compartilhado
    lparser.add_argument("dbase", type=str, help="caminho do catalog.db compartilhado.")

    # diretórios a varrer
    lparser.add_argument("-r", "--raw-dir", dest="raw_dirs", action="append", required=True,
                         type=pathlib.Path, help="diretório com .mvol (repetível).")

    # SHA1
    lparser.add_argument("--no-sha1", dest="sha1", action="store_false",
                         help="não calcula o SHA1 dos arquivos novos/alterados.")

    # ok
    return lparser.parse_args()

# -------------------------------------------------------------------------------------
def calculate_sha1(fpth_file: pathlib.Path) -> str:
    """
    calcula o SHA1 do arquivo, lendo em blocos de MI_SHA1_BLOCK bytes (não
    carrega o arquivo inteiro na memória)

    :param fpth_file: arquivo a ler

    :returns: digest hexadecimal
    """
    lsha1 = hashlib.sha1()

    with open(fpth_file, "rb") as lfh:
        while True:
            lblock = lfh.read(MI_SHA1_BLOCK)

            # fim do arquivo
            if not lblock:
                break

            lsha1.update(lblock)

    # ok
    return lsha1.hexdigest()

# -------------------------------------------------------------------------------------
def check_mvol(fpth_file: pathlib.Path) -> str | None:
    """
    confere se o .mvol é um HDF5 legível: não vazio, com a assinatura HDF5 no
    início e com o fim de arquivo que o superbloco declara (o h5py recusa um
    arquivo truncado).  Não decodifica o volume (isso é do nwcConvert): só
    pega o arquivo que nenhum leitor abriria

    :param fpth_file: .mvol a conferir

    :raises OSError: erro de E/S ao ler o arquivo (ex.: montagem fora do ar),
            que não diz nada sobre o arquivo -- quem chama não deve marcá-lo
            ilegível por isso

    :returns: None se legível, senão o motivo
    """
    # leitura direta primeiro: um erro de E/S aqui sobe (não é defeito do arquivo)
    with open(fpth_file, "rb") as lfh:
        lb_head = lfh.read(len(MB_HDF5_SIGNATURE))

    if not lb_head:
        return "arquivo vazio"

    if lb_head != MB_HDF5_SIGNATURE:
        return "sem assinatura HDF5"

    try:
        with h5py.File(fpth_file, "r"):
            pass

    # o h5py levanta OSError para HDF5 corrompido (ex.: "truncated file:
    # eof = ..."); a E/S do arquivo já foi provada pela leitura acima
    except OSError as lerr:
        return f"HDF5 ilegível: {lerr}"

    # ok
    return None

# -------------------------------------------------------------------------------------
def _scan_dir(fs_dir: str, flst_out: list) -> None:
    """
    acrescenta a flst_out os *.mvol de fs_dir e dos subdiretórios (sem descer
    em diretório que seja symlink, como o rglob de antes).  O stat de cada
    arquivo é feito DENTRO da iteração do scandir: intercalado com a leitura
    do diretório, o cliente NFS passa a pedir os atributos junto com os nomes
    (READDIRPLUS), em lote; feito depois, é uma ida ao servidor por arquivo.
    O symlink é reconhecido pelo tipo que a própria listagem dá (d_type),
    sem lstat

    :param fs_dir: diretório (já canônico)
    :param flst_out: lista de CMvolFile, atualizada aqui
    """
    llst_subdirs = []

    with os.scandir(fs_dir) as l_it:
        for l_entry in l_it:
            # temporários do rsync (".<nome>.XXXXXX") não terminam em .mvol
            if not l_entry.name.endswith(".mvol"):
                if l_entry.is_dir(follow_symlinks=False):
                    llst_subdirs.append(l_entry.path)

                # next
                continue

            if l_entry.is_dir(follow_symlinks=False):
                llst_subdirs.append(l_entry.path)
                # next
                continue

            lpth_file = pathlib.Path(l_entry.path)

            try:
                # symlink: tamanho e caminho do destino (como o resolve() e o
                # stat() de antes)
                li_filesize = l_entry.stat().st_size

                if l_entry.is_symlink():
                    ls_fullpath = str(lpth_file.resolve())

                else:
                    ls_fullpath = l_entry.path

                flst_out.append(CMvolFile(lpth_file, ls_fullpath, li_filesize))

            # symlink quebrado, arquivo que sumiu no meio: a fase 1 loga e conta
            except OSError as lerr:
                flst_out.append(CMvolFile(lpth_file, l_entry.path, None, lerr))

    for ls_subdir in llst_subdirs:
        _scan_dir(ls_subdir, flst_out)

# -------------------------------------------------------------------------------------
def list_mvol_files(flst_dirs: list) -> list:
    """
    procura recursivamente os *.mvol em cada diretório existente, em ordem
    determinística, já com caminho canônico e tamanho (_scan_dir).  os
    temporários do rsync (".<nome>.XXXXXX") não terminam em .mvol e ficam
    de fora

    :param flst_dirs: lista de pathlib.Path a varrer; diretório inexistente
                      só gera um aviso

    :returns: lista de CMvolFile
    """
    llst_files = []

    # for all directories...
    for lpth_dir in flst_dirs:
        if not lpth_dir.is_dir():
            # logger
            M_LOG.warning("diretório inexistente, ignorado: %s", lpth_dir)
            # next
            continue

        llst_dir_files = []

        # a partir da raiz já resolvida, os caminhos saem canônicos sem um
        # resolve() por arquivo (só o arquivo que é ele próprio symlink)
        _scan_dir(str(lpth_dir.resolve()), llst_dir_files)

        # ordem determinística pela string do caminho -- comparar objetos
        # Path é ~10x mais caro, e com 200 mil arquivos isso pesava
        llst_dir_files.sort(key=lambda l_file: str(l_file.file_path))

        # logger
        M_LOG.info("arquivo(s) .mvol em %s: %d", lpth_dir, len(llst_dir_files))

        llst_files.extend(llst_dir_files)

    # ok
    return llst_files

# -------------------------------------------------------------------------------------
def _read_mvol_identity(fpth_file: pathlib.Path, fs_fullpath: str,
                        fi_filesize: int) -> CVolumeCandidate | None:
    """
    monta o candidato de um arquivo a partir do nome (radar, alcance,
    horário UTC)

    :param fpth_file: .mvol encontrado
    :param fs_fullpath: caminho canônico (CMvolFile.fullpath)
    :param fi_filesize: tamanho em bytes

    :returns: CVolumeCandidate (sem SHA1), ou None se o nome não seguir o
              padrão .mvol
    """
    try:
        l_mvol = mv.parse_mvol(fpth_file)

    # nome fora do padrão / alcance desconhecido
    except ValueError as lerr:
        # logger
        M_LOG.warning("nome fora do padrão, ignorado: %s (%s)", fpth_file.name, lerr)
        # sem candidato
        return None

    # ok
    return CVolumeCandidate(file_path=fpth_file,
                            radar=l_mvol.product.station,
                            alcance=l_mvol.product.range_km,
                            # epoch do instante UTC do nome do arquivo
                            timestamp=int(l_mvol.timestamp.timestamp()),
                            fullpath=fs_fullpath,
                            filesize=fi_filesize)

# -------------------------------------------------------------------------------------
def _decide_action(frow, fs_fullpath: str, fi_filesize: int) -> str:
    """
    decide o que fazer com um arquivo, dado o registro atual do volume

    :param frow: registro atual do volume (sqlite3.Row) ou None se o volume
                 ainda não estiver registrado
    :param fs_fullpath: caminho absoluto do arquivo encontrado
    :param fi_filesize: tamanho do arquivo encontrado

    :returns: uma das constantes CS_ACTION_*
    """
    # volume novo
    if frow is None:
        return CS_ACTION_INSERT

    lb_same_file = frow["fullpath"] == fs_fullpath

    # mesmo arquivo, mesmo tamanho e o banco sabe que ele existe: nada mudou.
    # com has_mvol=0 (volPurge o achou ausente -- montagem instável, arquivo
    # devolvido) é UPDATE: pular deixaria has_mvol=0 para sempre, e o volume
    # sairia da retenção e da view cappi_pending (que exige has_mvol=1)
    if lb_same_file and frow["filesize"] == fi_filesize and frow["has_mvol"] == 1:
        return CS_ACTION_SKIP

    # outro arquivo, ainda presente, para o mesmo volume (ex: cópia "(1)" ou o
    # mesmo .mvol em outro diretório): mantém o registrado, em vez de alternar
    # entre os dois a cada varredura
    if not lb_same_file and pathlib.Path(frow["fullpath"]).exists():
        return CS_ACTION_IGNORE

    # volume conhecido: atualiza localização/integridade
    return CS_ACTION_UPDATE

# -------------------------------------------------------------------------------------
def _log_ignored_duplicate(fcandidate: CVolumeCandidate, fs_registered_path: str) -> None:
    """
    avisa que um arquivo foi ignorado porque o volume já está registrado com
    outro arquivo que ainda existe
    """
    # logger
    M_LOG.warning("volume %s %d %d já registrado com %s; ignorando %s",
                  fcandidate.radar, fcandidate.alcance, fcandidate.timestamp,
                  fs_registered_path, fcandidate.fullpath)

# -------------------------------------------------------------------------------------
def _collect_candidates(fs_dbase_path: str, flst_files: list, fdct_count: dict) -> list:
    """
    fase 1 (só leitura): decide, para cada arquivo, se ele precisa ser
    gravado.  arquivos pulados/ignorados só incrementam fdct_count

    :param fs_dbase_path: caminho do catalog.db
    :param flst_files: arquivos .mvol encontrados (CMvolFile, list_mvol_files)
    :param fdct_count: contadores, atualizados aqui

    :raises sqlite3.Error: falha de banco interrompe a varredura

    :returns: lista de CVolumeCandidate a gravar
    """
    llst_candidates = []

    # transação de leitura (WAL: não bloqueia escritores)
    with vd.transaction(fs_dbase_path) as ldb:
        # caminho rápido: fullpath -> tamanho dos registrados presentes, numa
        # consulta só.  Mesmo caminho e mesmo tamanho é o SKIP de
        # _decide_action, decidido sem decodificar o nome e sem consultar o
        # banco por arquivo -- é o caso de quase todo arquivo a cada execução
        ldct_present = ldb.present_files()

        for l_file in flst_files:
            lpth_file = l_file.file_path

            try:
                # o stat da listagem falhou (symlink quebrado, arquivo sumiu)
                if l_file.error is not None:
                    raise l_file.error

                # caminho e tamanho já vêm da listagem: nenhum stat aqui
                if ldct_present.get(l_file.fullpath) == l_file.filesize:
                    fdct_count["skipped"] += 1
                    # next
                    continue

                lcandidate = _read_mvol_identity(lpth_file, l_file.fullpath, l_file.filesize)

            # erro inesperado num arquivo específico (ex.: sumiu no meio da
            # varredura): loga e segue.  o banco não é acessado dentro deste
            # try, então um erro de banco nunca é engolido aqui
            except Exception as lerr:
                # logger
                M_LOG.exception("erro processando %s: %s", lpth_file.name, lerr)
                fdct_count["ignored"] += 1
                # next
                continue

            # nome inválido (já avisado)
            if lcandidate is None:
                fdct_count["ignored"] += 1
                # next
                continue

            # volume já registrado ?
            lrow = ldb.get_volume(lcandidate.radar, lcandidate.alcance, lcandidate.timestamp)

            ls_action = _decide_action(lrow, lcandidate.fullpath, lcandidate.filesize)

            if CS_ACTION_SKIP == ls_action:
                fdct_count["skipped"] += 1
                # next
                continue

            if CS_ACTION_IGNORE == ls_action:
                _log_ignored_duplicate(lcandidate, lrow["fullpath"])
                fdct_count["ignored"] += 1
                # next
                continue

            llst_candidates.append(lcandidate)

    # ok
    return llst_candidates

# -------------------------------------------------------------------------------------
def _compute_sha1_for_candidates(flst_candidates: list, fb_sha1: bool,
                                 fdct_count: dict) -> list:
    """
    fase 2 (fora de qualquer transação): calcula o SHA1 de cada candidato e
    confere se o .mvol é legível (check_mvol).  um arquivo que não puder ser
    lido (erro de E/S) sai da lista (conta como ignorado); um ilegível segue,
    com invalid_reason, para ser gravado FAILED

    :param flst_candidates: lista de CVolumeCandidate
    :param fb_sha1: False = não calcula (sha1 fica None)
    :param fdct_count: contadores, atualizados aqui

    :returns: lista de CVolumeCandidate com sha1 e invalid_reason preenchidos
    """
    llst_ready = []

    for lcandidate in flst_candidates:
        try:
            # sem SHA1 (--no-sha1): sha1 fica None
            ls_sha1 = calculate_sha1(lcandidate.file_path) if fb_sha1 else None
            ls_invalid = check_mvol(lcandidate.file_path)

        # erro ao ler este arquivo: loga e segue com os demais
        except Exception as lerr:
            # logger
            M_LOG.exception("erro processando %s: %s", lcandidate.file_path.name, lerr)
            fdct_count["ignored"] += 1
            # next
            continue

        if ls_invalid is not None:
            # logger
            M_LOG.warning(".mvol ilegível, registrado FAILED: %s (%s)",
                          lcandidate.file_path.name, ls_invalid)

        llst_ready.append(lcandidate._replace(sha1=ls_sha1, invalid_reason=ls_invalid))

    # ok
    return llst_ready

# -------------------------------------------------------------------------------------
def _write_candidates(fs_dbase_path: str, flst_candidates: list, fdct_count: dict) -> None:
    """
    fase 3 (transação de escrita curta): reconfere cada candidato e grava.
    a reconferência é necessária porque o registro pode ter mudado desde a
    fase 1, ou outra cópia do mesmo volume pode ter sido gravada agora

    um erro de banco desfaz a transação inteira (nada é gravado)

    :param fs_dbase_path: caminho do catalog.db
    :param flst_candidates: lista de CVolumeCandidate (com SHA1)
    :param fdct_count: contadores, atualizados aqui

    :raises sqlite3.Error: falha de banco
    """
    with vd.transaction_write(fs_dbase_path) as ldb:
        for lcandidate in flst_candidates:
            lrow = ldb.get_volume(lcandidate.radar, lcandidate.alcance, lcandidate.timestamp)

            ls_action = _decide_action(lrow, lcandidate.fullpath, lcandidate.filesize)

            if CS_ACTION_SKIP == ls_action:
                fdct_count["skipped"] += 1
                # next
                continue

            if CS_ACTION_IGNORE == ls_action:
                _log_ignored_duplicate(lcandidate, lrow["fullpath"])
                fdct_count["ignored"] += 1
                # next
                continue

            lb_valid = lcandidate.invalid_reason is None

            if not lb_valid:
                fdct_count["invalid"] += 1

            if CS_ACTION_INSERT == ls_action:
                ldb.insert_volume(lcandidate.radar, lcandidate.alcance, lcandidate.timestamp,
                                  lcandidate.fullpath, lcandidate.filesize, lcandidate.sha1,
                                  fb_valid=lb_valid)
                # logger
                M_LOG.info("novo volume: %s %d %d",
                           lcandidate.radar, lcandidate.alcance, lcandidate.timestamp)
                fdct_count["inserted"] += 1
                # next
                continue

            # CS_ACTION_UPDATE
            ldb.update_volume(lcandidate.radar, lcandidate.alcance, lcandidate.timestamp,
                              lcandidate.fullpath, lcandidate.filesize, lcandidate.sha1,
                              fb_valid=lb_valid)
            fdct_count["updated"] += 1

# -------------------------------------------------------------------------------------
def scan(fs_dbase_path: str, flst_dirs: list, fb_sha1: bool = True) -> dict:
    """
    registra/atualiza na tabela volumes os .mvol encontrados (ver o fluxo
    em três fases na docstring do módulo)

    :param fs_dbase_path: caminho do catalog.db
    :param flst_dirs: diretórios a varrer (pathlib.Path)
    :param fb_sha1: calcula o SHA1 de volumes novos/alterados

    :raises sqlite3.Error: falha de banco (nada da fase 3 é gravado)

    :returns: contadores {"inserted", "updated", "skipped", "ignored", "invalid"};
              "invalid" conta os inseridos/atualizados com .mvol ilegível
              (que também entram em "inserted"/"updated")
    """
    ldct_count = {"inserted": 0, "updated": 0, "skipped": 0, "ignored": 0, "invalid": 0}

    llst_files = list_mvol_files(flst_dirs)

    # logger
    M_LOG.info("total de arquivos encontrados: %d", len(llst_files))

    # 1. leitura: o que é novo/alterado
    llst_candidates = _collect_candidates(fs_dbase_path, llst_files, ldct_count)

    # 2. SHA1, sem segurar lock nenhum
    llst_candidates = _compute_sha1_for_candidates(llst_candidates, fb_sha1, ldct_count)

    # 3. escrita curta
    _write_candidates(fs_dbase_path, llst_candidates, ldct_count)

    # logger
    M_LOG.info("inseridos: %(inserted)d  atualizados: %(updated)d  "
               "pulados: %(skipped)d  ignorados: %(ignored)d  "
               "ilegíveis: %(invalid)d", ldct_count)

    # ok
    return ldct_count

# ─────────────────────────────────────────────────────────────────────────────────────
def main() -> int:
    """
    drive app

    :returns: 0 em sucesso, 1 se a gravação no catalog.db falhar
    """
    # parse args
    largs = arg_parse()

    try:
        # varre e registra
        scan(largs.dbase, largs.raw_dirs, largs.sha1)

    # em caso de erro de banco,...
    except sqlite3.Error as lerr:
        # logger
        M_LOG.error("falha no catalog.db (%s): %s", largs.dbase, lerr)
        # quit fail
        return 1

    # ok
    return 0

# -------------------------------------------------------------------------------------
def configure_logging() -> None:
    """
    log em UTC, como o resto do sistema, no padrão .log/.err dos scripts
    (cls_log): stdout recebe tudo (INFO+) e vai para o volScan.log;
    stderr recebe só WARNING+ e vai para o volScan.err, que fica com os
    problemas (junto com qualquer traceback não tratado)
    """
    logging.Formatter.converter = time.gmtime
    l_formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s",
                                    "%Y/%m/%d %H:%M:%S")

    l_stdout = logging.StreamHandler(sys.stdout)
    l_stdout.setLevel(logging.INFO)

    l_stderr = logging.StreamHandler(sys.stderr)
    l_stderr.setLevel(logging.WARNING)

    for l_handler in (l_stdout, l_stderr):
        l_handler.setFormatter(l_formatter)

    # nível nos handlers, não só no root: módulos importados (rd_mvol,
    # vol_product_key...) fixam o próprio logger em DEBUG, e sem isso
    # sairia um trace por arquivo
    logging.basicConfig(level=logging.INFO, handlers=[l_stdout, l_stderr], force=True)

# ─────────────────────────────────────────────────────────────────────────────────────
# this is the bootstrap process

if "__main__" == __name__:
    configure_logging()

    # run
    sys.exit(main())

# < the end >──────────────────────────────────────────────────────────────────────────
