# -*- coding: utf-8 -*-
"""
Centro Logístico de Simulação Meteorológica
Copyright (c) 1995-2026, Instituto de Controle do Espaço Aéreo

test_volPurge
testes unitários de volPurge (retenção dos .mvol): idade pelo horário do
volume, pendentes (view cappi_pending do nowcast ou status daqui), limite de
disco, ausentes, sync-dir e dry-run

2026.dez  mlabru  log: INFO no stdout (.log), WARNING+ também no stderr (.err)
2026.nov  mlabru  limites da guarda de disco (piso de idade, teto por execução)
2026.nov  mlabru  guarda de disco (--min-free-gb)
2026.set  mlabru  initial version (Linux/Python)
"""
# < imports >──────────────────────────────────────────────────────────────────────────

# python library
import pathlib
import sqlite3
import time
from unittest import mock

# pytest
import pytest

# model
import cls_common.dbase.vol_dbase as vd
import volPurge as vp

# < helpers >──────────────────────────────────────────────────────────────────────────

# "agora" dos testes e um dia em segundos
MI_NOW = 1_800_000_000
MI_DAY = 86400

# -------------------------------------------------------------------------------------
@pytest.fixture
def env(tmp_path):
    """
    (catalog.db, sync-dir, add) -- add(ts, status, write=True, path=None)
    registra um volume e cria o .mvol no sync-dir
    """
    ls_db = str(tmp_path / "catalog.db")
    lpth_sync = tmp_path / "sync"
    (lpth_sync / "Cangucu" / "250").mkdir(parents=True)

    def _add(fi_ts, fi_status=vd.CI_STATUS_DONE, fb_write=True, fpth=None):
        lpth = fpth or lpth_sync / "Cangucu" / "250" / f"CGU-250--{fi_ts}.mvol"

        if fb_write:
            lpth.parent.mkdir(parents=True, exist_ok=True)
            lpth.write_bytes(b"x")

        with vd.transaction_write(ls_db) as ldb:
            ldb.insert_volume("CGU", 250, fi_ts, str(lpth), 1, None)
            ldb.cursor.execute("UPDATE volumes SET status = ? WHERE timestamp = ?",
                               (fi_status, fi_ts))

        return lpth

    return ls_db, lpth_sync, _add

# -------------------------------------------------------------------------------------
def _has_mvol(fs_db):
    lconn = sqlite3.connect(fs_db)

    try:
        return dict(lconn.execute("SELECT timestamp, has_mvol FROM volumes"))

    finally:
        lconn.close()

# -------------------------------------------------------------------------------------
def _purge(fs_db, fpth_sync, **fdct):
    return vp.purge(fs_db, fpth_sync, fdct.pop("retain", 7), fi_now=MI_NOW, **fdct)

# < retenção >─────────────────────────────────────────────────────────────────────────

def test_apaga_so_os_antigos_ja_convertidos(env):
    ls_db, lpth_sync, add = env
    lpth_old = add(MI_NOW - 8 * MI_DAY)                                 # DONE, 8 d
    lpth_new = add(MI_NOW - 6 * MI_DAY)                                 # DONE, 6 d
    lpth_fail = add(MI_NOW - 9 * MI_DAY, vd.CI_STATUS_FAILED)           # FAILED final
    lpth_pend = add(MI_NOW - 9 * MI_DAY + 1, vd.CI_STATUS_NEW)          # pendente

    lctr = _purge(ls_db, lpth_sync)

    assert 2 == lctr[vp.CS_REMOVED]
    assert not lpth_old.exists() and not lpth_fail.exists()
    assert lpth_new.exists() and lpth_pend.exists()
    assert {MI_NOW - 8 * MI_DAY: 0, MI_NOW - 6 * MI_DAY: 1,
            MI_NOW - 9 * MI_DAY: 0, MI_NOW - 9 * MI_DAY + 1: 1} == _has_mvol(ls_db)

# -------------------------------------------------------------------------------------
def test_pendente_so_sai_pelo_limite_de_disco(env):
    ls_db, lpth_sync, add = env
    lpth_a = add(MI_NOW - 20 * MI_DAY, vd.CI_STATUS_PROCESSING)
    lpth_b = add(MI_NOW - 40 * MI_DAY, vd.CI_STATUS_NEW)

    lctr = _purge(ls_db, lpth_sync, ff_max_days=30)

    assert (1, 1) == (lctr[vp.CS_REMOVED], lctr[vp.CS_FORCED])
    assert lpth_a.exists() and not lpth_b.exists()

