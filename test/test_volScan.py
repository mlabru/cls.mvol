# -*- coding: utf-8 -*-
"""
Centro Logístico de Simulação Meteorológica
Copyright (c) 1995-2026, Instituto de Controle do Espaço Aéreo

test_volScan
testes unitários de volScan (registro dos .mvol na tabela volumes:
timestamp UTC, varredura incremental, nomes inválidos)

2026.dez  mlabru  log: INFO no stdout (.log), WARNING+ também no stderr (.err)
2026.dez  mlabru  listagem por os.scandir: symlinks como o rglob, nenhum stat na fase 1
2026.dez  mlabru  .mvol ilegível (check_mvol): vazio, sem assinatura, truncado -> FAILED
2026.nov  mlabru  caminho rápido (escala): inalterado pulado, symlinks
2026.nov  mlabru  arquivo devolvido com has_mvol=0 volta a has_mvol=1
2026.out  mlabru  o SHA1 roda sem lock de escrita; reconferência na escrita
2026.set  mlabru  initial version (Linux/Python)
"""
# < imports >──────────────────────────────────────────────────────────────────────────

# python library
import datetime
import pathlib
import sqlite3

# model
import cls_common.dbase.vol_dbase as vd
import volScan as vs

# < helpers >──────────────────────────────────────────────────────────────────────────

def _tree(ftmp):
    """
    árvore estação/alcance/arquivo como a sincronizada por vol_sync.sh
    """
    lpth_dir = ftmp / "raw" / "Cangucu" / "250"
    lpth_dir.mkdir(parents=True)

    (lpth_dir / "CGU-250--2026-06-15--13-40-22.mvol").write_bytes(b"abc")
    (lpth_dir / "CGU-250--2026-06-15--13-50-22.mvol").write_bytes(b"")
    (lpth_dir / "lixo.mvol").write_bytes(b"")
    # temporário do rsync: não termina em .mvol
    (lpth_dir / ".CGU-250--2026-06-15--14-00-22.mvol.Ab12Cd").write_bytes(b"")

    return ftmp / "raw"

# ─────────────────────────────────────────────────────────────────────────────────────
def test_scan_registra_com_timestamp_utc(tmp_path):
    ls_db = str(tmp_path / "catalog.db")

    ldct = vs.scan(ls_db, [_tree(tmp_path)])

    assert {"inserted": 2, "updated": 0, "skipped": 0, "ignored": 1,
            "invalid": 2} == ldct

    # 13:40:22 do nome é UTC (o nc_scan_mvol gravava +3h)
    li_expected = int(datetime.datetime(2026, 6, 15, 13, 40, 22,
                                        tzinfo=datetime.timezone.utc).timestamp())

    with vd.transaction(ls_db) as ldb:
        lrow = ldb.get_volume("CGU", 250, li_expected)

    assert lrow is not None
    assert 3 == lrow["filesize"]
    # SHA1 de b"abc"
    assert "a9993e364706816aba3e25717850c26c9cd0d89d" == lrow["sha1"]

# -------------------------------------------------------------------------------------
def test_scan_arquivo_devolvido_volta_a_has_mvol_1(tmp_path):
    """
    volPurge marcou has_mvol=0 (achou ausente), mas o arquivo está lá: não
    pode ser pulado, senão fica has_mvol=0 para sempre
    """
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)

    li_ts = int(datetime.datetime(2026, 6, 15, 13, 40, 22,
                                  tzinfo=datetime.timezone.utc).timestamp())

    vs.scan(ls_db, [lpth_raw])

    with vd.transaction_write(ls_db) as ldb:
        ldb.mark_mvol_removed("CGU", 250, li_ts)

    ldct = vs.scan(ls_db, [lpth_raw])
    assert (0, 1, 1) == (ldct["inserted"], ldct["updated"], ldct["skipped"])

    with vd.transaction(ls_db) as ldb:
        assert 1 == ldb.get_volume("CGU", 250, li_ts)["has_mvol"]

