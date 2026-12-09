# cls.mvol

**Ingestão dos volumes de radar (mvol)**: traz do servidor dos radares os arquivos volumétricos GAMIC-HDF5 (`.mvol`), registra cada volume no `catalog.db` compartilhado e aplica a retenção dos `.mvol` em disco.

Cada radar envia um volume a cada 10 min, com nome `<EEE>-<RRR>--<AAAA-MM-DD>--<HH-MM-SS>.mvol` (estação, alcance em km, horário **UTC**), numa árvore `<Estação>/<RRR>/`. **Tudo é UTC**: o horário de um volume é o do nome do arquivo, nunca o mtime (o relógio do servidor não é confiável).

O mvol é a primeira etapa da cadeia: o `catalog.db` que ele alimenta é lido pelo 27.nowcast (fila de conversão em CAPPI), pelo 21.mrad (painel de recepção) e pelo 25.oflow. O fluxo é **sincronizar → registrar → reter**, em dois crons independentes, cada um com sua trava:

1. `vol_sync.sh` lista por ssh (uma chamada, `find`) todos os `.mvol` do servidor e grava a listagem inteira no `catalog.db` (tabela `vol_raw_observations`, `volDBWriter.py`) **antes** de mover qualquer coisa: como o download **apaga a origem** (`rsync --remove-source-files`), essa tabela é o único histórico de recepção. Se a gravação falhar, nada é transferido. Em seguida baixa exatamente os arquivos listados para `VOL_SYNC_DIR` e marca `received_at` dos que chegaram; um nome já recebido que reaparece no servidor conta como reenvio;

2. `vol_register.sh` varre `VOL_SYNC_DIR` (`volScan.py`) e registra cada volume novo ou alterado na tabela `volumes` com status NEW, de forma incremental (arquivo de mesmo caminho e tamanho é pulado sem SHA1);

3. se a retenção estiver ligada, o mesmo `vol_register.sh` roda o `volPurge.py`, o **único** código que apaga um `.mvol` local: por idade (`VOL_RETAIN_DAYS`, só volumes sem conversão pendente; pendentes só depois de `VOL_RETAIN_MAX_DAYS`) e pela guarda de disco (`VOL_RETAIN_MIN_FREE_GB`: abaixo do mínimo livre, apaga os mais antigos, nunca um volume em conversão nem um com menos de 6 h).

Cada cron grava um heartbeat só quando termina bem; o `vol_check.sh` alarma quando um deles envelhece.

A conversão em CAPPI **não** é deste projeto: é do 27.nowcast (`nwc_convert.sh`), que lê `volumes` e roda em outro processo, com sua própria trava.

## Arquivos

- `vol_sync.sh` - ponto de entrada (cron): trava de instância (`flock -n`), listagem remota, gravação no banco, rsync e marcação da recepção
- `vol_register.sh` - ponto de entrada (cron): trava própria, registro (`volScan.py`) e retenção (`volPurge.py`)
- `vol_check.sh` - verificação externa: idade dos dois heartbeats, numa linha no estilo Nagios
- `vol_common.sh` - só funções: `log`, `check_log_size`, `launch_app`
- `vol_cfg.sh` - só variáveis (todas `VOL_*`): caminhos, servidor remoto, banco, retenção, e a trava `CLS_ENV=test`
- `apps/` - os programas:
  - `volDBWriter.py`: listagem remota (stdin `mtime|caminho`) → `vol_raw_observations`; com `--received`, marca a recepção
  - `volScan.py`: `VOL_SYNC_DIR` → tabela `volumes`
  - `volPurge.py`: retenção dos `.mvol` e guarda de disco
  - `volAudit.py`: auditoria só de leitura, cruza o que o servidor listou com o que foi registrado
  - `volDBList.py`: lista as observações brutas (só leitura)
- `test/` - testes (pytest)

`cls_common.sh` (log, rotação, heartbeat, guarda de ambiente de teste) e o pacote Python `cls_common` (leitores `.mvol` em `cls_common.radar`, acesso ao banco em `cls_common.dbase`, e a DDL inteira do `catalog.db` em `cls_common.dbase.schema`) vêm do repo `cls.common`, pelo `CLS_LIB`/`CLS_PYLIB` do `cls.env` da instalação.