# -------------------------------------------------------------------------------------
def test_view_do_nowcast_decide_o_pendente(env):
    ls_db, lpth_sync, add = env
    lpth_done = add(MI_NOW - 8 * MI_DAY)                          # DONE aqui, pendente lá
    lpth_new = add(MI_NOW - 9 * MI_DAY, vd.CI_STATUS_NEW)         # NEW aqui, com produto lá

    # view do nowcast: só o primeiro ainda sem produto final
    lconn = sqlite3.connect(ls_db)
    lconn.execute(f"CREATE VIEW {vd.CS_VIEW_PENDING} AS SELECT radar, alcance, timestamp, "
                  f"fullpath FROM volumes WHERE timestamp = {MI_NOW - 8 * MI_DAY}")
    lconn.commit()
    lconn.close()

    _purge(ls_db, lpth_sync)

    assert lpth_done.exists() and not lpth_new.exists()

# -------------------------------------------------------------------------------------
def test_ausente_so_corrige_has_mvol(env):
    ls_db, lpth_sync, add = env
    add(MI_NOW - 8 * MI_DAY, fb_write=False)

    lctr = _purge(ls_db, lpth_sync)

    assert (0, 1) == (lctr[vp.CS_REMOVED], lctr[vp.CS_MISSING])
    assert {MI_NOW - 8 * MI_DAY: 0} == _has_mvol(ls_db)

# -------------------------------------------------------------------------------------
def test_ausente_sem_diretorio_nao_marca(env):
    """
    diretório da estação sumiu (montagem parcial): não é "ausente", has_mvol
    fica 1 -- a raiz do sync-dir não está vazia, então _check_sync_dir passa
    """
    ls_db, lpth_sync, add = env
    li_ts = MI_NOW - 8 * MI_DAY
    add(li_ts, fb_write=False, fpth=lpth_sync / "Santiago" / "250" / "STI-250--x.mvol")

    lctr = _purge(ls_db, lpth_sync)

    assert (0, 0, 1) == (lctr[vp.CS_REMOVED], lctr[vp.CS_MISSING], lctr[vp.CS_NO_DIR])
    assert {li_ts: 1} == _has_mvol(ls_db)

# -------------------------------------------------------------------------------------
def test_fora_do_sync_dir_nao_e_apagado(env, tmp_path):
    ls_db, lpth_sync, add = env
    lpth = add(MI_NOW - 8 * MI_DAY, fpth=tmp_path / "outro" / "CGU-250.mvol")

    lctr = _purge(ls_db, lpth_sync)

    assert 1 == lctr[vp.CS_OUTSIDE]
    assert lpth.exists()
    assert {MI_NOW - 8 * MI_DAY: 1} == _has_mvol(ls_db)

# -------------------------------------------------------------------------------------
def test_sinteticos_nao_sao_tocados(env):
    ls_db, lpth_sync, add = env
    lpth = add(MI_NOW - 8 * MI_DAY, vd.CI_STATUS_INTERPOLATED)

    assert 0 == sum(_purge(ls_db, lpth_sync).values())
    assert lpth.exists()

# -------------------------------------------------------------------------------------
def test_dry_run_nao_altera(env):
    ls_db, lpth_sync, add = env
    lpth = add(MI_NOW - 8 * MI_DAY)

    assert 1 == _purge(ls_db, lpth_sync, fb_dry_run=True)[vp.CS_REMOVED]
    assert lpth.exists()
    assert {MI_NOW - 8 * MI_DAY: 1} == _has_mvol(ls_db)

# -------------------------------------------------------------------------------------
def test_erro_ao_apagar_mantem_has_mvol(env):
    ls_db, lpth_sync, add = env
    add(MI_NOW - 8 * MI_DAY)

    with mock.patch.object(pathlib.Path, "unlink", side_effect=PermissionError("ro")):
        lctr = _purge(ls_db, lpth_sync)

    assert 1 == lctr[vp.CS_ERROR]
    assert {MI_NOW - 8 * MI_DAY: 1} == _has_mvol(ls_db)

