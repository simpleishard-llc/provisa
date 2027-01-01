# Cypher sobre os seus dados relacionais {: #cypher-over-your-relational-data }

**As suas tabelas já são um grafo.** Uma linha é um nó. Uma chave estrangeira ou uma tabela de junção é um relacionamento. O Provisa permite consultá-las com Cypher onde elas estão, sem nada para copiar e sem banco de grafos para carregar.

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## Como as tabelas viram um grafo {: #how-tables-become-a-graph }

| No seu modelo | No Cypher |
|---|---|
| Tabela | Rótulo |
| Linha | Nó |
| Coluna | Propriedade do nó |
| Chave estrangeira com valor | Um relacionamento sem propriedades |
| Linha de junção | Um relacionamento |
| As outras colunas da junção | Propriedades do relacionamento |
| A coluna de tipo da junção, se houver uma | O tipo desse relacionamento |

Você vê só o que o seu papel pode ver. Regras de linha e máscaras se aplicam a uma consulta Cypher como ao SQL, e um relacionamento com uma tabela que o seu papel não pode ler não corresponde a nada.

Na leitura, uma chave estrangeira funciona exatamente como uma tabela de junção. Ela guarda menos: cada linha aponta para no máximo uma outra linha, e a ligação não tem propriedades.

## Use o que você já conhece {: #use-what-you-know }

O Provisa passa em 3.570 dos 3.880 casos da suíte de testes padrão do openCypher e não falha em nenhum. Os outros 310 são pulados de propósito, e a [página de conformidade](conformance/cypher.md) dá o motivo de cada um.

