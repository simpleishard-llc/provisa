# Suporte a Consulta Cypher {: #cypher-query-support }

O Provisa traduz um subconjunto do openCypher para SQL via o módulo `provisa/cypher/`. Consultas são analisadas por um parser recursivo-descendente personalizado (nenhuma biblioteca Cypher externa), resolvidas de esquema contra o modelo, e emitidas como SQL, depois roteadas para o motor de execução alvo.

## Funcionalidades Implementadas {: #implemented-features }

### Cláusulas {: #clauses }

| Cláusula | Status | Notas |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | Padrões de nó com labels, variáveis, propriedades inline |
| `OPTIONAL MATCH` | ✓ | Emite LEFT JOIN |
| `WHERE` | ✓ | Suporte completo a expressão; aplicado após MATCH |
| `RETURN` | ✓ | Star, acesso a propriedade, expressões, aliases |
| `RETURN DISTINCT` | ✓ | Emite SELECT DISTINCT |
| `WITH` | ✓ | Emite um CTE nomeado (`_w0`, `_w1`, …); suporta `WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | Mapeia para SQL OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | União recursiva através de sub-ASTs |
| `CALL { … }` | ✓ | Decomposição de subconsulta de call de nível superior via `cypher_calls_to_sql_list` |
| `CALL { WITH x … }` | ✓ | Subconsulta correlacionada → `CROSS JOIN LATERAL`; veja §CALL Correlacionado |
| `CALL db.labels()` | ✓ | Retorna labels de nó do modelo; sem tradução SQL |
| `CALL db.relationshipTypes()` | ✓ | Retorna tipos de relacionamento do modelo |
| `CALL db.propertyKeys()` | ✓ | Retorna todos os nomes de chave de propriedade em todos os tipos de nó |
| `UNWIND` | ✓ | Expansão de array para linhas; primeiro item se torna FROM, subsequentes se tornam CROSS JOIN UNNEST |

### Padrões de Match {: #match-patterns }

| Padrão | Status | Notas |
| --------- | -------- | ------- |
| `(n)` (nó sem label) | ✓ | UNION ALL sobre todos os tipos conhecidos |
| `(n:Label)` | ✓ | Mapeia para a tabela registrada para aquele tipo GraphQL |
| `(n:Label {prop: val})` | ✓ | Filtro de propriedade inline se torna WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | Direcionado, hop único |
| `(a)<-[:TYPE]-(b)` | ✓ | Travessia reversa; colunas de join invertidas |
| `(a)-[]->(b)` | ✓ | Qualquer relacionamento direcionado a→b; UNION ALL se múltiplos tipos correspondem |
| `(a)-[]-(b)` | ✓ | Bidirecional; expande para UNION ALL de todos os relacionamentos frente e trás |
| `(a)-[:TYPE*..N]->(b)` | ✓ | Comprimento variável com limite superior; CTE recursivo para auto-referencial, JOIN plano caso contrário |
| `(a)-[:TYPE*]->(b)`, `[*n..]` | ✓ | Comprimento variável sem limite superior; percorre até a profundidade máxima (veja abaixo) |
| `(a)-[]->(b)-[]->(c)` | ✓ | JOINs encadeados de múltiplos hops |
| `(n:DomainLabel)` | ✓ | Label de domínio → subconsulta UNION ALL sobre todos os tipos no domínio |
| `(n:A\|B)` | ✓ | Alternação de label → domínio ad-hoc injetado no mapa de label; UNION ALL sobre tipos correspondentes |
| `shortestPath(…)` | ✓ | JOIN plano para endpoints heterogêneos; CTE WITH RECURSIVE para mesmo-tipo/auto-referencial |
| `allShortestPaths(…)` | ✓ | Igual a shortestPath sem LIMIT 1 |

### Expressões e Predicados {: #expressions-and-predicates }

| Funcionalidade | Status | Mapeamento SQL |
| --------- | -------- | ------------ |
| Acesso a propriedade `n.prop` | ✓ | `n."prop"` |
| Parâmetros `$name` | ✓ | Posicional `$N` |
| Parâmetros legados `{name}` | ✓ | Normalizado para `$name` no momento da análise |
| Comparação `=`, `<>`, `<`, `>`, `<=`, `>=` | ✓ | Direto |
| `AND`, `OR`, `NOT` | ✓ | Direto |
| `IS NULL` / `IS NOT NULL` | ✓ | Direto |
| `IN [list]` | ✓ | SQL IN; sintaxe de colchetes Cypher `[...]` reescrita para `(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` regex | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | Subconsulta correlacionada `EXISTS (SELECT 1 FROM …)` |
| `COUNT { MATCH … }` | ✓ | Subconsulta correlacionada `(SELECT count(*) FROM …)` |
| `COLLECT { MATCH … RETURN x }` | ✓ | Subconsulta correlacionada `ARRAY(SELECT x FROM …)` |
| `id(n)` | ✓ | O id inteiro permanente do nó: o que o Bolt envia para ele e um procedimento GDS retorna como `nodeId`. Dois nós nunca têm o mesmo, sejam quais forem seus rótulos. A chave é uma propriedade (`n._id`). `elementId(n)` é o mesmo id como texto |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | Resolvido em tempo de compilação para literal string `'REL_TYPE'`; sem coluna em runtime |
| `length(p)` | ✓ | `_t.hops` para caminhos de CTE recursivo; `1` para caminhos de JOIN plano |
| `CASE WHEN … THEN … ELSE … END` | ✓ | Direto (formas buscadas e simples) |
| GROUP BY implícito | ✓ | Itens RETURN não agregados se tornam chaves GROUP BY quando qualquer item tem um agregado |

### Projeções de Mapa {: #map-projections }

| Sintaxe | Mapeamento SQL |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`, expandido do esquema |
| `n { .*, extra: expr }` | Todas as props do esquema mais chave nomeada; MAP combinado |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**Propriedades de objeto.** Uma coluna que contém um objeto declarado (o objeto embutido de um tipo GraphQL remoto, ou qualquer coluna registrada com campos de objeto) é uma propriedade de mapa: `RETURN n.address` a retorna como mapa, seja qual for a forma em que o motor a devolve, e o nó `n` a traz entre suas propriedades. Um campo GraphQL remoto que aponta para um tipo registrado, um objeto ou uma lista, não é uma propriedade; é alcançado pelo seu relacionamento.

### Funções de Agregação {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`, `count(x)` | direto |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`, `sum`, `min`, `max` | direto |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### Funções de String {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`, `rtrim(x)`, `trim(x)` | direto |
| `replace(x, a, b)` | direto |
| `reverse(x)` | direto |
| `split(x, d)` | direto |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)` (índice 0→1) |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### Funções de Conversão de Tipo {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`, `toIntegerOrNull`, `toFloatOrNull`, `toBooleanOrNull` | variantes `TRY_CAST` |