# -------------------------------------------------------------------------------------
def test_scan_incremental_pula_inalterados(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)

    vs.scan(ls_db, [lpth_raw])

    # segunda varredura: nada muda, SHA1 não é recalculado
    ldct = vs.scan(ls_db, [lpth_raw])
    assert (0, 0, 2) == (ldct["inserted"], ldct["updated"], ldct["skipped"])

    # arquivo alterado: update
    (lpth_raw / "Cangucu" / "250" / "CGU-250--2026-06-15--13-40-22.mvol").write_bytes(b"abcd")

    ldct = vs.scan(ls_db, [lpth_raw])
    assert (0, 1, 1) == (ldct["inserted"], ldct["updated"], ldct["skipped"])

# -------------------------------------------------------------------------------------
def test_scan_mantem_registro_de_copia_duplicada(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)

    vs.scan(ls_db, [lpth_raw])

    # cópia "(1)" do mesmo volume: mesmo radar/alcance/timestamp
    (lpth_raw / "Cangucu" / "250" / "CGU-250--2026-06-15--13-40-22(1).mvol").write_bytes(b"zz")

    ldct = vs.scan(ls_db, [lpth_raw])

    assert 0 == ldct["updated"]
    assert 2 == ldct["ignored"]   # lixo.mvol + a cópia

# -------------------------------------------------------------------------------------
def test_scan_diretorio_inexistente(tmp_path):
    ldct = vs.scan(str(tmp_path / "catalog.db"), [tmp_path / "nao_existe"])

    assert {"inserted": 0, "updated": 0, "skipped": 0, "ignored": 0,
            "invalid": 0} == ldct

# -------------------------------------------------------------------------------------
def test_scan_sha1_sem_lock_de_escrita(tmp_path, monkeypatch):
    """
    durante o SHA1 outro processo (o nwcConvert) consegue o lock de escrita
    sem esperar: a varredura não segura BEGIN IMMEDIATE durante o I/O
    """
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)
    llst_ok = []

    lv_sha1 = vs.calculate_sha1

    def sha1_com_escritor(fpth_file):
        lconn = sqlite3.connect(ls_db, timeout=0)

        try:
            lconn.execute("BEGIN IMMEDIATE")
            lconn.rollback()
            llst_ok.append(fpth_file.name)

        finally:
            lconn.close()

        return lv_sha1(fpth_file)

    monkeypatch.setattr(vs, "calculate_sha1", sha1_com_escritor)

    ldct = vs.scan(ls_db, [lpth_raw])

    assert 2 == ldct["inserted"]
    assert 2 == len(llst_ok)

# -------------------------------------------------------------------------------------
def test_scan_reconfere_na_escrita(tmp_path, monkeypatch):
    """
    volume registrado por outro processo entre a leitura e a escrita: vira
    skip (mesmo arquivo) em vez de IntegrityError no INSERT
    """
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)
    lpth_file = lpth_raw / "Cangucu" / "250" / "CGU-250--2026-06-15--13-40-22.mvol"

    lv_sha1 = vs.calculate_sha1

    def sha1_com_concorrente(fpth_file):
        ls_sha1 = lv_sha1(fpth_file)

        if fpth_file == lpth_file:
            li_ts = int(datetime.datetime(2026, 6, 15, 13, 40, 22,
                                          tzinfo=datetime.timezone.utc).timestamp())
            with vd.transaction_write(ls_db) as ldb:
                ldb.insert_volume("CGU", 250, li_ts, str(lpth_file.resolve()), 3, ls_sha1)

        return ls_sha1

    monkeypatch.setattr(vs, "calculate_sha1", sha1_com_concorrente)

    ldct = vs.scan(ls_db, [lpth_raw])

    assert {"inserted": 1, "updated": 0, "skipped": 1, "ignored": 1,
            "invalid": 1} == ldct

