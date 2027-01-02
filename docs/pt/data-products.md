# Produtos de dados {: #data-products }

Um produto de dados é um conjunto nomeado e possuído de tabelas publicadas juntas para consumo. É a unidade que o catálogo expõe aos consumidores, um conjunto curado de tabelas que um domínio declarou pronto. Os campos seguem o vocabulário do ODPS (Open Data Product Standard) onde o Provisa já detém a fonte da verdade.

## Regra de propriedade de domínio {: #domain-ownership-rule }

Todo produto de dados é possuído por exatamente um domínio (`domain_id` é um campo obrigatório). Uma tabela pode integrar um produto de dados somente quando ambos compartilham o mesmo `domain_id`. A interface do usuário delimita o seletor de tabelas ao domínio do produto; o backend recusa um membro cujo domínio não corresponda ao do produto quando os membros do produto são salvos.

Um produto que necessite de dados de outro domínio deve importá-los como uma view de domínio primeiro e só então incluir a view como membro.

## Portas de saída {: #output-ports }

As tabelas e comandos que são membros de um produto de dados são suas **portas de saída**, a superfície consultável que os consumidores veem. A associação é muitos-para-muitos: uma tabela, view ou comando pode pertencer a qualquer número de produtos do seu domínio, e um produto a qualquer número de membros. Os membros são adicionados e removidos apenas no produto: pela mutação `setDataProductMembers` (ou pelas listas `tables` e `commands` do produto na configuração). A página da própria tabela lista os produtos a que ela pertence, somente para leitura.

## Ofertas {: #offers }

O acesso a um produto de dados se dá por ofertas. Um produto começa com uma oferta, `default`: a função `viewer`, os dados completos, com resultados de qualidade de dados e sem perfis. Ela não está marcada como aberta. Qualquer outra oferta cabe ao dono acrescentar.

Cada oferta tem:

| Campo | Notas |
| --- | --- |
| `name` | Único dentro do produto |
| `role_id` | A função que a aceitação da oferta concede. Deve ser uma função que o dono pode conceder: uma que a lista de direitos `roles` dele alcança, por meio de uma função em que ele atua e que tem `assign_entitlements` ou `user_management`. Salvar qualquer outra função é recusado |
| `data_level` | `full` (os datasets do produto), `sample` (uma ou mais views existentes sobre os datasets, nomeadas em `sample_views`, que juntas leem todo dataset e nada mais) ou `synthetic` (todo dataset deve ter um profiler) |
| `dq_results` | Se os resultados de qualidade de dados do produto estão incluídos |
| `profiles` | Se os perfis dos datasets estão incluídos. Uma oferta sintética não tem |
| `open` | Permitido apenas quando os dados já são públicos: a função é uma que toda função da organização herda, lê todo dataset, e nenhuma concessão dela deixa um dataset de fora. Marcar uma oferta como aberta em outro caso é recusado, nomeando o que não é público. Uma oferta aberta não é uma solicitação: a API informa `query_now` para ela |
| `duration_days` | Por quanto tempo dura o que a aceitação concede; nenhum significa sem fim |

Os datasets de um produto são suas tabelas e views membros. Uma tabela verificadora que o produto possui guarda os seus resultados de qualidade de dados e não é um dataset.

### Lances {: #bids }

Um solicitante autenticado faz um lance por uma oferta e declara uma finalidade. O Provisa não decide o lance: o lance aciona o hook de solicitação de saída, e quem o recebe decide. Se a oferta muda depois do lance, aceitá-lo é recusado e o solicitante faz outro lance. Recusar declara um motivo. Um solicitante pode retirar um lance pendente ou cancelar um aceito; ambos são um cancelamento, enviado pelo mesmo hook.

### Hooks de solicitação {: #request-hooks }

O hook de solicitação da organização é uma URL e um segredo, definidos em `PUT /admin/data-products/request-hook`. O segredo é guardado como você o informa, seja um valor, seja uma referência como `${secret:NAME}`, e é resolvido quando usado, como qualquer outra credencial. Uma resposta diz apenas se o segredo está definido; nunca o devolve. Cada solicitação é enviada a ele como JSON, assinada em `X-Provisa-Signature` (`sha256=` e o HMAC-SHA256 hexadecimal do corpo sob o segredo), com o seu id como `Idempotency-Key`:

```json
{"id": "…", "kind": "bid", "requester": "u1", "product": "c360",
 "offer": {"name": "default", "role": "viewer", "data_level": "full", "sample_views": [],
           "dq_results": true, "profiles": false, "duration_days": null},
 "contracts": {"sales.orders": "1.0.0"}, "purpose": "churn study"}
```

Um cancelamento traz os termos e o `purpose` do lance, `"kind": "cancel"`, o seu próprio `reason` e o id da solicitação que ele cancela em `cancels`.

Sem hook configurado e sem provedor de identidade que detenha o acesso, uma solicitação cai na fila do próprio produto: a função dona a aceita ou recusa ali, e um cancelamento é aplicado na hora. Onde o provedor de identidade detém o acesso (`auth.assignments_source: claims`), uma solicitação sem hook configurado é recusada.

A decisão volta por `POST /admin/data-products/decisions`: `request_id`, `outcome` (`accepted` ou `declined`), `decider`, `decided_at` e, para uma recusa, `reason`. Quem chama está autenticado e decide como si mesmo, como a função dona do produto. Uma decisão é recusada quando não corresponde a nenhuma solicitação pendente ou quando quem decide não pode conceder a função da oferta. A mesma decisão enviada de novo é respondida com a solicitação como ela está.

Onde o Provisa detém o acesso, um lance aceito é uma concessão de administração comum de exatamente o que foi pedido, atribuída a quem decidiu. Ela atribui a função, ou concede de novo uma função que o solicitante já tem, e acrescenta entradas à lista de direitos `tables` do solicitante para essa função: os datasets (ou, para uma amostra, apenas as views, nunca as tabelas por baixo delas), mais os resultados de qualidade de dados e os perfis quando a oferta os inclui. Um solicitante que não tinha a função a recebe restringida a essas entradas.

Com uma duração, as entradas terminam depois dela, e também a concessão de função que a aceitação fez. Uma função concedida de novo termina no mais tardio dos vencimentos que a concederam, e nenhum fim é posterior a qualquer data. O resumo de uma oferta declara qualquer extensão que aceitá-la faria, por exemplo "extends your viewer role from 21 Nov 2026 to no end date".

Um cancelamento aceito remove o que só a concessão do lance acrescentou: as suas entradas, com o vencimento delas, e a função se a concessão a criou. Ele não traz de volta uma data estendida. Onde o provedor de identidade detém o acesso, uma decisão apenas atualiza o status da solicitação.

Uma oferta aberta cujos dados deixam de ser públicos é listada para revisão (`review`). Aceitar uma oferta sintética é recusado por enquanto, porque nenhuma leitura ainda serve a uma função os dados sintéticos do produto.

### Solicitações de funções e colunas {: #role-and-column-requests }

Em **Admin > Requests**, **Request access** pede uma função nova, leitura de colunas, ou as duas coisas em um só formulário. As colunas que um solicitante pode nomear são as que o catálogo lista para ele.

- Uma solicitação de função nova vai para quem tem `user_management`. Aceitá-la cria a função e a atribui ao solicitante. A função não lê nada até receber colunas.
- Uma solicitação de colunas vai para os data stewards do domínio das colunas, uma solicitação por domínio. Aceitá-la acrescenta a função aos leitores dessas colunas. Um domínio sem data steward é recusado.
- As solicitações de colunas enviadas com uma função nova ficam retidas até essa função ser aceita. Recusar ou retirar a solicitação de função as encerra.

Com um hook de solicitações configurado, as duas são enviadas a ele como `"kind": "role"` e `"kind": "columns"`, e as suas decisões voltam pelo mesmo endpoint de decisão. Uma solicitação retida é enviada quando é liberada.

Quem decide uma solicitação de colunas ou uma proposta de aquisição vê até onde vai a função em questão: as pessoas que a têm e as regras que a atribuem. Essa pessoa pode recusar porque a função é ampla demais. O solicitante recebe então uma solicitação de função já preenchida com as mesmas colunas.

## Contratos {: #contracts }

Os contratos são derivados das ofertas. Para cada oferta, cada dataset tem um contrato ODCS, os termos da oferta aplicados a esse dataset:

- o seu esquema são as colunas do dataset como a função da oferta as lê: uma coluna que a função não lê fica de fora, e uma coluna mascarada é declarada como mascarada;
- as suas regras de linha são declaradas em palavras (a descrição de cada regra);
- o seu nível de dados: o dataset completo, as views de amostra da oferta sobre ele, ou sintético;
- as promessas de qualidade de dados do produto são sempre declaradas, e a oferta diz se os resultados delas podem ser lidos;
- as tabelas de perfil do dataset são listadas quando a oferta inclui perfis.

O que todos os contratos de um produto compartilham é escrito uma vez no produto: o seu dono, a descrição (`purpose`, `usage`, `limitations`), `freshness` (segundos que uma leitura pode ficar atrás da sua fonte; sem ele, vale a atualidade de cache de cada dataset) e o suporte.

Os contratos de uma oferta são derivados de novo sempre que a oferta é salva. Um contrato cujos termos mudaram recebe a sua próxima versão: uma mudança que quebra (uma coluna removida ou mascarada, uma regra de linha acrescentada, menos dados, resultados de qualidade de dados ou perfis retirados, uma duração mais curta, uma limitação alterada) recebe a próxima versão principal, e qualquer outra mudança a próxima secundária. Cada versão é mantida com as suas diferenças em relação à anterior.

Os contratos de oferta substituem os contratos por tabela escritos à mão.