### Funções Matemáticas {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)` (log natural) |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`, `sqrt`, `ceil`, `floor`, `round`, `sign` | repassado |

### Funções de Lista {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### Compreensões de Lista {: #list-comprehensions }

| Sintaxe | Mapeamento SQL |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### Compreensões de Padrão {: #pattern-comprehensions }

| Sintaxe | Mapeamento SQL |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | tipo inferido do modelo; mesma forma de subconsulta ARRAY |

### Subconsultas CALL Correlacionadas {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` traduz para `CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`. Regras:

- A variável de escopo externo (`x`) deve aparecer em `WITH`
- Múltiplas vars importadas (`WITH a, b`) são suportadas
- O primeiro relacionamento no MATCH interno cuja fonte é uma var vinculada a lateral determina o `FROM` interno e a condição de join
- Blocos `CALL { ... }` de nível superior não correlacionados (sem `WITH`) são tratados por `cypher_calls_to_sql_list`

---

## Escritas {: #writes }

Cypher suporta três padrões de escrita através do endpoint `/data/cypher`, executados por `provisa/cypher/write_translator.py`.

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

Nomes de propriedade mapeiam para colunas via remoção de prefixo de domínio e resolução de alias; valores escalares Cypher são coagidos ao tipo de coluna alvo. O corpo da resposta carrega uma contagem `affected_rows`.

A propriedade de um nó é o nome publicado da sua coluna: o alias da coluna quando ela tem um, senão o nome pela convenção de nomenclatura, o nome pelo qual GraphQL e SQL a leem, em `MATCH`, `RETURN`, `CREATE`, `SET` e `MERGE` igualmente.

Um nome que não é propriedade do label é nulo onde quer que seja lido (`WHERE`, `RETURN`, `ORDER BY`, qualquer expressão), como uma propriedade ausente é no Neo4j. Uma coluna que o label não publica (uma coluna de objeto governada) ou que a função não pode ver é lida da mesma forma, como nula e sem sinal de que existe. Uma escrita nunca é silenciosa. `CREATE` ou `SET` de um nome assim é recusado com `<Label> has no property <name>`.

