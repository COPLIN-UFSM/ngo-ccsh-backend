# Produção

Esse arquivo descreve os passos que devem ser realizados para colocar em produção este servidor.

## Actions Runner e Docker Engine

> [!IMPORTANT]
> Isso só precisa ser feito uma ver por servidor de produção!


> [!NOTE]
> Ignore esta seção caso o servidor de produção já possua um Action Runner do GitHub configurado para a organização e
> uma engine do Docker rodando. Você pode verificar se a engine está ativa com `docker info`. Para o Action Runner, vá
> nas configurações da organização > Actions > Runners e verifique se há algum runner registrado.

Instale um Docker Engine no servidor de produção: https://docs.docker.com/engine/install/

Depois, também no servidor de produção, crie um action runner e execute-o. Siga o passo a passo da documentação do 
GitHub Actions: https://docs.github.com/en/actions/hosting-your-own-runners/managing-self-hosted-runners

## Crie um ambiente de execução

> [!IMPORTANT]
> Isso só precisa ser feito uma vez por repositório!

No repositório desse projeto, vá em Settings > Environments > New environment e crie dois ambientes:

- `production`
- `staging`

Para cada um dos ambientes, adicione os segredos e variáveis, como demonstrado na próxima seção.

## Adicione segredos e variáveis no repositório

> [!IMPORTANT]
> Isso só precisa ser feito uma vez por repositório!

> [!NOTE]
> Nem todas as variáveis e segredos precisam ser definidas para todos os ambientes de execução. As variáveis que 
> precisam ser definidas para o ambiente de produção serão anotadas com 🐎, enquanto as variáveis do ambiente de 
> homologação serão marcadas com 🐌. Use valores diferentes para cada ambiente, conforme necessário. 

No repositório desse projeto, vá em Settings > Environments e, para cada ambiente, adicione estes **segredos:**

* 🐎 **DB_HOST:** URL onde o banco de dados está hospedado;
* 🐎 **DB_DATABASE:** nome do banco de dados;
* 🐎 **DB_SCHEMA:** schema a ser utilizada;
* 🐎 **DB_PORT:** porta de acesso;
* 🐎 **DB_USERNAME:** nome do usuário para acesso;
* 🐎 **DB_PASSWORD:** senha de acesso;
* 🐎🐌 **SERVER_REPO_PATH:** caminho (e.g. `/var/www/ngo-ccsh-backend`) do clone compartilhado deste repositório
  no servidor que executa o runner e os containers de produção e homologação;
* 🐎🐌 **DJANGO_SECRET_KEY:** chave que invalida os logins quando trocada;
* 🐎🐌 **JWT_SIGNING_KEY:** chave de assinatura dos tokens;
* 🐎 **EMAIL_HOST_PASSWORD:** senha do endereço de e-mail utilizado para enviar e-mails de recuperação e relatórios.

* 🐌 **STAGING_ADMIN_CPF:** CPF do servidor (derivado dos csvs de seed, e.g. `00000000001`) que será criado como super 
  usuário após cada reset do banco de homologação;
* 🐌 **STAGING_ADMIN_EMAIL:** e-mail do superusuário;
* 🐌 **STAGING_ADMIN_PASSWORD:** senha do superusuário.

Em seguida, adicione as seguintes **variáveis**:

* 🐎 **EMAIL_HOST:** servidor SMTP utilizado para enviar e-mails (por exemplo, `smtp.gmail.com`);
* 🐎 **EMAIL_HOST_USER:** endereço de e-mail da conta que enviará e-mails de recuperação;
* 🐎 **DEFAULT_FROM_EMAIL:** nome por extenso da conta de e-mail;
* 🐎🐌 **APP_FULL_NAME:** nome por extenso da aplicação;
* 🐎🐌 **APP_SHORT_NAME:** nome curto da aplicação;
* 🐎🐌 **FRONTEND_URL:** endereço URL de onde o frontend está hospedado;
* 🐎🐌 **SCRIPT_PREFIX:** prefixo de URL do backend. Use e.g. `/api/ngo-ccsh` para produção e 
  `/homologacao/api/ngo-ccsh` para homologação. O prefixo deve ser o mesmo do nginx.

> [!NOTE]
> Confira [.env.example](.env.example) para exemplos de valores.

> [!IMPORTANT]
> O `EMAIL_HOST_PASSWORD` deve ser obtido a partir
> do [painel de controle de segurança do Google](https://myaccount.google.com/u/0/apppasswords),
> criando uma **senha de App** para o email.

## Clone o repositório

Entre no servidor de produção e clone este repositório:

```bash
git clone https://github.com/COPLIN-UFSM/ngo-ccsh-backend.git
```

> [!IMPORTANT]
> O caminho onde o repositório será criado deve ser o mesmo de `SERVER_REPO_PATH`!

## Faça o deploy

Depois de configurar os ambientes do GitHub e clonar o repositório no caminho de `SERVER_REPO_PATH`, faça o primeiro
deploy pelo GitHub:

1. Abra **Actions > CI/CD > Run workflow**;
2. selecione a branch `main` e execute o workflow.

O workflow testa o projeto e, se os testes passarem, cria os arquivos de ambiente com permissões restritas, constrói
as imagens, aplica as migrações, coleta os arquivos estáticos e inicia os containers de produção e homologação. Não é
necessário criar `.env` manualmente. Os próximos pushes para `main` também fazem o deploy automaticamente.

Depois do primeiro deploy, no servidor e dentro da pasta do repositório, crie o superusuário de produção:

```bash
docker compose -f docker-compose.yml exec production python manage.py createsuperuser
```

Antes de liberar o sistema para uso, sincronize as cópias internas de centros,
unidades e pessoas com o SIE:

```bash
docker compose -f docker-compose.yml exec production python manage.py sincronizar_entidades_sie
```

O comando sincroniza todas as pessoas e contatos disponíveis no SIE.

Para verificar se os modelos que não são gerenciados pelo Django estão conforme as tabelas e views do banco de 
dados, verifique com

```bash
docker compose -f docker-compose.yml exec production python manage.py check_unmanaged_tables
```

## Nginx

Configure também o roteamento do nginx no servidor no arquivo `/etc/nginx/sites-available/default` 
(ou outro arquivo de configuração do nginx):

```text
location /api/ngo-ccsh/ {
     proxy_pass          http://127.0.0.1:8001/;
     proxy_set_header    Host                 $host;
     proxy_set_header    X-Real-IP            $remote_addr;
     proxy_set_header    X-Forwarded-For      $proxy_add_x_forwarded_for;
     proxy_set_header    X-Forwarded-Proto    $scheme;
}

location /homologacao/api/ngo-ccsh/ {
     proxy_pass          http://127.0.0.1:8003/;
     proxy_set_header    Host                 $host;
     proxy_set_header    X-Real-IP            $remote_addr;
     proxy_set_header    X-Forwarded-For      $proxy_add_x_forwarded_for;
     proxy_set_header    X-Forwarded-Proto    $scheme;
}
```

Após modificar o arquivo, reinicie o nginx com:

```bash
sudo nginx -t
sudo systemctl restart nginx
```

> [!IMPORTANT]
> A localização do backend deve ser a mesma da variável `SCRIPT_PREFIX`!

> [!IMPORTANT]
> A localização do frontend deve ser a mesma da variável `FRONTEND_URL`!