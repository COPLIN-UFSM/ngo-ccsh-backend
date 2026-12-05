create view orcamento.V_SIE_UNIDADES as (
    select
        ID_UNIDADE AS ID_UNIDADE_SIE,
        STRIP(NOME_UNIDADE) NOME_UNIDADE,
        COD_ESTRUTURADO,
        ID_CENTRO AS ID_CENTRO_SIE,
        TIPO_UNIDADE_ITEM ID_TIPO_UNIDADE,
        SITUACAO_ITEM ID_SITUACAO_UNIDADE
    from bee.NAV_UNIDADES
    where ID_CENTRO in (
        select id_centro_sie from orcamento.V_SIE_CENTROS
    ) and NOME_UNIDADE is not null
);

comment on table orcamento.V_SIE_UNIDADES is 'Criada a partir de bee.nav_unidades.';