O guia de manutenção (`.doc/maintenance_guide.md`), as decisões (`.doc/DECISOES.md`), o dicionário de dados (`.doc/data_dictionary.md`) e o `CLAUDE.md` descrevem as regras, o mapa do código e as armadilhas.

## Dependências

`bash`, coreutils, `flock`, `ssh` e `rsync` (o do servidor ≥ 3.1). O acesso ssh ao servidor dos radares tem de ser por chave, sem senha (`BatchMode`).

Python 3 com o pacote `cls_common`; o mvol em si só usa a biblioteca padrão (os leitores HDF5 do `cls_common.radar`, com h5py/numpy, não são importados pelos crons). Não há `requirements.txt`: os crons usam o `python3` do sistema.

No servidor, um arquivo incompleto tem nome `*.mvol.?????` e só é renomeado para `*.mvol` no fim, no mesmo sistema de arquivos: por isso a listagem nunca vê um arquivo pela metade.

Para os testes: pytest (o venv `~/.venv`), e os checkouts de `cls.common` (variáveis `CLS_LIB`/`CLS_PYLIB` ou o diretório irmão).

## Instalação

1. Clone o repo e o `cls.common`. Copie `cls.common/etc/cls.env.example` para `~/.config/cls/cls.env` (ou aponte `CLS_ENV_FILE`) e defina `CLS_LIB`, `CLS_PYLIB` e `CLS_DBASE_FILE`. Sem `CLS_LIB` ou `CLS_PYLIB`, os scripts param com erro.

2. Crie ou migre o banco, depois de um backup (os programas nunca criam tabelas, só conferem a versão do esquema):

   ```bash
   python3 -m cls_common.dbase.schema <catalog.db> --dry-run
   python3 -m cls_common.dbase.schema <catalog.db>
   ```

3. Ajuste `vol_cfg.sh` se preciso. Os caminhos de execução derivam de `VOL_PATH` (padrão `/home/<usuário>/Public/mvol`); o destino dos `.mvol` é `VOL_SYNC_DIR`; o banco é `VOL_DBASE_FILE` (padrão: `CLS_DBASE_FILE` do `cls.env`); o servidor é `VOL_REMOTE_USER`/`VOL_REMOTE_IP`/`VOL_REMOTE_DIR`. O ambiente e o `cls.env` têm precedência.

4. Crontab (minutos escalonados para evitar disputa de escrita no SQLite com o nowcast):

   ```
   */10 * * * *    bash <repo>/vol_sync.sh     >> <VOL_PATH>/logs/cron.log 2>&1
   2-59/10 * * * * bash <repo>/vol_register.sh >> <VOL_PATH>/logs/cron.log 2>&1
   */10 * * * *    bash <repo>/vol_check.sh > /dev/null || <notificar>
   ```

   O `<notificar>` é o canal da casa (e-mail, Nagios, …); o projeto não tem um. Se a execução anterior ainda estiver rodando, a nova sai com 0 sem fazer nada.

5. Retenção: comece com ela **desligada** (`VOL_RETAIN_DAYS` e `VOL_RETAIN_MIN_FREE_GB` vazios) e só ligue depois de alguns ciclos com a conversão em dia. Em produção, defina também `VOL_RETAIN_MAX_DAYS`: sem ele, um volume que nunca vira produto nunca é apagado. Sem o `.mvol`, um volume não pode mais ser reconvertido.

## Configuração da retenção (`vol_cfg.sh`)

| Variável | Efeito | Vazio |
|---|---|---|
| `VOL_RETAIN_DAYS` | apaga o `.mvol` já convertido com mais de N dias (pelo horário do volume) | retenção por idade desligada |
| `VOL_RETAIN_MAX_DAYS` | apaga mesmo o pendente com mais de N dias | pendente nunca é apagado |
| `VOL_RETAIN_MIN_FREE_GB` | guarda de disco: abaixo de G GB livres, apaga os mais antigos até voltar a G | guarda desligada |
| `VOL_RETAIN_DISK_MIN_AGE_H` | a guarda nunca apaga volume mais novo que H horas (0 = sem piso) | 6 h |
| `VOL_RETAIN_DISK_MAX_GB` | a guarda apaga no máximo X GB por execução; atingido o teto, rc 1 | sem teto |