# < sync-dir >─────────────────────────────────────────────────────────────────────────

def test_sync_dir_vazio_ou_ausente_recusa(env, tmp_path):
    ls_db, _, add = env
    add(MI_NOW - 8 * MI_DAY, fb_write=False)

    (tmp_path / "vazio").mkdir()

    for lpth in (tmp_path / "vazio", tmp_path / "nao_existe"):
        with pytest.raises(RuntimeError):
            _purge(ls_db, lpth)

    # nada foi marcado como ausente
    assert {MI_NOW - 8 * MI_DAY: 1} == _has_mvol(ls_db)

# -------------------------------------------------------------------------------------
def test_main(env, tmp_path):
    ls_db, lpth_sync, _ = env

    assert 0 == vp.main([ls_db, "--sync-dir", str(lpth_sync), "--retain-days", "7"])
    assert 1 == vp.main([ls_db, "--sync-dir", str(tmp_path / "x"), "--retain-days", "7"])

    with pytest.raises(SystemExit):
        vp.main([ls_db, "--sync-dir", str(lpth_sync), "--retain-days", "7", "--max-days", "3"])

# < guarda de disco >──────────────────────────────────────────────────────────────────

# -------------------------------------------------------------------------------------
def _disk(fpth_sync, fi_capacity: int):
    """
    medidor de espaço falso: livre = capacidade - bytes dos .mvol do
    sync-dir -- cada remoção libera espaço de verdade, sem depender do disco
    """
    def _free(fpth_dir):
        return fi_capacity - sum(lp.stat().st_size for lp in fpth_sync.rglob("*.mvol"))

    return _free

def _guard(fs_db, fpth_sync, fi_capacity: int, fi_min_free: int, **fdct):
    # mínimo em bytes, convertido para o GB que a interface recebe
    return vp.purge(fs_db, fpth_sync, fdct.pop("retain", None), fi_now=MI_NOW,
                    ff_min_free_gb=fi_min_free / vp.MI_GB,
                    fn_free_bytes=_disk(fpth_sync, fi_capacity), **fdct)

def test_disco_com_espaco_nao_apaga_nada(env):
    ls_db, lpth_sync, add = env
    add(MI_NOW - 1 * MI_DAY)

    lctr = _guard(ls_db, lpth_sync, fi_capacity=10, fi_min_free=5)

    assert 0 == lctr[vp.CS_DISK]
    assert {MI_NOW - 1 * MI_DAY: 1} == _has_mvol(ls_db)

def test_disco_apaga_os_mais_antigos_ate_o_minimo(env):
    ls_db, lpth_sync, add = env
    llst = [add(MI_NOW - li * MI_DAY) for li in (4, 3, 2, 1)]       # 4 bytes, todos DONE

    # capacidade 4: livre 0; mínimo 2 -> os dois mais antigos saem
    lctr = _guard(ls_db, lpth_sync, fi_capacity=4, fi_min_free=2)

    assert 2 == lctr[vp.CS_DISK] and 0 == lctr[vp.CS_DISK_SHORT]
    assert [False, False, True, True] == [lp.exists() for lp in llst]
    assert {MI_NOW - 4 * MI_DAY: 0, MI_NOW - 3 * MI_DAY: 0,
            MI_NOW - 2 * MI_DAY: 1, MI_NOW - 1 * MI_DAY: 1} == _has_mvol(ls_db)

def test_disco_pendente_so_depois_dos_convertidos(env):
    ls_db, lpth_sync, add = env
    lpth_pend = add(MI_NOW - 9 * MI_DAY, vd.CI_STATUS_NEW)    # mais antigo, mas pendente
    lpth_done = add(MI_NOW - 1 * MI_DAY)

    lctr = _guard(ls_db, lpth_sync, fi_capacity=2, fi_min_free=1)
    assert (lpth_pend.exists(), lpth_done.exists()) == (True, False)
    assert 0 == lctr[vp.CS_FORCED]

    # sem convertido sobrando, o pendente sai (último recurso, com aviso)
    lctr = _guard(ls_db, lpth_sync, fi_capacity=1, fi_min_free=1)
    assert not lpth_pend.exists()
    assert 1 == lctr[vp.CS_FORCED] and 1 == lctr[vp.CS_DISK]