O Neo4j Browser e os drivers do Neo4j se conectam [por Bolt](#connect). Estas bibliotecas estão incluídas:

- **Algoritmos de grafo.** 22 da biblioteca Graph Data Science do Neo4j rodam com os seus nomes do Neo4j, entre eles PageRank e Louvain. Veja [Análise de grafos](#graph-analytics).
- **APOC.** Você tem as chamadas que as pessoas usam comumente para consultar um esquema, seguir caminhos e trabalhar com texto, listas e datas. [O conjunto APOC que acompanha o Provisa](commands.md#the-apoc-set-provisa-ships) nomeia cada uma.

Algumas coisas diferem do Neo4j. Um rótulo que o modelo não tem é recusado, para que um erro de digitação não passe por uma resposta vazia. Os horários são guardados com precisão de microssegundos.

---

## Conectar {: #connect }

O Cypher chega aos seus dados de três maneiras, todas sob a mesma governança.

**HTTP.** Envie `POST /data/cypher` com um corpo JSON: `{"query": "...", "variables": {...}}`. Uma leitura retorna linhas tipadas, e uma gravação retorna `affected_rows` com as contagens do que criou, definiu e excluiu. Nós, relacionamentos e caminhos em um `RETURN` voltam como JSON:

| Valor | Campos |
|---|---|
| Nó | `id`, `label`, `tableLabel`, `properties` |
| Relacionamento | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| Caminho | `nodes`, `edges` |

**Bolt.** O Neo4j Browser, o Bloom e os drivers Bolt se conectam ao Provisa como a um servidor Neo4j. Defina `PROVISA_BOLT_PORT` com um valor diferente de zero para iniciá-lo; ele vem desativado por padrão. Para TLS, defina `PROVISA_BOLT_CERT` e `PROVISA_BOLT_KEY`.

Conecte-se com `bolt://` ou `neo4j://`, ou com `bolt+s://` ou `neo4j+s://` sobre TLS. Um driver `neo4j://` pergunta quais servidores usar, e o Provisa responde com o endereço a que o driver se conectou, então um proxy ou uma porta de contêiner mapeada funciona. Um cliente que não envia endereço recebe `PROVISA_HOSTNAME` (`server.hostname`) e a porta do Bolt. Se isso não estiver definido, a requisição falha e nomeia a configuração.

Você entra no Bolt com o seu usuário do Provisa, e o banco de dados que escolhe é o seu papel. `SHOW DATABASES` lista `provisa_<role>`, que contém os seus domínios de negócio, e `provisa_ops_<role>`, que acrescenta os domínios de sistema. Troque com `:use`.

**Arrow Flight.** O Flight envia o resultado como lotes de registros Arrow. Use-o para levar um resultado grande a um data frame ou a um arquivo. Veja [Exportar resultados Cypher grandes com Arrow Flight](cypher-over-flight.md).

Sobre HTTP e Bolt, um comando registrado é um procedimento: `CALL command(args) YIELD col1, col2`. Argumentos posicionais preenchem em ordem os argumentos declarados do comando. Veja [Comandos](commands.md).

---

## Ler {: #read }

### Cláusulas {: #clauses }

| Cláusula | Notas |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | Padrões de nós e relacionamentos com rótulos, variáveis e propriedades inline |
| `WHERE` | Depois de `MATCH`, `OPTIONAL MATCH` ou `WITH` |
| `RETURN`, `RETURN DISTINCT` | `*`, propriedades, expressões e aliases |
| `WITH` | Leva valores para a parte seguinte da consulta, com os seus próprios `WHERE`, `ORDER BY`, `SKIP` e `LIMIT` |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` ou `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | Transforma uma lista em linhas |
| `CALL { … }` | Uma subconsulta. Comece-a com `WITH x` para usar uma variável da consulta externa, e ela roda uma vez para cada linha |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | O que o grafo do seu papel contém |

### Padrões {: #patterns }

| Padrão | Corresponde a |
|---|---|
| `(n)` | Todo nó que o seu papel pode ver |
| `(n:Label)`, `(n:Domain:Label)` | As linhas de uma tabela. Acrescente o domínio quando dois domínios têm um nome de tabela em comum |
| `(n:Domain)` | As linhas de todas as tabelas de um domínio |
| `(n:A\|B)` | Nós com qualquer um dos dois rótulos |
| `(n:Label {prop: value})` | Nós com esse valor de propriedade |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | Um relacionamento, na direção em que a seta aponta |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | Um relacionamento de qualquer tipo, em uma direção ou em qualquer uma |
| `(a)-[:TYPE*1..5]->(b)` | Um caminho de um a cinco relacionamentos |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | Um caminho sem limite superior, até a profundidade máxima (veja [Limites](#limits)) |
| `shortestPath(…)`, `allShortestPaths(…)` | Para cada par de pontas, um caminho mais curto, ou todos os desse comprimento (veja [Limites](#limits)). As duas pontas precisam de um rótulo |

Você pode testar um rótulo em uma expressão com `n:Label` ou `n IS :Label`.

### Expressões {: #expressions }

A gramática de expressões é a do openCypher. Você pode usar parâmetros (`$name`, e o mais antigo `{name}`), aritmética, comparação, `IN`, `STARTS WITH`, `ENDS WITH`, `CONTAINS`, `=~` para expressões regulares, `IS NULL`, `CASE`, e `AND`, `OR`, `XOR` e `NOT`. Listas e mapas podem ser escritos, indexados e fatiados.

| Forma | Exemplo |
|---|---|
| Subconsultas | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| Projeção de mapa | `n { .name, .* , extra: expr }` |
| Compreensão de lista | `[x IN list WHERE x > 1 \| x * 2]` |
| Compreensão de padrão | `[(a)-[:R]->(b) \| b.name]` |
| Quantificadores | `any`, `all`, `none`, `single`, como em `any(x IN list WHERE x > 1)` |
| Redução | `reduce(total = 0, x IN list \| total + x)` |

Um `RETURN` ou `WITH` que contém uma agregação agrupa pelos seus demais itens.

### Funções {: #functions }

| Tipo | Funções |
|---|---|
| Agregação | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| Grafo | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| Lista | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| String | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| Conversão | `toString`, `toInteger`, `toFloat`, `toBoolean`, cada uma com uma forma `OrNull`, e `valueType` |
| Matemática | `abs`, `ceil`, `floor`, `round`, `sign`, `sqrt`, `exp`, `log`, `log10`, `log2`, `rand`, `isNaN`, `e`, `pi` e as funções trigonométricas |
| Data e hora | `date`, `datetime`, `localdatetime`, `time`, `localtime`, `duration`, `timestamp`, `date.truncate` e as suas irmãs, `duration.between`, `duration.inMonths`, `duration.inDays`, `duration.inSeconds`, `datetime.fromEpoch`, `datetime.fromEpochMillis` |
| Outras | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` é o logaritmo natural. `substring` conta a partir de 0. Uma função que o Cypher não tem é recusada, mesmo quando o motor subjacente tem uma com esse nome.

### Nomes e chaves {: #names-and-keys }

A propriedade de um nó é o nome publicado da sua coluna: o alias quando a coluna tem um, senão o nome pelo qual o GraphQL e o SQL a leem. O mesmo nome funciona em todas as cláusulas.

Ler um nome que não é uma propriedade do rótulo dá null, como no Neo4j. Uma coluna que o seu papel não pode ver é lida da mesma forma, sem sinal de que existe. Gravar uma é recusado com `<Label> has no property <name>`.

Todo nó tem uma propriedade embutida, `_id`, que é a sua chave. Para uma chave composta ela é a identidade do nó, `Label|v1|v2`, com cada coluna da chave na ordem da chave e todo `|` ou `\` em um valor escapado com um `\`. Você pode usar `_id` em `WHERE`, `RETURN` e `ORDER BY`.

`id(n)` é outra coisa: um inteiro permanente que nenhum outro nó compartilha, seja qual for o rótulo. O Bolt envia o mesmo número, e um algoritmo de grafo o responde como `nodeId`. `elementId(n)` é esse id como texto.

Uma coluna que contém um objeto é um mapa, então `RETURN n.address` dá um mapa. Um campo GraphQL que aponta para um tipo registrado é um relacionamento, e você chega a ele seguindo-o.

### Pesquisar texto {: #search-text }

Um rótulo pode ser pesquisado por texto quando a sua tabela tem colunas com a tag `natural_language` que o seu papel lê sem máscara. `SHOW INDEXES` lista cada índice pelo nome. Um índice de nós é o rótulo com o seu domínio, unidos por `_`, e depois `_fulltext`; os relacionamentos de uma junção têm um chamado `<TYPE>_rel_fulltext`.

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

A string de pesquisa é escrita como o Lucene a escreve: `+` exige uma palavra e `-` exclui uma. As linhas são classificadas por significado além de por palavra-chave, as melhores primeiro. `db.index.fulltext.queryRelationships` faz o mesmo para relacionamentos e produz `relationship` e `score`. Os dois aceitam `skip` e `limit`.

---

## Gravar {: #write }

Uma gravação Cypher vai para um de dois lugares. Mudanças nas linhas do seu modelo são salvas na fonte. Todo o resto é mantido na sua [sessão de grafo](#graph-session), onde só você o vê.

| Você escreve | Para onde vai |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`, um rótulo que nomeia uma tabela | Uma linha nova na fonte |
| `CREATE (n:Note {text: 'call back'})`, um rótulo que o modelo não tem | A sua sessão |
| `SET n.name = 'Ada'`, uma coluna da tabela do nó | A fonte |
| `SET n.score = 7`, uma propriedade que a tabela não tem | A sua sessão, mantida ao lado do nó |
| `SET n:Vip` | A sua sessão, como marca no nó |
| `CREATE (a)-[:TYPE]->(b)`, um tipo armazenado em uma tabela de junção, entre dois nós do modelo | Uma linha de junção nova |
| `CREATE (a)-[:NOTED]->(b)`, um tipo que o modelo não tem | A sua sessão |

Uma mesma instrução pode fazer as duas coisas. Em `CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})`, o cliente é uma linha na fonte e o resto fica na sua sessão.

### Gravar nas suas tabelas {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

Você precisa do direito `write` e de uma concessão para a operação que cubra as colunas que grava. Regras de linha e máscaras se aplicam como a qualquer outra gravação, e a fonte precisa aceitar gravações: uma somente leitura as recusa.

Relacionamentos e exclusões têm regras próprias:

- Um relacionamento armazenado em uma tabela de junção pode ser criado, alterado e excluído. A gravação vai para a linha de junção e é governada como uma gravação nessa tabela.
- Um relacionamento que vem de uma chave estrangeira só pode ser lido. Para mudá-lo, defina a coluna de chave no nó que a contém.
- `DETACH DELETE` exclui a linha e as linhas de junção que a ligam a outras. É recusado quando o nó tem um relacionamento que vem de uma chave estrangeira, para que nenhuma outra linha fique apontando para nada.
- O `REMOVE` de uma coluna é recusado. Use `SET n.column = null`.

Uma gravação também limpa as respostas em cache que ela torna desatualizadas, atualiza as réplicas e as hot tables que dependem da linha, e envia os eventos de mudança da tabela.

### MERGE

`MERGE` procura o padrão e o cria quando nada corresponde. `ON CREATE SET` e `ON MATCH SET` rodam no caso que cada um nomeia.

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

A busca e a criação são dois passos. Se duas pessoas executam o mesmo `MERGE` no mesmo momento, as duas podem não encontrar nada e as duas podem criar uma linha. Coloque uma restrição de unicidade na coluna na fonte quando isso importar.

---

## Sessão de grafo {: #graph-session }

Você tem uma única sessão de grafo, compartilhada pelas suas conexões Bolt, requisições HTTP e chamadas MCP. Nós, relacionamentos, rótulos e propriedades que você acrescenta ali são visíveis só para você. Você os lê ao lado dos dados do seu modelo na mesma consulta, e a fonte nunca os vê.

### Criar nós {: #create-nodes }

Dê a um nó qualquer rótulo que o modelo não tenha, vários rótulos ou nenhum:

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

Um nó com dois rótulos do modelo também é só seu, porque nenhuma linha pode pertencer a duas tabelas. O nome de um domínio não pode ser usado sozinho como rótulo. Os domínios são fechados, então nada em uma sessão pode passar por dados governados.

### Criar relacionamentos {: #create-relationships }

Um relacionamento na sua sessão pode ter qualquer tipo e pode unir quaisquer dois nós, seus ou do modelo:

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

Depois leia através dos dois:

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

O cliente é lido sob as regras de linha e as máscaras do seu papel, como sempre.

### Definir rótulos e propriedades {: #set-labels-and-properties }

`SET n:Label` acrescenta um rótulo a qualquer nó. Em um nó do modelo é uma marca na sua sessão, e `labels(n)` a lista depois das do modelo. `REMOVE n:Label` a retira.

Uma propriedade que a tabela não tem é mantida na sua sessão ao lado do nó. Toda instrução posterior a lê. Nos seus próprios nós e relacionamentos você também pode substituir todas as propriedades com `SET n = {…}` ou acrescentar várias com `SET n += {…}`.

### Excluir {: #delete }

`DELETE` remove os seus próprios nós e relacionamentos. Um nó que ainda tem relacionamentos é recusado, como no Neo4j; `DETACH DELETE` os remove com ele. Você pode excluir várias coisas de uma vez: `DETACH DELETE n, r`.

Se uma instrução falha, o que ela gravou na sua sessão é desfeito. Uma linha que ela já tinha salvado em uma fonte continua salva, e o erro diz isso.

### Indexar o que você acrescenta {: #index-what-you-add }

Uma sessão grande é lida mais rápido com um índice:

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` indexa uma propriedade de relacionamento. `SHOW INDEXES` lista os índices da sessão e `DROP INDEX note_day` remove um. Esses índices são para os seus próprios rótulos e tipos. Um rótulo do modelo é recusado, porque os índices dele pertencem à fonte.

### Mantê-la, salvá-la ou limpá-la {: #keep-it-save-it-or-clear-it }

A sua sessão é mantida por `temp_tables.graph_session_retention_days` depois do último uso. Ela termina antes se você a limpar ou se os seus direitos mudarem.

Você pode salvá-la como um script Cypher e executá-lo depois para reconstruí-la. A página Cypher tem um botão para cada ação, ao lado da lista do que a sua sessão contém. Por HTTP:

| Requisição | O que faz |
|---|---|
| `GET /data/cypher/session` | Lista os rótulos e os tipos de relacionamento que você tem, com as suas contagens |
| `GET /data/cypher/session/script` | Retorna as instruções que construíram a sessão, com os parâmetros preenchidos |
| `DELETE /data/cypher/session` | Limpa-a |

Um cliente MCP pode limpá-la com uma ferramenta. O Bolt não tem procedimento para isso.

As tabelas temporárias do SQL são à parte: cada uma pertence à própria conexão.

---

## Análise de grafos {: #graph-analytics }

Os algoritmos de grafo rodam com os procedimentos da biblioteca Graph Data Science do Neo4j, chamados com `CALL` por HTTP ou Bolt com seus nomes do Neo4j. Projete um grafo nomeado, execute um algoritmo sobre ele e depois associe a resposta aos seus nós.

| Procedimento | O que faz |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projeta um grafo a partir de duas consultas Cypher: uma retorna o `id` de cada nó, a outra o `source` e o `target` de cada relacionamento |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projeta todos os nós dos rótulos indicados e os relacionamentos dos tipos indicados entre eles. Escreva um rótulo do modelo com o seu domínio, como em `'PetStore:Pets'`. Rótulos e tipos da sua sessão de grafo também funcionam, sozinhos ou ao lado dos do modelo, e `'*'` pega tudo |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | Lista seus grafos projetados |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | Remove um grafo projetado |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Pontua cada nó pelos relacionamentos que chegam a ele |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank em que contam menos os relacionamentos dos nós que têm poucos |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | Pontua cada nó por quantos caminhos mais curtos entre outros nós passam por ele |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | Pontua cada nó por quão próximos estão os nós que chegam a ele |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | Proximidade para um grafo em partes separadas: a média de 1 / distância |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | Conta os relacionamentos de cada nó |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | Pontua cada nó pelas pontuações dos nós que levam a ele |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Encontra os componentes fracamente conexos: grupos de nós sem relacionamento entre um grupo e outro |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | Encontra os componentes fortemente conexos: grupos em que cada nó pode chegar a todos os outros |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | Encontra comunidades: grupos com mais relacionamentos internos do que o acaso daria |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | Encontra comunidades como Louvain, sem deixar nenhuma mal conectada |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | Encontra comunidades dando a cada nó o rótulo que a maioria dos seus vizinhos tem |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | Conta os triângulos dos quais cada nó faz parte |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | Dá a parcela dos vizinhos de um nó que são vizinhos entre si |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | Dá a cada nó o seu valor de núcleo: o maior k para o qual ele pertence a um grupo em que cada nó tem k relacionamentos |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | Encontra os nós mais parecidos pelos nós a que levam os seus relacionamentos |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | Encontra os vizinhos mais próximos de cada nó pelos valores das propriedades de nó que você indicar |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | Encontra o caminho mais curto de um nó a um ou mais outros |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | Dá a distância entre cada dois nós ligados por um caminho |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | Visita os nós que um nó de origem alcança, primeiro os mais próximos |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | Visita os nós que um nó de origem alcança, seguindo primeiro cada ramo até o fim |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | Encontra uma árvore que liga o nó de origem a cada nó que ele alcança |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | Dá um caminho a cada nó que um nó inicial alcança, escolhido por tipo de relacionamento, rótulo e profundidade |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | Encontra o caminho mais barato entre dois nós, por uma propriedade de relacionamento que você indicar |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | Dá todos os caminhos entre dois nós que não visitam nenhum nó duas vezes, até o comprimento que você indicar |
| `gds.<algorithm>.write` | Executa um dos algoritmos de `gds.pageRank` a `gds.kcore` e grava o resultado de cada nó como propriedade do nó, na sua sessão de grafo. `gds.pageRank.write` e `gds.louvain.write` são dois deles |
| `gds.util.asNode` | Retorna o nó que um `nodeId` representa |
| `gds.util.asNodes` | Retorna os nós que uma lista de valores `nodeId` representa, na ordem da lista |

Cada algoritmo tem estes três modos. `gds.pageRank.stream` retorna uma linha por nó, `gds.pageRank.stats` retorna um resumo da execução e `gds.pageRank.mutate` grava o resultado como propriedade no grafo projetado. Os algoritmos de `gds.pageRank` a `gds.kcore`, que retornam um valor por nó, têm um quarto: `write`, como em `gds.pageRank.write`, grava o resultado como propriedade nos próprios nós, na sua [sessão de grafo](#graph-session). Ele retorna as colunas de `mutate`, com `writeMillis` no lugar de `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` e `gds.spanningTree` funcionam apenas com relacionamentos não direcionados, como no Neo4j: projete-os com `gds.graph.project` e `{orientation: 'UNDIRECTED'}`. Um procedimento GDS que não está na tabela é recusado.

Os procedimentos de similaridade e de caminhos diferem disso em quatro pontos. `gds.shortestPath.dijkstra` e `gds.dfs` não têm o modo `stats`, e `gds.allShortestPaths` tem apenas `stream`. O `mutate` deles acrescenta relacionamentos ao grafo projetado, do tipo que `mutateRelationshipType` indica. `gds.knn` compara propriedades de nó que um `mutate` anterior gravou, porque uma projeção não contém outras. Cada relacionamento conta como uma distância de 1. Os três procedimentos `apoc` não precisam de projeção: seguem os relacionamentos que o seu papel pode ver.

Um argumento de nó, como `sourceNode`, `targetNodes` ou o nó inicial de um procedimento `apoc`, aceita um nó que a sua instrução encontrou ou um id de nó. Uma coluna `path` é um caminho: um driver Bolt a lê como tal, a página Graph a desenha, e `nodes(path)`, `relationships(path)` e `length(path)` a leem.

Este exemplo classifica os pets da demo por seus companheiros. Envie cada instrução separadamente. Primeiro, projete o grafo:

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

A resposta traz 7 nós e 6 relacionamentos. Leia as pontuações:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` é um inteiro: o mesmo id que os clientes Neo4j recebem para o nó. Nas duas consultas, `id(p)` o representa. As pontuações seguem a fórmula do Neo4j, portanto não são escaladas para somar 1. Passe `nodeId` para `gds.util.asNode` para ler os próprios pets:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

Para manter as pontuações nos animais, grave-as. `writeProperty` dá nome à propriedade:

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

Cada instrução posterior da sua sessão de grafo a lê, por HTTP e por Bolt:

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

Nada é gravado na origem, e as pontuações desaparecem quando a sessão termina. O script da sessão inclui as instruções que as gravaram. Uma `writeProperty` que o modelo já usa para esses nós, como `name`, é recusada.

Remova o grafo quando terminar:

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

Uma projeção é lida com a sua função, portanto contém apenas os nós e relacionamentos que você pode ver. Ela pertence só a você e dura tanto quanto a sua [sessão de grafo](#graph-session). Ela contém a estrutura do grafo: pesos de relacionamentos, propriedades de semente e pontuações personalizadas para alguns nós (`sourceNodes`) são recusados.

---

## Limites {: #limits }

**Um caminho sem limite para na profundidade máxima.** Um padrão sem limite superior (`[*]`, `[*2..]` ou um `shortestPath` sem limite) percorre até 1.000 relacionamentos por padrão. Nenhum caminho usa um relacionamento duas vezes, então na maioria dos dados o percurso termina muito antes. Um que atinge o máximo e poderia continuar falha com `variable-length path exceeded the maximum depth 1000`; você nunca recebe uma resposta cortada em silêncio. Escreva um limite superior, como `[*..10]`, quando souber a profundidade dos seus dados.

Um operador define o máximo com `server.limits.graph_depth_limit`, ou com a variável de ambiente `PROVISA_GRAPH_DEPTH_LIMIT`. Vale a partir da consulta seguinte, e os caminhos de propriedade do SPARQL o compartilham.

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**Um caminho mais curto é o mais curto que os seus dados contêm.** Para cada par de pontas, `shortestPath` dá um caminho com o menor número de relacionamentos e `allShortestPaths` dá todos os caminhos desse comprimento. Um limite inferior (`[*2..5]`) ou um `WHERE` no caminho (`length(p) >= 2`) é atendido primeiro, e a resposta é o caminho mais curto que o atende. Entre dois rótulos, todas as rotas do seu modelo dentro do limite de saltos são pesquisadas, então dois pares podem estar ligados por tipos de relacionamento diferentes. Dois relacionamentos entre os mesmos nós são dois caminhos: `allShortestPaths` retorna uma linha para cada um.

**A busca de um caminho mais curto tem um limite de tamanho.** Uma instrução pode conter 180 leituras, e uma busca entre dois rótulos que precisa de mais só avança os saltos que elas alcançam. Se ainda pudesse existir um caminho mais longo, a consulta falha com `variable-length path exceeded the maximum depth N`, em que N é o número de saltos pesquisados. Uma consulta que não pode informar isso, como uma com `ORDER BY` ou uma busca dentro de `CALL { }`, é recusada antes de ser executada. Escreva um limite de saltos (`[*..4]`) ou nomeie os tipos de relacionamento para pesquisar menos.

**Um caminho mais curto entre dois rótulos precisa de chaves sem máscara.** A busca liga cada salto ao seguinte pelas chaves primárias dos nós. Uma função que lê uma dessas chaves mascarada é recusada com `V005`, exceto quando o modelo tem uma única rota entre os dois rótulos e ela dá a cada par no máximo um caminho.

**`shortestPath` vai em `MATCH`.** Escreva `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`. Ele não pode ser chamado dentro de `RETURN` ou `WHERE`.

**Um relacionamento de chave estrangeira não tem propriedades.** `r.since` em um deles é null. Registre uma tabela de junção quando a própria ligação tem algo a dizer. As outras colunas dela viram as propriedades do relacionamento, e um `WHERE` em uma delas restringe quais relacionamentos são seguidos.

**Rótulos e tipos não podem ser calculados.** Um padrão como `(n:$label)` é recusado; escreva o rótulo na consulta.