O `volPurge.py` só apaga dentro de `VOL_SYNC_DIR`, recusa um `VOL_SYNC_DIR` ausente ou vazio (ponto de montagem desmontado) e nunca toca volumes não registrados nem sintéticos.

## Saídas

- `catalog.db` (`VOL_DBASE_FILE`): as tabelas `vol_raw_observations` (tudo que o servidor listou: caminho, horário do nome, mtime do servidor, recepção, reenvios) e `volumes` (um registro por volume baixado, status NEW; `has_mvol=0` quando a retenção apagou o arquivo). Colunas em `.doc/data_dictionary.md`;
- `VOL_SYNC_DIR`: os `.mvol` baixados, na árvore `<Estação>/<RRR>/` do servidor;
- `$VOL_PATH/data/state/`: travas de instância e os heartbeats `vol_sync.ok`/`vol_register.ok` (`<epoch> <ISO UTC>`), lidos pelo `vol_check.sh` e, o do sync, pelo 21.mrad;
- `$VOL_PATH/data/temp/`: intermediários de cada execução (a lista do `rsync --files-from`).

Os logs ficam em `$VOL_PATH/logs/` (`vol_sync.{log,err}`, `vol_register.{log,err}`, `volScan.{log,err}`, `volPurge.{log,err}`), em UTC, com rotação em 10 MB.

## Códigos de saída

`vol_sync.sh`: 1 se a listagem, a gravação no banco, o rsync (exceto rc 24, origem que sumiu) ou a marcação da recepção falharem. `vol_register.sh`: o rc do `volScan.py` (e aí não há retenção) ou do `volPurge.py` (inclusive disco insuficiente ou teto da guarda atingido). Sem sucesso, não há heartbeat.

## Alarme

```bash
bash vol_check.sh
```

Sai com 0 OK, 2 CRITICAL (heartbeat com mais de `VOL_CHECK_MAX_AGE_MIN`, padrão 30 min = três execuções perdidas) ou 3 UNKNOWN (heartbeat ausente ou ilegível); CRITICAL prevalece.

## Auditoria e consulta

```bash
python3 apps/volAudit.py catalog.db [-s EEE] [--grace MIN] [-c]
python3 apps/volDBList.py catalog.db [-f CGU-400] [-s ORIGEM] [-n N] [-r] [-c]
```

O `volAudit.py` lista: arquivos vistos no servidor e não registrados, volumes registrados que o servidor nunca listou, nomes inválidos, arquivos listados e não recebidos depois da carência, e o total de reenvios. Os dois abrem o banco só para leitura.

## Uso manual

```bash
python3 apps/volScan.py catalog.db --raw-dir <VOL_SYNC_DIR> [--no-sha1]
python3 apps/volPurge.py catalog.db --sync-dir <VOL_SYNC_DIR> --retain-days 30 [--max-days 60] --dry-run
python3 apps/volPurge.py catalog.db --sync-dir <VOL_SYNC_DIR> --min-free-gb 50 [--disk-max-gb 20] --dry-run
```

(com `PYTHONPATH` contendo `CLS_PYLIB`; os scripts `.sh` já fazem isso.)

## Testes

```bash
~/.venv/bin/python3 -m pytest -q
bash -n vol_sync.sh vol_register.sh vol_check.sh vol_common.sh vol_cfg.sh
shellcheck -x -S warning vol_sync.sh vol_register.sh vol_check.sh
```

O ambiente de teste com dados reais (`.mvol` de `03.dat/lmc15.ori`, servidor em localhost) é o repo `cls.test`: com `CLS_ENV=test`, o `vol_cfg.sh` recusa servidor que não seja localhost e qualquer caminho fora de `CLS_TST_ROOT`, porque o sync **apaga a origem**. Nunca rode o `vol_sync.sh` apontado para o servidor real fora da produção.