Todo nó tem uma propriedade embutida, `_id`, que é a sua chave. É o valor da coluna de chave ou, para uma chave composta, a identidade do nó, `Label|v1|v2` (cada coluna de chave na ordem da chave, com um `|` ou `\` em um valor escapado por um `\`). `_id` funciona em `WHERE`, `RETURN` e `ORDER BY`, e todo nó do modelo retornado a carrega entre as suas propriedades. Um nó que uma sessão de grafo criou não tem chave que uma instrução tenha escrito. Ele é respondido com as propriedades que recebeu (`CREATE (:X {prop: 42})` retorna `(:X {prop: 42})`), e o seu `_id` é o identificador próprio da sessão para ele. Onde uma coluna `_id` da própria fonte é a chave, como a de uma coleção do MongoDB, o embutido lê o mesmo valor.

Regras:

- O label deve resolver para exatamente uma tabela registrada. Labels ambíguos ou desconhecidos são erros rígidos; sem correspondência fuzzy. Novos labels ou tipos não podem ser criados através do Cypher.
- Toda escrita é bloqueada pelas restrições de escrita da tabela alvo: a função precisa do direito `write` e de uma permissão para a operação, e as colunas escritas devem estar na permissão. Uma função sem elas é rejeitada no momento da compilação.
- O conector de fonte subjacente deve suportar DML. Fontes somente-leitura (federadas via Trino, Iceberg sem um conector Delta) rejeitam escritas no momento da tradução.
- Um relacionamento apoiado em uma chave estrangeira ou em colunas de uma das suas tabelas das pontas é somente leitura. Escrever um é recusado pelo nome.
- Um relacionamento apoiado em uma tabela de junção registrada é gravável como aresta. `CREATE (a)-[:TYPE]->(b)` insere a linha de junção quando as duas pontas já têm correspondência na instrução; `DELETE` de uma aresta assim exclui essa linha; `SET` das suas propriedades a atualiza. A escrita é governada exatamente como qualquer outra escrita na tabela de junção: restrições de escrita, regras de linha, máscaras e a admissão da função se aplicam. Um tipo de relacionamento que o modelo não registra, ou um registrado entre outros labels que os dois nós que ele une, é recusado pelo nome. Os dois nós das pontas devem ter correspondência na mesma instrução; uma escrita de relacionamento nunca cria os seus nós das pontas.
- Escritas rodam através do pipeline de escrita completo: injeção de RLS e hooks pós-mutação (invalidação de cache de resposta, marcação de obsolescência de view materializada, eventos de mudança Kafka, recarga de tabela quente).
- `MERGE` é reescrito como MATCH e depois CREATE sob as mesmas regras de escrita acima. É uma escrita governada no modelo quando o label do resultado nomeia exatamente uma tabela do modelo, e efêmera em caso contrário.
- `DETACH DELETE` de um nó do modelo é governado quando o seu label nomeia exatamente uma tabela do modelo e cada relacionamento que ele desanexa é uma linha de junção registrada. Um relacionamento por chave estrangeira não pode ser desanexado e é recusado pelo nome.
- `REMOVE n:Label` tira um label de sessão de um nó. `REMOVE` de propriedades de um nó do modelo é recusado.

---

## Acesso por Protocolo {: #protocol-access }

Cypher alcança o mesmo pipeline governado através de dois transportes:

- **HTTP.** `POST /data/cypher` com um corpo JSON (`{"query": "...", "params": {...}}`). Retorna linhas tipadas, ou `affected_rows` para escritas. Variáveis de grafo na cláusula `RETURN` serializam como JSON: nós carregam `id`, `label`, `tableLabel`, e `properties`; arestas carregam `identity`, `start`, `end`, `type`, `properties`, `startNode`, e `endNode`; caminhos carregam `nodes`, `edges`, e `length`/`hops`. Commands registrados também são chamáveis aqui via `CALL fn(args) YIELD col1, col2`, e args posicionais mapeiam para os nomes de argumento declarados do command em ordem.
- **Bolt.** Um servidor de protocolo binário compatível com Neo4j (codec PackStream, framing em chunks) que permite ao Neo4j Browser, Bloom, e drivers Bolt rodar Cypher sobre o grafo federado. Ele inicia quando `PROVISA_BOLT_PORT` é definido para um valor não-zero e é desabilitado por padrão; defina `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` para TLS. A autenticação Bolt mapeia principal para usuário e banco de dados para função: `SHOW DATABASES` lista uma entrada por par (view × função), nomeada `provisa_<role>` (domínios de negócio) ou `provisa_ops_<role>` (com domínios system/meta/ops); `:use` seleciona a função e view ativas. Relacionamentos recebem IDs inteiros duráveis via uma tabela `rel_ids`, espelhando o design de `node_ids`. Commands registrados são chamáveis com `CALL command(args)`, e args posicionais mapeiam para nomes de argumento declarados em ordem; procedimentos `CALL dbms.*` / `CALL db.*` têm precedência.

### Análise de Grafo (Graph Analytics) {: #graph-analytics }

Os algoritmos de grafo rodam com os procedimentos da biblioteca Graph Data Science do Neo4j, chamados com `CALL` por HTTP ou Bolt com seus nomes do Neo4j. Projete um grafo nomeado, execute um algoritmo sobre ele e depois associe a resposta aos seus nós.

| Procedimento | O que faz |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | Projeta um grafo a partir de duas consultas Cypher: uma retorna o `id` de cada nó, a outra o `source` e o `target` de cada relacionamento |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | Projeta todos os nós dos rótulos indicados e os relacionamentos dos tipos indicados entre eles. Escreva o rótulo com seu domínio, como em `'PetStore:Pets'` |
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
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | Executa `gds.pageRank` e grava a pontuação de cada nó como propriedade do nó, na sua sessão de grafo |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | Executa `gds.wcc` e grava o componente de cada nó como propriedade do nó, na sua sessão de grafo |
| `gds.util.asNode` | Retorna o nó que um `nodeId` representa |
| `gds.util.asNodes` | Retorna os nós que uma lista de valores `nodeId` representa, na ordem da lista |

Cada algoritmo tem estes três modos. `gds.pageRank.stream` retorna uma linha por nó, `gds.pageRank.stats` retorna um resumo da execução e `gds.pageRank.mutate` grava o resultado como propriedade no grafo projetado. `gds.pageRank` e `gds.wcc` têm um quarto: `gds.pageRank.write` e `gds.wcc.write` gravam o resultado como propriedade nos próprios nós, na sua [sessão de grafo](#graph-session). `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` e `gds.spanningTree` funcionam apenas com relacionamentos não direcionados, como no Neo4j: projete-os com `gds.graph.project` e `{orientation: 'UNDIRECTED'}`. Um procedimento GDS que não está na tabela é recusado pelo nome.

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

## Sessão de grafo {: #graph-session }

Cada principal tem um grafo de sessão, compartilhado pelas suas conexões Bolt, requisições HTTP Cypher e chamadas MCP. Dentro dessa sessão você pode criar nós e relacionamentos que existem só na sessão, visíveis apenas a esse principal, e lê-los ao lado dos dados do seu modelo governado na mesma consulta.

### Criando nós efêmeros {: #creating-ephemeral-nodes }

Um `CREATE` que nomeia um label que o modelo não registra produz um nó efêmero. Os labels seguem a mesma convenção `Domain:Table` dos nós do modelo, com um domínio reservado, `Session`:

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

O primeiro label livre em um `CREATE` vira a tabela de armazenamento do nó no domínio de sessão. Cada label adicional é uma tag: ela vai para uma tabela `node_labels` da sessão, de modo que `MATCH (n:Tag)` encontre o nó e `labels(n)` liste todos os seus labels. Um `CREATE` que nomeia um label de domínio é recusado pelo nome; nós de sessão nunca entram em um domínio governado.

Um `CREATE` que nomeia exatamente uma tabela do modelo e nenhum label livre é uma escrita governada no modelo, como antes.

### Criando relacionamentos efêmeros {: #creating-ephemeral-relationships }

Um relacionamento efêmero pode ter qualquer nome de tipo. Quando o seu nome de tipo corresponde a um tipo de junção registrado e os dois nós das pontas são nós do modelo com correspondência, ele é uma escrita governada de junção (veja §Escritas). Todo outro relacionamento, com uma ponta efêmera ou com um tipo que o modelo não registra, tem escopo de sessão.

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

A linha de `Customer` é governada; `Note` e `HAS_NOTE` existem só na sessão.

### Lendo dados da sessão ao lado de dados governados {: #reading-session-data-beside-governed-data }

Um `MATCH` sobre um label com correspondências de sessão se expande para incluí-las ao lado das linhas do modelo, sob a governança da função. Labels sem correspondências de sessão compilam exatamente como antes, e nada muda para uma sessão que não guarda objetos efêmeros.

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

Se a sessão guarda nós `Note`, isso retorna clientes do modelo unidos às suas notas de sessão. As linhas governadas de `Customer` são lidas sob as regras de linha e as máscaras da função, como sempre.

`labels(n)` em um nó do modelo retorna o seu `Domain:Table` mais as tags de sessão que você acrescentou com `SET n:Tag`. Em um nó efêmero, retorna os labels que o `CREATE` lhe deu.

### Adicionando e removendo labels em nós vivos {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` adiciona um label a qualquer nó da sessão. Em um nó do modelo, registra uma tag de sessão; o modelo em si não muda. `REMOVE n:Label` remove uma tag de sessão de um nó do modelo, ou qualquer label de um nó efêmero. As escritas de label em nós do modelo terminam com a sessão.

### Escopo da sessão {: #session-scope }

A sessão pertence ao principal em todas as superfícies: Bolt, HTTP Cypher e MCP. Ela é guardada por principal e mantida por `temp_tables.graph_session_retention_days` depois do seu último uso. Ela termina quando o principal a limpa, quando os direitos do principal mudam, ou quando a retenção expira.

Uma tabela temporária SQL pertence à sua própria conexão e não faz parte da sessão de grafo; só a sessão de grafo é compartilhada entre as conexões de um principal.

### Limpando a sessão {: #clearing-the-session }

Limpe a sessão pela página Cypher (`DELETE /data/cypher/session`) ou pela ferramenta MCP. O Bolt não tem procedimento para isso.

---

## Limitações {: #limitations }

### Restrições de design {: #design-constraints }

1. **Cláusulas de escrita suportadas:**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   Cada uma executa como uma escrita de tabela governada. `MERGE` roda MATCH e depois CREATE sob as mesmas regras de escrita. `DETACH DELETE` é governado quando o nó tem um alvo exato no modelo e cada relacionamento desanexado é uma junção registrada. `REMOVE n:Label` remove um label de sessão; `REMOVE` de propriedades de um nó do modelo é recusado. Procedimentos APOC não são suportados.

2. **Propriedades de relacionamento existem apenas em arestas apoiadas em junção.** Uma aresta declarada sobre um par de colunas de chave estrangeira existe só como metadado de join no modelo e não guarda atributos, então `WHERE r.since > 2020` ou `RETURN r.weight` não significam nada nela. Uma aresta declarada sobre uma tabela de junção carrega atributos. As colunas restantes da tabela associativa são as propriedades do relacionamento, e `RETURN r` as devolve. Um `WHERE` sobre uma delas compila para um predicado no alias da junção, então restringe a própria travessia em vez de filtrar linhas já montadas. A tabela de junção sai do lado dos nós do esquema do grafo: porque aqui ela é uma aresta, e em todo o resto uma tabela.

3. **Travessia bidirecional** `(a)-[]-(b)` é reescrita como o UNION ALL para frente e para trás de cada relacionamento dirigido correspondente no modelo. Todo relacionamento do modelo tem direção, e a sintaxe bidirecional é açúcar que se expande para as duas. Os ramos extras são emitidos no nível mais externo da consulta. Um padrão MATCH posterior na mesma consulta não é duplicado entre os ramos, o que limita padrões bidirecionais numa consulta com várias cláusulas MATCH.

4. **Um caminho sem limite para na profundidade máxima.** Um padrão de comprimento variável sem limite superior (`[*]`, `[*2..]`, ou um `shortestPath` sem limite) percorre até a profundidade máxima, 1000 saltos por padrão. Uma travessia nunca toma o mesmo relacionamento duas vezes no mesmo caminho, então em um grafo finito ela termina por conta própria. O limite é uma rede de segurança. Uma travessia que o atinge e ainda poderia continuar falha com `variable-length path exceeded the maximum depth 1000`; você nunca recebe uma resposta cortada em silêncio. Escreva um limite superior (`[*..10]`) quando souber a profundidade dos dados.

   O máximo é a configuração de operador `server.limits.graph_depth_limit` (variável de ambiente `PROVISA_GRAPH_DEPTH_LIMIT`). Ela vale para a próxima consulta, e os caminhos de propriedade do SPARQL a compartilham.

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### Notas de comportamento {: #behaviour-notes }

5. **`shortestPath` em caminhos não auto-referenciais usa JOIN plano sem ordenação por hops.** Quando os tipos de início e fim diferem e o esquema não tem relacionamento auto-referencial, o tradutor emite uma cadeia de JOIN plana ao longo do caminho de esquema mais curto. Esse caminho de código não rastreia hops, então não emite `ORDER BY hops`. O resultado é o caminho de esquema estruturalmente mais curto. Ele pode diferir do caminho mais curto pelos dados em várias linhas.

6. **Múltiplos caminhos de esquema produzem `UNION ALL`.** Quando dois caminhos de esquema de igual contagem de hop conectam os mesmos tipos de início e fim (ex.: `Person -[WORKS_AT]-> Company` e `Person -[MANAGES]-> Company`), ambos são emitidos como branches `UNION ALL`. Deduplicação de linhas que aparecem em ambos os branches não é realizada.

7. **Um `RelationshipMapping` por par fonte→alvo e combinação de rel\_type.** Se dois campos GraphQL no mesmo tipo de fonte produzem a mesma string `rel_type` (após maiusculização) para o mesmo tipo alvo, o segundo registro sobrescreve o primeiro em `CypherLabelMap.relationships`. A chave de relacionamento inclui nomes de tipo fonte e alvo, então pares fonte/alvo distintos com o mesmo nome de tipo cada um recebe sua própria entrada e não são afetados.

8. **CTEs de cláusula `WITH` são nomeados `_w0`, `_w1`, …** Nomes são atribuídos posicionalmente dentro de uma única chamada de tradução. Compor múltiplas consultas traduzidas (ex.: em um batch) pode produzir nomes de CTE colidentes se forem concatenadas ingenuamente.

### Cobertura de expressão e padrão {: #expression-and-pattern-coverage }

Expressões Cypher são analisadas em uma AST e reduzidas nó a nó para SQL (`provisa/cypher/expr_parser.py`, `provisa/gql/expr_visitor.py`). A gramática segue a torre de precedência `oC_Expression` do openCypher. Suportado: literais, parâmetros, acesso a propriedade, `n.prop`, índice e slice, aritmética (`+ - * / % ^`), comparação, `IN`, `STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`, `IS [NOT] NULL`, booleano `AND` / `OR` / `XOR` / `NOT`, `CASE`, literais de lista e mapa, compreensões de lista e padrão (incluindo a vinculação de caminho `p = (…)`), projeção de mapa, `reduce`, os quantificadores `all` / `any` / `none` / `single`, subconsultas existenciais, e chamadas de função.

9. **Labels são fixos; você não pode criar tipos de objeto através do Cypher.** Um label resolve para um domínio conhecido, um tipo de objeto conhecido ou um `domain:object_type` qualificado, o conjunto fechado que o esquema registrado define. O Cypher nunca introduz um label ou tipo novo. Você só pode criar instâncias de tipos já definidos numa fonte de dados gravável: `CREATE` escreve linhas numa tabela assim (veja §Writes) e não pode definir um label ou tipo novo. As duas formas de label são aceitas e significam o mesmo teste, a pós-fixa `n:Label` e a verbosa `n IS :Label` (com a negação `n IS NOT :Label`). Um label qualificado se escreve `n:domain:object_type`.

10. **`shortestPath` e `allShortestPaths` funcionam só dentro de `MATCH`.** Num padrão (`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`) eles se traduzem numa CTE `WITH RECURSIVE` e exigem nós de origem e destino com label. Não são suportados em posição de expressão, por exemplo `RETURN shortestPath((a)-[*]->(b))` ou `WHERE length(shortestPath((a)-[*]->(b))) < 5`. A reescrita recursiva parte da cláusula `MATCH`, e não há subconsulta correlacionada que a carregue.

11. **Compreensões de lista, `REDUCE`, e quantificadores rodam contra valores de lista; compreensões de padrão percorrem.** `reduce(...)`, `all/any/none/single(...)` e a compreensão de lista `[x IN list | …]` trabalham sobre uma expressão de lista e se reduzem às funções de lista de ordem superior do motor. Elas mesmas não percorrem o grafo. A compreensão de **padrão** `[(a)-[:R]->(b) WHERE p | e]` percorre: seu padrão de grafo é tratado como subconsulta correlacionada, então sua origem é uma travessia. Para alimentar as formas de lista com resultados de travessia, use `nodes(p)` / `relationships(p)` / `collect(...)`, ou use diretamente uma compreensão de padrão.
