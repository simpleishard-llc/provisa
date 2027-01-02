# Modelo de segurança {: #security-model }

Toda consulta passa pela mesma governança, seja qual for a linguagem em que é escrita (GraphQL, SQL, Cypher) e o caminho por onde chega (REST, gRPC, Arrow Flight, JDBC, WebSocket). Não há como contorná-la.

As verificações acontecem em ordem. Uma requisição precisa passar por cada uma antes que a próxima seja examinada.

O [Modelo de Acesso](access-model.md) explica como escopo, capacidades, restrições de leitura e restrições de escrita se combinam nos direitos de uma função.

## Sete dimensões {: #seven-dimensions }

Sete dimensões governam o acesso aos dados e aos recursos de processamento.

| Dimensão | A pergunta que responde | Onde é definida |
|-----------|---------------------|-----------------|
| Capacidades | Quais recursos uma função pode usar? | [Modelo de direitos](#rights-model) |
| Domínios | Quais tabelas e entradas de catálogo uma função alcança? | [Camada 2: Acesso por domínio](#layer-2-domain-access) |
| Restrições de coluna e restrições de escrita | Quais colunas uma função pode ler ou escrever? | [Modelo de permissões de coluna](#column-permission-model) |
| Escopos de coluna | Até onde uma coluna alcança além das funções nomeadas? | [Modelo de permissões de coluna](#column-permission-model) |
| Máscaras | Que valor uma coluna que uma função lê mostra a ela? | [Mascaramento em nível de coluna](#column-level-masking) |
| Regras de linha | Quais linhas de uma tabela alcançável uma função vê? | [Segurança em nível de linha (RLS)](#row-level-security-rls) |
| Regiões | Onde os dados podem ser armazenados e processados? | [Residência de dados](#data-residency) |

Quem detém esses direitos é definido pela forma como as funções são mantidas: atribuídas diretamente, derivadas de atributos do usuário ou montadas no momento da requisição como uma meta-função. Veja [Funções: concedidas, derivadas e meta](#roles-granted-derived-and-meta).

Os fakes são uma proteção de um ambiente (um ambiente de teste serve colunas sensíveis falsificadas a todas as funções), não uma dimensão de acesso.

### A identidade é a fronteira {: #identity-is-the-boundary }

O Provisa nunca autoriza uma pessoa. Seu provedor de identidade prova quem alguém é. Depois disso, uma requisição carrega apenas suas funções e seus valores de atributo, mais a região por onde chegou. Toda restrição de coluna, restrição de escrita, máscara, regra de linha e decisão de residência é escrita contra apenas isso, de modo que uma regra continua funcionando quando as pessoas mudam de cargo.

É também por isso que nenhuma restrição de leitura nomeia um indivíduo. Uma regra por pessoa precisa ser revista toda vez que o cargo dessa pessoa muda, e o número de regras cresce com o quadro de funcionários, não com o número de cargos. Direitos escritos contra funções e atributos crescem com a estrutura da organização. O que você concede a uma pessoa é uma função, ou um direito individual que seleciona dentro do teto da função. Veja [Restrições de leitura e concessões](access-model.md#read-constraints-and-grants).

As funções vêm das reivindicações do provedor de identidade. Quando o provedor não as traz, elas vêm do armazenamento de atribuições do próprio Provisa (`assignments_source`, veja [Autenticação](#authentication)). Os valores de atributo vêm do provedor, e o registro próprio de uma organização sobre um membro pode sobrescrever um deles.

Para pequenas equipes e desenvolvimento, o Provisa inclui um provedor de identidade mínimo. O provedor `basic` mantém contas locais, que você gerencia em Admin › Security › Local users. Ele substitui um provedor de identidade e não muda nada na autorização, então uma equipe pode começar com contas locais e depois passar para o provedor da sua organização sem mudar nenhuma regra.

### Hierarquias e herança {: #hierarchies-and-inheritance }

Capacidades e domínios formam hierarquias, cada uma com suas regras.

Uma função detém a união das suas próprias capacidades, restrições de coluna, restrições de escrita e residência com as de todo ancestral. As regras de linha se compõem de outra forma. A regra própria de uma função prevalece e, quando ela não tem nenhuma, as regras de seus ancestrais são combinadas com OR. Acrescentar um pai nunca levanta uma regra de linha. Limites de taxa e propriedades semelhantes vêm da própria função ou do primeiro ancestral que define um, pesquisado em profundidade. O alcance de domínio não desce pelas funções; cada função nomeia o seu próprio alcance. Nada no modelo subtrai. Veja [Herança de funções](#role-inheritance).

Conceder a uma função um domínio pai estende seu alcance a todo domínio abaixo dele, em qualquer profundidade, inclusive os domínios acrescentados depois. O alcance flui para baixo e nunca para cima. O filtro de linhas de um domínio pai é combinado com AND nas tabelas de cada domínio filho. As colunas `own-domain` são uma exceção: só as funções que receberam diretamente o domínio filho são servidas por elas, mesmo quando a restrição de coluna nomeia uma função que alcança esse domínio por meio de um pai. Veja [Hierarquia de domínios](access-model.md#domain-hierarchy).


## Modelo em camadas {: #layered-model }

### Camada 0 — Filtragem de introspecção {: #layer-0-introspection-filtering }

Uma função vê apenas as tabelas que seu `domain_access` alcança e as colunas que suas regras `visible_to` permitem. O resto não existe para essa função, até onde ela pode saber. Não dá para consultar, autocompletar nem adivinhar. O esquema GraphQL, o catálogo SQL e o navegador de esquema do editor de consultas mostram todos a mesma visão reduzida.

Veja [Visibilidade do esquema](#schema-visibility).

### Camada 1 — Acesso público {: #layer-1-public-access }

Uma coluna publicada com o escopo `public` é servida a todas as funções da organização, até a uma cujo `domain_access` não alcança o domínio da tabela. Essa função vê a tabela com as colunas públicas e mais nada. Uma coluna com o escopo `listed` mostra o nome da sua tabela e o seu próprio nome no catálogo de toda função, e não serve nada. Nada é listado nem público até que quem registrou a tabela decida que é. Veja [Colunas públicas](#public-columns).

### Camada 2 — Acesso por domínio {: #layer-2-domain-access }

Cada papel tem uma lista `domain_access` de IDs de domínio, e uma consulta que toca uma tabela de outro domínio é recusada antes de rodar. É a fronteira grossa de propriedade. Um papel de RH não alcança as tabelas de finanças, não importa como o SQL seja escrito.

Veja [Modelo de direitos](#rights-model).

### Camada 3 — Segurança em nível de linha {: #layer-3-row-level-security }

Resolvido o acesso por domínio, o filtro de linhas do papel para cada tabela é acrescentado a todo `SELECT` como predicado `WHERE` e avaliado sobre os dados brutos. Um gerente regional que roda `SELECT *` na tabela compartilhada de pedidos continua recebendo só as linhas da sua região.

Veja [Segurança em nível de linha (RLS)](#row-level-security-rls).

### Camada 4 — Visibilidade e mascaramento de colunas {: #layer-4-column-visibility-and-masking }

Uma coluna cuja lista `visible_to` deixa seu papel de fora some do resultado. Uma coluna mascarada tem os valores substituídos antes de saírem do servidor, por uma expressão regular, uma constante ou um truncamento. Isso vale em toda linguagem de consulta e todo formato de saída.

Veja [Modelo de permissões de coluna](#column-permission-model) e [Mascaramento de colunas](#column-level-masking).

### Camada 5 — Proteção de predicados {: #layer-5-predicate-guard }

Você não pode filtrar por uma coluna mascarada: `WHERE` e `HAVING` a recusam já na análise da consulta. Do contrário, quem chama poderia recuperar o valor real por busca binária, um filtro de cada vez, mesmo que todo resultado visto estivesse mascarado.

### Governança de relacionamentos (V002) {: #relationship-governance-v002 }

Um join de SQL precisa seguir um relacionamento registrado e aprovado, e qualquer outro join é recusado. Cada relacionamento traz um motivo e uma descrição que explicam às pessoas e à IA por que aquele caminho existe. Trate isso como política de governança, não como fronteira de segurança. As camadas 2 a 5 valem seja como forem os joins, então contornar a verificação não expõe nada que o papel não pudesse ler com duas consultas separadas. As tentativas de contorno ficam registradas.

Há duas maneiras de passar pelo V002. A primeira é uma capacidade: um papel com `ignore_relationships` pode unir relações que o catálogo não cobre. Dos papéis já criados, só `modeler` a tem, porque seu trabalho é descobrir o modelo; `analyst` não tem.

A segunda exige duas coisas ao mesmo tempo:

1. **Flag do papel**: `relationship_guard: false` na definição do papel (o padrão é `true`).
2. **Exclusão por consulta**: o comentário `--relationship-guard=false` no SQL, ou `// relationship-guard=false` no Cypher.

Qualquer uma sozinha não faz nada.

**O modo de alta segurança trava a verificação.** Com `security.mode: high`, nenhuma das duas maneiras funciona. `ignore_relationships` e `relationship_guard: false` são ambos ignorados, e todo join precisa estar no catálogo aprovado. A redundância é proposital: um papel de produção que recebeu a capacidade por engano continua sem conseguir sair do modelo.

**GraphQL** pula o V002. Seus relacionamentos vêm do modelo, então já estão aprovados.

**SQL e Cypher** aplicam o V002 por padrão, com a exclusão de duas condições descrita acima.

**pgwire** aplica a mesma verificação que o SQL. O comentário `--relationship-guard=false` é removido antes de a consulta chegar ao banco.

---

As camadas se somam. Um papel com acesso por domínio, filtros de linhas e colunas mascaradas tem tudo isso em vigor ao mesmo tempo. Adicionar uma fonte, uma coluna ou um relacionamento não obriga a mexer em cada regra, porque cada camada é configurada à parte e vale para qualquer consulta que alcance o que ela governa.

---

## Modelo de direitos {: #rights-model }

Uma função detém capacidades, e uma capacidade abre um recurso: consultar, registrar fontes, editar o glossário, gerenciar verificações de qualidade de dados. O que o recurso então lê ou altera é limitado pelas restrições de leitura e pelas restrições de escrita da função. Nenhuma capacidade vai além delas, e nenhuma função é superusuária. Ignorar a governança de relacionamentos também é uma capacidade, detida pela função padrão Modeler, e o modo de alta segurança a ignora.

O Provisa fornece funções padrão, de Viewer até Org admin, e você cria suas próprias funções como filhas delas. Cada função padrão faz um trabalho. Developer cria o modelo e não escreve dados; Data writer escreve dados; Member admin gerencia os membros e suas funções. O [Modelo de Acesso](access-model.md#capabilities) lista cada função padrão e o que ela acrescenta.

Você pode deter várias funções e, por padrão, age com a união delas. O que você pode fazer em um ambiente vem apenas das funções que lhe são atribuídas ali, de modo que a produção é restringida atribuindo funções mais estreitas nela. [Ambientes](environments.md#authorization) mostra como.

### Herança de funções {: #role-inheritance }

Direitos e listas de funções são herdados de maneiras diferentes.

| | A função filha recebe |
|---|---|
| **Direitos** (capacidades, domínios, regiões) | O que é dado à filha, restringido ao que suas funções pai detêm |
| **Listas de funções** (restrições de coluna, e as funções que uma métrica, função ou webhook nomeia) | Toda lista que nomeia uma função pai admite também a filha, ao lado das listas que nomeiam a filha |

Uma função nomeia seus pais na página Segurança, em "Inherits from". Uma função pai que detém `query` e `export` pode dar a uma função filha apenas `query`. Essa filha detém `query`. Salvar `export` na função filha é recusado, nomeando esse direito, porque nenhum pai detém `export`. Uma função sem pais detém exatamente o que você lhe dá.

Você só pode dar a uma função filha alcance a um domínio se você mesmo detém esse domínio.

Os filtros de linha seguem a mesma lógica. O predicado de linha de uma função filha é a regra da própria filha AND o OR das regras de cada pai. Uma função pai sem regra de linha permite todas as linhas, então um único pai permissivo remove essa restrição para a função filha.

As propriedades (limite de taxa, limite de linhas, variáveis de sessão) vêm primeiro da própria função. Quando uma função não define nenhuma, o primeiro ancestral que declara uma a fornece. Os pais são pesquisados em profundidade, na ordem em que foram declarados.

Nada no modelo subtrai. Uma função que deva carecer de uma capacidade herdada precisa de pais mais estreitos. O [Modelo de Acesso](access-model.md#no-deny) trata de cada outro uso de uma negação.

## Funções: concedidas, derivadas e meta {: #roles-granted-derived-and-meta }

Três tipos de função trabalham juntos no modelo de acesso do Provisa. A página Funções lista as duas primeiras juntas; uma meta-função nunca é listada.

### Funções concedidas {: #granted-roles }

Uma função concedida é atribuída diretamente a um usuário. Ela detém capacidades, acesso a domínios e filtros de linha. Quando uma função filha tem funções pai, a filha detém o que lhe é dado, restringido ao que as funções pai detêm. Uma função pai que detém um direito não o repassa automaticamente a uma função filha. O direito precisa ser dado explicitamente à filha, e à filha só podem ser dados direitos que ao menos um pai detenha. As listas de funções funcionam de outro modo. Uma restrição de coluna, métrica, função ou webhook que nomeia uma função pai admite também toda função filha. Nenhuma ação explícita é necessária. Uma função sem capacidades não pode fazer nada com os dados. Ela pode carregar um nome ou valores de sessão, ser nomeada por um comando, ou servir de pai que apenas listas de funções nomeiam.

Para saber como as entradas de máscara são resolvidas pela cadeia de funções, veja [Mascaramento em nível de coluna](#column-level-masking).

### Atribuições que expiram e sem uso {: #expiring-and-unused-grants }

Uma atribuição que o Provisa mantém pode terminar. Uma atribuição concedida com expiração deixa de ser mantida a partir desse instante, em cada solicitação. Uma função pode indicar `inactivity_days`: uma atribuição dessa função da qual nenhuma solicitação dependeu por mais tempo, contado a partir do mais recente entre o último uso e a criação, é removida. As funções que vêm das reivindicações ou dos mapeamentos de funções de um provedor de identidade são limitadas no tempo pelo provedor; defina lá a expiração delas. Funções derivadas e meta-funções nunca expiram.

Uma solicitação dependeu de uma função quando essa função a atendeu sozinha ou, quando a solicitação atua como várias funções, quando uma restrição de coluna de uma tabela que a instrução leu nomeia a função. Atuar como «Todas» não conta como usada cada função mantida. O último uso de uma atribuição é registrado no máximo uma vez por dia.

A cada 15 minutos, a varredura de cada organização exclui as atribuições expiradas e sem uso e registra cada uma no registro administrativo como `role.expired` ou `role.removed_inactive`. Onde o e-mail de saída está configurado, inclusive numa implantação com uma só organização, o titular e os administradores da organização recebem um e-mail `auth.role_grant_notice_days` dias (padrão 7) antes de uma atribuição terminar, e os administradores recebem um quando uma é removida; onde não há e-mail configurado, a entrada do registro é o comprovante. Esses avisos são enviados qualquer que seja a preferência de e-mail do usuário.

### Concessões por endereço de e-mail {: #grants-by-email-address }

Uma concessão de função pode nomear uma pessoa pelo endereço de e-mail em vez de pelo id de usuário. Cada login registra se o provedor de identidade verificou o endereço de e-mail da pessoa. Uma concessão por e-mail só se vincula a uma conta cujo endereço foi verificado pelo provedor de identidade no login. Um endereço digitado pelo titular de uma conta local, ou um que o provedor nunca verificou, não corresponde a ninguém. A concessão aguarda como concessão pendente até que uma pessoa entre com esse endereço verificado, e então se vincula.

A concessão vai para a pessoa que o provedor de identidade avaliza. Quem controla um nome de usuário não controla automaticamente as concessões endereçadas ao e-mail desse nome.


### Funções derivadas {: #derived-roles }

Uma função derivada vem dos atributos de um usuário. A organização declara quais atributos viram funções (`derived_roles`), cada um com uma descrição. Para cada atributo declarado `a` cujo valor `v` os atributos do usuário fornecem, o usuário tem a função pai `a` e a sua função de valor `a__v`: `region = eu` dá `region` e `region__eu`. Sem valor, nenhuma das duas.

A resolução dos atributos importa. O registro próprio da organização sobre um membro prevalece sobre o que o provedor de identidade fornece: quando os dois nomeiam o mesmo atributo, o valor da organização é usado e o do provedor é marcado como substituído.

Funções derivadas não trazem direitos e nunca são atribuídas à mão. Uma restrição de coluna, uma máscara ou uma regra de linha as nomeia exatamente como nomeia uma função concedida; uma requisição as nomeia em `X-Provisa-Role` e age como elas.

Na página Funções, cada atributo declarado é uma função pai marcada como *derivada*, com suas funções de valor listadas abaixo à medida que seus valores aparecem. **+ Função → Derivada de um atributo** declara uma. O painel dela mostra o atributo, sua descrição, os valores vistos até agora e cada máscara, regra de linha e restrição de coluna que nomeia ela ou uma de suas funções de valor. Ela não tem controles para ser concedida. A descrição de uma função de valor é gerada: "Mantida quando o region do usuário é eu".

Declare-as na configuração como uma lista:

```yaml
derived_roles:
- attribute: region
  description: The subsidiary a member works for; region__eu marks EU staff.
```

Pense em um JWT: seus claims são fatos sobre a pessoa. Funções derivadas transformam fatos escolhidos em funções, de modo que uma restrição de coluna possa endereçá-las sem criar uma função por combinação.

### Meta-funções {: #meta-roles }

Quando uma requisição nomeia mais de uma função, o Provisa monta uma meta-função efêmera identificada como `meta:<ids sorted, joined by +>`. Ela é um único filho de cada função do conjunto nomeado. O pipeline inteiro então roda com ela como uma função única comum.

Os direitos são a união dos de cada membro. Os filtros de linha são o OR do filtro resolvido de cada membro; se algum membro que lê uma tabela não tem filtro, a meta-função também não tem. Sem filtro significa todas as linhas. Uma meta-função nunca é armazenada, listada nem exportada. Ela é remontada a partir dos seus membros quando o modelo muda.

As colunas de cada linha são mascaradas e exibidas conforme as funções cujo filtro de linhas admitiu essa linha. Dessas funções, aplica-se a leitura menos restritiva da coluna, e uma função que não admitiu a linha não contribui em nada para como ela é lida. As máscaras se aplicam onde a tabela é lida, antes de qualquer join ou agregação, de modo que uma agregação lê os valores mascarados. As escritas são verificadas da mesma forma: uma coluna é escrita em uma linha apenas onde uma função que detém uma restrição de escrita sobre essa coluna admite a linha.

O registro de auditoria nomeia cada função atuante, não o id da meta-função. Como uma meta-função nunca é armazenada, ela não tem descrição própria. Onde quer que uma seja mostrada, sua descrição é a de seus membros, cada id com a sua.

### Descrições {: #descriptions }

Toda função e toda regra de linha diz para que serve. Uma revisão de acesso lê quem pode ver o quê e por quê. Uma função ou regra que ninguém sabe explicar é uma que ninguém pode revisar, então a descrição é obrigatória: uma função, uma função pai derivada ou uma regra de linha com descrição vazia é recusada pelo carregamento da configuração, pela API de administração e pela UI, com o motivo. As listas Funções e Regras de linha mostram cada descrição, e seus painéis de detalhe a mostram e editam.

Uma função tem uma descrição, não uma por domínio. Uma função geral que não descreve suas responsabilidades dentro de um domínio específico significa que esse domínio precisa de uma função própria, geralmente uma filha da função geral, que herda seus direitos e descreve o que faz ali.

### Como uma requisição nomeia funções {: #how-a-request-names-roles }

Um cliente envia uma função, ou um conjunto separado por vírgulas, em `X-Provisa-Role`. Cada função nomeada precisa ser tida. Uma função não atribuída à identidade é recusada pelo nome.

Direitos e dados seguem apenas as funções com que a requisição age. Ter uma função não é agir como ela. Uma função é essa função; duas ou mais agem como sua meta-função. Uma função atuante que trouxesse junto os direitos de cada função tida não significaria nada, então uma requisição recebe o menor privilégio e o registro de auditoria nomeia exatamente o que agiu.

Funções derivadas nomeadas entram como qualificadores. Um qualificador não tem direitos, acesso a domínios, máscaras ou filtros de linha próprios, então não é membro dos direitos da meta-função. Como membro sem máscaras, desmascararia toda coluna, e como membro que não lê nenhuma tabela, encerraria todo OR de filtros de linha. Ele entra só nas listas de funções. Uma restrição de coluna ou entrada de máscara que nomeia `region__eu` alcança uma requisição que nomeia esse qualificador junto com uma função concedida.

Um cliente MCP nunca age além dos papéis que lhe foram dados. Um cliente remoto só nomeia papéis que o principal do seu token detém. Um cliente stdio local só nomeia papéis dentro do conjunto fixado em `mcp.role` (`PROVISA_MCP_ROLE`), e age como esse conjunto quando não nomeia nenhum; qualquer outro papel é recusado pelo nome. Um cliente local age em nome do principal indicado em `mcp.principal` (`PROVISA_MCP_PRINCIPAL`), o id de usuário que o token de login dessa pessoa carrega, de modo que os direitos dessa pessoa restringem o papel fixado exatamente como restringem as consultas da mesma pessoa em qualquer outro cliente. Um servidor MCP local cuja configuração não indica nenhum principal recusa toda chamada, nomeando a configuração; um que indica um principal que não está na organização também recusa toda chamada.

Um cliente MCP pergunta com qual função age por meio da ferramenta MCP `describe_role`. A resposta é essa função e para que ela serve (uma meta-função com cada um de seus membros), e as funções para as quais o cliente pode mudar, cada uma com sua descrição. Ela nunca traz uma regra de linha, máscara, restrição de coluna ou condição. O Provisa nunca diz a um cliente por que um resultado foi restringido, e um resultado não traz nenhum indicador de "filtrado", porque os dados de uma função são toda a sua visão, e um motivo para o que falta convidaria a sondá-lo.

### O que `+` significa {: #what-means }

`+` aparece em dois lugares, com significado diferente em cada um.

**Em uma entrada de restrição.** `analyst+region__eu` em uma lista `visible_to` ou `to` significa que o leitor tem todas elas: `analyst` E `region__eu` ao mesmo tempo. Uma entrada que não é um composto é uma função única. Entre as entradas de uma lista a regra é qualquer uma: um leitor passa pela restrição se tiver qualquer entrada.

**Em um id de meta-função.** `meta:analyst+engineer` é o identificador do servidor para a meta-função do conjunto {analyst, engineer}. Seus direitos são a união dos dois. Um cliente nunca nomeia diretamente o id da meta-função; ele nomeia as funções que tem, e o servidor monta a meta-função.

### Regras de coluna ABAC como RBAC simples {: #abac-column-rules-as-plain-rbac }

Uma política baseada em atributos pergunta: "este usuário, com estes atributos, pode ver esta coluna?" O RBAC pergunta: "quais funções podem ver esta coluna?" Concessões compostas e funções derivadas as tornam a mesma pergunta.

"Desmascarar este e-mail só para um analista na UE" é uma entrada de máscara `{to: [analyst+region__eu], mask: null}`. Qualquer leitor que tenha tanto a função `analyst` quanto a função derivada `region__eu` lê a coluna sem máscara, sem linguagem de política e sem uma função por combinação.

A troca é cálculo em vez de enumeração. Um catálogo de funções pequeno mantém a manutenção baixa, mas "quem pode ver este e-mail da UE?" vira uma resposta calculada. Entradas compostas são avaliadas contra as atribuições e os claims de cada usuário. O Provisa consegue responder nas duas direções porque o modelo é uma única definição. A verificação de acesso do editor de colunas (`POST /admin/masks/check`) executa essa avaliação para um conjunto de funções escolhido.

### Benefícios {: #benefits }

- Uma regra de coluna ABAC vira uma entrada de restrição de coluna RBAC.
- Um catálogo de funções pequeno em vez de uma função por combinação.
- Uma única definição coordenando as regras de cada região.
- Menor privilégio e um registro de auditoria exato por requisição.

### Boas práticas {: #best-practices }

- Mantenha o catálogo de funções tão pequeno quanto a organização permitir.
- Herde dentro de um eixo (senioridade, nível de habilitação). Componha entre eixos independentes (função + região, função + departamento).
- Coloque primeiro as entradas de máscara mais específicas. Uma entrada anterior vence mesmo quando o leitor tem uma posterior.
- Verifique o acesso efetivo com `POST /admin/masks/check` antes de colocar uma combinação em produção.

## Modelo de permissões de coluna {: #column-permission-model }

Cada coluna tem um modelo de permissões que controla o acesso de leitura, escrita e mascaramento por função.

### Visibilidade em três níveis {: #three-tier-visibility }

| Nível | Condição | Resultado |
| ------ | ----------- | -------- |
| **Oculta** | Função fora de `visible_to` | Coluna ausente do esquema e do catálogo |
| **Mascarada** | Função em `visible_to`; a primeira entrada de máscara que ela tem traz uma `mask`, ou a coluna tem máscaras e ela não tem nenhuma | Coluna visível, valor substituído na saída |
| **Sem máscara** | Função em `visible_to`; a primeira entrada de máscara que ela tem não traz `mask`, ou a coluna não tem máscaras | Acesso completo de leitura |

### Colunas públicas {: #public-columns }

Toda coluna tem um `scope`, definido no arquivo do modelo, na API de administração ou na página Tabelas. O escopo diz até onde uma coluna alcança além do domínio da sua tabela, e só `visible_to` diz quem a lê. Em todo escopo, um `visible_to` vazio significa nenhuma função. Um editor de tabela pode restringir o escopo de uma coluna. Ampliá-lo serve a coluna a mais funções, então exige o direito que uma mudança de restrição de coluna exige. Uma coluna sendo registrada é comparada com `domain`, então registrá-la como `public` é uma ampliação. Em uma coluna com uma tag sensível, qualquer mudança de escopo exige o direito de governar dados sensíveis. Uma mudança recusada nomeia a coluna e o direito.

| Escopo | Servida a |
| ------- | ----------- |
| `domain` (padrão) | As funções que alcançam o domínio da tabela, como diz `visible_to`. Fora do domínio, a coluna não existe. |
| `listed` | As mesmas funções. Toda função da organização também vê, no catálogo, o nome da tabela e o nome da coluna, e nada mais sobre ela. |
| `public` | As mesmas funções, e também as que não alcançam o domínio da tabela, como diz `visible_to`. Toda função da organização vê os nomes e as descrições. |

Publicar uma coluna remove a condição de domínio para essa coluna e nada mais:

- Uma função fora do domínio recebe a tabela apenas com suas colunas públicas. As outras colunas da tabela, e as tabelas que não publicam nada, ficam fora do seu esquema, do seu catálogo e do seu SQL.
- O próprio `visible_to` da coluna ainda decide quem: uma coluna pública restrita a uma função é pública só para essa função.
- Máscaras, filtros de linha, limites de linha e a proteção de relacionamentos se aplicam como dentro do domínio. Sem filtro de linha para a função, as colunas publicadas são lidas sem filtro; um filtro de linha na tabela ou no seu domínio continua valendo.
- Um relacionamento é servido quando as colunas das suas duas pontas são.
- Uma coluna de parâmetro de uma tabela de API (um argumento de caminho ou de consulta) não é dado e não publica nada.

A regra é a mesma em toda superfície, porque cada uma lê o esquema compilado da função: GraphQL, SQL (HTTP, pgwire, Flight, JDBC), Cypher e Bolt, gRPC, REST e JSON:API, os catálogos de Flight e MCP e as listagens de administração. Um escopo que não é um dos três valores é recusado quando uma coluna é salva.

### Restrições de escrita {: #write-restrictions }

A leitura de uma coluna é controlada pela sua restrição de coluna (`visible_to`). A restrição é uma lista de permissão, e uma que não lista nenhuma função significa que nenhuma função pode ler a coluna. Registrar uma tabela coloca a função que registra e as funções de leitura padrão da sua organização no `visible_to` de cada coluna. As funções de leitura padrão são uma configuração da organização, Viewer a menos que você escolha outras, e mudá-la nunca reescreve uma coluna já registrada. A escrita é controlada por tabela com `write_grants`. Por padrão, uma tabela não tem nenhuma permissão, então nenhuma função pode escrever nela.

Uma restrição de escrita indica o que uma função pode escrever em uma tabela por uma operação (`insert`, `update` ou `delete`):

| Campo | Finalidade |
| ------- | --------- |
| `columns` | As colunas que um `INSERT` pode listar ou um `UPDATE` pode definir |
| `rows` | As linhas que um `UPDATE` ou `DELETE` pode tocar (um predicado SQL) |
| `check` | O que toda linha escrita por um `INSERT`, ou deixada por um `UPDATE`, deve satisfazer (um predicado SQL) |
| `presets` | Colunas que a própria permissão define, a partir de uma variável de sessão, de um literal ou do momento da escrita. A instrução não pode fornecê-las. |

Se você omitir `rows` ou `check`, a permissão assume o filtro de linhas de leitura da função sobre a tabela, de modo que uma função escreve as linhas que lê. `"TRUE"` significa todas as linhas.

Uma única admissão decide cada escrita em cada superfície, nesta ordem: a função tem o direito `write`; tem uma permissão para a operação sobre a tabela; cada coluna que a instrução escreve está na permissão; os presets são adicionados; `rows` é combinado com AND no `WHERE`; e `check` é avaliado sobre as novas linhas antes de qualquer coisa ser enviada à fonte. Uma recusa nomeia a tabela, a função e a operação.

Uma escrita que a restrição admite ainda exige o direito individual da pessoa à tabela e a cada coluna que ela nomeia, e é recusada caso contrário.

Instruções mais amplas exigem permissões mais amplas. `TRUNCATE` exige uma permissão `delete` sobre todas as linhas. `MERGE` exige uma permissão `insert` e uma `update` sobre todas as linhas. `INSERT ... ON CONFLICT DO UPDATE` exige uma permissão `update` sobre todas as linhas sem presets. `COPY` exige uma permissão `insert` sem presets.

O GraphQL oferece a cada função um campo de mutação exatamente para as operações em que ela tem permissões, com as colunas da permissão. Uma função filha herda as permissões de sua função pai, as suas próprias primeiro. Uma meta-função mantém a dobra das permissões de seus membros: a união das colunas, o OR de `rows` e `check`, e apenas os presets que todos os membros compartilham. Na interface de administração, a seção **Gravações** de uma tabela lista e edita suas permissões.

### Exemplo {: #example }

```yaml
tables:
  - source_id: hr-pg
    domain_id: people
    schema: public
    table: employees
    columns:
      - name: id
        visible_to: [hr, viewer]      # every role built on viewer can read
      - name: email
        visible_to: [admin, analyst, viewer]
        masks:
          - to: [admin]               # admin sees raw value (no mask)
          - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader sees it masked
      - name: salary
        visible_to: [admin, hr]
        masks:
          - to: [admin, hr]           # admin and hr see real value
          - mask: {type: constant, value: 0}  # every other reader sees 0
      - name: created_at
        visible_to: [hr, viewer]      # every role built on viewer can read
    write_grants:
      - role: admin
        operation: update
        columns: [email]
        rows: "TRUE"
      - role: hr
        operation: update
        columns: [salary]
      - role: hr
        operation: insert
        columns: [email, salary]
        presets:
          - {column: created_at, source: now}
```

Neste exemplo:

- `email`: admin vê `alice@example.com` e pode atualizá-lo em qualquer linha; analyst e viewer veem `a***@example.com` e não podem escrever
- `salary`: admin e hr veem o valor real; hr pode atualizá-lo nas linhas que hr pode ler, porque a permissão não indica `rows`; qualquer outra função visível vê `0`
- `created_at`: toda função construída sobre viewer pode lê-lo, nenhuma função o fornece, e um insert de hr o define como o momento da escrita

## Autorização de mutações {: #mutation-authorization }

Uma mutação registrada (GraphQL remoto, OpenAPI, gRPC, Hasura) passa por duas verificações. A função precisa ter a capacidade global `write`, e o comando precisa estar atribuído a ela por `visible_to`; uma lista vazia não o atribui a nenhuma função. Um comando não tem lista `writable_by`, e a configuração recusa uma pelo nome.

O que decide se algo é uma escrita é o seu contrato, não o que diz quem chama. Um `SELECT` que chama uma função do tipo mutação é tratado como escrita e passa pelas mesmas duas verificações, então você não consegue rodar uma mutação disfarçando-a de leitura. Marcar uma mutação como segura para leitura exige a capacidade `access_config` e fica registrado como decisão de governança. Nenhuma requisição pode se isentar.

## Visibilidade do esquema {: #schema-visibility }

Cada papel tem o próprio esquema GraphQL. Só aparecem tabelas dos domínios do seu `domain_access` (`"*"` são todos), e uma coluna fora de `visible_to` para o papel também fica fora do SDL. O que o papel não pode ler, ele não vê.

## Segurança em nível de linha (RLS) {: #row-level-security-rls }

Um filtro de linhas é um predicado `WHERE` para uma tabela e um papel, acrescentado depois da compilação e antes da execução.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

O filtro entra com AND na cláusula `WHERE` da consulta, tanto em leituras quanto em `UPDATE` e `DELETE`.

### Os direitos de uma regra {: #a-rules-rights }

Toda regra tem um predicado e um conjunto de `rights`, qualquer um entre `R`, `U` e `D`, as três coisas que podem ser feitas a uma linha existente. Uma regra que não declara nenhum é uma regra `R`. Um direito está em no máximo uma regra de uma função sobre uma tabela, um domínio, uma tag ou uma ação, e um salvamento que o coloca em uma segunda é recusado pelo nome, seja qual for o caminho por onde veio. Duas regras podem compartilhar um predicado.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    rights: [U, D]
    filter: "owner_role IN (current_setting('provisa.acting_roles'))"
    description: Analysts update only the orders their own role owns.
```

Uma regra apenas restringe. O R ou RW da função sobre o modelo é o teto, e RW inclui criar, que não tem linha a restringir. Cada direito se resolve em um predicado simples, de modo que uma leitura continua sendo um filtro empurrado para a fonte. As leituras compilam apenas as regras `R`. A regra `U` de uma função é combinada com AND no seu `UPDATE`, e a regra `D` no seu `DELETE`, ao lado da sua restrição de escrita. Uma regra `U` ou `D` em uma função que tem apenas R não faz nada. Uma função sem regra para um direito faz isso em toda linha que a sua permissão admite, então uma regra `U` não restringe uma exclusão. Uma regra de domínio e uma regra de tag chegam às suas tabelas como uma regra `R` chega, e uma função filha herda as regras de seus pais para o mesmo direito. As linhas de uma ação são apenas lidas, então a regra de uma ação contém apenas `R`. Um `TRUNCATE`, um `MERGE` e um `INSERT ... ON CONFLICT DO UPDATE` não podem carregar uma regra `U` ou `D`, então uma função que tem uma é impedida de executá-los, pelo nome.

Objetos semânticos também são modelos. As tabelas de modelo do domínio meta e o `_terms` do domínio de ontologia aceitam regras `U` e `D`, e o armazenamento do modelo as aplica a toda escrita em um deles, seja qual for o caminho: GraphQL, REST ou MCP. A escrita é recusada pelo nome quando uma linha que ela toca está fora da regra, e nada é gravado. Um contrato pertence ao seu produto, então salvar um fica sujeito à regra de `data_products`. As colunas de uma regra são as do modelo, e uma coluna que apenas a sua view `*_meta` ou `*_ontology` tem é lida da view. Só uma pessoa é restringida: um carregamento de configuração, uma reconstrução, uma implantação e o agendador não têm pessoa atuante, e nenhuma regra os alcança.

Um produto de dados é editado por um administrador da organização, que detém `data_product_rw` sem regra `U` nem `D`, ou pelo seu dono. Ninguém escreve uma regra para ser dono de um produto. Nomear uma função no campo Owner de um produto dá a essa função `data_product_rw` com regras `U` e `D` que leem `owner_role IN (current_setting('provisa.acting_roles'))`, e uma filha da função recebe o mesmo. Elas são calculadas a partir dos campos Owner, não armazenadas, então a página Segurança não as mostra nem as edita, e o campo Owner é como elas mudam. Uma função que não é dona de nenhum produto deixa de deter a concessão. Isso é só o padrão. Um administrador da organização pode dar a uma função própria `data_product_rw` sem regras, ou com uma regra sobre `domain_id`. Uma função que detém `data_product_rw` desse modo mantém sua concessão e suas próprias regras quando é nomeada dona.

Um filtro lê a requisição por `current_setting('provisa.<name>')`. A requisição vincula `user_id` a partir da identidade conectada, `role` a partir da função em ação, `acting_roles` com as funções com que age e cada claim escalar do token, em minúsculas e com sublinhados no lugar de hífens. `provisa.user_id` é sempre a identidade conectada, e nenhum claim pode substituí-la.

Uma requisição pode agir como várias funções, então `acting_roles` contém vários valores. Leia-o como um membro de uma lista `IN`, `owner_role IN (current_setting('provisa.acting_roles'))`, e ele se expande em um valor por função. Em qualquer outro lugar, são os ids das funções unidos por vírgulas. Ele contém as funções com que se age e seus ancestrais, então uma regra que nomeia uma função dona admite uma filha dela.

As variáveis de sessão do Hasura mantêm o nome. `X-Hasura-User-Id` é `hasura_user_id`, lido do claim `x-hasura-user-id` do token (no nível superior ou dentro do objeto de claims do Hasura, como `https://hasura.io/jwt/claims`) ou do atributo `hasura_user_id` registrado para o membro. Assim, um filtro do Hasura importado sobre `X-Hasura-User-Id` lê `provisa.hasura_user_id`.

Debaixo dos valores da requisição ficam os `session_vars` configurados do papel, que a requisição sobrescreve. Um papel que herda recebe as constantes dos antecessores sob as suas, e para cada nome vence o papel mais próximo. `user_id`, `role`, `acting_roles`, `region` e `org` vêm da requisição ou do nó e não podem ser configurados como constantes. No modo sem segurança, um cabeçalho `x-provisa-session-<name>` vincula `<name>`. Uma variável não vinculada em lugar nenhum é NULL, e um filtro sobre ela não encontra linhas.

Uma constante de papel funciona ao contrário de um papel derivado. Um papel derivado transforma em papel um valor que um membro tem. Uma constante de papel dá um valor a toda requisição feita como aquele papel, e uma regra de linhas o lê do mesmo jeito que lê um claim. A constante pode ser uma referência `${env:NAME}` ou `${secret:NAME}`, resolvida pelo mesmo resolvedor de qualquer outra referência quando uma consulta a usa. O modelo guarda a referência, nunca o valor, e uma referência que não resolve para nada faz a consulta falhar, nomeando a constante. Depois de resolvido, o valor faz parte da consulta: os registros do próprio Provisa ficam cobertos pela ocultação central, mas os logs próprios de uma fonte federada ficam fora do alcance do Provisa.

## Mascaramento em nível de coluna {: #column-level-masking }

O mascaramento é definido como uma lista ordenada em cada coluna. A primeira entrada que o leitor tem decide o que ele vê.

| Tipo de máscara | Tipos de coluna suportados | Expressão SQL |
| ----------- | ----------------------- | --------------- |
| `regex` | String (varchar, char, text) | `REGEXP_REPLACE(col, pattern, replace)` |
| `constant` | Qualquer | Valor literal (`NULL`, `0`, uma string personalizada) |
| `truncate` | Data/Timestamp | `DATE_TRUNC(precision, col)` |

Cada entrada tem uma lista `to` que nomeia os leitores a que se dirige, e uma `mask` opcional. Uma entrada sem `mask` significa sem máscara para esses leitores. A última entrada da lista pode omitir `to`; ela vale para todos os outros leitores, e uma lista tem no máximo uma entrada assim.

A expressão de máscara é levada para a projeção SQL SELECT. O banco de dados retorna o valor mascarado; dados sem máscara nunca atravessam a rede para funções mascaradas. Colunas mascaradas também são bloqueadas em cláusulas `WHERE` e `HAVING` (proteção de predicados da camada 5) para impedir a dedução de valores por filtragem.

**Uma máscara cobre todos os nomes da coluna, não uma coluna relacionada.** Uma coluna lida pelo seu alias ou pelo seu nome físico é mascarada da mesma forma. Uma máscara não oculta uma chave que um relacionamento aprovado une a uma coluna que o papel pode ver: o join compara os valores reais, então a coluna relacionada mostra o que a chave mascarada contém. Mascare também a coluna relacionada, ou não aprove o relacionamento para esse papel.

**Nenhuma entrada tida significa totalmente mascarado.** Quando uma coluna tem alguma máscara, um leitor que não tem nenhuma entrada a lê totalmente mascarada: `****` em uma coluna de texto, `NULL` em qualquer outro tipo. Só uma entrada dá acesso sem máscara. Para que os leitores que a lista não nomeia leiam sem máscara, termine-a com uma entrada explícita sem `to` nem `mask`. Uma coluna sem máscaras não muda.

**Uma entrada que nenhum leitor alcança é recusada.** Salvar uma lista de máscaras que a contenha é recusado com `You have defined a mask that is not reachable: ` seguido das entradas inalcançáveis, cada uma nomeada por seus papéis. Isso vale para a interface de administração, a API de administração e o carregamento de uma configuração.

**Negar pela ordem.** Uma entrada anterior vence mesmo quando o leitor também tem uma posterior mais permissiva. Para que prestadores de serviço vejam sempre um salário mascarado, quaisquer que sejam suas outras funções, coloque a entrada deles antes da entrada sem máscara. Uma função concedida nunca perde o que o pai concede por herança, mas uma entrada de máscara colocada antes na lista se aplica primeiro. É assim que a restrição funciona aqui.

**Meta-funções.** A cadeia de uma meta-função inclui as funções de cada membro, seus ancestrais e quaisquer funções derivadas nomeadas. Uma entrada concedida a qualquer membro alcança a meta-função. Uma entrada anterior, tida por outro membro, ainda se aplica primeiro.

**Verificar o acesso.** `POST /admin/masks/check` aceita uma lista de máscaras e um conjunto opcional de funções, e retorna qual entrada se aplica para essas funções, mais as entradas que nenhum leitor consegue alcançar. Protegido por `masking_config`.

```yaml
# email column: analyst+region__eu sees raw; every other reader sees it masked
masks:
  - to: [analyst+region__eu]          # composite: analyst AND in EU region
  - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader

# hire_date column: hr sees raw; every other reader sees the year only
masks:
  - to: [hr]
  - mask: {type: truncate, precision: year}
```

## Governança das respostas de ações {: #governing-action-responses }

O que uma função rastreada ou um webhook retorna é governado como as linhas de uma tabela. O Provisa vincula as linhas retornadas como uma relação cujas colunas são a saída declarada da ação: `output_columns` para uma função, `inline_return_type` para um webhook, ou as propriedades do objeto do `return_schema` do tipo array de uma função. Essa relação passa então pela mesma etapa de governança de qualquer leitura de tabela, sobre uma CTE VALUES com as linhas, de modo que segurança de linhas, mascaramento e visibilidade não são reimplementados para ações.

Valem três regras, na mesma ordem de uma tabela:

- **Filtro de linhas.** A regra RLS do papel salva para a ação pelo nome (`upsertRlsRule` com `actionName`), ou a regra do domínio da ação quando ela não tem uma própria. O predicado é verificado contra o contrato ao ser salvo, como uma regra de tabela.
- **Restrições de coluna.** Uma coluna do contrato que declara `visible_to` é retirada para qualquer papel que a lista deixe de fora. Uma coluna que não declara faz parte da forma pública da ação e permanece.
- **Máscaras.** Uma coluna do contrato traz `masks`, a mesma lista ordenada de uma coluna de tabela.

A herança de papéis resolve a cadeia para as três. Se uma resposta retornar uma coluna fora do contrato declarado, a chamada falha com 502, de modo que nada passa sem governança. Uma ação que não declara colunas retorna um escalar, que não tem nada a vincular, e ele volta como está. A invocação de teste da administração informa quais filtros, exclusões e máscaras se aplicaram, e a instrução governada vai para o log de auditoria de consultas.

## Amostragem {: #sampling }

Todo papel recebe uma amostra dos resultados, 100 linhas por padrão, a menos que tenha a capacidade `full_results`. Defina o tamanho com `server.limits.default_row_limit` ou a variável de ambiente `PROVISA_DEFAULT_ROW_LIMIT`.

## Registro de auditoria {: #audit-logging }

Toda consulta que toca um ativo de domínio é escrita em `query_audit_log`. O log pertence à organização, não à plataforma: o registro da própria plataforma, com organizações, usuários e convites, não guarda entradas de auditoria. O log de cada organização é uma tabela no esquema dela, no armazenamento que a organização indica para seus registros em cada região que escolhe. Uma organização sem regiões o mantém no banco do plano de controle da implantação, ao lado do modelo.

Uma linha registra `tenant_id` (a organização), `user_id`, `role_id`, um hash SHA-256 do texto da consulta, o próprio texto (criptografado), `table_ids` e `table_names`, `source`, `status_code`, `duration_ms`, a rota e a contagem de linhas, o que foi aplicado à instrução e `logged_at`. O texto é criptografado com a chave da organização, se ela tiver definido uma, e com a da implantação caso contrário. Uma implantação sem provedor de criptografia o guarda sem criptografia. Em nenhum caso ele aparece nas tabelas de operação consultáveis, e só é descriptografado em leituras administrativas autorizadas.

O log aceita só acréscimos, no próprio banco: regras do PostgreSQL transformam `DELETE` e `UPDATE` em `query_audit_log` em operações sem efeito. Dois índices, `(tenant_id, logged_at)` e `(user_id, logged_at)`, deixam rápidas as consultas de conformidade por organização e por usuário dentro de um intervalo de tempo.

### Quando não é possível salvar um registro {: #when-a-record-cannot-be-saved }

A configuração `audit.failure_level` diz o que uma instrução faz quando não é possível salvar seu registro de auditoria. Ela está no cartão Segurança da página de configurações, na API de configurações e no arquivo de configuração como `audit.failure_level` (`PROVISA_AUDIT_FAILURE_LEVEL` no ambiente). Só um administrador da plataforma pode alterá-la. Cada alteração feita ali é registrada no histórico administrativo, assim como uma mudança do nível que venha do modo de segurança ou de uma configuração enviada.

| | Melhor esforço (padrão) | Garantido |
|---|---|---|
| Quando o registro é criado | Quando a instrução termina, em memória. Um gravador em segundo plano o salva, geralmente em um vigésimo de segundo. | Antes de a instrução ser executada. Quem, o quê e quando são salvos, e a requisição espera por isso. O resultado (status, linhas, duração) vem depois, em segundo plano. |
| O armazenamento de auditoria está fora do ar | As instruções continuam sendo executadas. Até 10.000 registros do log de cada organização esperam na memória de cada worker, e os seguintes são descartados e contados. | As instruções são recusadas de imediato com o erro `query.audit_unavailable`. Voltam a ser executadas assim que o armazenamento retorna. |
| Como você fica sabendo | Um erro no log do servidor, a métrica `provisa.audit.records_dropped` e um aviso em `/health` e na visão geral de administração. Quando o armazenamento retorna, o log recebe uma entrada de lacuna: quando a lacuna começou e terminou e quantos registros estão faltando. | Um erro no log do servidor, a métrica `provisa.audit.statements_refused` e um aviso em `/health` e na visão geral de administração. |
| Um servidor é parado ou reiniciado de forma ordenada | O Provisa grava primeiro o que está em memória. Se o armazenamento ainda estiver fora do ar, a contagem de registros faltantes e as negações não salvas ficam guardadas na pasta de dados do servidor. Elas são gravadas após o reinício, assim que a organização estiver em uso. | O mesmo, para resultados que não puderam ser salvos. O início de uma instrução que foi executada nunca fica esperando em memória. |
| Um processo do servidor é morto | Os registros ainda em memória são perdidos, e também a contagem de registros descartados dele. Nenhuma entrada de lacuna informa isso. | Toda instrução que foi executada está no log. Aquela cujo resultado não foi salvo mostra "resultado desconhecido". |

Os dois níveis cobrem leituras, escritas, cada instrução de uma requisição que contém várias e respostas dadas a partir do cache, em todos os protocolos.

Garantido acrescenta a cada instrução o tempo de um commit. Instruções que chegam juntas compartilham um commit. Quando o armazenamento trava em vez de falhar, as primeiras instruções esperam até 6 segundos antes de serem recusadas, e as seguintes são recusadas de imediato. O Provisa pergunta uma vez por segundo a um armazenamento fora do ar se ele voltou a aceitar registros, e o aviso some quando isso acontece. O armazenamento de cada organização é avaliado separadamente, então um que esteja travado recusa só as instruções da própria organização. Resultados, negações e entradas de lacuna são separados do mesmo modo: o log de cada organização tem sua própria fila e seu próprio gravador em segundo plano. Uma chamada a um armazenamento que nunca responde é encerrada após 30 segundos, junto com sua conexão, e tentada de novo. Se foi encerrada durante o commit, o Provisa primeiro pergunta ao armazenamento se o commit foi feito, de modo que nenhum registro é salvo duas vezes. Até o armazenamento concluir esse commit, nada mais é gravado nesse log.

Um registro também cita o estágio do seu ambiente, que fica no plano de controle. Por isso, um log que uma região mantém em um armazenamento próprio também precisa do plano de controle. Enquanto o plano de controle está indisponível, os registros desse log esperam, e são descartados e contados, como quando o próprio armazenamento está fora do ar.

Salvo significa confirmado por um commit no banco de dados que guarda o log de auditoria da organização. Um registro confirmado é tão durável quanto a configuração desse banco permite: um servidor PostgreSQL com `synchronous_commit` desligado, ou uma réplica promovida antes de ter o commit, pode perdê-lo.

Em Garantido, o log guarda uma instrução em duas linhas que compartilham um id: seu início em `query_audit_start` e seu resultado em `query_audit_log`. Nenhuma das duas linhas é alterada, então o log continua aceitando só acréscimos. As tabelas de operação `query_audit_log` e `queries` fazem a junção delas para você. A coluna `outcome` dessas tabelas mostra `recorded`, ou `unknown` para uma instrução cujo resultado não está no log: ela ainda está em execução, ou seu processo terminou antes. As entradas de lacuna ficam na tabela de operação `query_audit_gap`.

Algumas poucas instruções podem estar no log sem terem sido executadas. Quando uma requisição desiste enquanto seu início está sendo salvo, o resultado é a recusa, com status 503. Quando desiste antes disso, o log não tem início. Uma requisição também pode falhar entre seu início e a fonte. Um início assim tem resultado quando o Provisa conseguiu dizer como terminou, e mostra `unknown` caso contrário. O mesmo vale para um início cujo commit o armazenamento nunca confirmou.

O modo de alta segurança significa Garantido. Nele o nível é Garantido quando nenhum foi definido, e um Melhor esforço explícito é recusado, citado pelo nome. Garantido precisa do log de auditoria de consultas ativado, então desativar `audit.query_log` é recusado enquanto o nível for Garantido. A mesma verificação vale em todas as páginas e em uma configuração enviada. O modo muda em um reinício e o nível de imediato, então o modo de alta segurança nunca funciona em Melhor esforço nesse intervalo. Isso vale também em uma frota: um servidor que ainda funciona em alta segurança permanece em Garantido até reiniciar, seja o que for que tenha sido salvo desde então. Para sair do modo quando o nível está definido como Garantido, altere o modo, reinicie e depois reduza o nível.

As negações, e o SQL de motor que um administrador executa, não são descartados em nenhum dos dois níveis. Enquanto a fila está cheia, a requisição deles espera. Se ela depois falhar, o registro é contado na entrada de lacuna, então o log diz que falta algo. Os que ainda estão em memória quando um servidor para com o armazenamento fora do ar são guardados por inteiro na pasta de dados do servidor e gravados no log mais tarde, então nenhuma entrada de lacuna os conta. Em Garantido, o SQL de motor de um administrador é registrado antes de ser executado, como qualquer outra instrução, e seu resultado não espera por nada. As contagens de uso do Provisa são mantidas separadas do log. Uma falha ao salvá-las não interrompe nenhuma instrução.

### O que um servidor que está parando guarda {: #what-a-stopping-server-keeps }

Um servidor que para de forma ordenada enquanto um armazenamento de auditoria está fora do ar guarda duas coisas na pasta `audit-gaps` de sua pasta de dados: a contagem de registros faltantes e as negações que não conseguiu salvar. Uma negação é guardada como a linha que o log teria. O texto dela é ocultado, e criptografado com a mesma chave do texto do log. Uma implantação sem provedor de criptografia guarda ali o texto sem criptografia, como faz seu log. Os arquivos só podem ser lidos pela conta com que o servidor é executado.

Os arquivos são gravados assim que o servidor recebe a ordem de parar, antes de qualquer etapa que precise de um banco de dados, e depois a cada meio segundo enquanto os registros mudam. Isso vale mesmo que um banco de dados esteja fora do ar ou travado, ou que uma requisição ou assinatura aberta segure a parada. Se o servidor for morto enquanto espera, os registros feitos desde a última gravação são perdidos.

Enquanto espera as requisições abertas, um servidor que está parando ainda pode aceitar instruções. Ele não mantém em memória mais registros delas do que o habitual: as instruções além disso são contadas como faltantes, e as negações esperam por espaço, como fazem enquanto a fila está cheia. As requisições e assinaturas abertas têm 10 segundos para terminar, ou 5 segundos em um sandbox hospedado. As que ainda estiverem abertas são cortadas, para que o servidor possa salvar seus registros e terminar antes que o Kubernetes o mate.

Uma negação é contada como faltante até seu texto estar criptografado. Se o serviço de chaves da organização não responder, a negação permanece na contagem. Os registros das outras organizações são guardados mesmo assim, e a parada ainda chega ao fim.

Qualquer servidor que use a mesma pasta recolhe os arquivos, ao iniciar e a cada poucos segundos depois disso. Um arquivo só é tomado depois que o servidor que o gravou terminou, e por um único servidor. Se um armazenamento retornar com servidores em execução, não é preciso reiniciar. Um arquivo guardado por uma versão mais antiga também é lançado, e um guardado por uma versão mais nova espera por um servidor dessa versão.

`/health` e a visão geral de administração mostram um aviso quando registros guardados precisam de atenção. O log do servidor informa o motivo:

- A pasta não pode ser lida, ou nada pode ser gravado nela porque está somente leitura ou cheia. O Provisa tenta isso ao iniciar e a cada poucos segundos depois disso.
- Um arquivo de bloqueio (`.lock`) não pode ser aberto, por exemplo porque outra conta o criou. Os outros arquivos são lançados mesmo assim.
- Um arquivo está danificado, ou sua gravação foi interrompida. Ele é renomeado para terminar em `.damaged`. O aviso permanece até você retirar o arquivo.
- Um arquivo pertence a uma organização que este servidor não atende. Ele é lançado na próxima vez que a organização for usada.

Se a conta de uma pessoa foi removida depois que uma negação ocorreu, a negação é lançada sob o mesmo token `deleted-user-` que o restante de seus registros. Os dois horários vêm do relógio do banco de dados do plano de controle, então um servidor com o relógio errado não muda nada. Se o horário de uma negação por esse relógio não for conhecido, ela recebe o token. Quando o arquivo é lançado, qualquer outro registro dessa pessoa que o servidor parado salvou depois da remoção também recebe o token.

Uma remoção também alcança os arquivos que ainda esperam: os servidores que usam a pasta substituem neles o id da pessoa, em geral em um ou dois minutos. Ela não alcança um arquivo em uma pasta que nenhum servidor em execução usa, um guardado por uma versão mais nova que a dos servidores, nem um renomeado para terminar em `.damaged`; um arquivo assim contém o id até que um servidor o lance ou você o exclua.

Um registro que ainda está na memória de um servidor quando a conta é removida é salvo sob o token. Um que estava sendo salvo naquele momento recebe o token alguns segundos depois.

Um servidor morto durante sua parada pode deixar uma entrada de lacuna que conta alguns registros a mais: os que foram salvos depois que a contagem foi guardada pela última vez. O mesmo vale para um servidor cujo último commit o armazenamento nunca confirmou. Uma negação é lançada uma única vez mesmo assim: antes de um commit ser pedido, o arquivo cita a transação dele, e nada do arquivo é lançado até o armazenamento tê-la encerrado. Um servidor morto enquanto grava o arquivo pela primeira vez deixa um arquivo cortado, e não se sabe o que ele teria contado.

No Kubernetes, o disco próprio de um pod some com o pod. Por isso o chart do Helm coloca a pasta em um volume persistente (`provisa.auditGaps.volume`), ativado por padrão porque o log de auditoria de consultas também é. Com uma réplica da API, o volume é `ReadWriteOnce`, que qualquer classe de armazenamento oferece. Com várias, o padrão, é `ReadWriteMany` e precisa de um armazenamento que suporte bloqueios de arquivo entre nós, como NFSv4. Se seu cluster não tiver uma classe de armazenamento assim, informe um claim ou desative o volume. Com ele desativado, um pod substituído enquanto o armazenamento está fora do ar perde a contagem e as negações não salvas.

Quando uma organização ou um ambiente é excluído, os registros que ainda esperam pelo log dele são descartados. O log do servidor diz isso uma vez para cada servidor, com a quantidade.

### Conservar o log {: #keeping-the-log }

As linhas são mantidas para sempre. O Provisa não tem configuração de retenção e nunca expurga o log, e como `DELETE` não faz nada, apagar linhas antigas significa um operador excluir ou arquivar os dados das tabelas fora do Provisa.

O log são duas tabelas, `query_audit_log` e `query_audit_start`. Em Garantido, cada instrução tem uma linha em cada uma, então o log cresce cerca de duas vezes mais rápido. Arquive as duas juntas e associe suas linhas por `id`. Se você arquivar só `query_audit_log`, toda instrução cujo início ficar para trás mostrará "resultado desconhecido" nos relatórios.

## Ocultação {: #redaction }

O que o Provisa registra sobre o próprio trabalho, e cada texto de erro que envia a um cliente, passa por uma lista de regras de ocultação antes de ser escrito em qualquer lugar. Nos logs, spans e trilha de auditoria do Provisa, o texto que uma regra reconhece é substituído por `[REDACTED:<rule>]`, que nomeia a regra correspondente. Um cliente recebe o marcador simples `[REDACTED]`. Ele não nomeia regra nem variável, então você não consegue saber a qual segredo corresponde uma palavra que enviou.

A lista tem quatro partes:

- **Padrões integrados.** Números de cartão que passam na verificação de Luhn, números de Seguro Social dos EUA, tokens bearer, tokens de acesso do Provisa, chaves da AWS, GCP, Azure, GitHub e Slack, tokens web assinados, endereços de armazenamento assinados, chaves privadas e o que estiver no lugar de uma credencial (abaixo). São um conjunto inicial, não uma garantia.
- **As regras da implantação**, que valem em todas as organizações. Alterá-las exige o direito `platform_settings`.
- **As regras próprias da organização.** Alterá-las exige o direito `org_settings`.
- **A regra automática** sobre os segredos da organização: todo valor que o armazenamento do próprio Provisa guarda para a organização, todo `${secret:NAME}` que o modelo e as configurações da organização nomeiam (em qualquer backend de segredos), e cada valor `${secret:…}` ou `${user:…}` a partir da primeira resolução. Nenhuma regra precisa nomeá-los.

Uma regra é uma expressão regular nomeada ou uma referência `${secret:NAME}` / `${env:NAME}` nomeada, que reconhece o valor para o qual a referência se resolve. Uma referência que não se resolve é registrada em `ERROR` pelo nome e mostrada como não resolvida; as demais regras continuam valendo. Valores com menos de quatro caracteres não são reconhecidos.

Como uma credencial é substituída depende do que ela é. O Provisa decide isso uma vez, quando passa a guardar o valor:

- **Um valor aleatório longo** é substituído onde quer que seu texto apareça como palavra inteira, também entre aspas e em formas codificadas.
- **Um valor adivinhável** é substituído apenas onde há uma credencial. Um valor é adivinhável quando tem menos de oito caracteres, é formado só por palavras comuns (`harvest`, `postgres`, `correct-horse-battery`), é formado só por dígitos ou é igual ao próprio nome de usuário. Em outros lugares essa palavra fica como foi digitada, de modo que uma senha `postgres` não apaga cada menção ao usuário ou ao banco de dados `postgres`.

Um valor que o Provisa não pode ter certeza de que é adivinhável, como uma palavra seguida de um número, é tratado como aleatório.

Uma credencial fica depois do nome de um campo de senha ou de segredo (`password=`, `"client_secret": "…"`, `PASSWORD '…'`), na parte de usuário de um endereço (`postgresql://user:…@host`) e em um valor de autorização Basic. O que estiver ali é substituído sob o nome de regra `credential_field`, quer o Provisa guarde esse valor ou não. Por isso uma mensagem de erro não serve para testar um palpite: `password=harvest` aparece como `password=[REDACTED]` em todos os casos. Uma referência como `${env:NAME}` continua legível ali.

Use senhas aleatórias longas. Uma senha adivinhável que o erro de uma fonte repete fora dessas posições é mostrada.

Uma regra sua que nomeia um segredo (`${secret:NAME}`) substitui o valor desse segredo onde quer que ele apareça, inclusive um adivinhável.

O log de auditoria mantém cada instrução legível. Em uma instrução SQL só é substituído um valor que está onde fica uma credencial: um literal de string, ou um valor entre aspas duplas depois do campo de uma credencial e de um operador de ligação (`password = "x"`), que o MySQL lê como string. Valores aleatórios guardados e os padrões integrados são substituídos também dentro de literais. Nenhum comentário ou aspa em uma instrução consegue esconder as tabelas e colunas que ela leu. Linhas de log, mensagens de erro e atributos de span que carregam SQL são lidos pelo mesmo leitor, então cada um esconde o que a linha de auditoria esconde; uma instrução com uma aspa ou um comentário que nunca se fecha também é lida tomando cada aspa como ela vem, e o valor entre aspas de uma credencial é escondido em toda leitura.

A credencial de uma instrução SQL é escondida onde a instrução nomeia a posição dela: depois de uma palavra-chave ou de uma chave de opção (`PASSWORD`, `IDENTIFIED BY`, `SECRET`, uma configuração com pontos como `fs.azure.account.key.<account>.dfs.core.windows.net` com uma palavra de credencial em qualquer parte), depois de uma chave de string de conexão ou de endereço, em uma propriedade de catálogo do Trino cujo nome contém uma palavra de credencial (`bigquery.credentials-key`), e em um argumento de função de tabela que a assinatura documentada da função torna a credencial (ClickHouse `s3` e `remote`, `postgresql`, `mysql` e `mongodb`). Uma instrução dentro de um corpo `DO` ou de uma string `EXECUTE` é lida da mesma forma, qualquer que seja a forma de citação do corpo.

Um valor que é uma credencial só por seu lugar em uma lista de argumentos ou em uma linha `VALUES` não é escondido. Este é um limite declarado. Exemplos são a chave passada a `crypt` ou `pgp_sym_encrypt`, uma senha inserida com `INSERT ... VALUES` e os argumentos de `sp_addlinkedsrvlogin` e `sp_password`. Mantenha esses valores fora do texto da instrução: vincule-os como parâmetros ou referencie um segredo.

Uma instrução que é PostgreSQL válido, com toda aspa e todo comentário fechados, é mantida como o PostgreSQL a lê. Texto que o PostgreSQL lê como parte de uma string ou de um comentário não é uma posição de credencial na linha de auditoria, mesmo onde o leitor de texto simples de uma linha de log o esconderia. Este é um limite declarado. Ele tem uma exceção: um valor entre aspas duplas comparado com o campo de uma credencial é escondido em toda forma de comparação, como um entre aspas simples, embora o PostgreSQL o leia como um nome. Isso cobre `password = "x"`, cada valor de `password IN ("a", "x")`, os dois limites de `password BETWEEN "a" AND "x"` e uma string escrita ao lado do valor, como em `password = 'a' "x"`.

Uma credencial com que o armazenamento próprio ou uma fonte da sua organização se autentica é reconhecida apenas no texto da sua organização. Apenas os logins com que o Provisa abre os próprios planos de controle são reconhecidos no texto de todas as organizações. Um chamador que não entrou em nenhuma organização tem os erros ocultados apenas com os valores da implantação, e uma requisição que falha na validação (HTTP 422) é respondida sem a entrada que enviou.

Em uma sandbox, e em um servidor de muitas organizações, as regras da sua organização não podem usar `${env:NAME}`. Salvar uma é recusado com `redaction.server_reference`. Use `${secret:NAME}` do cofre da sua organização. A própria organização da implantação mantém `${env:NAME}`.

Os padrões da sua organização são verificados quando você os salva. O Provisa recusa um padrão que usa uma referência retroativa, lookaround, um grupo atômico, uma repetição possessiva ou uma condicional (`redaction.pattern_unsupported`). Também recusa um que aninha uma repetição dentro de uma repetição ilimitada, ou que coloca alternativas que podem começar pelo mesmo caractere dentro de uma repetição ilimitada (`redaction.pattern_backtracks`). Um padrão que compila grande demais é recusado com `redaction.pattern_too_large`. As regras da implantação mantêm a sintaxe completa de expressões regulares.

Em tempo de execução, os seus padrões passam por um reconhecedor que nunca retrocede. Cada busca tem um limite de passos que cresce com o tamanho do texto. Se um padrão o exceder, o texto inteiro é retido e substituído pelo marcador dessa regra. O Provisa registra a regra pelo nome em `ERROR`, uma vez, e `GET /admin/redaction` a lista em `exceeded`. Assim, o padrão de uma organização não consegue travar a escrita dos registros de outra organização.

O Provisa não tem como conhecer todos os formatos sensíveis. Os padrões integrados cobrem formas comuns; uma organização acrescenta padrões para os próprios formatos, como matrículas de funcionários, identificadores de conta ou nomes de host internos. A ocultação é feita na medida do possível: um valor escrito numa forma que nenhuma regra descreve passa sem alteração.

As regras ficam na página **Segredos da organização**, em **Regras de ocultação**. A página lista os padrões integrados, as regras da implantação (editáveis com `platform_settings`), as regras da organização, os segredos da regra automática apenas pelo nome e toda referência que não se resolve. As regras são carregadas quando o servidor inicia e quando o runtime de uma organização é construído, e recarregadas quando o modelo ou as configurações mudam e quando um segredo da organização é salvo ou removido.

A lista vale em cada saída que o Provisa escreve:

- cada span, como uma cópia ocultada entregue a cada exportador, e a visão de spans recentes;
- cada registro de log no pipeline de logs OpenTelemetry do Provisa, e cada linha que um handler de logging escreve, incluindo a saída padrão e os logs dos contêineres;
- o texto da consulta no log de auditoria, antes de ter o hash calculado e ser criptografado, de modo que nem o texto nem o hash revelam um valor reconhecido; e o detalhe da trilha administrativa;
- as mensagens de erro que um cliente recebe por HTTP, pgwire, gRPC, Arrow Flight, MCP e Bolt. Um erro dentro de uma resposta bem-sucedida, como uma lista `errors` do GraphQL em uma resposta 200 ou o último frame de uma assinatura, é ocultado da mesma forma que um em uma resposta 400;
- o texto que o Provisa envia a um modelo, como um prompt ou uma entrada de embedding, que leva o marcador simples.

As regras da sua organização se aplicam apenas ao texto que a sua organização produziu: seus spans, registros de log, entradas de auditoria e trilha administrativa, e o que as suas requisições enviam a clientes e modelos. Alguns registros não vêm de nenhuma organização, como uma linha escrita na inicialização. Esses recebem os padrões integrados, as regras da implantação e todo valor secreto que o Provisa guarda, de modo que nenhum segredo é escrito por falta de uma organização. Os segredos de outra organização nunca são reconhecidos no texto da sua organização, inclusive enquanto as suas próprias regras ainda estão sendo carregadas. Dois erros passam sem ocultação: um corpo de erro HTTP maior que 1 MiB e o erro de um stream do Arrow Flight que falha depois de começar a enviar.

Uma fonte federada mantém os próprios logs, que o Provisa não escreve e não alcança. Os registros que uma fonte guarda das instruções que o Provisa lhe envia cabe a essa fonte proteger.

## Estatística pelo MCP {: #statistics-over-mcp }

As ferramentas de estatística do MCP (`describe`, `correlate`, `regress`, `compare`, `forecast`) executam o SQL que um cliente MCP define pelo pipeline governado com o papel do cliente, então as regras de linha, o mascaramento e a ocultação se aplicam ao que analisam. As ferramentas de estatística devolvem apenas resultados, então as linhas por trás de uma análise nunca entram no contexto do modelo: minimização de dados por padrão.

O controle de acesso é o que limita o que a IA pode saber. Para manter identidades fora do alcance dela, nomeie a função com que ela age apenas nas restrições de colunas que não identificam ninguém; uma função que pode ler uma coluna pode agregá-la, e agregados sobre grupos pequenos ainda podem identificar pessoas.

## Cobertura de colunas sensíveis {: #sensitive-column-coverage }

A view `sensitive_coverage` no domínio meta lista cada coluna sensível da organização com o valor fictício e a regra sintética que declara e um status: `covered`, `no_fake`, ou `inadequate` quando uma das verificações de adequação do Provisa falhou. As verificações procuram um valor fictício que deixa os valores reais inalterados, um valor fictício cujo tipo não corresponde ao que a coluna contém, e um valor fictício ou uma regra que lê o valor real de outra coluna sensível. Um data steward vê as colunas sem valor fictício no detalhe de cada ambiente, e um ambiente Test (fake) se recusa a servir dados até que cada coluna sensível tenha um. As verificações e a view são descritas em [Construir ambientes de teste](test-data.md#coverage-and-adequacy-checks).

## Julgamentos em revisão {: #judgments-under-review }

As escolhas de governança dependem de julgamento, e um julgamento pode estar errado ou ficar desatualizado quando mudam os fatos em que se apoiava. Todo julgamento de governança pode levar um **porquê**: uma tag em um objeto, o valor fictício e a regra sintética de uma coluna, uma entrada de máscara, uma regra de linhas e uma restrição de escrita. Um porquê contém a razão em que se apoiou, o propósito, as bases nomeadas citadas e uma data de revisão, tudo opcional. Em uma atribuição de tag a razão é o próprio `reason` da atribuição; em uma regra de linhas o propósito é sua descrição obrigatória. O Provisa registra quem tomou a decisão, quando e com base em qual evidência de perfil: a última execução de perfil da tabela e um resumo dela. Ele registra isso a cada gravação que muda a decisão ou o seu porquê. Uma gravação que omite o porquê mantém o armazenado, e um arquivo de modelo leva cada porquê em um bloco `why:`.

As **bases nomeadas** são o contexto que os dados não conseguem mostrar: uma regulação, uma política, uma estratégia. Um julgamento as cita por id a partir de uma lista curta (`/admin/judgments/bases`). Quem tem `access_config` declara uma base alterada com uma nota, e todo julgamento que a cita e foi decidido antes fica desatualizado na hora.

A revisão roda a cada hora para cada organização, ao fim de cada execução de perfil para a tabela perfilada e na hora em que uma base é declarada alterada. Ela coloca o que encontra em uma única fila:

| Categoria | Encontrado quando |
|---|---|
| Errado | uma verificação de adequação do valor fictício de uma coluna sensível falha, ou a regra sintética de uma coluna sensível copia valores reais |
| Desatualizado pelos dados | o perfil derivou na coluna decidida (pelos limites do próprio profiler), seu tipo plausível, família ou tipo de dados mudou, uma coluna foi adicionada à tabela, a coluna decidida foi removida ou teve o tipo alterado, ou quem decidiu não é mais membro |
| Desatualizado pelo contexto | uma base citada foi declarada alterada depois da decisão, chegou a data de revisão, ou passou o `expires_on` de uma atribuição de tag |
| Não decidido | uma coluna sensível não tem valor fictício, ou uma coluna foi adicionada a uma tabela que tem uma tag sensível ou um valor fictício |
| Vale uma olhada | uma credencial de fonte está armazenada como valor e não como referência; a fonte de um ambiente de teste lê a conexão de prod; nenhuma autenticação está configurada; o administrador de bootstrap não foi reivindicado; um listener serve sem TLS; um papel ou fonte alcança todos os domínios; uma atribuição de tag expirada ainda está em vigor |

A última categoria é observada, não imposta: nada na revisão recusa coisa alguma. `GET /admin/judgments/findings` lista os achados abertos que quem chama pode ver; um achado sobre uma coluna sensível exige `sensitive_data`, e qualquer outro `view_governance`. *Reafirmar* (`POST /admin/judgments/findings/{id}/reaffirm`) registra de novo o julgamento com a evidência de hoje e exige o direito que edita a decisão. Um achado de postura é dispensado com uma nota (`.../dismiss`, `access_config`). Um achado que a revisão não vê mais é encerrado. Como evidência de auditoria, a view `judgment_review` no domínio ops liga cada achado ao porquê do seu julgamento e é consultada sob o acesso por papel e domínio.

## Limitação de taxa {: #rate-limiting }

Você define limites por papel em `provisa.yaml`: requisições por segundo, assinaturas SSE simultâneas e fluxos Arrow Flight simultâneos. Eles são verificados na API, antes de qualquer compilação ou execução, e uma requisição acima do limite recebe HTTP 429 com um cabeçalho `Retry-After`.

Consultas em linguagem natural (`POST /query/nl`) têm um limite próprio, `nl.rate_limit`, em requisições por minuto por papel. Uma requisição acima dele é recusada antes de qualquer chamada ao LLM.

As contagens ficam no Redis (`cache.redis_url`) como janelas deslizantes, sem nada guardado por instância, então um limite vale não importa quantas instâncias do Provisa você rode.

## Limite de complexidade de consulta {: #query-complexity-limit }

Um limite de taxa limita quantas requisições uma função envia. O limite de complexidade limita o que uma instrução pode pedir.

Toda instrução tem uma pontuação de complexidade: as relações que lê, seus joins, as colunas que seleciona (um `*` conta como as colunas que representa) e as consultas aninhadas nela. Uma relação lida de uma fonte de API remota (OpenAPI, GraphQL remoto, gRPC remoto) conta 10, porque cada leitura gasta um orçamento que o sistema remoto define para todos que usam essa fonte.

O limite é `max_query_complexity` no `rate_limit` de uma função. A configuração de toda a organização `limits.max_query_complexity` é um teto para cada função. Uma função pode definir um limite menor, e um maior não tem efeito. Nenhum dos dois é definido por padrão.

```yaml
roles:
  - id: analyst
    rate_limit:
      max_query_complexity: 200
```

A pontuação é medida depois que uma requisição é analisada e antes de ser governada ou executada, então um mesmo limite vale em toda interface por onde uma instrução pode chegar: GraphQL, SQL sobre HTTP, pgwire, Arrow Flight, gRPC, Cypher, JSON:API e MCP. Uma instrução acima do limite é recusada com sua pontuação, o limite e o que pediu. As interfaces HTTP respondem 413. A recusa é registrada como uma negação de política.

## Autenticação {: #authentication }

Provedores de autenticação plugáveis:

| Provedor | Credencial | Caso de uso |
| ---------- | ----------- | ---------- |
| `none` | Cabeçalho X-Provisa-Role | Somente desenvolvimento |
| `basic` | Contas locais (bcrypt) + JWT de sessão | Implantações autônomas |
| `firebase` | Token de ID do Firebase | Produção |
| `keycloak` | JWT do Keycloak | Empresa |
| `oauth` / `oidc` | JWT OIDC | PingFed, Okta, Azure AD, Auth0 |
| `ldap` | Nome de usuário e senha do diretório (LDAP ou Active Directory) | Diretórios corporativos |
| `saml` | Asserção assinada SAML 2.0, depois um JWT de sessão | Single sign-on corporativo |
| `simple` | bcrypt + JWT | Testes |

O `ldap` autentica um usuário por search-then-bind: o Provisa se conecta como uma conta de serviço, encontra a única entrada que o nome de usuário indica, depois se conecta como essa entrada com a senha apresentada, de modo que o diretório a verifica. Os grupos do usuário se tornam suas funções. A conta e seus grupos são lidos de novo toda vez que um token de sessão retorna, então um usuário removido do diretório, ou de um grupo, perde esse acesso antes de o token expirar. `ldaps://` e StartTLS são ambos suportados.

O `saml` é o Web Browser SSO iniciado pelo SP. A assinatura XML da resposta é verificada contra os metadados do provedor de identidade, e os claims são lidos apenas do elemento assinado. Issuer, Audience, a URL do ACS, a expiração e `InResponseTo` são todos verificados. Respostas não solicitadas (iniciadas pelo IdP), asserções cifradas, documentos com DOCTYPE, múltiplas asserções e assinaturas SHA-1 são recusados. Uma sessão SAML não é verificada de novo com o provedor de identidade: um usuário removido ali mantém o acesso até o token de sessão expirar.

Mapeamento de funções: claims de identidade → função do Provisa via regras configuráveis. O campo `assignments_source` controla de onde vêm as atribuições de funções: `claims` as lê dos claims do token JWT (padrão), `provisa` as lê do armazenamento interno de atribuições do Provisa. Uma implantação multi-tenant (`multitenancy: true`) concede as funções ela mesma, por organização, então precisa usar `assignments_source: provisa`: com `claims` ela não inicia, e uma mudança de configuração que produziria essa combinação é recusada. Uma implantação single-tenant pode usar qualquer uma.

Um superusuário configurado em `provisa.yaml` (nome de usuário mais uma senha de um segredo de ambiente) sempre recebe a função admin e todas as capacidades, seja qual for o provedor configurado, um caminho de bootstrap para a configuração inicial.

### Quando uma mudança passa a valer {: #when-a-change-takes-hold }

Retirar uma atribuição de função, uma associação, uma conta ou um token de acesso pessoal vale para toda nova solicitação em até 5 segundos após salvar. O mesmo vale para uma mudança que concede acesso. É igual em cada superfície, worker e instância, e nenhuma configuração muda isso.

- **Solicitações já em execução** terminam com os direitos com que começaram.
- **Conexões pgwire e Bolt abertas** são verificadas antes de cada instrução. Uma conexão cujas funções mudaram continua com as que seu usuário tem agora e mantém suas instruções preparadas. Um resultado ou cursor que ela ainda estava lendo termina com um erro que diz isso; execute a instrução novamente. Uma conexão cuja conta, token, associação ou função nomeada não existe mais é fechada com "not permitted".
- **Um resultado buscado em partes** é verificado novamente quando uma solicitação posterior pede mais linhas (um `Execute` do pgwire depois de um `Sync`, um `FETCH` de um cursor).
- **Assinaturas e sinks do Kafka em execução** verificam o acesso de seu proprietário a cada 30 segundos.
- **Um worker que não consegue alcançar o plano de controle** por 5 segundos recusa solicitações até conseguir. Uma conexão aberta é avisada para tentar de novo e continua aberta. Ela recebe o mesmo aviso enquanto seu worker carrega uma função criada há pouco.
- **Uma atribuição ou um token com expiração** termina nesse instante. Uma conexão pgwire ou Bolt aberta que entrou com um token (um token de acesso pessoal, um token de sessão do Provisa ou o de um provedor de identidade) é fechada na próxima instrução depois que o token expira, e o erro diz que ele expirou. Uma senha não expira.

A definição da própria função e seus filtros de linha fazem parte do modelo. Uma mudança neles se aplica quando cada worker carrega o modelo, dentro do [intervalo de recarga das configurações](environments.md#changing-the-model-of-a-running-server).

Contas em um provedor de identidade externo pertencem a esse provedor. Desativar uma lá impede o próximo login. O que acontece com uma conexão pgwire ou Bolt já aberta depende de o Provisa poder consultar o provedor novamente:

- **Contas LDAP e Firebase, e grupos de `auth.directory`,** são lidos novamente pela primeira instrução depois que se passam 5 segundos desde a última leitura. A conexão passa então a ter o que um novo login receberia: suas funções, listas de direitos e atributos. Se a conta foi removida ou desativada, a conexão é fechada. No LDAP, o Provisa lê na entrada da conta se ela está desativada: `userAccountControl` no Active Directory (`msDS-UserAccountDisabled` em seu Lightweight Directory Services), `nsAccountLock` no 389 Directory Server e no FreeIPA, `pwdAccountLockedTime` com o valor `000001010000Z` no OpenLDAP, e `loginDisabled` no eDirectory. A conta de serviço precisa conseguir ler esse atributo; no Active Directory, enquanto ela não consegue ler `userAccountControl`, as instruções de uma conexão são recusadas, assim como toda solicitação de uma sessão de navegador (HTTP 503). Uma conta que expirou, ou que está bloqueada por um tempo após senhas erradas, é recusada em seu próximo login e mantém as conexões que tem.
- **Um token do Firebase com um claim que a conta não tem, ou tem com outro valor,** fecha a conexão, e o erro diz para entrar novamente. Isso vale para claims personalizados e para o perfil: nome, endereço de e-mail e se ele está verificado, foto e número de telefone. Mudar um claim na conta, ou mudar seu nome ou endereço, exige portanto entrar novamente. Coloque funções, listas e atributos nos [claims personalizados da conta](sources.md#authentication).
- **Outros logins OIDC, OAuth e SAML** não podem ser consultados novamente. Uma conexão ou um token de sessão funciona até que seu token expire. Para interromper qualquer um deles antes, remova no Provisa a associação ou as atribuições do usuário.

### Superfícies e credenciais {: #surfaces-and-credentials }

Toda superfície autentica quem chama pelo mesmo provedor, então uma credencial que funciona em uma funciona em todas, onde quer que o protocolo tenha lugar para levá-la.

| Superfície | Senha | Token do provedor | Token de acesso pessoal | Certificado de cliente (mTLS) |
| --------- | ---------- | ---------------- | ----------------------- | --------------------------- |
| HTTP (REST, JSON:API, GraphQL) | `Authorization: Basic` | `Authorization: Bearer` | `Authorization: Bearer` | via proxy de terminação |
| pgwire | campo de senha (texto puro ou SCRAM) | campo de senha, implantações OIDC | campo de senha | sim |
| Bolt | esquema `basic` | esquema `bearer` | esquema `bearer` | sim |
| Arrow Flight | — | `token` no payload do ticket; cabeçalho de chamada `authorization: Bearer` em `list_flights`, `get_flight_info`, `get_schema` e todas as chamadas Flight SQL; o handshake não aceita nenhuma credencial | o mesmo | sim |
| gRPC | — | metadados `authorization` | metadados `authorization` | sim |
| Airport (extensão `airport` do DuckDB, opcional) | — | `authorization: Bearer` (o `auth_token` do segredo) | o mesmo | — |
| MCP | — | `Authorization: Bearer` | `Authorization: Bearer` | via proxy de terminação |

A extensão `airport` do DuckDB só consegue enviar o `auth_token` bearer do seu segredo. Um cliente DuckDB coloca ali um token do provedor ou um token de acesso pessoal e age como o papel para o qual sua identidade é resolvida. Qualquer cliente que consiga definir cabeçalhos de chamada pode pedir um dos seus papéis, ou um conjunto separado por vírgulas, em `x-provisa-role`.

Toda superfície diz que tipo de recusa você recebeu. Uma credencial ausente, rejeitada ou inutilizável é uma recusa de autenticação: HTTP 401, gRPC `UNAUTHENTICATED`, Arrow Flight e Airport `Unauthenticated`. Uma credencial válida que pede para agir como um papel que sua identidade não tem é uma recusa de autorização, e nomeia o papel: HTTP 403, gRPC `PERMISSION_DENIED`, Arrow Flight e Airport `Unauthorized`. Uma exceção vem da biblioteca cliente do Arrow, não do servidor. Quando o `get_schema` do Flight é recusado, um cliente Python vê um erro genérico do Arrow que traz o motivo do servidor mas não o tipo; `list_flights`, `get_flight_info` e `do_get` entregam o tipo.

Um `—` na tabela significa que o protocolo não tem campo de nome de usuário para parear com uma senha, e as formas de token cobrem o caso. O pgwire é o caso oposto. Seu pacote de inicialização tem um único campo secreto e nenhum esquema, então o próprio segredo decide o método: um token de acesso pessoal é reconhecido pelo prefixo, o segredo é lido como token bearer quando o provedor configurado emite tokens, e todo o resto é uma senha. Essa escolha é feita uma vez, e uma credencial recusada pelo validador escolhido não é tentada em outro.

### Tokens de acesso pessoal {: #personal-access-tokens }

Um token de acesso pessoal é um segredo bearer de longa duração que você cria para um cliente que não consegue fazer login interativo: um script, uma ferramenta de BI, um driver. Ele traz a própria organização e os seus escopos, as funções como as quais pode agir, e toda superfície o verifica com o mesmo validador, então nenhuma precisa saber o que ele é.Ele age apenas como um escopo que o seu dono ainda detém: sem nenhuma função nomeada, age como a primeira delas, e nomear qualquer outra é recusado como qualquer função não detida.

Na rede, ele é `provisa_pat_` seguido de 43 caracteres base64 seguros para URL. O prefixo é o que manda um segredo apresentado para o armazenamento de tokens em vez do provedor de identidade, e deixa um token vazado fácil de achar em logs e repositórios.

Só o SHA-256 do segredo é guardado. Você vê o segredo uma vez, ao criá-lo, e depois ele não pode ser recuperado; a lista dos seus tokens mostra um prefixo de exibição e datas, nunca uma credencial que funcione. Você cria, lista e revoga os próprios tokens com `POST /auth/tokens`, `GET /auth/tokens` e `DELETE /auth/tokens/{token_hash}`, ou na seção de tokens do seu perfil na interface de administração.

Um token válido é resolvido para a conta do dono, com id de usuário, e-mail e nome de exibição, de modo que uma linha de auditoria ou um relatório de uso gravado com um token nomeia a pessoa, não a credencial. Qual dos tokens dela agiu fica registrado à parte, em `raw_claims["token_name"]`. Um token pode ter validade, depois da qual é recusado, e remover a associação de um usuário revoga também os tokens dele.

Com um provedor de identidade externo, um token também segue o login do dono. Com LDAP e Firebase, o Provisa lê a conta novamente quando o token é usado. Com o Firebase, se as listas de direitos da conta ganharam uma entrada desde o último login, o token é recusado até que o dono entre novamente. OIDC, OAuth, Keycloak e SAML não podem ser consultados, então o token usa as funções e as listas de direitos do último login do dono. Quando esse login expira, o token é recusado até que o dono entre novamente, o que pode parar um script sem supervisão. Para evitar isso, faça o Provisa guardar as funções (`assignments_source: provisa`), não inclua listas de direitos no login e verifique se o token do provedor traz a hora de emissão (`iat`). O token funciona então até expirar ou ser revogado, ou até o dono perder a função.

**Atualização a partir da 0.1.0-alpha.521 ou anterior.** Essas versões não registravam os logins. Depois da atualização, um token cujo dono tem a conta em um provedor de identidade externo é recusado até que esse dono entre uma vez. Peça aos donos de tokens que entrem antes da próxima execução de seus scripts.

### SCRAM-SHA-256 no pgwire {: #scram-sha-256-on-pgwire }

Com o provedor `basic`, definir `auth.scram: true` faz o pgwire anunciar SASL (código de autenticação 10) com o mecanismo `SCRAM-SHA-256`, para que uma senha seja provada em vez de enviada. O channel binding (`SCRAM-SHA-256-PLUS`) não é oferecido.

O SCRAM precisa de um verificador RFC 5802, que não pode ser derivado de um hash bcrypt. Um verificador é gravado sempre que uma senha passa em texto puro (cadastro, login, troca de senha, redefinição por administrador) então uma implantação que ativa o SCRAM coleta verificadores à medida que seus usuários se autenticam, e a primeira conexão SCRAM de cada usuário vem depois da sua próxima digitação de senha. Um usuário ainda sem verificador recebe uma troca simulada indistinguível de uma real, para que a rede não revele quem já migrou.

### TLS mútuo {: #mutual-tls }

A verificação do certificado do cliente move a primeira checagem para o handshake TLS: um chamador sem um certificado assinado pela CA da implantação nunca chega à camada de credenciais. Está disponível no pgwire, Bolt, gRPC e Arrow Flight: os quatro transportes que terminam o próprio TLS.

| Variável | Significado |
| ---------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | Pacote PEM das CAs autorizadas a assinar certificados de cliente |
| `PROVISA_MTLS_MODE` | `required` (o padrão quando uma CA é definida) ou `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | Se verdadeiro, o common name do certificado deve ser igual ao nome de usuário com que a conexão então se autentica |

As substituições por protocolo seguem a mesma nomenclatura das configurações de TLS. Nada é deduzido: um modo definido sem CA se recusa a iniciar, e um modo não reconhecido se recusa a iniciar em vez de ser lido como o vizinho mais seguro. Uma implantação que acredita exigir certificados de cliente e não exige está em situação pior que uma que não inicia.

### Versões do TLS {: #tls-versions }

Todo listener que o Provisa termina (a API HTTP e a UI, pgwire, Bolt, MCP, gRPC e Arrow Flight) aceita TLS 1.2 e TLS 1.3 e recusa TLS 1.0 e 1.1. O Provisa não define versão de protocolo nem lista de cifras próprias. Os listeners pgwire e Bolt usam os padrões de servidor do módulo `ssl` do Python (mínimo TLS 1.2). gRPC e Arrow Flight usam os padrões do gRPC (mínimo TLS 1.2). As versões não são configuráveis.

**Clientes TLS 1.2 do listener HTTP.** A API HTTP e a UI são servidas por um listener compilado. Ele aceita um cliente TLS 1.2 que ofereça uma suíte ECDHE com AES-GCM ou ChaCha20-Poly1305 e recusa um que ofereça apenas suítes de cifra DHE ou CBC. Clientes TLS 1.3 não são afetados, nem os demais listeners. No Windows, o listener HTTP também usa os padrões de `ssl` do Python.

### Limitação de logins {: #login-throttling }

Adivinhar senhas não depende do protocolo: a mesma conta pode ser atacada por HTTP, pgwire e Bolt. O contador fica, portanto, na camada de validação de credenciais, não em uma superfície específica, de modo que um bloqueio obtido em qualquer lugar é aplicado em todo lugar.

Ela fica ligada por padrão (cinco falhas em cinco minutos bloqueiam o sujeito por quinze minutos) e é ajustada em `auth.login_throttle`. Um sujeito bloqueado é recusado antes mesmo de a credencial ser examinada, e uma autenticação bem-sucedida apaga o histórico desse sujeito.

A chave é o principal que o protocolo traz. Uma superfície só de bearer não traz principal, então a chave é um digest da própria credencial; o que isso impede é que um token ruim seja reapresentado sem limite. O armazenamento é por processo, então uma implantação com vários workers de API permite até `max_attempts` por worker. A limitação freia as tentativas, não é uma cota distribuída.

### Sondagem de papéis {: #role-probing }

Nomear um papel que o autor da chamada não detém é tratado como um evento de segurança detectado de gravidade alta, em todas as superfícies: a API HTTP, MCP, pgwire, Bolt, Arrow Flight, o serviço Flight do airport e gRPC. Um cliente legítimo nomeia os papéis que lhe foram dados; um que nomeia outro está com defeito ou sondando.

A solicitação é recusada. O autor da chamada recebe apenas "not permitted", nada sobre a existência do papel, e a conexão ou sessão termina onde houver uma: a conexão pgwire, a sessão Bolt, a chamada gRPC, a sessão MCP. A exceção é a API HTTP com qualquer credencial que não seja um token de acesso pessoal: ali o navegador apresenta sua sessão ou o token do seu provedor de identidade, por isso a recusa continua nomeando o papel.

O restante depende da credencial e do transporte:

| Credencial | Transporte | Suspenso |
|---|---|---|
| O token do visitante de um sandbox de demonstração | a API HTTP | nada |
| Token de acesso pessoal | qualquer | o token |
| Token assinado por um provedor de identidade externo | MCP, pgwire, Bolt, Flight, gRPC | o acesso por token do principal à organização |
| Token assinado por um provedor de identidade externo | a API HTTP | nada |
| Uma sessão ou senha que esta implantação verifica | qualquer | nada |
| Uma sessão MCP local (sem bearer) | MCP | nada; o evento vai para o log do operador |

A API HTTP é a exceção porque o navegador apresenta o mesmo token bearer que um cliente de API, de modo que o servidor não consegue distingui-los, e uma aba que ainda nomeia um papel que o usuário perdeu (depois que um administrador mudou seus papéis, ou após uma troca de organização) é rotineira. MCP e os demais transportes nunca são uma sessão de navegador. Lá o evento é recusado, registrado e notificado como qualquer outro; apenas a suspensão é omitida. O token do visitante de um sandbox de demonstração é um token de acesso pessoal, mas é a única credencial da aba do navegador do visitante; por isso, na API HTTP é tratado como uma sessão: recusado e registrado, nunca suspenso.

Um token suspenso é recusado como um revogado. Um principal cujo acesso por token está suspenso é recusado em MCP, pgwire, Bolt, Flight e gRPC nessa organização, e ainda pode entrar na interface. Somente um administrador levanta uma suspensão; nada a levanta por tempo. Equipe → Acesso suspenso lista cada suspensão com o evento que a causou e a levanta (`GET /admin/orgs/{org}/suspensions`, `POST /admin/orgs/{org}/suspensions/lift`).

Cada evento é gravado no registro administrativo da organização (ação `security.role_probe`) com o principal, o identificador da credencial, o endereço do cliente, o transporte, o endpoint ou a ferramenta, o papel nomeado, os papéis detidos, a hora e os identificadores das instruções auditadas mais recentes do principal. O texto delas permanece no log de auditoria de consultas e é lido com o direito `view_governance`.

Os administradores da organização recebem um e-mail onde a implantação envia e-mail. O evento também é enviado como JSON ao webhook de segurança do operador quando `security.webhook_url` está definido. O que sai da organização nomeia o principal, o identificador da credencial, o transporte, o endpoint, o papel nomeado, a hora e a gravidade, com um link para a visão administrativa; não contém nenhuma instrução nem nenhum papel detido. Um aviso que não pode ser entregue é registrado em log e nunca desfaz a recusa nem a suspensão.

### Nomear a organização {: #naming-the-org }

Em multi-tenant, toda requisição nomeia a organização a que se destina. Pertencer a exatamente uma organização não a nomeia: uma requisição que não nomeia nenhuma é recusada, e a recusa diz o que enviar. Cada superfície nomeia uma organização assim:

| Superfície | Como um cliente nomeia a organização |
| ------- | -------------------------- |
| HTTP (interface, REST, GraphQL) | O nome de host próprio da organização, `acme.provisa.dev`, ou o cabeçalho `X-Org-Provisa` no host do plano de controle |
| pgwire | O nome do banco de dados (`psql -d acme`, o campo de banco de dados de uma ferramenta de BI), ou o nome de host próprio da organização discado via TLS |
| Bolt | O nome do banco de dados, `<org>.provisa_<role>` (ou `<org>.provisa_ops_<role>`), ou o nome de host próprio da organização discado via TLS |
| Arrow Flight | `"org"` no ticket |
| gRPC | O cabeçalho de metadados `x-provisa-org` |
| MCP (transporte HTTP) | O nome de host próprio da organização, ou o cabeçalho `X-Org-Provisa` |
| Cliente Python | `org=` em `ProvisaClient`, `connect()` e `adbc_connect()`; `?org=` em uma URL do SQLAlchemy |

Um cliente pgwire que disca um nome de host via TLS o envia no ClientHello do TLS, e o Provisa lê a organização dali. Quando o nome de host e o nome do banco de dados nomeiam ambos uma organização e diferem, a conexão é recusada; nenhum dos dois tem preferência. O nome de banco de dados `provisa`, o padrão, não nomeia nenhuma organização, e uma ferramenta de BI conectada a uma organização mostra
essa organização como seu banco de dados. No Bolt, `SHOW DATABASES` lista um `<org>.provisa_<role>` por organização a que
o usuário pertence; um `provisa_<role>` sozinho é recusado em multi-tenant, e uma sessão permanece na
organização que nomeou primeiro.

Um nome é um pedido, não uma concessão. Ele chega em todo lugar ao mesmo resolvedor, que recusa uma organização da qual o principal autenticado não é membro nem tem o direito entre organizações.

Um token de acesso pessoal é emitido para uma organização e a nomeia ele mesmo. Ele abre só essa organização: uma requisição que nomeia outra é recusada, mesmo quando o dono do token pertence às duas.

Uma implantação single-tenant não tem organização a nomear. Nenhuma superfície lê ali um nome de host, um nome de banco de dados ou um cabeçalho para isso.

## Segredos entre organizações {: #secrets-across-organizations }

Os segredos de uma organização são lidos só por essa organização. No armazenamento próprio do Provisa cada segredo fica sob a sua organização. Em um serviço central (Vault, AWS Secrets Manager, GCP Secret Manager, Azure Key Vault) de uma implantação de muitas organizações, toda leitura é feita dentro do prefixo da organização que lê, e uma referência que sairia dele é recusada. Os prefixos e os passos para mover os segredos existentes para debaixo deles estão em [Segredos](secrets.md#one-organizations-secrets-in-a-central-service).

## Telemetria entre organizações {: #telemetry-across-organizations }

Numa implantação compartilhada por muitas organizações, os sinais operacionais (`"ops"."traces"` e, no motor Trino, as métricas e os logs ao lado) são um único armazenamento onde chega o trabalho de todas as organizações. Cada span registra a organização para a qual foi iniciado, guardada como `tenant_id`, e toda leitura dos sinais responde apenas as linhas da organização que lê, seja qual for o papel. Um span iniciado fora do trabalho de qualquer organização (a inicialização do servidor, por exemplo) não pertence a nenhuma e nenhuma o lê. O administrador da plataforma não tem acesso a dados em nenhuma organização e não lê nenhuma pelo Provisa.

Os sinais operacionais são mantidos indefinidamente nos dois motores, como o log de auditoria: a compactação reescreve os arquivos em que estão guardados e não remove nenhuma de suas linhas. No Trino eles são as tabelas Iceberg do catálogo `otel`. Num motor nativo (DuckDB) o servidor grava os próprios registros de trace como arquivos Parquet na sua pasta de telemetria e o motor os lê com o mesmo nome, `"ops"."traces"`, com a visão de linhagem de atualizações `"ops"."mv_refresh_lineage"` sobre eles; ambos são lidos pela mesma regra por organização.

Os sinais são mantidos em claro no seu armazenamento. Uma carga de trabalho que precise de mais do que um limite por organização dentro de uma implantação roda numa implantação dedicada; uma muito sensível ou regulada é auto-hospedada.

## Trabalho em segundo plano entre organizações {: #background-work-across-organizations }

Um processo que atende muitas organizações executa o trabalho em segundo plano de cada uma como essa organização. O processamento de mudanças de cada organização (o loop de eventos que grava as mudanças das fontes e atualiza as visões sobre elas), suas construções de réplicas e os gatilhos de tabela que disparam pertencem ao seu próprio runtime: uma mudança é processada pela tarefa da sua própria organização, lê sua fonte com o endereço e a credencial dessa organização e grava no armazenamento dessa organização. Cada ambiente de uma organização tem seu próprio slot de replicação lógica do PostgreSQL e sua publicação, nomeados pela organização, pelo ambiente e pela fonte, de modo que duas organizações que dão o mesmo nome a uma fonte num mesmo banco leem cada uma as próprias mudanças.

## Residência de dados {: #data-residency }

Numa implantação com regiões, uma tabela pode nomear uma região como sua casa, e seus dados pessoais são armazenados e processados lá.

- Só a região de casa constrói e atualiza a réplica da tabela. Qualquer outra região lê essa réplica no lugar, com as regras de linha e coluna do leitor aplicadas na região de casa, de modo que só sai dela o que o leitor pode ver.
- Uma região de casa cuja réplica não foi construída, ou cujos armazenamentos não podem ser alcançados, recusa a leitura (`query.home_region_unavailable`). A fonte nunca é lida ao vivo de outra região no lugar.
- Um rascunho só é pré-visualizado onde vive. Uma tabela em rascunho que nomeia uma região é lida para a pré-visualização do seu responsável só nos nós dessa região e recusada em outros lugares; a cópia que a pré-visualização grava é mantida lá para a sua liberação. Uma cópia que qualquer região tenha de uma tabela, rascunho ou publicada, cuja casa agora é outra região é retirada e depois removida.
- Definir, mudar ou remover a região de uma tabela exige o direito `data_residency` para as regiões envolvidas, além de ser dono da tabela pelo seu domínio. Uma mudança pode passar pelo rascunho, de modo que a tabela não é servida em lugar nenhum no intervalo.

Regras de linha e coluna escritas sobre a região do nó que responde (`current_setting('provisa.region')`) e sobre o atributo `region` dos membros decidem o que atravessa entre regiões. [Regiões](regions.md) descreve por completo regiões, a atribuição de casa e essas regras.

## Fortalecimento da implantação {: #deployment-hardening }

### Credenciais dos stores e onde eles escutam {: #store-credentials-and-where-the-stores-listen }

Os stores incluídos não têm credenciais padrão. O armazenamento de modelo PostgreSQL, o Redis, o MinIO, a conta de administrador do Grafana e o segredo compartilhado do cluster Trino recebem cada um um valor gerado para a implantação:

- Os launchers (`provisa start`, os instaladores de desktop e de servidor) os geram uma vez e os mantêm em `~/.provisa/store-credentials.env` (modo 600). Um valor já presente no ambiente é usado como está, e um nó secundário, que usa os stores do primário, se recusa a iniciar sem os do primário.
- Os módulos Terraform os geram com `random_password` e dão os mesmos valores a cada nó. Eles ficam no estado do Terraform, então proteja o estado como protegeria as senhas.
- O chart Helm não define nenhum. Ele exige um Secret que você cria, nomeado por `credentials.existingSecret`, contendo `pg-password`, `source-pg-password` (a senha de `provisa_source`, o login com que as fontes PostgreSQL do chart entram), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` e `trino-shared-secret`.

O Redis exige a sua senha, e a senha do papel PostgreSQL é definida de novo a cada início, de modo que um volume criado antes acompanhe a senha atual da implantação. Os stores, o motor de federação e os serviços de telemetria publicam suas portas em um só endereço, `PROVISA_STORE_BIND_IP`: `127.0.0.1` em um nó isolado, ou o endereço privado do primário quando secundários se conectam a ele. A conta de administrador do Grafana usa a senha gerada; a stack compose deixa visitantes anônimos verem os painéis, e o chart Helm não admite visitante anônimo.

### Criptografia de transporte {: #transport-encryption }

Todo listener que o Provisa termina serve TLS (veja [Versões do TLS](#tls-versions)). Um nó servidor usa o certificado em `PROVISA_TLS_CERT`/`PROVISA_TLS_KEY`, ou gera um autoassinado. O chart Helm serve TLS por padrão (`tls.enabled: true`) a partir do Secret `kubernetes.io/tls` que `tls.secretName` nomeia.

### O PostgreSQL embarcado {: #the-embedded-postgresql }

As camadas desktop e nativa executam o PostgreSQL embarcado. No macOS e no Linux ele escuta em um unix socket dentro do seu diretório de dados (modo 700), que só a conta dona do diretório alcança. Por TCP (Windows, onde escuta em 127.0.0.1), toda conexão deve fornecer uma senha gerada para o diretório de dados e mantida nele (`provisa.password`, modo 600). Ele nunca é iniciado como root.

### O motor de federação (Trino) {: #the-federation-engine-trino }

- **Entre nós.** Um coordenador e seus workers se autenticam mutuamente com o segredo compartilhado gerado da implantação (`internal-communication.shared-secret`). Criptografar o tráfego entre eles é uma opção do operador, desativada por padrão: desativada, o tráfego fica dentro da rede privada ou do cluster da implantação. Ative-a onde um requisito de conformidade ou de zero-trust peça criptografia dentro da implantação. O Trino documenta que ela torna mais lentas as consultas com muito shuffle (joins distribuídos, agregações, funções de janela) de 10% a mais de 100%. Em uma implantação compose é a configuração `engine.trino_internal_tls` (Configurações da implantação → Engine), com a rede do motor e o endereço fixado do coordenador ao lado, e vale a partir do próximo início. Com o chart Helm é o valor `trino.internalTls`; o chart gera a CA e o certificado que os nós usam, mantém-nos entre atualizações e endereça cada nó pelo nome DNS do seu pod. Os motores da plataforma hospedada são coordenadores de nó único, sem tráfego entre nós, e a recusam.
- **Dados em spool.** A execução tolerante a falhas criptografa os dados de exchange que grava em spool com uma chave gerada para cada consulta e descartada quando ela termina (`fault-tolerant-execution.exchange-encryption-enabled=true`, definido explicitamente). O spill legado em disco não é usado.
- **Organizações em um só motor.** Os catálogos de cada organização são dela, nomeados com a organização, e as instruções de cada organização são executadas em seu próprio resource group.
- **Os catálogos, e as credenciais neles, vivem só na memória do motor.** O Provisa cria cada catálogo do Trino em tempo de execução, e cada um guarda as propriedades de conexão da sua fonte, senhas incluídas. Todo motor que o Provisa executa os mantém em memória (`catalog.store=memory`): nenhum catálogo é gravado no disco do motor, e nenhum é montado a partir de um arquivo. Um coordenador que reinicia volta sem catálogos; cada processo do Provisa percebe na sua próxima consulta, e o observador do motor em até um minuto, e recria os catálogos que serve. Uma fonte Kafka com credenciais SASL precisa de um arquivo: o conector Kafka do Trino lê as configurações de cliente apenas de um arquivo, então o Provisa as grava, senha incluída, em `kafka-client/<catalog>.properties`. O arquivo é legível só pelo Trino. Onde o Provisa roda como root, como na pilha de contêineres, ele pertence ao usuário do Trino (modo 0600 num diretório 0700). Onde o Provisa roda como outro usuário ao lado do contêiner do Trino, como numa instalação nativa, ele é dado ao grupo do Trino (modo 0640 num diretório 0750): o grupo é `PROVISA_ENGINE_FILES_GID`, 1000 por padrão, o usuário do Provisa precisa ser membro dele, e uma gravação por um usuário de fora é recusada pelo nome. A chave de cliente de um host de código é gravada da mesma forma, e seus certificados, que são públicos, podem ser lidos por qualquer um (modo 0644). Na pilha de contêineres o diretório é um volume em memória compartilhado pela API e pelo motor. Nos motores da plataforma hospedada é o próprio Secret do Kubernetes do motor, mantido na memória do nó e legível só pelo grupo do Trino (modo 0440). De qualquer forma, o arquivo nunca chega a um disco. Nos motores hospedados uma fonte Kafka deve nomear um registro de esquemas: uma cujas colunas dos tópicos só o modelo declara é recusada pelo nome ao ser salva ou aplicada, pois suas descrições de tabela exigiriam um diretório que não pode ser dado ao motor em execução. Iniciar a pilha remove os arquivos de catálogo e de cliente Kafka que versões anteriores deixaram em disco.

### Fontes em uma implantação compartilhada {: #sources-on-a-shared-deployment }

Em uma implantação que abriga muitas organizações, as fontes de uma organização só podem alcançar endereços públicos: nunca a rede privada da plataforma, onde estão seu armazenamento de modelo, cache e armazenamento de objetos. A verificação se aplica quando uma fonte é salva, pela UI, pela API de administração ou por uma aplicação de configuração, e de novo a cada conexão e a cada redirecionamento HTTP. As fontes de um sandbox de demonstração são ainda presas ao endereço em que foram verificadas. A organização da própria implantação, cujas fontes o operador configura, não é restringida.

## Criptografia em repouso e as chaves da própria organização {: #encryption-at-rest-and-the-organizations-own-keys }

A criptografia sob uma chave da própria organização está disponível e fica desativada até que a organização a ative. Nada é criptografado sob uma chave da organização a menos que um administrador da organização crie uma.

**A chave de criptografia da organização** envolve os segredos da organização, suas colunas criptografadas e o texto de suas consultas de auditoria. Um administrador da organização a cria em **Admin → Org Secrets → Org Key**, ou com `PUT /admin/org-encryption`: sem corpo o Provisa gera a chave, que nunca é exibida, e um corpo `key_b64` fornece 32 bytes seus. `GET /admin/org-encryption` informa só a sua impressão digital. Sem uma chave da organização, os dados da organização são envolvidos pela chave da implantação (`encryption.provider` em `provisa.yaml`). Uma implantação que não configura nenhum provedor de criptografia guarda colunas criptografadas e texto de consultas de auditoria sem criptografia; segredos nunca são guardados em texto claro (veja [Segredos](secrets.md#provisas-built-in-store)).

**A pasta da organização** guarda seus arquivos enviados e aterrissados, os arquivos de spill do seu motor e seus arquivos temporários. Um administrador da organização ativa a criptografia dela em **Admin → Org Secrets → File folder encryption**, ou com `PUT /admin/org-files` (`{"encrypted": true, "key_reference": "${secret:NAME}"}`). `POST /admin/org-files/generate-key` responde uma só vez com uma nova chave de 256 bits, para ser guardada no cofre. A chave fica no cofre da própria organização (AWS Secrets Manager, GCP Secret Manager, Azure Key Vault ou HashiCorp Vault): o Provisa guarda só a referência, e o gocryptfs mantém os arquivos da pasta criptografados em disco sob a chave. Isso exige FUSE, portanto um host Linux ou contêiner com `/dev/fuse`; no macOS a configuração é recusada.

Em uma implantação auto-hospedada, que normalmente executa uma organização em motores próprios, ativar as duas criptografa os segredos, arquivos, arquivos de spill e arquivos temporários dessa organização sob as suas chaves:

- O motor DuckDB que uma organização executa faz spill na pasta da organização.
- As linhas que um row filter busca e o código enviado são preparados (staged) na pasta da organização.
- A execução tolerante a falhas do Trino criptografa os dados de exchange em spool com uma chave gerada para cada consulta e descartada quando ela termina (`fault-tolerant-execution.exchange-encryption-enabled=true`). O Provisa não ativa o spill legado do Trino em disco.
- O Trino mantém os catálogos da organização, com suas credenciais, em memória e não grava nenhum em disco (`catalog.store=memory`); as configurações de cliente SASL de uma fonte Kafka ficam num arquivo que só o Trino lê, pelo seu usuário ou pelo seu grupo, em memória na pilha de contêineres (veja [O motor de federação](#the-federation-engine-trino)).
- Um motor de federação PostgreSQL grava seus arquivos temporários onde aquele servidor PostgreSQL os guarda, sob a criptografia de armazenamento do próprio servidor, não na pasta da organização.

### Plataformas hospedadas compartilhadas e dedicadas {: #shared-and-dedicated-hosted-platforms }

A plataforma hospedada compartilhada isola as organizações logicamente. Uma implantação atende a todas, e os dados de cada organização continuam seus por meio da governança, de seus próprios schemas, catálogos e resource groups no motor, de suas chaves, de chaves por consulta para dados de motor em spool e da recusa de suas fontes nos endereços privados da plataforma. É recomendada para experimentação e pequenas empresas. Uma plataforma hospedada dedicada é fisicamente separada: máquinas, rede e stores próprios, atendendo a um só cliente. Para cargas de trabalho muito sensíveis ou reguladas, auto-hospede o Provisa dentro do seu próprio perímetro, onde seus próprios operadores detêm cada chave e cada host. As plataformas hospedadas não têm um relatório SOC 2. Se você precisa de SOC 2, recomendamos a auto-hospedagem.

### Python no navegador {: #python-in-the-browser }

As abas Python e Notebook do Explore executam Python no navegador do visitante. Cada leitura que fazem vai ao servidor como o usuário conectado, com seu papel ativo, sua organização e seu ambiente, e é governada exatamente como a mesma instrução de qualquer outro cliente.

## Modo de alta segurança {: #high-security-mode }

`security.mode: high` em `provisa.yaml` afirma uma garantia: o backend do Provisa nunca manipula dados em texto puro. Toda coluna que importa é cifrada na fonte, e só um cliente que tem a chave de decifração pode lê-la. Essa garantia tem consequências que uma implantação precisa planejar.

**O que o modo faz:**

- **Os endpoints de dados exigem prova de decifração no cliente.** Tudo sob `/data/` retorna 403 a menos que o chamador apresente o cabeçalho `X-Provisa-KMS-Key`, a marca de um cliente JDBC ou Python configurado para decifrar localmente. Um navegador ou um consumidor REST em texto puro não traz essa chave e é recusado. O controle é uma negação por padrão sobre a árvore inteira: uma rota adicionada amanhã fica protegida no dia em que é lançada, e uma exceção precisa ser justificada.
- **Os endpoints de metadados de esquema continuam abertos.** `/data/sdl`, `/data/introspection`, `/data/schema-version`, `/data/domains`, `/data/proto` e `/data/compile` não retornam dados de linha, e um cliente precisa ler o esquema (incluindo quais campos são `@encrypted`) antes de poder se conectar.
- **gRPC e Arrow Flight continuam servindo, com a mesma prova.** São os transportes que os clientes que cifram realmente usam; fechá-los deixaria uma implantação de alta segurança sem protocolo de transmissão. Uma chamada de dados em qualquer um deles precisa levar a mesma chave KMS como metadados de chamada.
- **pgwire, Bolt e MCP não iniciam.** Nenhum dos três tem um handshake por conexão capaz de levar um contexto de decifração: um conjunto de linhas do pgwire e um resultado Cypher trafegam em texto puro, e uma chamada de ferramenta MCP entrega seus resultados a um modelo como texto. Uma porta configurada para qualquer um deles é recusada na inicialização em vez de servida.
- **A proteção de relacionamentos não pode ser contornada.** `ignore_relationships` e `relationship_guard: false` são ambos ignorados; veja [Governança de relacionamentos](#relationship-governance-v002).

**Verificar se uma implantação está no modo:** o log de inicialização o nomeia, uma requisição `/data/sql` sem chave KMS responde 403 com uma mensagem que nomeia o modo de alta segurança, e as portas do pgwire, Bolt e MCP não estão escutando.

## Hook de aprovação ABAC {: #abac-approval-hook }

Um hook de política externo opcional que dispara antes da execução da consulta. Quando configurado, o Provisa chama o seu motor de políticas com a identidade do usuário, as funções, as tabelas, as colunas e a operação. A resposta determina se a consulta prossegue. Um comando registrado com **Requer aprovação** é submetido ao mesmo hook antes de cada chamada; veja [Chamadas de comandos](#command-calls).

### Escopo {: #scoping }

O hook só dispara quando uma consulta toca uma tabela ou fonte incluída, então qualquer outra consulta roda sem custo extra.

| Configuração | Efeito |
| -------- | -------- |
| `auth.approval_hook.scope: all` | Cada tabela registrada aciona o hook |
| `sources[].approval_hook: true` | Todas as tabelas dessa fonte disparam o hook |
| `tables[].approval_hook: true` | Essa tabela dispara o hook |

O sinalizador de uma tabela ou de uma fonte também é definido na UI de administração, como **Requer aprovação**:

- Para uma tabela, na seção **API** do seu formulário. Exige `table_registration`.
- Para uma fonte, na seção **Governança** do seu formulário. Exige `source_registration`.

O formulário da tabela informa quando o sinalizador da sua fonte ou `scope: all` já cobre a tabela. Os dois formulários informam quando nenhum hook está configurado. Um sinalizador definido antes disso é mantido e passa a valer assim que um hook é configurado. O hook em si é definido apenas na configuração.

Um sinalizador salvo entra em vigor imediatamente, como uma configuração aplicada, e fica registrado no histórico de alterações. Na API de administração, ele é `approvalHook` em `tables`, `sources`, `updateTable`, `createSource`, `updateSource` e `updateSourceAllowedDomains`; veja [Admin GraphQL](admin-graphql.md). Um salvamento que o omite mantém o sinalizador armazenado, e null é recusado.

Uma tabela coberta aciona o hook em todos os protocolos, para leituras e gravações, e quando é lida por meio de uma view. Para as linhas enviadas a `POST /data/ingest/{source}/{table}`, pergunta-se antes de gravar qualquer uma. Para uma instrução que não lê nenhuma tabela registrada, como `SELECT 1`, não se pergunta.

Para `CREATE TABLE … AS SELECT`, pergunta-se uma vez, como `mutation`, antes de sua consulta ser executada. `tables` lista as tabelas que a consulta lê pelo id, e a nova tabela como `source.schema.table`, pois ela ainda não tem id. A nova tabela é coberta pelo sinalizador da sua fonte ou por `scope: all`, então se pergunta pela instrução mesmo que sua consulta não leia nenhuma tabela. Um filtro que precise valer na nova tabela faz a instrução ser recusada; um filtro que nomeia uma tabela lida pela consulta vale nessa tabela.

Enquanto um hook estiver definido, nada do que o Provisa guarda é respondido sem perguntar, a menos que você ative as [aprovações lembradas](#remembered-approvals). A repetição de uma instrução preparada é perguntada de novo, assim como uma solicitação cuja resposta está no cache de respostas. Em um ambiente cujas mutações são Reversible, uma mutação é perguntada uma vez, como `mutation`. A leitura das linhas que ela mudaria faz parte dela, leva o mesmo filtro adicionado e não é perguntada de novo.

A construção de uma exibição materializada sobre uma tabela coberta é perguntada como `build`. Sua política deve permitir `build`. Se ela negar as operações que não conhece, essas exibições deixam de ser atualizadas e são lidas por meio de suas definições.

### Protocolos {: #protocols }

Três transportes são suportados:

| Tipo | Caso de uso | Campo de configuração |
| ------ | ---------- | ------------- |
| `webhook` | Qualquer serviço de política com HTTP (OPA, próprio) | `url` |
| `unix_socket` | OPA ou sidecar de política na mesma máquina | `socket_path` + `url` |
| `grpc` | Serviço de política co-localizado de alto throughput | `url` (host:port) |

O transporte gRPC usa o contrato `provisa.auth.ApprovalService` definido em `provisa/auth/approval.proto`. Implemente este serviço no seu motor de políticas:

```proto
service ApprovalService {
  rpc Evaluate (ApprovalRequest) returns (ApprovalResponse);
}

message ApprovalRequest {
  string user = 1;
  repeated string roles = 2;
  repeated string tables = 3;
  repeated string columns = 4;
  string operation = 5;
  map<string, string> session_vars = 6;
  string command = 7;         // a command call's name; empty for a query
  string arguments_json = 8;  // a command call's arguments as a JSON object
}

message ApprovalResponse {
  bool approved = 1;
  string reason = 2;
  string additional_filter = 3;  // a condition on the rows; empty for none
}
```

O canal gRPC é persistente: um canal por instância do Provisa, reutilizado em todas as chamadas a esse endpoint do hook.

#### Manter a conexão aberta {: #keeping-the-connection-open }

Cada pergunta enviada por `webhook` ou `unix_socket` leva um novo id aleatório no cabeçalho `X-Provisa-Question-Id`. Devolva-o no mesmo cabeçalho da resposta, e o Provisa mantém a conexão para perguntas posteriores em vez de abrir uma a cada vez. Para um serviço Flask, em que `is_allowed` é a sua política:

```python
@app.post("/evaluate")
def evaluate():
    return {"approved": is_allowed(request.json)}, {"X-Provisa-Question-Id": request.headers["X-Provisa-Question-Id"]}
```

Devolver o cabeçalho é opcional:

| O `X-Provisa-Question-Id` da resposta | Efeito |
| -------- | -------- |
| O id da pergunta | A resposta é usada, e a conexão é mantida |
| Ausente | A resposta é usada, e a conexão é fechada |
| Qualquer outro id, em uma conexão mantida | A resposta não é usada, a conexão é fechada, e o Provisa faz a pergunta de novo em uma nova conexão |
| Qualquer outro id, em uma nova conexão | A resposta não é usada, e a política `fallback` se aplica |

Devolva o id em todas as respostas ou em nenhuma, uma vez e sem alterações: uma resposta que o repete, ou muda suas maiúsculas e minúsculas, não nomeia a pergunta. Uma resposta sem ele em uma conexão mantida não é usada, e o Provisa faz a pergunta de novo em uma nova conexão. Ele também pergunta de novo quando o serviço fechou uma conexão mantida antes de responder, então seu serviço pode ver a mesma pergunta duas vezes.

Uma conexão mantida deixa de ser usada depois de 30 segundos sem perguntas, ou quando completa 60 segundos. Uma mudança no endereço ou no certificado do serviço é percebida dentro desse tempo. As autoridades de certificação em que o Provisa confia são lidas uma vez, então reinicie o Provisa depois de alterá-las.

### Requisição / resposta {: #request-response }

Os três transportes levam o mesmo payload:

| Campo | Tipo | Descrição |
| ------- | ------ | ------------- |
| `user` | string | O usuário autenticado; `anonymous` onde nenhum login está configurado (pgwire e Bolt informam o nome que o cliente enviou), ou um leitor de sistema nomeado para o trabalho do próprio servidor. Nunca vazio. Veja [Em nome de quem se pergunta](#who-is-asked-as) |
| `roles` | string[] | A função do Provisa com que a solicitação age |
| `tables` | string[] | IDs das tabelas que a consulta lê ou grava, incluindo tabelas por trás de uma view e as tabelas das quais a tabela hub, de valores, de vínculos ou de arestas de uma entidade obtém seus valores |
| `columns` | string[] | Nomes registrados das colunas que a consulta lê ou grava, incluindo as usadas apenas em um filtro ou uma ordenação |
| `operation` | string | `"query"`, `"mutation"`, `"build"` para a construção de uma exibição materializada, ou `"command"` para uma chamada de comando |
| `command` | string | O nome do comando em uma chamada de comando; vazio em uma consulta |
| `arguments` | object | Os argumentos com que um comando é chamado; vazio em uma consulta |

Os transportes webhook e Unix socket trocam JSON, com `command` e `arguments` como chaves. No gRPC, os argumentos viajam como o texto JSON `arguments_json`. A resposta deve incluir `approved` e pode incluir `reason` (string) e `additional_filter` (string). Apenas o booleano JSON `true` aprova. Qualquer outro valor, como `"true"` ou `1`, é uma negação que diz isso, seja qual for o valor de `fallback`. Um corpo que não é um objeto JSON também é uma negação.

Uma consulta negada é recusada com 403 e o código `data.approval_denied`. O motivo está na mensagem.

### Em nome de quem se pergunta {: #who-is-asked-as }

Muitas vezes as linhas são lidas depois que a solicitação que as queria terminou. `user` é então a pessoa para quem a leitura é feita:

- Cada sondagem de uma consulta ao vivo pergunta em nome do seu assinante. Uma pessoa que sua política nega depois de assinar não recebe mais linhas. Cada sondagem também aparece no log de auditoria de consultas em nome dessa pessoa.
- Uma mutação mantida em um ambiente Reversible pergunta em nome da pessoa que a enviou.
- O trabalho que uma solicitação deixa rodando em segundo plano, como uma execução de descoberta, pergunta em nome da pessoa que o iniciou.
- Um gatilho agendado pergunta como `scheduler:<trigger id>`, e o relacionamento agendado verifica como `scheduler:relationships:kind_checks`.

Uma leitura feita para nenhuma pessoa é perguntada sob um nome fixo, que sua política pode permitir ou negar:

| `user` | O que é lido |
| -------- | -------- |
| `system:view-refresh` | As linhas que uma exibição materializada armazena, para todos os leitores. Isso vale mesmo quando a solicitação de uma pessoa iniciou a atualização |
| `system:build-check` | O que uma verificação das linhas de uma construção pergunta ao serviço de qualidade de dados do Provisa |
| `system:live-output` | Linhas que uma consulta ao vivo envia a um tópico Kafka configurado |
| `system:profiler` | A execução agendada de uma fonte Data Profiler |
| `system:fake-checks` | As verificações agendadas do que os valores fictícios revelam |
| `system:model-build` | O que uma construção do modelo mede para colunas mascaradas com valores fictícios |
| `system:metadata-export` | Resultados de qualidade de dados que uma publicação agendada envia a um catálogo de dados |
| `system:demo-data` | Os perfis e as linhas geradas de uma demo |
| `system:startup` | A leitura que um worker faz antes de se declarar pronto |

Uma política que permite apenas os usuários que conhece deve permitir esses nomes, ou o trabalho para onde o hook cobre uma tabela. Um login cujo nome de usuário é igual a um desses nomes é julgado como esse nome, então não emita um nome de usuário assim.

O Provisa nunca pergunta com um `user` vazio. Uma leitura que não nomeia nem uma pessoa nem um leitor de sistema é recusada e registrada como erro, mesmo que `fallback` seja `allow`.

### Filtros adicionados {: #added-filters }

`additional_filter` é uma condição SQL sobre uma linha, como `region = 'east'`. Omita-a, ou envie `null`, para não adicionar nenhuma.

A condição vale em cada tabela coberta que a instrução lê ou grava, em cada ramo, subconsulta e view, e limita quais linhas uma gravação pode tocar. Cada parte unida por `AND` é aplicada separadamente. Para aplicar uma parte a uma única tabela, qualifique suas colunas com o nome registrado da tabela, com ou sem o domínio: `orders.region = 'east'` ou `sales.orders.region = 'east'`. Um alias que a instrução dá a uma tabela não é um nome que o filtro possa usar.

Uma tabela em uma subconsulta do filtro é sempre a tabela registrada com esse nome. Uma CTE ou tabela temporária a que quem chama dá o mesmo nome nunca é lida no lugar dela. Escreva o domínio, como em `sales.payments`, quando dois domínios tiverem uma tabela com o mesmo nome.

A solicitação é recusada quando o filtro não pode valer:

- Falta a uma tabela coberta na instrução uma coluna que o filtro lê, e o filtro não nomeia sua tabela. Com `scope: all`, uma view também é uma tabela coberta.
- O filtro nomeia uma tabela que a instrução não lê.
- Uma tabela coberta é lida por meio de uma view respondida a partir de suas próprias linhas armazenadas: uma view bitemporal, uma view de uma transformação de coluna ou de um comando de código, ou uma cópia mantida por outra região. Isso vale mesmo que a instrução também leia a tabela diretamente.
- Os valores de uma tabela coberta são lidos da tabela hub, de valores, de vínculos ou de arestas de uma entidade, ou nas páginas de entidades de um steward (pares vetados, blocos grandes demais, conflitos de alias, sugestões de alias, explicações de nomes).
- O filtro não é uma condição: uma instrução, várias instruções, um valor, um agregado ou uma condição com um parâmetro como `$1`.
- Uma subconsulta no filtro lê um nome que nenhuma tabela registrada tem, ou que mais de uma tem.
- Uma subconsulta no filtro lê a linha de fora dela. `id IN (SELECT order_id FROM sales.payments)` funciona; `EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = orders.id)` não.
- A solicitação é um `build`, cujas linhas são armazenadas para todos os leitores, ou um `command`.

### Chamadas de comandos {: #command-calls }

Um comando com `requires_approval` definido (a chave **Requer aprovação** no formulário do comando) vai ao hook antes de cada chamada, em toda superfície. Ele só executa se o hook aprovar. A requisição leva `operation: "command"`, o nome do comando e seus argumentos; `tables` e `columns` ficam vazios.

```json
{
  "user": "dana@example.com",
  "roles": ["analyst"],
  "tables": [],
  "columns": [],
  "operation": "command",
  "command": "create_issue",
  "arguments": {"input": {"title": "Crash on save"}}
}
```

Duas recusas, ambas 403:

- `functions.approval_unavailable`: nenhum hook está configurado. Diferente de uma consulta, um comando que precisa de aprovação nunca passa sem um.
- `functions.approval_denied`: o hook não aprovou, ou adicionou um filtro, que um comando não pode levar. O motivo está na mensagem.

### Aprovações lembradas {: #remembered-approvals }

Você pode fazer o Provisa lembrar as respostas do serviço por pouco tempo, para que a mesma consulta da mesma pessoa não seja perguntada de novo dentro desse tempo. Vem desativado por padrão. Ative-o em **Admin > Security > Approval Hook**, onde começa em 5 segundos.

O tempo é a configuração `auth.approval_hook.remember_s`, em segundos inteiros. Em 0 está desativado; pode ser definido de 1 a 60. Ela também está no cartão Segurança da página de configurações. Para uma implantação sem valor salvo, defina a variável de ambiente `PROVISA_APPROVAL_HOOK_REMEMBER_S` ou coloque `remember_s` no bloco do hook. Um valor salvo prevalece sobre a variável de ambiente, que prevalece sobre o arquivo de configuração.

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    remember_s: 5       # 0 (the default) asks the service for every query
```

Uma alteração salva não exige reinicialização. O processo do servidor que a salva passa a usá-la na consulta seguinte, e os outros a recebem em poucos segundos.

Com isto ativado, o seu serviço de aprovação deixa de ver cada consulta, e uma alteração que você fizer no serviço leva até `remember_s` segundos para ter efeito. A página diz isso ao lado da configuração.

O que é lembrado, e para quê:

- Uma resposta só é usada de novo para uma pergunta que coincide em tudo o que é enviado ao serviço: `user`, `roles`, `tables`, `columns`, `operation` e os valores de sessão. Para outra coluna ou outra pessoa, pergunta-se.
- Só as consultas são lembradas. Uma mutação, um `build` e uma chamada de comando são perguntados todas as vezes.
- Uma negação é lembrada pelo mesmo tempo que uma aprovação.
- O `additional_filter` de uma aprovação é lembrado com ela e aplicado sempre que a aprovação é usada.
- Uma resposta que o serviço não deu nunca é lembrada: a resposta de `fallback` para um serviço fora do ar, lento demais ou atrás de um circuit breaker aberto vale só para aquela solicitação.
- As respostas ficam na memória de cada processo do Provisa. Uma alteração na configuração do hook começa sem nenhuma lembrada, assim como uma alteração em `remember_s`.

O log de auditoria de consultas diz quando uma instrução foi liberada, ou recusada, com base numa resposta lembrada: a sua coluna `enforced` tem `"approval": "remembered"`.

### Timeout e fallback {: #timeout-and-fallback }

```yaml
auth:
  approval_hook:
    type: grpc          # webhook | grpc | unix_socket
    url: "localhost:50051"
    timeout_ms: 500     # default 500
    fallback: deny      # allow | deny — applied on timeout or error
    scope: ""           # "" = use per-table/per-source flags; "all" = every registered table
```

Em caso de tempo esgotado ou erro de transporte, a política `fallback` se aplica. O tempo limite padrão é de 500 ms, então um hook que demora mais para responder não respondeu. Com `fallback: allow`, essa solicitação então é executada como se o hook a tivesse aprovado, sem filtro adicionado, mesmo que o hook a tivesse negado. Defina `timeout_ms` acima da resposta mais lenta que você espera, ou mantenha `fallback: deny`.

Uma solicitação também tem seu próprio limite de tempo, definido para o protocolo por onde chegou. Se ele passar antes de o hook responder, a solicitação termina com o seu tempo esgotado: a resposta atrasada não é usada, nem a política `fallback`.

Um circuit breaker evita que um endpoint de hook lento segure todas as solicitações. Ele abre depois de 5 falhas consecutivas, e a política `fallback` responde enquanto ele está aberto. Depois de 30 segundos, uma chamada passa como teste: se tiver sucesso, o breaker fecha, e se falhar, o breaker abre por mais 30 segundos.

### Exemplo de configuração {: #configuration-example }

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    timeout_ms: 300
    fallback: deny

sources:
  - id: analytics_pg
    approval_hook: true   # all tables on this source require hook approval

tables:
  - id: salary_data
    approval_hook: true   # this table always requires hook approval
```

## Segredos {: #secrets }

As credenciais usam a sintaxe `${env:VAR_NAME}`, resolvida em tempo de execução. Senhas nunca são armazenadas no banco de dados de configuração.

Para o serviço completo de segredos (cofres, sintaxe de referência e provedores) veja [Segredos](secrets.md).
