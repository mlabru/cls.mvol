# -*- coding: utf-8 -*-
"""
Centro Logístico de Simulação Meteorológica
Copyright (c) 1995-2026, Instituto de Controle do Espaço Aéreo

vol_log
logging dos estágios do 21.mvol chamados pelo cron (volScan, volPurge), no
padrão .log/.err dos scripts (cls_log do cls.common): o vol_register.sh
manda o stdout para <app>.log e o stderr para <app>.err.

2026.dez  mlabru  initial version: configure_logging, saído do volScan (antes o
                  basicConfig de cada estágio escrevia só no stderr, o .log
                  ficava vazio e o .err recebia o log inteiro)
"""
# < imports >──────────────────────────────────────────────────────────────────────────

# python library
import logging
import sys
import time

# ─────────────────────────────────────────────────────────────────────────────────────
def configure_logging() -> None:
    """
    log em UTC, como o resto do sistema: stdout recebe tudo (INFO+) e vai
    para o <app>.log; stderr recebe só WARNING+ e vai para o <app>.err, que
    fica com os problemas (junto com qualquer traceback não tratado)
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

# < the end >──────────────────────────────────────────────────────────────────────────