A exportação ODPS escreve uma porta de saída por oferta e dataset, com versão e nome do contrato dessa oferta, e lista as ofertas em `customProperties` (`offers`). Cada contrato é servido em `/data-products/{id}/offers/{offer}/contracts/{source.schema.table}.yaml`, e as suas versões em `.../versions.json`. Cada campo de um contrato nomeia o seu termo fundamentado, e os termos que o produto alcança são servidos como uma ontologia Apache Ossie em `/data-products/{id}/ontology.ossie.yaml` (veja [Termos fundamentados](metadata-export.md#grounded-terms)).

## API de ofertas {: #offers-api }

| Método e caminho | Quem | O quê |
| --- | --- | --- |
| `GET /admin/data-products/{id}/offers` | `data_product_read` | As ofertas, cada uma com os seus contratos e o resumo de extensão de quem chama |
| `GET /admin/data-products/{id}/grantable-roles` | `data_product_rw` no domínio | As funções que quem chama pode pôr em uma oferta |
| `POST /admin/data-products/{id}/offers`, `PUT .../offers/{offer_id}`, `DELETE .../offers/{offer_id}` | `data_product_rw` no domínio, e as regras de linha do produto | Acrescentar, alterar ou remover uma oferta. Remover uma recusa os seus lances pendentes |
| `POST /admin/data-products/{id}/offers/{offer_id}/bids` | um solicitante autenticado | Fazer um lance, declarando `purpose`; aciona o hook de solicitação. Recusado para uma oferta aberta (`query_now`) |
| `GET /admin/data-products/{id}/bids` | a função dona vê todo lance, qualquer outra pessoa só os seus | Os lances, do mais novo ao mais antigo |
| `POST /admin/data-products/{id}/bids/{bid_id}/accept`, `.../decline` (com `reason`) | `data_product_read` e a função dona do produto | Decidir um lance na fila local, pelo hook de decisão |
| `POST /admin/data-products/{id}/bids/{bid_id}/withdraw`, `.../cancel` (com `reason`) | `data_product_read`, como o solicitante | Cancelar um lance pendente ou aceito |
| `POST /admin/data-products/decisions` | `data_product_read` e a função dona do produto | O hook de decisão |
| `GET`, `PUT /admin/data-products/request-hook` | configurações da organização | O hook de solicitação da organização |
| `GET /admin/data-products/{id}/profiles` | `data_product_read` | O perfil mais recente de cada dataset, sanitizado para a função de quem chama: uma coluna mascarada ou marcada como PII mostra o seu tipo, a taxa de nulos e a contagem de distintos, e nenhum valor |

## Seções do painel de detalhes {: #detail-panel-sections }

Ao abrir um produto de dados na interface de administração, são exibidos os seguintes painéis:

| Painel | O que exibe |
| --- | --- |
| Output Ports | Tabelas membro e suas colunas; comandos membros; consultas de exemplo (GraphQL, SQL, Cypher, gRPC, JSON:API, REST) |
| Contracts | As ofertas do produto, cada uma abrindo para o contrato que ela dá sobre cada dataset |
| Related Terms | Termos do glossário vinculados às tabelas membro do produto |
| Related Tables | Tabelas alcançáveis a partir das tabelas membro por meio de relacionamentos aprovados, mas ainda não integrantes do produto |
| Relationships | Relacionamentos aprovados entre as tabelas membro deste produto |
| Lineage | Grafo de linhagem de coluna mostrando as tabelas membro como o endpoint publicado mais toda tabela upstream. Exige a capability `view_governance` |
| Input Ports | Entradas a um salto → transformação → saídas derivadas da linhagem. Exige `view_governance` |
| Data Quality | Tabelas de verificação cujos contratos escaneiam as portas de saída deste produto; uma linha por verificação por execução. Inclui um modal de regras e exibição de tag PII |

## Exportação de metadados {: #metadata-export }

Por padrão, somente tabelas atribuídas a um produto são publicadas em catálogos externos. `build_snapshot` aplica um filtro `data_products_only`, que retém as tabelas não atribuídas, juntamente com suas arestas de relacionamento, arestas de linhagem e tags de governança. Fontes e domínios sempre são publicados independentemente.

Um produto sem membros exportados não é publicado. Uma listagem vazia afirmaria que um produto existe sem nada por trás dele.

Somente catálogos com um conceito nativo de produto de dados o publicam como entidade própria; os demais publicam as tabelas membro (já filtradas) sem agrupamento por produto:

| Catálogo | Publicado como |
| --- | --- |
| Snowflake Horizon | SHARE + listagem da organização (Data Product nativo); `publish=false` mantém como DRAFT, `publish=true` torna ativo. O dicionário de dados da listagem cobre cada membro e coluna; os cinco primeiros membros são destacados e colunas mascaradas ficam ocultas na pré-visualização |
| BigQuery Analytics Hub | Listagem do Analytics Hub (nativo) |
| OpenMetadata | Entidade `DataProduct` (nativo) |
| DataHub | Entidade URN nativa `dataProduct` com suas próprias propriedades/aspectos de propriedade |
| Collibra | Ativo do tipo de comunidade `Data Product`, relacionado às tabelas membro |
| Apache Atlas | Melhor esforço com typedef personalizado `provisa_data_product`, porque o Atlas não tem tipo nativo de produto de dados |
| Atlan | Melhor esforço com suposição de typedef personalizado `DataProduct`, porque o Atlan não tem tipo documentado e estável para este conceito |
| OpenLineage | Não é uma listagem. As tabelas membro carregam uma faceta personalizada `provisa_data_product` nomeando o produto |

## Campos {: #fields }

| Campo | Obrigatório | Notas |
| --- | --- | --- |
| `id` | Sim | Identificador estável legível por máquina, ex. `customer_360` |
| `domain_id` | Sim | Domínio proprietário; regra de associação aplicada contra este valor |
| `name` | Sim | Nome de exibição |
| `owner_role` | Não | Função responsável por este produto; distinta do steward do domínio. Nomear uma função aqui permite que ela edite os produtos que a nomeiam (veja [regras de linha](security.md#a-rules-rights)) |
| `team_role` | Não | Função cujos membros formam a equipe de trabalho do dia a dia; resolve para indivíduos |
| `purpose` | Não | O que este produto publica e por quê |
| `limitations` | Não | Restrições, ressalvas ou exclusões conhecidas |
| `usage` | Não | Como consumir este produto |
| `version` | Não | ex. `1.2.0` |
| `status` | Não | `draft`, `live`, `deprecated` ou `retired`; o padrão é `draft` |
| `support` | Não | Orientação de suporte em texto livre |
| `support_contact` | Não | Email ou URL; exigido pelos manifestos de listagem da organização do Snowflake Horizon Catalog |
| `publish` | Não | `true` para publicar listagens do Horizon Catalog imediatamente; novas listagens padrão como DRAFT |
| `custom_properties` | Não | Metadados arbitrários de chave-valor não cobertos pelos campos padrão |
| `freshness` | Não | Segundos que uma leitura pode ficar atrás da sua fonte, prometidos por todo contrato do produto |
