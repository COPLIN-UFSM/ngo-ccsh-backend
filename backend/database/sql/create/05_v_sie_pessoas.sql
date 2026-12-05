create view orcamento.v_sie_pessoas as
    with ativos as (
        select id_pessoa
        from GERAL_SERVIDORES_UFSM gsu
        where ((DT_DESLIGAMENTO is NULL) or (year(DT_DESLIGAMENTO) >= year(current_date)))
        union
        select id_pessoa
        from cursos_alunos_atz
        where ((ano_evasao is null) or (ano_evasao = year(current_date)))
    )
    select
        pessoas.ID_PESSOA ID_PESSOA_SIE,
        strip(NOME_PESSOA) as NOME_PESSOA,
        replace(replace(strip(doc_cpf.NUMERO_DOCUMENTO), '.', ''), '-', '') as CPF,
        upper(strip(doc_rg.NUMERO_DOCUMENTO)) as RG
    from PESSOAS
    inner join DOC_PESSOAS doc_cpf on pessoas.ID_PESSOA = doc_cpf.ID_PESSOA
    inner join DOC_PESSOAS doc_rg on pessoas.ID_PESSOA = doc_rg.ID_PESSOA
    inner join ativos on pessoas.ID_PESSOA = ativos.id_pessoa
    where
        pessoas.NATUREZA_JURIDICA = 'F'
        and doc_cpf.ID_TDOC_PESSOA = 1 -- cpf
        and doc_rg.ID_TDOC_PESSOA = 3; -- rg

comment on table orcamento.v_sie_pessoas is 'View criada a partir da tabela PESSOAS e DOC_PESSOAS.';

select count(*)
from orcamento.v_sie_pessoas;