def test_disco_nunca_apaga_processing_e_acusa_falta(env):
    ls_db, lpth_sync, add = env
    lpth = add(MI_NOW - 9 * MI_DAY, vd.CI_STATUS_PROCESSING)

    lctr = _guard(ls_db, lpth_sync, fi_capacity=1, fi_min_free=1)

    assert lpth.exists()
    assert 0 == lctr[vp.CS_DISK] and 1 == lctr[vp.CS_DISK_SHORT]

def test_disco_dry_run_estima_e_nao_apaga(env):
    ls_db, lpth_sync, add = env
    llst = [add(MI_NOW - li * MI_DAY) for li in (3, 2, 1)]

    lctr = _guard(ls_db, lpth_sync, fi_capacity=3, fi_min_free=2, fb_dry_run=True)

    # dois "apagariam" (estimativa pelo tamanho), nada sai de fato
    assert 2 == lctr[vp.CS_DISK] and 0 == lctr[vp.CS_DISK_SHORT]
    assert all(lp.exists() for lp in llst)
    assert {1} == set(_has_mvol(ls_db).values())

def test_disco_depois_da_retencao_por_idade_sem_repetir(env):
    ls_db, lpth_sync, add = env
    lpth_old = add(MI_NOW - 9 * MI_DAY)                       # sai pela idade (7 d)
    lpth_mid = add(MI_NOW - 2 * MI_DAY)
    lpth_new = add(MI_NOW - 1 * MI_DAY)

    # capacidade 2: depois da idade, livre 0; mínimo 1 -> só mais um sai
    lctr = _guard(ls_db, lpth_sync, fi_capacity=2, fi_min_free=1, retain=7)

    assert (lpth_old.exists(), lpth_mid.exists(), lpth_new.exists()) == (False, False, True)
    assert 1 == lctr[vp.CS_REMOVED] and 1 == lctr[vp.CS_DISK]

def test_disco_piso_de_idade_protege_os_recentes(env):
    ls_db, lpth_sync, add = env
    lpth_old = add(MI_NOW - 1 * MI_DAY)
    lpth_new = add(MI_NOW - 2 * 3600, vd.CI_STATUS_NEW)        # 2 h: abaixo do piso de 6 h

    # disco cheio por "outra coisa" (capacidade 0): sem o piso, os dois sairiam
    lctr = _guard(ls_db, lpth_sync, fi_capacity=0, fi_min_free=1)

    assert (lpth_old.exists(), lpth_new.exists()) == (False, True)
    assert 1 == lctr[vp.CS_DISK] and 1 == lctr[vp.CS_DISK_SHORT]
    assert 1 == _has_mvol(ls_db)[MI_NOW - 2 * 3600]

def test_disco_piso_zero_desliga(env):
    ls_db, lpth_sync, add = env
    lpth_new = add(MI_NOW - 2 * 3600)

    lctr = _guard(ls_db, lpth_sync, fi_capacity=1, fi_min_free=1, ff_disk_min_age_h=0.)

    assert not lpth_new.exists()
    assert 1 == lctr[vp.CS_DISK] and 0 == lctr[vp.CS_DISK_SHORT]

def test_disco_piso_nao_para_a_busca_nos_pendentes(env):
    ls_db, lpth_sync, add = env
    lpth_done = add(MI_NOW - 1 * 3600)                         # convertido, mas recente
    lpth_pend = add(MI_NOW - 9 * MI_DAY, vd.CI_STATUS_NEW)     # pendente antigo

    # a lista vem por (pendente, horário): o recente pulado não pode
    # encerrar a busca antes dos pendentes antigos
    lctr = _guard(ls_db, lpth_sync, fi_capacity=1, fi_min_free=1)

    assert (lpth_done.exists(), lpth_pend.exists()) == (True, False)
    assert 1 == lctr[vp.CS_FORCED]