# -------------------------------------------------------------------------------------
def test_scan_copias_novas_na_mesma_varredura(tmp_path):
    """
    duas cópias de um volume novo: a primeira é gravada, a outra ignorada
    """
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)

    (lpth_raw / "Cangucu" / "250" / "CGU-250--2026-06-15--13-40-22(1).mvol").write_bytes(b"zz")

    ldct = vs.scan(ls_db, [lpth_raw])

    assert {"inserted": 2, "updated": 0, "skipped": 0, "ignored": 2,
            "invalid": 2} == ldct

# < caminho rápido (escala) >──────────────────────────────────────────────────────────

def _fullpaths(fs_db):
    lconn = sqlite3.connect(fs_db)

    try:
        return sorted(lt[0] for lt in lconn.execute("SELECT fullpath FROM volumes"))

    finally:
        lconn.close()

def test_rapido_pula_inalterado_e_detecta_tamanho_novo(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)
    vs.scan(ls_db, [lpth_raw])

    # nada mudou: tudo pulado pelo índice (o "lixo" segue ignorado pelo nome)
    assert {"inserted": 0, "updated": 0, "skipped": 2, "ignored": 1,
            "invalid": 0} == vs.scan(ls_db, [lpth_raw])

    # tamanho mudou: sai do caminho rápido e é atualizado
    (lpth_raw / "Cangucu" / "250" / "CGU-250--2026-06-15--13-50-22.mvol").write_bytes(b"xyz")
    assert {"inserted": 0, "updated": 1, "skipped": 1, "ignored": 1,
            "invalid": 1} == vs.scan(ls_db, [lpth_raw])

def test_sync_dir_por_symlink_grava_o_caminho_real(tmp_path):
    # VOL_SYNC_DIR dado por um link (ex.: /mnt/... -> disco): fullpath é o
    # caminho canônico, como era com o resolve() por arquivo
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)
    lpth_link = tmp_path / "link"
    lpth_link.symlink_to(lpth_raw, target_is_directory=True)

    vs.scan(ls_db, [lpth_link])

    assert all(ls.startswith(str(lpth_raw.resolve())) for ls in _fullpaths(ls_db))
    # e a próxima varredura pelo mesmo link pula tudo
    assert 2 == vs.scan(ls_db, [lpth_link])["skipped"]

