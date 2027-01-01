# Resolução de entidades e dados mestres {: #entity-resolution-and-master-data }

O Salesforce chama uma empresa de Acme Corp. O seu ERP a chama de ACME Holdings. A resolução de entidades decide que são uma única empresa e dá aos dois registros uma única chave, para que uma consulta possa ir de um sistema ao outro.

O Provisa inclui resolução de entidades baseada em regras, com controles limitados para o steward. Ela é completa por si só: você não precisa de nenhum sistema externo de gerenciamento de dados mestres (MDM) para resolver entidades, consultá-las ou publicar registros mestres. Se você já usa um, traduz as decisões dele para [uma tabela](#the-canonical-mdm-crosswalk-table) e o Provisa as usa primeiro.

Você cria uma entidade a partir de um termo do glossário. A página [Ontologia](ontology.md#entity-settings) é a referência das configurações dela, e [GLEIF e Wikidata](entities-gleif-wikidata.md) constrói uma a partir de registros públicos.

## As tabelas que o Provisa constrói {: #the-tables-provisa-builds }

Considere uma entidade chamada `company`, alimentada por uma tabela `accounts` no domínio `crm` e uma tabela `vendors` no domínio `erp`. O domínio `sales` adotou os registros mestres dela.

![Modelo de entidade: as tabelas accounts e vendors alimentam cada uma a tabela de vínculos do seu domínio, as duas tabelas de vínculos se juntam ao hub company por hub_key, a tabela de valores se junta ao hub por hub_key, e as tabelas de vínculos se juntam ao registro mestre e à view adotada a partir dele pelo mesmo hub_key. Uma tabela de crosswalk de MDM canônica opcional, tracejada, alimenta as tabelas de vínculos](images/entity-model.svg)

| Tabela | Nome | O que contém |
| --- | --- | --- |
| Tabelas de origem | O próprio | Os seus registros. O Provisa os lê e não muda nada neles. |
| Tabela de vínculos, uma por domínio | `<domain>_entity_links`, nesse domínio | Uma linha para cada nome, identificador ou chave pelo qual um registro de origem é correspondido, com o `hub_key` do seu registro |
| Hub, um por entidade | O nome da entidade, no domínio Entidades | Uma linha e um `hub_key` por coisa real |
| Tabela de valores, uma por entidade | `<entity>__values`, no domínio Entidades | Os nomes, identificadores e valores de atributo mantidos para cada linha do hub, e as tabelas de fonte com uma linha correspondente a ela |
| Registro mestre, um por entidade | `<entity>__golden`, no domínio Entidades | Uma linha por registro em serviço, com as suas fontes e uma coluna para cada tipo de identificador e cada atributo. É uma view do hub e da tabela de valores e não armazena nada |
| Registros mestres adotados | O nome que você der a eles, no domínio que os adota | As mesmas linhas, armazenadas em uma view materializada que pertence ao domínio |
| Tabela de crosswalk de MDM canônica, apenas com um MDM externo | A sua view ou tabela, no seu domínio | As decisões do MDM: quais registros de origem são a mesma coisa |

O hub e o registro mestre são coisas diferentes. O hub tem uma linha por coisa real e diz que ela existe. O registro mestre são os valores escolhidos para essa coisa.

Um domínio cujos [relacionamentos](ontology.md#relationship-kinds) conectam os registros de uma entidade aos de outra também recebe `<domain>_entity_edges`. Cada linha dela une duas chaves do hub.

A tabela de vínculos é a junção entre os seus registros e todo o resto. O `hub_key` dela alcança o hub, e a mesma chave alcança o registro mestre:

```sql
SELECT a.id, a.name, g.display_name
FROM "crm"."accounts" AS a
JOIN "crm"."crm_entity_links" AS l
  ON l.entity = 'company'
  AND l.source_ref = 'accounts.name'
  AND l.raw_value = a.name
  AND l.match IN ('exact', 'name')
JOIN "entities"."company__golden" AS g ON g.hub_key = l.hub_key
ORDER BY a.id
```

`source_ref` nomeia a coluna de onde um vínculo foi lido. A condição sobre `match` mantém os vínculos que fizeram um registro parte da entidade, porque a tabela também lista correspondências próximas que não fizeram.

A junção é por valor. Se duas contas compartilham um nome mas pertencem a registros diferentes, uma junção pelo nome retorna os dois registros para cada conta. Quando uma tabela tem uma coluna de identificador que alimenta a entidade, junte por essa coluna, como faz o próprio relacionamento do Provisa da tabela com o hub.

Todas são tabelas governadas comuns. Elas seguem os seus direitos de domínio e de tabela, e um valor lido de uma fonte que você não pode ver por inteiro fica oculto para você.

### Relacionamentos com o registro mestre {: #relationships-to-the-golden-record }

O Provisa relaciona cada tabela de origem ao hub e ao registro mestre por meio da tabela de vínculos, e relaciona o hub ao registro mestre. Cada relacionamento tem o seu inverso. GraphQL, Cypher e SPARQL os seguem como a qualquer outro:

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

A consulta SQL aberta a partir do relacionamento de uma tabela de origem com o hub ou com o registro mestre nomeia as colunas:

- as colunas da linha de origem;
- `rung`, `match`, `score` e `seen_at` da tabela de vínculos, que dizem como a linha correspondeu;
- as colunas do registro mestre, cada uma com o prefixo `golden_`, como `golden_email`;
- `first_seen`, `last_seen` e `retired` do hub.

As colunas do registro mestre ficam vazias para uma linha cujo registro está retirado ou excluído. As colunas do hub continuam mostrando as datas dele e se ele está retirado.

A coluna `sources` do registro mestre lista as tabelas que têm uma linha correspondente ao registro, como `accounts, vendors`. Uma tabela é listada mesmo quando nenhum dos seus valores foi escolhido. Um documento que só menciona a entidade não é listado. Em `<entity>__golden` cada leitor vê só as tabelas de que pode ler uma coluna vinculada. Uma view adotada armazena a lista completa, então o dono dela decide quem pode ler essa coluna.

Uma função só vê um relacionamento quando pode ler as duas pontas e a tabela de vínculos, e lê por meio do registro mestre apenas os nomes e valores que pode ler no hub e na tabela de valores.

## Como os registros correspondem {: #how-records-match }

O Provisa tenta primeiro as evidências mais fortes. Uma etapa posterior pode adicionar um registro sem correspondência a um grupo, mas nunca une dois grupos que uma etapa anterior formou.

1. **Relacionamentos de identidade.** Duas linhas unidas por um [relacionamento de identidade](ontology.md#relationship-kinds) confirmado são um único registro. As linhas de uma [tabela de crosswalk de MDM canônica](#the-canonical-mdm-crosswalk-table) também se aplicam aqui.
2. **Identificadores.** Valores iguais de um mesmo tipo, como um LEI ou um endereço de e-mail, correspondem exatamente.
3. **Nomes e aliases.** Os nomes são comparados depois de remover maiúsculas, pontuação, acentos e sufixos jurídicos. "Acme Corp" e "ACME, Inc." viram ambos `acme`. Um alias é correspondido como o nome que ele representa.

Algumas evidências são fracas demais para mesclar. Defina um limite de correspondência aproximada e os nomes semelhantes são pontuados e listados; defina um limite de nome comum e um nome compartilhado por linhas demais também é listado. Um relacionamento de identidade que ninguém confirmou também produz apenas candidatos pontuados. Nenhum deles é mesclado. Os stewards veem os nomes semelhantes na aba **Revisão de aliases**, e aceitar um o torna um alias.

Identificadores diferentes mantêm os registros separados. Quando dois registros de um domínio têm valores diferentes do mesmo tipo de identificador, eles ficam separados, compartilhem o que compartilharem, um id mestre inclusive. **Saúde do contexto** lista cada par em **Conflitos de identificadores**.

Cada vínculo guarda na coluna `rung` a evidência que o colocou:

| `rung` | O vínculo foi colocado por |
| --- | --- |
| `locator` | Um relacionamento de identidade ou a tabela de crosswalk de MDM canônica |
| `identifier` | Um identificador igual |
| `key` | A chave autoritativa de uma [entidade com chave](ontology.md#resolved-and-keyed-entities) |
| `name` | Um nome ou alias |
| `probabilistic` | Apenas uma pontuação. O vínculo é um candidato e nada foi mesclado |
| `unresolved` | Nada. O registro está sozinho, ou sem correspondência em uma entidade fechada |

## O que um steward controla {: #what-a-steward-controls }

A governança de entidades do Provisa é limitada. Ela cobre as regras que decidem uma correspondência e fica aquém do que se espera de um MDM.

| Um steward pode | Efeito |
| --- | --- |
| Confirmar quais colunas são nomes e [identificadores](ontology.md#identifier-kinds-and-foreign-keys) | Apenas colunas confirmadas são correspondidas |
| Confirmar [relacionamentos de identidade](ontology.md#relationship-kinds) | As linhas que eles unem viram um único registro |
| Classificar [fontes canônicas](ontology.md#closed-entities-and-canonical-sources) | A fonte mais bem classificada vinculada a um registro dá o nome dele |
| Fechar uma entidade | Apenas fontes canônicas criam registros. As outras linhas se vinculam a um deles ou ficam sem correspondência |
| Adicionar [aliases](ontology.md#alias-columns), e nomes que nunca correspondem | A próxima atualização os aplica |
| Excluir um vínculo ou um registro inteiro | Ele fica de fora em toda atualização até que a exclusão seja revertida |

A aba **Correspondência** da entidade lista as exclusões dela e as reverte. Você cria uma pela API de administração, ou aprovando uma solicitação que um cliente de IA fez por MCP.

**Upgrade a partir de 0.1.0-alpha.521 ou anterior.** Essas versões geravam `hub_key` a partir do próprio valor do registro. As chaves agora são aleatórias, então uma decisão salva contra uma chave antiga não corresponde a nenhum registro, e o Provisa a exclui na primeira vez que inicia depois do upgrade. Você perde vínculos e registros excluídos, relacionamentos excluídos entre registros e decisões sobre onde um texto menciona um registro. O que você tinha excluído volta na próxima atualização. Antes do upgrade, anote as exclusões da aba **Correspondência** de cada entidade e crie-as de novo depois.

Algumas coisas que você poderia esperar de um MDM não existem:

- As correspondências não são aprovadas uma a uma. As regras se aplicam a todo registro a cada atualização.
- Ninguém escreve um registro mestre à mão. Todo valor do registro mestre é lido de uma fonte e escolhido por uma regra.
- `hub_key` não é um id mestre com histórico de mesclagens. É um valor aleatório que o Provisa gera para o registro e mantém entre atualizações. Um registro ainda pode receber outra chave quando se mescla com outro ou ganha um valor. Use-o em junções, mas não o armazene em outro sistema como id permanente. Quando dois registros viram um, a linha do hub que deixou de ser usada é marcada como `retired`.
- Nada é gravado de volta nos seus sistemas de origem.

Se você precisa disso, use um MDM e deixe o Provisa lê-lo.

## Com um MDM externo {: #with-an-external-mdm }

Integrar um MDM externo significa traduzir as tabelas de crosswalk dele para a tabela de crosswalk canônica do Provisa. O Provisa a usa para construir as tabelas de vínculos, que conectam cada registro de origem ao seu registro do hub. Isso dá a você um único modelo vinculado entre as suas fontes. O Provisa pode ajudar a escrever a tradução, mas nem sempre.

Registre o banco de dados do MDM como fonte, como qualquer outro. O Provisa o lê e nunca grava nele.

### A tabela de crosswalk de MDM canônica {: #the-canonical-mdm-crosswalk-table }

A tabela de crosswalk de MDM canônica tem uma linha para cada registro de origem que o MDM conhece. Linhas com os mesmos `entity` e `master_id` são um único registro.

| Coluna | O que contém |
| --- | --- |
| `entity` | O nome da entidade, como `company` |
| `master_id` | O id do MDM para a coisa real |
| `source` | O id da fonte em que o registro está, ou `__derived__` para um registro de uma view |
| `table` | O nome da tabela, como você o escreve em SQL |
| `columns` | As colunas que identificam a linha, como um array JSON de nomes |
| `keys` | Os valores delas na mesma ordem, como um array JSON |

Normalmente você a escreve como uma view sobre o crosswalk do próprio MDM. Na página **Tabelas**, abra a view, edite-a e ative **Mapeamento de MDM** na seção **API** dela. Em `config.yaml`, defina `mdm_mapping: true` na view. O Provisa verifica as colunas ao salvar e nomeia as que faltam.

Você pode marcar mais de uma tabela, por exemplo uma por MDM. Nada é declarado na entidade: cada tabela marcada é lida para cada entidade que as linhas dela nomeiam.

`columns` pode nomear quaisquer colunas que identifiquem uma linha, não apenas a chave da tabela. Cada chave é comparada pelo tipo da sua coluna, então `1007` e `"1007"` encontram a mesma linha de uma coluna inteira. Uma chave que é `null` não corresponde a nada.

Escreva as chaves de texto com os próprios caracteres. Dentro de uma string, apenas `\"`, `\\` e `\/` são lidos como escapes, e uma linha que usa `\n` ou `\u00e9` não é aplicada.

### Deixar a descoberta escrever a view {: #let-discovery-write-the-view }

Primeiro crie a entidade, com duas ou mais tabelas que a alimentam, e registre a tabela de crosswalk do MDM. Depois abra **Relações**, pressione **Descobrir** e execute a descoberta sobre os domínios que as contêm.

Acima das sugestões da execução, o Provisa nomeia cada tabela que parece a tabela de crosswalk de um MDM externo. Ele se guia pelas chaves da tabela, não pelo nome dela. Três coisas precisam valer:

- as chaves dela pertencem a pelo menos duas tabelas que alimentam a entidade
- cada chave aparece mais ou menos uma vez
- os registros que ela emparelha concordam em um nome ou um identificador

Uma lista de pedidos, ou de empresas e suas controladoras, não passa. Nem uma tabela cujas chaves são hashes ou aleatórias, porque elas não correspondem a nenhum registro.

Pressione **Revisar a view** para ver:

- como as chaves de cada sistema são lidas, com um exemplo. O Provisa lida com zeros à esquerda, um texto fixo na frente, várias colunas de chave em um único texto e o nome do sistema escrito na chave
- o SQL, que você pode editar
- quantas linhas encontram o seu registro, e amostras das que não encontram
- os sistemas do MDM que não estão mapeados para nenhuma tabela da entidade

Se as chaves de um sistema se encaixam igualmente bem em duas tabelas, o Provisa mostra as duas e você escolhe. Se editar o SQL, pressione **Contar de novo** antes de criar a view. **Criar view** a salva no domínio da tabela do MDM com **Mapeamento de MDM** ativado. A próxima construção da entidade a lê.

### Linhas que não são aplicadas {: #rows-that-are-not-applied }

O Provisa nunca adivinha. **Saúde do contexto** lista cada linha que ele não conseguiu aplicar em **Linhas do crosswalk de MDM não aplicadas**, com um destes motivos:

| Motivo | O que corrigir |
| --- | --- |
| Não nomeia nenhuma entidade em serviço | `entity` está vazio, ou não nomeia nenhuma entidade em serviço, por exemplo porque está escrito errado |
| Sem id mestre | `master_id` está vazio |
| Nenhuma tabela assim alimenta a entidade | Nenhuma tabela com esse nome nessa fonte alimenta a entidade |
| Não há tais colunas na tabela | `columns` não é um array de nomes de colunas da tabela |
| As chaves não podem ser lidas | `keys` não é um array com um valor para cada coluna |
| Nenhuma linha tem estas chaves | A tabela não contém tal registro |
| Várias linhas têm estas chaves | As colunas não identificam uma única linha |
| Os MDMs discordam sobre este registro | Duas tabelas marcadas conhecem ambas dois registros, e só uma delas diz que são o mesmo. Nenhuma é aplicada a esses registros |

Uma linha pertence à entidade que nomeia. Se `entity` estiver vazio ou escrito errado, a linha não pertence a nenhuma e não é aplicada. Ela é listada uma vez, sob a entidade que nomeia, ou sob **Nenhuma entidade** quando `entity` está vazio. Uma linha só é listada depois da atualização de uma entidade, então sem nenhuma entidade em serviço nada é listado.

### Um exemplo prático {: #a-worked-example }

O Salesforce tem a conta 1007, Acme Corp. O NetSuite tem o fornecedor americano 88, ACME Holdings. Eles são as fontes `crm` e `erp`. Os nomes deles são normalizados para `acme` e `acme holdings`, então nenhuma regra os une. Os dois sistemas também têm a Globex, que corresponde pelo nome.

```yaml
glossary_terms:
- name: company
  definition: A company we sell to or buy from.
  approve: true
  domains: [crm, erp]
  entity:
    groundings:
    - { table: accounts, column: name, role: name }
    - { table: vendors, column: name, role: name }
    canonical:
    - { table: accounts, column: name }
```

O MDM sabe mais. O próprio crosswalk dele, `mdm.customer_xref`, dá aos dois registros da Acme um único id mestre. Ele escreve as duas colunas de chave de um fornecedor como um único texto com `|` entre elas:

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### Uma chave codificada {: #an-encoded-key }

Esta view divide o texto e nomeia as colunas:

```sql
SELECT 'company' AS entity, x.master_id,
       'crm' AS source, 'accounts' AS "table",
       '["id"]' AS "columns",
       '[' || x.record_key || ']' AS "keys"
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'salesforce'
UNION ALL
SELECT 'company', x.master_id,
       'erp', 'vendors',
       '["country","vendor_no"]',
       '["' || split_part(x.record_key, '|', 1) || '",'
            || split_part(x.record_key, '|', 2) || ']'
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'netsuite'
```

Ela produz a tabela de crosswalk de MDM canônica:

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### Uma chave com hash {: #a-hashed-key }

Alguns MDMs armazenam um hash da chave, aqui em `mdm.customer_xref_hashed`:

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

Um hash não pode ser convertido de volta na chave. Se você sabe como o MDM o gera, gere o mesmo hash a partir das suas próprias linhas e faça a correspondência por ele. Primeiro adicione uma view, `vendor_hashes`, no domínio `erp`:

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

Depois registre um relacionamento de `customer_xref_hashed.record_hash` para `vendor_hashes.record_hash`, porque o Provisa só junta tabelas ao longo de [relacionamentos registrados](admin.md#relationship-editor). A view que você marca lê cada chave de `vendor_hashes`:

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

Se você não sabe como o hash é gerado, o MDM precisa fornecer as chaves. Esse é um caso em que o Provisa não consegue ajudar a escrever a tradução.

#### O que muda {: #what-changes }

Esta consulta lista cada registro de origem com a sua chave, aqui encurtada para oito caracteres. As chaves do hub são aleatórias, então as mostradas abaixo são exemplos e as suas serão diferentes:

```sql
SELECT l.source_ref, l.raw_value AS name, l.rung,
       substring(l.hub_key, 1, 8) AS hub_key, h.display_name
FROM (
  SELECT * FROM "crm"."crm_entity_links"
  UNION ALL
  SELECT * FROM "erp"."erp_entity_links"
) AS l
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
WHERE l.entity = 'company' AND l.match IN ('exact', 'name')
ORDER BY l.source_ref, l.raw_value
```

Antes de a view ser marcada, os dois registros da Acme têm uma linha do hub cada:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Depois, eles compartilham uma:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Duas linhas do hub viraram uma. A linha de `acme holdings` continua no hub, marcada como `retired`, e a view do registro mestre a deixa de fora. O Salesforce é a fonte canônica, então o registro se chama Acme Corp.

O que não mudou importa tanto quanto:

- `accounts` e `vendors` contêm o que continham antes.
- O modelo tem os mesmos tipos de tabela. O domínio `mdm` recebe uma tabela de vínculos como todo domínio que alimenta uma entidade, e ela fica vazia porque uma linha de crosswalk é evidência sobre outros registros.
- `M-1` não é o `hub_key`. Ele só diz quais registros andam juntos.
- A Globex não está no crosswalk e continua correspondendo pelo nome.

### Usar os nomes do MDM {: #use-the-mdms-names }

A tabela mestre do MDM contém os nomes que os stewards dele escolheram. Para colocá-los nos seus registros mestres, torne a tabela mestre também uma fonte da entidade:

1. Ancore a coluna de nome dela na entidade e classifique-a em primeiro lugar entre as [fontes canônicas](ontology.md#closed-entities-and-canonical-sources).
2. Adicione à tabela de crosswalk de MDM canônica uma linha para cada registro mestre, com o MDM como `source`, a tabela mestre como `table` e o id mestre tanto como `master_id` quanto como chave.

O registro mestre fica então ligado ao mesmo registro do hub que os registros que ele representa, e dá a eles o seu nome. As [colunas de alias](ontology.md#alias-columns) dele funcionam como em qualquer outra fonte.

## Encontrar e verificar um registro {: #find-and-check-a-record }

Abra **Contexto**, depois **Entidades**, e escolha uma entidade. O painel dela abre em **Registros**, que conta os registros da entidade e as linhas de origem por trás deles. Um steward também vê quantos aliases esperam revisão. **Encontrar um registro** pesquisa por nome, alias ou identificador.

A visão do registro se lê de cima para baixo:

- **Registro mestre** mostra cada valor mantido, a coluna de onde veio e a regra que o manteve.
- **Registros de origem** mostra cada linha correspondida a ele, com o seu sistema, tabela e chave e a evidência que a correspondeu. Uma correspondência pela tabela de crosswalk de MDM canônica mostra o id mestre e as chaves.
- **Linhagem** desenha o caminho dessas linhas, através do hub, até cada view de registro mestre.
- **Registros relacionados** desenha os registros de outras entidades aos quais ele está conectado.

Você vê apenas as linhas e colunas que a sua função pode ler. Cada registro tem o próprio endereço, então você pode enviar a alguém um link para ele.

### Adotar registros mestres {: #adopt-golden-records }

O hub pertence ao domínio Entidades. Para gerar relatórios sobre os registros dele, um domínio os adota com **Adotar como registros mestres**, e o Provisa constrói uma view materializada que pertence ao domínio. Ele também relaciona a view às tabelas de origem e ao hub da entidade, nos dois sentidos, e a página da entidade nomeia esses relacionamentos. Eles desaparecem quando a view é removida ou deixa de ser materializada. As colunas da view e os direitos de que você precisa estão em [Registros mestres](ontology.md#golden-records).

### O mapa de entidades {: #the-entity-map }

**Ver ERD**, na página Entidades, desenha as suas entidades e os relacionamentos que as conectam. Cada entidade é uma caixa para as tabelas que a alimentam, e o botão na caixa a expande para elas. Uma tabela que apenas referencia uma entidade, como um pedido que contém a chave de um cliente, fica fora da caixa, desenhada só em contorno e ligada por uma linha tracejada. Escolha uma entidade para abrir os registros e as fontes dela ao lado do diagrama. Veja [Mapa de entidades](ontology.md#entity-map).

### Ferramentas de entidade para clientes de IA {: #entity-tools-for-ai-clients }

Os clientes de IA alcançam as entidades pelo [servidor MCP](integrations.md#mcp-ai-agents), com a própria função de quem chama.

| Ferramenta | O que faz |
| --- | --- |
| `list_entities` | Lista as entidades, com as fontes e regras delas |
| `describe_entity` | Fornece a definição, as fontes, os aliases e as exclusões de uma entidade |
| `resolve_entity` | Encontra as chaves do hub para as quais um nome ou identificador é resolvido, com pontuações e motivos |
| `entity_references` | Lista cada valor de origem e menção em texto por trás de uma chave do hub |
| `entity_neighbors` | Percorre os registros conectados, com uma confiança para cada um |
| `request_entity_exclusion` | Pede aos stewards da entidade que excluam um vínculo ou um registro |
| `request_entity_grounding` | Pede aos stewards de uma coluna que a tornem uma fonte da entidade |

Um cliente de IA não pode alterar uma entidade. As duas últimas ferramentas geram solicitações, e um steward as decide.