@pytest.mark.parametrize("fb_dry_run", [False, True])
def test_disco_teto_por_execucao(env, fb_dry_run):
    ls_db, lpth_sync, add = env
    llst = [add(MI_NOW - li * MI_DAY) for li in (4, 3, 2, 1)]       # 4 bytes

    # o mínimo pediria apagar os 4; o teto (2 bytes) para no segundo
    lctr = _guard(ls_db, lpth_sync, fi_capacity=4, fi_min_free=4,
                  ff_disk_max_gb=2 / vp.MI_GB, fb_dry_run=fb_dry_run)

    assert 2 == lctr[vp.CS_DISK]
    assert 1 == lctr[vp.CS_DISK_CAP] and 1 == lctr[vp.CS_DISK_SHORT]

    if fb_dry_run:
        assert all(lp.exists() for lp in llst)

    else:
        assert [False, False, True, True] == [lp.exists() for lp in llst]

def test_main_teto_atingido_e_rc_1(env, monkeypatch):
    ls_db, lpth_sync, add = env
    # main usa o relógio real (o MI_NOW dos testes está no futuro e cairia
    # abaixo do piso de idade)
    li_now = int(time.time())
    add(li_now - 9 * MI_DAY)
    add(li_now - 8 * MI_DAY)
    monkeypatch.setattr(vp, "_free_bytes", lambda fpth: 0)

    # cada .mvol tem 1 byte; teto de 1 byte: apaga um e para
    assert 1 == vp.main([ls_db, "--sync-dir", str(lpth_sync), "--min-free-gb", "1",
                         "--disk-max-gb", str(1 / vp.MI_GB)])
    assert 1 == sorted(_has_mvol(ls_db).values()).count(0)

def test_main_disco_insuficiente_e_rc_1(env, monkeypatch):
    ls_db, lpth_sync, add = env
    add(MI_NOW - 9 * MI_DAY, vd.CI_STATUS_PROCESSING)
    monkeypatch.setattr(vp, "_free_bytes", lambda fpth: 0)

    assert 1 == vp.main([ls_db, "--sync-dir", str(lpth_sync), "--min-free-gb", "1"])

def test_args_da_guarda_de_disco(env):
    ls_db, lpth_sync, _ = env
    lt_base = (ls_db, "--sync-dir", str(lpth_sync))

    # só a guarda de disco basta
    assert 1.5 == vp.arg_parse([*lt_base, "--min-free-gb", "1.5"]).min_free_gb

    # limites da guarda: piso de 6 h por padrão, teto desligado
    largs = vp.arg_parse([*lt_base, "--min-free-gb", "1"])
    assert (vp.MF_DISK_MIN_AGE_H, None) == (largs.disk_min_age_hours, largs.disk_max_gb)
    largs = vp.arg_parse([*lt_base, "--min-free-gb", "1", "--disk-min-age-hours", "0",
                          "--disk-max-gb", "20"])
    assert (0., 20.) == (largs.disk_min_age_hours, largs.disk_max_gb)

    for llst in ([], ["--min-free-gb", "0"], ["--min-free-gb", "1", "--max-days", "9"],
                 ["--min-free-gb", "1", "--disk-min-age-hours", "-1"],
                 ["--min-free-gb", "1", "--disk-max-gb", "0"],
                 ["--retain-days", "7", "--disk-max-gb", "5"]):
        with pytest.raises(SystemExit):
            vp.arg_parse([*lt_base, *llst])

# < log (.log/.err) >──────────────────────────────────────────────────────────────────

def test_log_info_no_stdout_e_avisos_tambem_no_stderr(env, tmp_path):
    # como o vol_register.sh chama: stdout -> volPurge.log, stderr -> volPurge.err
    import os
    import subprocess
    import sys

    ls_db, lpth_sync, add = env
    # antigo e fora do sync-dir: candidato que gera um aviso ("não apagado")
    add(int(time.time()) - 8 * MI_DAY, fpth=tmp_path / "outro" / "CGU-250.mvol")

    l_proc = subprocess.run([sys.executable, str(pathlib.Path(vp.__file__)), ls_db,
                             "--sync-dir", str(lpth_sync), "--retain-days", "7", "--dry-run"],
                            capture_output=True, text=True, env=os.environ.copy(), check=True)

    assert "candidatos: 1" in l_proc.stdout
    assert "candidatos:" not in l_proc.stderr
    assert "fora do sync-dir" in l_proc.stdout
    assert "fora do sync-dir" in l_proc.stderr

# < the end >──────────────────────────────────────────────────────────────────────────
