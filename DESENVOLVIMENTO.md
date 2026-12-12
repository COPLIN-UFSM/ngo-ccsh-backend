# Desenvolvimento

Esse documento explica como configurar o ambiente de desenvolvimento para a aplicação.

## Sumário

* [Onde fazer commits](#onde-fazer-commits)
* [Configuração](#configuração)
  * [Rodando a aplicação em ambiente de desenvolvimento](#rodando-a-aplicação-em-ambiente-de-desenvolvimento)
  * [Usando ferramentas de análise de qualidade de código (linters)](#usando-ferramentas-de-análise-de-qualidade-de-código-linters)
* [Variáveis de ambiente](#variáveis-de-ambiente)
* [Integração contínua](#integração-contínua)
* [Gerar diagramas do banco de dados](#gerar-diagramas-do-banco-de-dados)
* [Contrato da API](#contrato-da-api)

## Onde fazer commits

Existem duas branches principais: `main` e `dev`.

Na `main` deve ser mantido **apenas** o código de produção, pronto para ser usado. Já na `dev` deve ser mantido o código
de desenvolvimento, que contém código (a princípio) estável, mas que ainda não está totalmente testado.

Quando desenvolver um novo recurso, crie uma branch a partir da branch `dev`. Prefixe ela com `dev_*`, onde `*` deve ser
o nome do novo recurso sendo implementado. Commite para `dev` apenas quando tiver terminado de implementar o novo 
recurso:

```mermaid
gitGraph
    commit
    branch dev
    checkout dev
    commit
    commit
    branch dev_novatela
    checkout dev_novatela
    commit
    commit
    checkout dev
    merge dev_novatela
    commit
    checkout main
    merge dev
```

## Configuração

Para desenvolvimento, recomenda-se utilizar o gerenciador de pacotes [conda](https://docs.conda.io/en/latest/), 
e criar um ambiente virtual para a aplicação:

```bash
conda env create -f environment.yml
```

Depois é necessário ativar o ambiente de trabalho com `conda activate ngo` (sendo `ngo` o nome do ambiente criado, 
especificado no arquivo `environment.yml`).

### Rodando a aplicação em ambiente de desenvolvimento

Crie o banco de dados com

```bash
conda activate ngo
python backend/manage.py create_dev_database --settings=ngo_ccsh.dev_settings
python backend/manage.py seed_dev_database --settings=ngo_ccsh.dev_settings
python backend/manage.py makemigrations --settings=ngo_ccsh.dev_settings
python backend/manage.py migrate --settings=ngo_ccsh.dev_settings
python backend/manage.py createsuperuser --settings=ngo_ccsh.dev_settings
```

> [!NOTE]
> É necessário usar um usuário que já exista no banco de dados para criar o super usuário. Use o CPF 00000000001
> para isto.

Rode a aplicação com 

```bash
python backend/manage.py runserver --settings=ngo_ccsh.dev_settings
```

Ou então criar uma configuração no PyCharm, adicionando a variável de ambiente `DJANGO_SETTINGS_MODULE` com o valor 
`ngo_ccsh.dev_settings`:

![Configuração do PyCharm](imagens/configuração_desenvolvimento.png)

Teste a aplicação entrando na URL [http://localhost:8000/admin/](http://localhost:8000/admin/) e usando o usuário criado com o comando 
`createsuperuser`.

### Usando ferramentas de análise de qualidade de código (linters)

Execute estes comandos antes de dar commit, pois são os mesmos do workflow [lint.yml](.github/workflows/lint.yml):

```bash
black --check .  # garante estilo do código consistente
ruff check .  # verifica erros de programação 
pylint --recursive=y --errors-only --django-settings-module=ngo_ccsh.test_settings .  # verifica erros de programação
```

Caso encontre erros, você pode corrigir a maioria deles usando os mesmos pacotes:

```bash
black .
ruff check . --fix
```

## Variáveis de ambiente

Crie uma cópia do arquivo [.env.example](.env.example) com o nome `.env`, e preencha os campos de maneira apropriada.

O CORS permite apenas a origem derivada de `FRONTEND_URL` (esquema, host e porta; caminhos são ignorados). A documentação
Swagger, ReDoc e schema fica disponível apenas com `DEBUG=True`, portanto não é publicada em produção.

O `EMAIL_HOST_PASSWORD` deve ser obtido a partir do [painel de controle de segurança do Google](https://myaccount.google.com/u/0/apppasswords), criando uma 
**senha de aplicativo** para o email.

## Perfis e permissões

O perfil de administrador é identificado por `Usuario.is_superuser`. Administradores podem gerir contas de usuário,
fechar ou reabrir exercícios fiscais e consultar CPF/RG de outras pessoas. Usuários padrão mantêm os fluxos existentes
de entidades e despesas, mas não podem gerir outras contas nem fechar/reabrir exercícios; respostas da API omitem
CPF/RG de outras pessoas. O CPF próprio continua sendo usado como identificador de login.

A listagem de usuários e a busca de servidores por CPF são restritas a administradores. A busca de beneficiários por
CPF continua disponível aos usuários padrão, mas retorna apenas o identificador interno e o nome da pessoa.

O sistema usa esses dois perfis fixos por enquanto. Se forem necessários papéis adicionais, grupos Django poderão ser
associados a permissões de negócio explícitas, em vez de configurar permissões por URL.

## Integração contínua

O repositório usa três workflows do GitHub Actions, em `.github/workflows/`:

* **lint.yml**: roda em todo pull request para a `main` e em cada push na `main`. Verifica formatação (`black --check`),
  estilo (`ruff`) e qualidade de código (`pylint`). Se alguma checagem falhar, o PR fica bloqueado até ser corrigido.
* **ci_cd.yml**: roda em pushes para `main` e `dev`. Constrói a imagem Docker e roda os testes
  (`python manage.py test`) com `ngo_ccsh.test_settings`; se os testes passarem, `main` atualiza os backends de produção
  e de homologação, cada um com configuração, container e banco isolados.
* **reset_staging_database.yml**: workflow manual da branch `main` para recriar o banco SQLite de homologação com os 
  CSVs do seed. Não há reset automático; a execução exige confirmação.

## Gerar diagramas do banco de dados

Para gerar diagramas do banco de dados, use o seguinte comando:

```bash
python .\backend\manage.py graph_models -a -g -o instance/models.png --settings=ngo_ccsh.dev_settings
```

## Contrato da API

Você pode verificar o contrato da API ao executar o backend e acessar o endereço `http://localhost:8000`:

```bash
python backend\manage.py runserver --settings=ngo_ccsh.dev_settings
```