def test_arquivo_symlink_grava_o_destino(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_real = tmp_path / "fora" / "CGU-250--2026-06-15--13-40-22.mvol"
    lpth_real.parent.mkdir()
    lpth_real.write_bytes(b"abc")
    lpth_dir = tmp_path / "raw" / "Cangucu" / "250"
    lpth_dir.mkdir(parents=True)
    (lpth_dir / lpth_real.name).symlink_to(lpth_real)

    vs.scan(ls_db, [tmp_path / "raw"])

    assert [str(lpth_real.resolve())] == _fullpaths(ls_db)
    assert 1 == vs.scan(ls_db, [tmp_path / "raw"])["skipped"]


# < listagem (os.scandir) >────────────────────────────────────────────────────────────

def test_listagem_nao_segue_diretorio_symlink_e_lista_symlink_quebrado(tmp_path):
    # mesmo comportamento do rglob de antes: diretório que é link não é
    # percorrido; link quebrado aparece, com o erro do stat
    lpth_raiz = tmp_path / "raw"
    (lpth_raiz / "a").mkdir(parents=True)
    (tmp_path / "fora").mkdir()
    (tmp_path / "fora" / "X.mvol").write_bytes(b"x")
    (lpth_raiz / "a" / "Y.mvol").write_bytes(b"yy")
    (lpth_raiz / "link").symlink_to(tmp_path / "fora", target_is_directory=True)
    (lpth_raiz / "a" / "Z.mvol").symlink_to(tmp_path / "nao_existe.mvol")

    llst = vs.list_mvol_files([lpth_raiz])

    assert ["Y.mvol", "Z.mvol"] == [l.file_path.name for l in llst]
    assert (2, None) == (llst[0].filesize, llst[0].error)
    assert llst[1].filesize is None and isinstance(llst[1].error, OSError)

# -------------------------------------------------------------------------------------
def test_symlink_quebrado_conta_como_ignorado(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)
    (lpth_raw / "Cangucu" / "250" / "CGU-250--2026-06-15--14-10-22.mvol").symlink_to(
        tmp_path / "nao_existe.mvol")

    ldct = vs.scan(ls_db, [lpth_raw])

    # o quebrado se soma ao "lixo.mvol" nos ignorados; os outros entram
    assert (2, 2) == (ldct["inserted"], ldct["ignored"])

# -------------------------------------------------------------------------------------
def test_fase1_nao_faz_stat(tmp_path, monkeypatch):
    # o tamanho vem da listagem (stat intercalado com o scandir): a fase 1
    # não pode voltar a fazer stat por arquivo -- no NFS era o que custava
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw = _tree(tmp_path)
    vs.scan(ls_db, [lpth_raw])

    llst_files = vs.list_mvol_files([lpth_raw])

    def sem_stat(*fargs, **fkwargs):
        raise AssertionError("stat na fase 1")

    monkeypatch.setattr(pathlib.Path, "stat", sem_stat)
    monkeypatch.setattr(pathlib.Path, "is_symlink", sem_stat)

    ldct = {"inserted": 0, "updated": 0, "skipped": 0, "ignored": 0, "invalid": 0}
    assert [] == vs._collect_candidates(ls_db, llst_files, ldct)
    assert (2, 1) == (ldct["skipped"], ldct["ignored"])

# < .mvol ilegível (check_mvol) >──────────────────────────────────────────────────────

CS_MVOL_NAME = "CGU-250--2026-06-15--13-40-22.mvol"

def _hdf5(fpth_file):
    """
    grava um HDF5 pequeno e legível (o .mvol GAMIC é um HDF5)
    """
    import h5py
    import numpy as np

    with h5py.File(fpth_file, "w") as lh5:
        lh5.create_dataset("scan0/moment_0", data=np.arange(20000, dtype="uint16"))

    return fpth_file

def _status(fs_db):
    li_ts = int(datetime.datetime(2026, 6, 15, 13, 40, 22,
                                  tzinfo=datetime.timezone.utc).timestamp())

    with vd.transaction(fs_db) as ldb:
        return ldb.get_volume("CGU", 250, li_ts)["status"]

def _one_file_tree(ftmp, fb_content=None):
    lpth_dir = ftmp / "raw" / "Cangucu" / "250"
    lpth_dir.mkdir(parents=True)
    lpth_file = lpth_dir / CS_MVOL_NAME

    if fb_content is None:
        _hdf5(lpth_file)

    else:
        lpth_file.write_bytes(fb_content)

    return ftmp / "raw", lpth_file

# -------------------------------------------------------------------------------------
def test_check_mvol_hdf5_legivel(tmp_path):
    assert vs.check_mvol(_hdf5(tmp_path / "ok.mvol")) is None

# -------------------------------------------------------------------------------------
def test_check_mvol_vazio_sem_assinatura_e_truncado(tmp_path):
    lpth_ok = _hdf5(tmp_path / "ok.mvol")
    lb_ok = lpth_ok.read_bytes()

    lpth = tmp_path / "x.mvol"

    lpth.write_bytes(b"")
    assert "arquivo vazio" == vs.check_mvol(lpth)

    lpth.write_bytes(b"\0" * 4096)
    assert "sem assinatura HDF5" == vs.check_mvol(lpth)

    # truncado no meio, como os que chegam do servidor de origem
    lpth.write_bytes(lb_ok[:len(lb_ok) // 2])
    assert vs.check_mvol(lpth).startswith("HDF5 ilegível")

# -------------------------------------------------------------------------------------
def test_check_mvol_erro_de_es_sobe(tmp_path):
    # arquivo que não pode ser lido não é "ilegível": a falha de E/S sobe
    import pytest

    with pytest.raises(OSError):
        vs.check_mvol(tmp_path / "sumiu.mvol")

# -------------------------------------------------------------------------------------
def test_scan_legivel_nasce_new(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw, _ = _one_file_tree(tmp_path)

    ldct = vs.scan(ls_db, [lpth_raw])

    assert (1, 0) == (ldct["inserted"], ldct["invalid"])
    assert vd.CI_STATUS_NEW == _status(ls_db)

# -------------------------------------------------------------------------------------
def test_scan_truncado_nasce_failed_e_volta_new_se_trocado(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw, lpth_file = _one_file_tree(tmp_path)
    lb_ok = lpth_file.read_bytes()

    # chega truncado: registrado (auditoria), mas FAILED
    lpth_file.write_bytes(lb_ok[:len(lb_ok) // 2])

    ldct = vs.scan(ls_db, [lpth_raw])
    assert (1, 1) == (ldct["inserted"], ldct["invalid"])
    assert vd.CI_STATUS_FAILED == _status(ls_db)

    # próxima varredura: mesmo arquivo, mesmo tamanho -> pulado, segue FAILED
    ldct = vs.scan(ls_db, [lpth_raw])
    assert (1, 0) == (ldct["skipped"], ldct["invalid"])

    # o arquivo bom chega depois (outro tamanho): UPDATE, volta a NEW
    lpth_file.write_bytes(lb_ok)

    ldct = vs.scan(ls_db, [lpth_raw])
    assert (1, 0) == (ldct["updated"], ldct["invalid"])
    assert vd.CI_STATUS_NEW == _status(ls_db)

# -------------------------------------------------------------------------------------
def test_scan_no_sha1_ainda_confere_o_arquivo(tmp_path):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw, _ = _one_file_tree(tmp_path, b"")

    ldct = vs.scan(ls_db, [lpth_raw], fb_sha1=False)

    assert 1 == ldct["invalid"]
    assert vd.CI_STATUS_FAILED == _status(ls_db)

# -------------------------------------------------------------------------------------
def test_scan_erro_de_es_no_check_nao_marca_failed(tmp_path, monkeypatch):
    ls_db = str(tmp_path / "catalog.db")
    lpth_raw, _ = _one_file_tree(tmp_path)

    def check_com_es(fpth_file):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(vs, "check_mvol", check_com_es)

    ldct = vs.scan(ls_db, [lpth_raw])

    # ignorado nesta rodada (volta na próxima), nada gravado
    assert (0, 1, 0) == (ldct["inserted"], ldct["ignored"], ldct["invalid"])

    with vd.transaction(ls_db) as ldb:
        assert [] == ldb.cursor.execute("SELECT * FROM volumes").fetchall()

# < log (.log/.err) >──────────────────────────────────────────────────────────────────

def test_log_info_no_stdout_e_avisos_tambem_no_stderr(tmp_path):
    # como o vol_register.sh chama: stdout -> volScan.log, stderr -> volScan.err
    import os
    import subprocess
    import sys

    lpth_raw = _tree(tmp_path)
    lpth_app = pathlib.Path(vs.__file__)

    l_proc = subprocess.run([sys.executable, str(lpth_app), str(tmp_path / "catalog.db"),
                             "--raw-dir", str(lpth_raw)],
                            capture_output=True, text=True, env=os.environ.copy(), check=True)

    # resumo (INFO) só no stdout; o .mvol ilegível (WARNING) nos dois
    assert "inseridos: 2" in l_proc.stdout
    assert "inseridos:" not in l_proc.stderr
    assert ".mvol ilegível" in l_proc.stdout
    assert ".mvol ilegível" in l_proc.stderr
    # nada de DEBUG dos módulos importados
    assert " DEBUG " not in l_proc.stdout + l_proc.stderr

# < the end >──────────────────────────────────────────────────────────────────────────
