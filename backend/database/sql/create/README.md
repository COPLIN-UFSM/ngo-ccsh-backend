# DDL do schema financeiro

Os arquivos desta pasta descrevem a criação do schema novo para um banco vazio.
Execute-os manualmente no Db2, na ordem numerada dos arquivos, pois as tabelas possuem relacionamentos entre si:

Os arquivos `*_v_sie_*.sql` criam as **views** do SIE (`v_sie_*`), alimentadas por dados do banco de dados 
institucional da UFSM.  

Os scripts descrevem a criação de tabelas e views. Não execute os comandos `CREATE TABLE` sobre tabelas existentes.

## Contrato de nomes

Os modelos Django definem os nomes canônicos por `Meta.db_table` e pelas colunas resolvidas em `field.column`
(incluindo `db_column`). Os nomes dos objetos e das colunas em DDL são comparados sem diferenciar maiúsculas e
minúsculas, conforme o comportamento dos identificadores Db2 não delimitados. Cada CSV de dados iniciais usa o nome
da tabela no nome do arquivo e somente colunas existentes no modelo correspondente; campos gerados ou calculados
podem ser omitidos.

O teste `despesas.tests.test_schema` verifica o alinhamento de modelos, scripts SQL e CSVs. Execute com:

```bash
python backend\manage.py test despesas.tests.test_schema --settings=ngo_ccsh.test_settings
```

Para inspecionar o banco já configurado, execute:

```bash
python backend\manage.py check_unmanaged_tables
```

O comando compara tabelas/views, colunas e tipos de campo reconhecidos pelo backend de banco de dados. Por padrão,
verifica apenas modelos não gerenciados; use `--all` para incluir os gerenciados. A comparação de tipos não valida
comprimentos, precisão ou constraints.
