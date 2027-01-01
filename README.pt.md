# Provisa

**Conecte Postgres, Snowflake e Salesforce. Consulte com SQL, GraphQL ou o seu agente de IA. Em 5 minutos.**

Governado desde a primeira consulta.

---

O Provisa é um data fabric neutro em relação a fornecedores e nativo de IA, criado para cargas de trabalho mistas (operacionais e analíticas, leituras e gravações). Por baixo há um plano de controle de dados: um compilador e um runtime que transformam os componentes que você já tem nesse data fabric, on-premises, na nuvem ou abrangendo ambos sob um único modelo. Declare um pequeno conjunto de primitivas semânticas e toda a API governada decorre delas.

Ele é construído do jeito que um sistema operacional é construído. Drivers de fonte, drivers de motor e drivers de segredos se encaixam e se trocam sem reinstalar, as vinculações de commands atendem às chamadas de outras ferramentas, e os clientes se conectam por protocolos padrão.

As primitivas são [fontes](docs/sources.md), [tabelas](docs/configuration.md#tables), [relacionamentos](docs/configuration.md#relationships), [termos](docs/ontology.md), [papéis](docs/access-model.md), [capacidades](docs/access-model.md#capabilities), [concessões](docs/access-model.md#grants), [escopo](docs/access-model.md#scope), [produtos](docs/data-products.md) e contratos.

Toda linguagem compila para uma única IR. A governança é aplicada ali e empurrada para dentro da consulta nativa que o seu motor executa.

O Provisa compila cada requisição e a entrega ao seu motor. Os resultados voltam em streaming. Ele escala na horizontal e na vertical para sustentar as suas cargas de trabalho, e o trabalho pesado de computação é transferido para o seu motor.

Quatro coisas decorrem do modelo único:

- **Consultas entre fontes.** Qualquer banco de dados SQL, API ou armazenamento de arquivos pode ser uma fonte, incluindo Salesforce, ServiceNow e Stripe. Os sistemas SaaS em que seu negócio roda são lidos como tabelas ao lado dos seus bancos, no lugar, sem um pipeline para um data warehouse antes. A federação é declarada no modelo; o motor que você escolhe a executa.
- **Métricas.** Uma métrica é um agregado nomeado e governado. Defina-a uma vez, e toda ferramenta e linguagem que a pede recebe a mesma definição.
- **Ontologia.** O glossário de negócio é um grafo de conceitos, das suas definições e de como se relacionam. O Provisa o mapeia para as tabelas e colunas que guardam os valores. Um conceito continua rascunho até chegar aos dados. O glossário diz o que um conceito é; uma métrica diz como um número é calculado.
- **Governança.** Seis camadas de verificação são compiladas em todo plano de consulta, em toda linguagem e por todo protocolo. Toda requisição é registrada do mesmo jeito: quem consultou o quê, como qual papel, sob qual política. Traces, métricas e logs são registrados como tabelas consultáveis ao lado dos seus dados de negócio.

Você pode usá-lo de duas formas, e elas se combinam:

- **Para modernizar.** Modele seu acervo, deixe o Provisa gerar o SQL nativo de cada fonte e depois adote esse SQL no sistema de destino. O Provisa é a ponte da transição, e você pode dispensá-lo depois.
- **Para governar de vez.** Mantenha-o como o caminho de toda consulta, para que definição, aplicação e auditoria fiquem juntas enquanto o acervo existir.

## Experimente uma demo {: #try-a-demo }

O jeito mais rápido é uma demo ao vivo no navegador, sem instalar nada: [provisa.dev/demos](https://provisa.dev/demos). Cada uma abre um sandbox privado com um tour guiado.

A partir de uma cópia deste repositório, você pode executar qualquer demo na sua própria máquina:

```bash
./start-ui-install.sh --list-demos     # the demos you can run, and which are published
./start-ui-install.sh --demo weblogs   # start one, with its tour
```

Uma demo publicada é baixada como um pacote pronto; as outras são executadas a partir de `demo/named/<name>/`. Executar a partir de uma cópia exige o Rust (`cargo`): antes de a API iniciar, o script de início compila `provisa._encoders`, os codificadores Rust que pgwire, gRPC e JSON usam, com `rust/build-local.sh` quando `provisa/_encoders.so` está ausente ou é mais antigo que seus fontes em `rust/`, e para se o `cargo` estiver ausente ou a compilação falhar. Veja [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md) para todas as opções.

## O modelo {: #the-model }

Quatro ideias sustentam todo o desenho. Toda fonte é reduzida a tabelas. Toda consulta é reduzida a uma forma parecida com SQL. A alcançabilidade decide o que é consultado ao vivo e o que é copiado antes. E uma estratégia de atualização mantém cada cópia, e cada conjunto de dados derivado, tão atual quanto precisa ser.

Comece pelas fontes. Cada uma é expressa como um conjunto de tabelas bidimensionais sobre um único sistema de tipos compartilhado, e esse é o único contrato que uma fonte precisa cumprir para entrar no acervo. Uma tabela MySQL ou PostgreSQL já é uma. O resultado de uma consulta GraphQL vira uma quando é achatado. Triplestores SPARQL e o Neo4j não parecem nada com tabelas, mas você fornece uma consulta com resultado tabular, e a consulta vira o adaptador. Seja qual for a fonte, o acervo vê linhas, colunas e tipos. Trazer um novo tipo de fonte é cumprir esse único contrato, às vezes com uma pequena ajuda humana. Ninguém escreve uma integração sob medida.

As consultas recebem o mesmo tratamento. O SQL, com todos os seus dialetos, é a linguagem da análise sobre tabelas, e isso faz de uma forma parecida com SQL o destino comum natural. Então toda requisição, em qualquer linguagem que chegue, é reduzida primeiro a essa forma. SQL e GraphQL se reduzem com facilidade. Os caminhos e a semântica de grafos do Cypher dão trabalho de verdade, mas chegam lá. Como tudo passa por uma forma antes de qualquer outra coisa, a governança se aplica em um só lugar, seja qual for a linguagem da requisição.

Com fontes tabulares e uma só forma de consulta, o modelo cobre tanto a consulta ao vivo quanto o data warehousing, que é o que um motor de consulta ao vivo como o Trino faz mais a materialização em que esses motores se apoiam. A **alcançabilidade** junta as duas coisas. O motor consegue consultar uma fonte onde ela está, ou os dados dela precisam ser copiados antes para um lugar consultável? A resposta divide o acervo entre o que é lido ao vivo e o que é copiado.

A maioria dos bancos já tem algum tipo de vínculo ao vivo: o `ATTACH` do DuckDB, o `postgres_fdw` do PostgreSQL, os links externos do Databricks. Então a maioria dos bancos pode atuar como motor de federação até certo ponto. Nenhum cobre tudo. Cada um alcança um conjunto específico de fontes e copia o resto, e nenhum diz claramente o que é o quê. O modelo torna a alcançabilidade explícita, como um conjunto definido de métodos por fonte que dizem o que o motor alcança ao vivo e, por exclusão, o que precisa ser copiado.

Resta a atualização. Para cada fonte que o motor não alcança, o quanto a cópia dela precisa estar atual? Na prática há poucas respostas: sob demanda, em um agendamento, em um sinal de mudança (CDC, uma marca d'água, um snapshot) ou fixada. Escolher uma por fonte é toda a política de atualização.

Conjuntos de dados derivados cabem na mesma forma: tabelas derivadas, agregados, a saída de uma transformação. Eles são escritos na mesma forma, então a linhagem vem de graça. O caminho de cada sistema de origem até uma saída final é a definição que a produziu, legível de ponta a ponta. Construí-los leva a pergunta da atualização um passo adiante: o conjunto é atualizado em um agendamento, só quando suas pré-condições são atendidas, continuamente, ou como um snapshot histórico fixado? As opções são o mesmo pequeno conjunto da cópia de uma fonte, então a política de construção de um conjunto derivado usa o mesmo vocabulário.

Modelos dimensionais decorrem diretamente disso. Fatos e dimensões de um esquema estrela são conjuntos derivados como quaisquer outros. Uma dimensão é uma projeção conformada e sem duplicatas, e uma tabela de fatos é um join com agregação reduzido a um grão, cada um com sua política de construção e de atualização. Dimensões de mudança lenta não precisam de nada especial, já que um snapshot fixado é histórico de Tipo 2 e uma reconstrução agendada é Tipo 1. Como o esquema é definido no modelo e não fica preso às tabelas de um warehouse, os mesmos fatos e dimensões podem ser construídos no Oracle, no Databricks, ou ficar virtuais sobre um motor MPP, sem remodelar.

O Data Vault se encaixa do mesmo jeito, uma camada antes. Hubs são conjuntos sem duplicatas de chaves de negócio, links são os relacionamentos registrados entre eles, e satélites são conjuntos de atributos só de inserção, com carimbo de tempo, que guardam o histórico. Um satélite é um conjunto derivado na estratégia de sinal de mudança. Sua data de carga mais hashdiff é captura de mudanças aplicada a atributos descritivos, e seu histórico só de inserção é a estratégia do snapshot fixado. Tabelas point-in-time e bridge são mais conjuntos derivados, construídos para a velocidade da consulta. Então um raw vault é um conjunto de dados derivados no modelo, e um esquema estrela é uma projeção dele, ambos gerados e ambos portáveis entre motores. Você ainda decide o que vira hub, o grão de um satélite e como dividir. Depois de decidido, a decisão vive no modelo, e nenhum ETL a prende a um único warehouse.

Você declara os dois padrões com **dois atalhos** em vez de views escritas à mão. Eles são os blocos de que todo esquema estrela e todo Data Vault são feitos, e não prendem você a nenhum dos dois métodos:

- **`entity`** é uma projeção de uma fonte com chave, sem duplicatas, que pode guardar histórico. Declare a chave, os atributos e um modo de histórico, e o Provisa constrói uma view materializada. Peça histórico e ele constrói em vez disso uma **MV bitemporal** (`scd2` → delta, `snapshot` → snapshot). Uma única construção dá a você uma **dimensão** de Kimball (SCD1 ou SCD2) ou um **hub com satélite** de Data Vault.
- **`fact`** se une a chaves de entidade, se reduz a um grão declarado e agrega medidas. O Provisa constrói uma MV de agregado mais os relacionamentos registrados com as entidades. Uma única construção dá a você uma **tabela de fatos** em estrela ou um **link** de Data Vault; um fato sem medidas é um link de puro conjunto de chaves.

Cada `entity` ou `fact` vira exatamente as views materializadas, as configurações bitemporais e os relacionamentos que um modelador escreveria à mão, então o warehouse fica no modelo e muda de motor sem remodelar. Declare um na interface de administração (o formulário **Model**) ou pela API de administração (`registerEntity` / `registerFact`). O modelo gera para você uma estrela de Kimball ou um Data Vault; não impõe nenhum dos dois.

### Viagem no tempo {: #time-travel }

Viajar no tempo significa guardar cada versão de uma linha em vez de sobrescrevê-la, para que você possa perguntar como os dados eram em qualquer momento passado. Os motores diferem muito na eficiência com que fazem isso, então o Provisa torna isso parte da **definição** da view materializada, seja qual for o motor de armazenamento. Declare uma vez e funciona em qualquer armazenamento capaz de guardar uma view materializada.

O que o mantém portável é ser **só de acréscimo**. Uma versão, uma vez gravada, nunca é atualizada nem apagada. O truque bitemporal usual de fechar uma linha regravando uma data de "válido até" exige um UPDATE, que muitos motores não fazem de forma barata, ou nem fazem, sobre um armazenamento federado. Então cada atualização **acrescenta**, e qual versão valia em um dado momento é descoberto na leitura, a partir do log. Há dois jeitos de acrescentar:

- **Snapshot** acrescenta o conjunto inteiro recém-obtido, carimbado com a hora de sistema da atualização. Não há comparação de diferenças e é correto em todo motor, mas o armazenamento cresce uma cópia inteira por atualização.
- **Delta** acrescenta só o que mudou, mais marcas de exclusão para as chaves removidas. O próprio motor calcula o delta, com anti-joins dentro de um `INSERT … SELECT`. O Provisa nunca o junta linha a linha. É menor e precisa de uma chave de entidade.

O Provisa gerencia assim o tempo de sistema, quando ele registrou uma versão. O tempo de validade, quando um fato é verdade no negócio, vem do próprio SELECT da view e é mantido. Motores que fazem melhor, como snapshots nativos do Iceberg ou um MERGE que toca menos linhas, podem ser usados por trás da mesma declaração; o caminho só de acréscimo é o piso correto em toda parte.

A leitura não precisa de sintaxe especial. Uma consulta simples em uma MV bitemporal devolve o estado **atual**, reconstruído a partir do log. Para voltar no tempo, envie um cabeçalho `X-Provisa-As-Of: <timestamp>` e a consulta inteira é respondida como o acervo estava naquele momento, do mesmo jeito em todo armazenamento. Acrescente `X-Provisa-As-Recorded` para ler os dados como o Provisa os tinha registrado em um momento, para que uma correção registrada depois não mude a reprodução do passado. Ative isso para qualquer view materializada na interface de administração (o controle **Time Travel**: desligado, snapshot ou delta, mais uma chave de entidade) ou pela API de administração.

Alcançabilidade e atualização juntas formam um modelo geral de federação: uma definição do que é ao vivo, do que é copiado e de quão atual cada cópia fica, independente do que qualquer motor alcança. O modelo é portável, então o seu acervo não fica preso ao fornecedor cuja federação hoje alcança mais fontes.

## Recursos {: #features }

### Interfaces de consulta {: #query-interfaces }

Estas são as linguagens e APIs estruturadas em que você escreve consultas. Cada uma tem sua própria sintaxe e semântica. A governança (RLS, mascaramento, visibilidade de colunas, imposição de relacionamentos) se aplica do mesmo jeito a todas elas, seja qual for o protocolo de rede que as entrega.

- **GraphQL.** Esquemas por papel com visibilidade por campo, filtragem, paginação por cursor e consultas de agregação (`count`, `sum`, `avg`, `min`, `max`). O esquema oferece apenas relacionamentos registrados, então toda consulta é estruturalmente válida por construção, e o GraphQL é o caminho mais rápido para uma consulta simples correta. O Apollo APQ está incluído. As consultas são calculadas por hash e registradas no servidor, as chamadas seguintes enviam só o hash por HTTP GET, e as respostas passam a ser cacheáveis em CDN sem mudança alguma no cliente. Tabelas de consulta abaixo de um limite de linhas configurável aparecem como tipos enum.
- **SQL.** SQL completo sobre todas as fontes, sem restrições e mais expressivo que o GraphQL. Escreva SQL padrão, subconsultas correlacionadas incluídas, e ele roda entre fontes sem mudanças. Uma consulta de fonte única é roteada direto ao driver (menos de 100 ms).
- **Cypher.** A linguagem de consulta de grafos roda sobre o mesmo modelo. Você pode percorrer relacionamentos como arestas de grafo, unir fontes e seguir caminhos de comprimento variável. A governança se aplica como no GraphQL e no SQL.
- **API de modelo gRPC.** Um `.proto` gerado a partir do esquema registrado, com RPCs tipadas de consulta e de inserção para cada tabela na raiz do esquema de um papel, e respostas em streaming. Como o GraphQL, ela é dirigida por esquema, com o modelo de registro como contrato e o protobuf como codificação de rede. É uma interface de consulta completa por tabela, enquanto o Arrow Flight é um transporte de streaming colunar.
- **JSON:API.** Uma API de consulta estruturada em `/data/jsonapi/{table}`, somente HTTP por desenho. Ela suporta JSON:API 1.1 com conjuntos de campos esparsos (`fields[table]=col1,col2`), expressões de filtro (`filter[field][op]=value`), documentos compostos (`include=relation`) e ordenação. Ela consulta uma tabela por vez com uma sintaxe de filtro padrão, então use SQL ou GraphQL quando precisar de uma linguagem de consulta de uso geral.
- **Explorador de linguagem de consulta.** Escreva uma consulta GraphQL e veja traduções ao vivo em **SQL Semântico** e **Cypher** em painéis laterais; copie qualquer uma ou vá direto ao editor SQL ou de Grafo. Um fluxo prático é esboçar fragmentos de consulta em GraphQL e depois costurar o SQL resultante em views ou relatórios complexos.

O Explorer mostra uma consulta GraphQL ao lado de suas traduções ao vivo em SQL e Cypher:

![Query Language Explorer](docs/images/query-explorer.png)

O modelo também aparece como um grafo vivo, com rótulos de domínio e de nó, tipos de relacionamento e travessias de comprimento variável:

![Graph Visualization](docs/images/graph-view.png)

### Ferramentas de composição de consulta {: #query-composition-tools }

Estas ferramentas ajudam você a escrever consultas nas linguagens acima. Elas mesmas não são linguagens de consulta.

- **Consulta em linguagem natural.** Um pipeline NL→SQL/Cypher/GraphQL que roda no Claude. Descreva o que você quer em inglês simples, e o pipeline escreve uma consulta na linguagem que você escolher, com um laço interativo de validação antes de qualquer execução.

![Natural Language Query](docs/images/natural-language.png)

### Protocolos de rede {: #wire-protocols }

Estes são os protocolos de conexão. SQL, GraphQL e Cypher trafegam por eles, e o protocolo escolhido não muda nem a interface de consulta nem o comportamento da governança.

- **pgwire.** Qualquer cliente PostgreSQL (psql, DBeaver, DataGrip, asyncpg, SQLAlchemy, pandas `read_sql`) se conecta na porta 5439 como se fosse um servidor Postgres. Ele aceita somente SQL, e o pipeline completo de governança se aplica. O Provisa responde `pg_catalog` e `information_schema` a partir de um catálogo em memória, então navegadores de esquema funcionam sem uma ida e volta ao catálogo. O TLS é opcional.
- **Bolt (Neo4j).** Qualquer cliente Neo4j (Neo4j Browser, Bloom, drivers oficiais) se conecta pelo protocolo Bolt e roda Cypher sobre o esquema registrado. Cada papel que o usuário tem aparece como um banco `provisa_<role>`. A governança é a mesma de todo outro transporte, e o TLS é opcional.
- **Arrow Flight.** Streaming colunar de alta vazão sobre gRPC, com GraphQL ou SQL como entrada da consulta. Os conjuntos de resultado são ilimitados, nada é materializado no servidor, e você não precisa de infraestrutura separada.
- **JDBC.** Conecta ferramentas de BI como Tableau, Power BI e DBeaver.
- **WebSocket / SSE.** As subscriptions entregam eventos de mudança quase em tempo real, apoiadas em PG nativo, MongoDB nativo, CDC ou polling. Elas também são expostas pelo Kafka.

### Fontes de dados {: #data-sources }

- **Qualquer banco de dados SQL, API ou armazenamento de arquivos.** Os conectores genéricos (resolvedores de código, GraphQL, OpenAPI e JDBC) alcançam bem além dos nomeados, assim como os serviços PostgreSQL hospedados e os formatos de arquivo do File Crawler. PostgreSQL, MySQL, MongoDB, Cassandra, Elasticsearch, Neo4j, triplestores SPARQL, Kafka, Google Sheets, Kaggle, Salesforce, ServiceNow, Stripe e o resto ficam atrás de uma única API. Fontes de grafo e RDF ficam em pé de igualdade com as relacionais.
- **Roteamento inteligente.** Uma consulta de fonte única é roteada direto ao driver (menos de 100 ms). Uma consulta de várias fontes é roteada pelo motor, no seu próprio cluster ou nos workers embutidos.
- **Fontes de API.** Registre endpoints REST, GraphQL, gRPC, WebSocket ou RSS como tabelas consultáveis, com auxiliares de SPARQL incluídos. Joins entre fontes de API e fontes relacionais não exigem configuração extra.
- **Introspecção de esquema remoto.** Aponte para qualquer endpoint GraphQL, OpenAPI ou gRPC, e suas operações documentadas aparecem como tabelas consultáveis, nós e arestas de grafo, com governança completa aplicada por cima.
- **Fontes de arquivo.** Arquivos CSV, Parquet e SQLite viram tabelas consultáveis, a partir de caminhos locais ou de armazenamento de objetos remoto (`s3://`, `ftp://`, `sftp://`).
- **Conjuntos de dados do Kaggle.** Pesquise o catálogo público do Kaggle por busca ao vivo autenticada por token e registre um conjunto de dados sem download manual. Ele é registrado como uma única fonte de arquivo cujas tabelas são descobertas automaticamente. Só pacotes CSV e Parquet são suportados.
- **Integração Kafka.** Tópicos lidos como tabelas somente-leitura, e resultados de consulta podem ir para sinks Kafka.
- **Gatilhos agendados.** Gatilhos cron e de intervalo (APScheduler) disparam webhooks, mutações ou publicações em sinks Kafka.
- **Dicas de roteamento de consultas.** Comentários SQL sobrepõem as decisões automáticas de roteamento.

![Data Sources](docs/images/data-sources.png)

Você registra fontes, arquivos e endpoints remotos como tabelas governadas pela UI:

![Table Registration](docs/images/table-registration.png)

### Segurança e Governança {: #security-governance }

- **Segurança em nível de linha.** O Provisa injeta uma cláusula WHERE por tabela e por papel.
- **Mascaramento de colunas.** Cada coluna pode ser mascarada por regex, constante ou truncamento, com bypass por papel.
- **Presets de coluna.** O servidor injeta valores estáticos ou de variáveis de sessão em inserções e atualizações. Eles não aparecem nos tipos de entrada de mutação.
- **Permissões de escrita.** `writable_by` controla o acesso de mutação por coluna.
- **Papéis herdados.** Os papéis herdam RLS, visibilidade e mascaramento de um papel pai, recursivamente.
- **Funções rastreadas e webhooks.** Funções do banco e webhooks de saída são expostos como mutações GraphQL com formatos de retorno tipados.
- **Hook de aprovação ABAC.** Um hook autoriza as requisições antes da execução. Ele roda por transporte webhook, gRPC ou unix_socket, em escopo de tabela, fonte ou global, com uma política de fallback configurável.
- **Autenticação plugável.** Firebase, Keycloak, OAuth 2.0, ou autenticação simples para testes.

![Security Roles](docs/images/security-roles.png)

### Entrega e desempenho {: #delivery-performance }

- **Views materializadas como transformações registradas.** Uma MV registra o seu formato de join ou SQL, os sinais de entrada por fonte a partir dos quais foi construída (snapshot do Iceberg, marca d'água de RDB) e uma verificação de determinismo no registro. Como a transformação é registrada, o Provisa pode reescrever uma consulta, ou parte dela, sobre uma MV atualizada sem que você mude a consulta. A correspondência funciona sobre padrões de join e aceita correspondências parciais, então uma MV que cobre um subconjunto dos joins ainda se aplica, e os demais joins são mantidos.
- **Inlining de tabelas quentes.** Tabelas de consulta pequenas e muito juntadas são embutidas como CTEs VALUES no plano de consulta, o que elimina idas e voltas entre fontes para os dados de dimensão.
- **Cache de consultas.** Um cache de resultados no Redis é particionado por papel e RLS, e um cache de hash do APQ está incluído.
- **Observabilidade como dado.** Traces distribuídos, métricas e logs são coletados pelo OpenTelemetry, compactados em Iceberg no S3 e registrados como tabelas consultáveis (`traces`, `metrics`, `logs`, `queries`) no esquema. Consulte-os com SQL, GraphQL ou Cypher ao lado dos seus dados de negócio. Junte uma tabela `customers` a `queries`, por exemplo, para ver quem executou o quê e quanto tempo levou.

### Administração e integração {: #administration-integration }

- **API de administração.** O GraphQL em `/admin/graphql` cobre upload e download de configuração, edição de relacionamentos e aprovação de consultas.
- **Visualizador de relatórios.** `/admin/reports` lista as views de gerenciamento embutidas do domínio ops e quaisquer relatórios personalizados registrados. Exige a capacidade `observability`.
- **Pré-visualização de tabela.** Toda tabela registrada tem um visualizador de dados governados paginado no servidor, com filtros empurrados para baixo, group-by em vários níveis e exportação CSV.
- **GraphQL Voyager.** Uma visualização interativa, com escopo por papel, do esquema como um diagrama entidade-relacionamento.
- **Descoberta de relacionamentos por LLM.** O Claude sugere candidatos a chave estrangeira.
- **Cliente Python.** `pip install provisa-client` entrega resultados GraphQL e SQL como DataFrames, resultados do Arrow Flight como Tables do pyarrow, um dialeto SQLAlchemy e suporte a ADBC.
- **Ingestão de dados.** Endpoints HTTP aceitam dados de evento JSON enviados.
- **Importação Hasura v2 / DDN.** Converta metadados do Hasura v2 ou o YAML de supergraph do DDN para a configuração do Provisa.
- **Apollo Federation.** Exponha o Provisa como um subgraph Apollo Federation v2.

O GraphQL Voyager desenha o esquema de um papel como um diagrama entidade-relacionamento:

![Schema Voyager](docs/images/schema-voyager.png)

Relacionamentos são registrados, aprovados e impostos como os únicos caminhos de JOIN legais:

![Relationships](docs/images/relationships.png)

## Modelo de segurança {: #security-model }

O Provisa aplica um modelo de segurança em camadas a toda linguagem de consulta (GraphQL, SQL, Cypher) e a todo transporte (REST, gRPC, Arrow Flight, JDBC, pgwire, Bolt, WebSocket), e nenhum caminho de consulta o contorna. Ninguém precisa se lembrar de nada. Adicione uma fonte, uma coluna ou um relacionamento, e toda camada se aplica a ele de uma vez, sem nada extra a registrar.

As camadas se aplicam em ordem, e uma requisição precisa passar por cada uma antes de a próxima ser verificada.

### Camada 0 — Filtragem de introspecção {: #layer-0-introspection-filtering }

O esquema e o catálogo que um papel vê contêm apenas as tabelas da sua lista `domain_access` e as colunas que passam nas suas regras `visible_to`. O que está fora do acesso do papel não pode ser consultado, autocompletado nem sequer inferido como existente. Isso cobre o esquema GraphQL, o catálogo SQL e o navegador de esquema do editor de consultas.

### Camada 1 — Acesso público {: #layer-1-public-access }

Tabelas em domínios sem restrição `domain_access` são visíveis a toda identidade autenticada, sem mais nada a configurar.

### Camada 2 — Acesso a domínio {: #layer-2-domain-access }

Cada papel carrega uma lista `domain_access` de IDs de domínio, e uma consulta que toca uma tabela fora desses domínios é recusada antes de executar. Esta é a fronteira ampla de propriedade. Um papel de RH não alcança tabelas financeiras, seja como o SQL for escrito.

### Camada 3 — Segurança em nível de linha {: #layer-3-row-level-security }

Confirmado o acesso ao domínio, predicados `WHERE` por tabela e por papel são acrescentados a cada `SELECT` na execução e avaliados sobre os dados brutos. Uma gerente regional que consulta uma tabela de pedidos compartilhada vê só as linhas da sua região, mesmo com `SELECT *`.

### Camada 4 — Visibilidade e mascaramento de coluna {: #layer-4-column-visibility-and-masking }

Colunas cuja lista `visible_to` deixa de fora o papel solicitante são removidas da saída. Colunas com regra de mascaramento têm os valores trocados por ocultação via regex, uma constante ou truncamento antes de os resultados saírem do servidor. O mascaramento vale em toda linguagem de consulta e todo formato de saída.

### Camada 5 — Guarda de predicado {: #layer-5-predicate-guard }

Colunas mascaradas são recusadas em cláusulas `WHERE` e `HAVING`. Do contrário, quem consulta poderia descobrir o valor real por busca binária num filtro, mesmo com a saída mascarada. A recusa acontece na análise da consulta, antes de qualquer execução.

### Governança de relacionamento {: #relationship-governance }

No SQL, uma condição de JOIN deve corresponder a um relacionamento registrado e aprovado entre as tabelas, e um join não aprovado é recusado. Cada relacionamento carrega um motivo e uma descrição legíveis, que dizem às pessoas e à IA por que o caminho existe. Isto é política de governança. Não é uma fronteira rígida de segurança. As camadas 2 a 5 valem seja qual for o formato do join, então um contorno deliberado não expõe nada que o papel não alcançaria com duas consultas separadas, e toda tentativa é registrada para auditoria.

Nenhum join inválido roda nos seus dados. Os papéis são governados por padrão, e sair disso significa conceder de propósito o direito `ignore_relationships` a um papel de confiança. O token OAuth de um cliente de IA corresponde a um papel, então o cliente recebe as mesmas camadas que uma pessoa. Catálogos de dados com uma camada de contexto dizem à IA o que ela deveria fazer; o Provisa impõe o que ela pode fazer.

---

Um papel com acesso de domínio, RLS e colunas mascaradas tem toda camada ativa ao mesmo tempo, porque cada camada é configurada por conta própria e se aplica a qualquer consulta que toque um objeto governado.

## Início rápido {: #quick-start }

### pip (qualquer SO) {: #pip-any-os }

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install provisa
provisa run --demo
```

O Provisa roda em Python 3.12. Os extras acrescentam capacidades: `provisa[vector]` acrescenta a biblioteca em que rodam os modelos de embeddings locais (a busca no catálogo, a biblioteca de referência) e `provisa[demo]` o verificador que a varredura de qualidade de dados da demo executa. No Linux, acrescente `--extra-index-url https://download.pytorch.org/whl/cpu` a uma instalação com `vector` para obter o torch somente de CPU. `provisa run --demo` inicia a API na porta 8000 e a UI na porta 3000, implanta a demo de pet store incluída e abre o navegador. Execute uma primeira consulta nela:

```bash
curl -X POST http://localhost:8000/data/sql \
  -H "Content-Type: application/json" \
  -d '{"sql": "SELECT * FROM pet_store.inquiries LIMIT 5"}'
```

### macOS

1. Baixe [Provisa-macOS.dmg](https://provisa.dev/dl/macos) (sempre a versão mais recente)
2. Arraste **Provisa.app** para `/Applications` e clique duas vezes para abrir
3. A primeira execução completa uma configuração única (~2 min, sem internet necessária)
4. Abra o Terminal:

```bash
provisa start   # start all services
provisa open    # open the UI in your browser
```

### Linux

1. Baixe [Provisa-linux-x86_64.AppImage](https://provisa.dev/dl/linux) (sempre a versão mais recente)
2. Torne-o executável e execute-o. A primeira execução completa uma configuração única (sem internet necessária):

```bash
chmod +x Provisa-*-linux-x86_64.AppImage
./Provisa-*-linux-x86_64.AppImage
provisa start && provisa open
```

### Windows

1. Baixe [Provisa-windows-x64.exe](https://provisa.dev/dl/windows) (sempre a versão mais recente)
2. Execute o instalador. Ele não exige privilégios de administrador.
3. Abra **Provisa First Launch** no Menu Iniciar. Ele completa uma configuração única (~5 min, sem internet necessária).
4. Abra um novo terminal:

```bash
provisa start
```

### Primeira consulta {: #first-query }

No desenvolvimento local (`PROVISA_MODE=test`), nenhuma credencial é necessária. Em produção, você se autentica com um token Bearer, e o Provisa lê o papel a partir dele.

```bash
# Local dev — no auth required, role defaults to admin
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'

# Ad-hoc SQL works the same way
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "SELECT id, amount, region FROM orders"}'

# Production — authenticate with a Bearer token; role is derived from the token
curl -X POST https://provisa.example.com/data/graphql \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'
```

### JDBC (Tableau, DBeaver, Power BI)

Baixe [provisa-jdbc.jar](https://provisa.dev/dl/jdbc) (sempre a versão mais recente) e adicione-o ao caminho de drivers da sua ferramenta de BI.

```text
# Provisa installed on this machine
jdbc:provisa://localhost:8000?flight_port=8815
# a server with an https address
jdbc:provisa:https://provisa.example.com
```

A URL indica a porta da API, onde o driver faz login. `flight_port` é a porta do Arrow Flight, de onde os resultados são transmitidos. Com um endereço https, as duas conexões usam TLS.

Autentique-se com seu usuário e senha do Provisa, e o servidor atribui o seu papel.

Veja [docs/integrations.md](docs/integrations.md) para os passos de configuração do Tableau e Power BI.

### Protocolo de rede PostgreSQL (pgwire) {: #postgresql-wire-protocol-pgwire }

O Provisa fala o protocolo de rede do PostgreSQL na porta 5439. Qualquer cliente que se conecte ao Postgres se conecta ao Provisa, sem driver nem adaptador e sem mudança nas suas ferramentas existentes.

**O nome de usuário do PostgreSQL seleciona o papel do Provisa.** Com `provider: none` (modo trust), a senha é ignorada e qualquer nome de papel configurado é aceito como nome de usuário. Conecte-se como `analyst`, `admin` ou qualquer outro papel para ver a visão governada dos dados desse papel. Com `provider: simple`, a senha é validada por bcrypt. Os outros provedores (`firebase`, `keycloak`, `oauth`) não são suportados pelo pgwire.

```bash
# psql — connect as analyst role
psql -h localhost -p 5439 -U analyst

# psql — connect as admin role
psql -h localhost -p 5439 -U admin

# asyncpg (Python) — role = username, password ignored in trust mode
conn = await asyncpg.connect(host="localhost", port=5439, user="analyst", password="x")
rows = await conn.fetch("SELECT id, amount FROM orders WHERE region = 'west'")

# SQLAlchemy
engine = create_engine("postgresql+psycopg2://analyst:x@localhost:5439/provisa")

# pandas
df = pd.read_sql("SELECT * FROM orders", engine)
```

Toda consulta passa pelo pipeline de governança completo, então acesso a domínios, RLS, mascaramento e proteção de predicados valem exatamente como em GraphQL e REST. Navegadores de esquema (DBeaver, DataGrip, pgAdmin) funcionam sem configuração. O Provisa responde às consultas `pg_catalog` e `information_schema` deles a partir de um catálogo em memória limitado ao acesso a domínios do papel, então os usuários veem só as tabelas e colunas que podem consultar.

Aqui o DataGrip navega pelo esquema governado e pelo seu diagrama de chaves estrangeiras por pgwire, sem driver nem adaptador:

![Provisa in DataGrip over pgwire](docs/images/pgwire-datagrip.png)

O TLS é habilitado configurando `PROVISA_PGWIRE_CERT` e `PROVISA_PGWIRE_KEY`. A porta é configurável via `PROVISA_PGWIRE_PORT` (padrão `5439`).

### Bolt (protocolo de rede Neo4j) {: #bolt-neo4j-wire-protocol }

O Provisa também fala o protocolo **Bolt** do Neo4j, então ferramentas nativas de grafo se conectam diretamente e rodam Cypher sobre o esquema registrado. Nada é exportado, e você não precisa de um banco de grafos separado. Aponte o **Neo4j Browser** ou o **Bloom** para o Provisa e percorra relacionamentos entre fontes sob a mesma governança (acesso a domínio, RLS, mascaramento).

Aqui o Neo4j Browser roda Cypher contra o Provisa. Seus rótulos de nó, tipos de relacionamento e chaves de propriedade vêm todos do esquema registrado:

![Provisa in Neo4j Browser over Bolt](docs/images/bolt-neo4j-browser.png)

Ative-o definindo `PROVISA_BOLT_PORT` (o padrão do Neo4j é `7687`), e ligue o TLS com `PROVISA_BOLT_CERT` e `PROVISA_BOLT_KEY`. Cada papel do Provisa que o usuário autenticado tem aparece como um banco de dados selecionável `provisa_<role>` (o seletor `provisa_admin` acima). Escolher um restringe a sessão aos direitos de domínio desse papel, e o usuário nunca pode ir além dos papéis que tem.

### Cliente Python {: #python-client }

```bash
pip install provisa-client                       # core
pip install "provisa-client[pandas]"             # + DataFrame support
pip install "provisa-client[sqlalchemy]"         # + SQLAlchemy dialect
pip install "provisa-client[adbc]"               # + ADBC over Arrow Flight
```

```python
from provisa_client import ProvisaClient, connect

# GraphQL → DataFrame
client = ProvisaClient("http://localhost:8000", username="alice", password="secret")
df = client.query_df("{ orders { id amount region } }")

# SQL → DataFrame
df = client.query_df("SELECT id, amount, region FROM orders WHERE region = 'west'")

# Arrow Flight → pyarrow Table (high-throughput columnar)
table = client.flight("{ orders { id amount region } }")

# DB-API 2.0 (PEP 249) — GraphQL or SQL, detected automatically
with connect("http://localhost:8000", username="alice", password="secret") as conn:
    cur = conn.cursor()

    # GraphQL
    cur.execute("{ orders { id amount region } }")
    rows = cur.fetchall()

    # SQL (routed through governance engine — RLS and masking applied)
    cur.execute("SELECT id, amount FROM orders WHERE region = %s", ("west",))
    rows = cur.fetchall()

# SQLAlchemy dialect — provisa+http:// or provisa+https://
from sqlalchemy import create_engine, text
import pandas as pd

engine = create_engine("provisa+http://alice:secret@localhost:8000")

# pandas read_sql — GraphQL or SQL
df = pd.read_sql("{ orders { id amount region } }", engine)
df = pd.read_sql("SELECT id, amount, region FROM orders WHERE region = 'west'", engine)

# raw execute
with engine.connect() as conn:
    rows = conn.execute(text("SELECT id, amount FROM orders")).fetchall()

# role URL parameter
engine = create_engine(
    "provisa+http://alice:secret@localhost:8000?role=analyst"
)

# ADBC — Arrow-native streaming via Flight
from provisa_client.adbc import adbc_connect
with adbc_connect("http://localhost:8000", user="alice", password="secret") as conn:
    with conn.cursor() as cur:
        cur.execute("{ orders { id amount } }")
        table = cur.fetch_arrow_table()
```

Veja [docs/python-client.md](docs/python-client.md) para a referência completa.

## Documentação {: #documentation }

| Tópico | Doc |
| --- | --- |
| Início rápido para desenvolvedores (rodando a partir do código-fonte) | [docs/quickstart.md](docs/quickstart.md) |
| Referência completa de configuração YAML | [docs/configuration.md](docs/configuration.md) |
| Referência de endpoints (GraphQL, REST, Flight, gRPC) | [docs/api-reference.md](docs/api-reference.md) |
| Design de sistema e mapa de componentes | [docs/architecture.md](docs/architecture.md) |
| Modelo de segurança (RLS, mascaramento, autenticação) | [docs/security.md](docs/security.md) |
| Armazenamento de segredos e referências `${secret:NAME}` | [docs/secrets.md](docs/secrets.md) |
| Glossário de negócios e curadoria de termos | [docs/ontology.md](docs/ontology.md) |
| Ambientes (dev / staging / prod) | [docs/environments.md](docs/environments.md) |
| Criar ambientes de teste (perfilamento, dados falsos, dados sintéticos) | [docs/test-data.md](docs/test-data.md) |
| Referência dos métodos de dados falsos | [docs/fake-methods.md](docs/fake-methods.md) |
| Executar e criar demos em um notebook (engenheiros de vendas) | [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md) |
| Tipos de fonte suportados | [docs/sources.md](docs/sources.md) |
| Subscriptions SSE | [docs/subscriptions.md](docs/subscriptions.md) |
| JDBC, ferramentas de BI, clientes Arrow Flight, Apollo Federation | [docs/integrations.md](docs/integrations.md) |
| Cliente Python (`provisa-client`) | [docs/python-client.md](docs/python-client.md) |
| API de administração | [docs/admin.md](docs/admin.md) |
| Implantação (Docker Compose, Kubernetes, macOS) | [docs/deployment.md](docs/deployment.md) |
| Importação Hasura v2 / DDN | [docs/import.md](docs/import.md) |
| Como uma mudança vira uma release | [docs/release-process.md](docs/release-process.md) |
| Fluxo de trabalho de release (tags alpha/beta/stable) | [docs/releasing.md](docs/releasing.md) |

## Dimensionamento {: #sizing }

O Provisa inclui workers de consulta embutidos para consultas de várias fontes. No primeiro lançamento você escolhe um orçamento de RAM; o Provisa deriva automaticamente o número de workers.

| RAM do host | Workers | Carga de trabalho típica |
| --- | --- | --- |
| < 24 GB | 0 | Desenvolvimento, consultas de fonte única, equipes pequenas |
| 24–47 GB | 1 | Equipe pequena, consultas moderadas entre fontes |
| 48–95 GB | 2 | Implantação departamental, uso misto de BI + notebook |
| 96 GB+ | 4 | Departamento grande, cargas de trabalho concorrentes pesadas entre fontes |

O número de workers pode ser alterado a qualquer momento editando `~/.provisa/config.yaml` (`federation_workers: N`) e executando `provisa restart`. Defina como `0` para rodar apenas coordenação (nó único).

### Escalando além de uma única máquina {: #scaling-beyond-a-single-box }

**Escalonamento horizontal.** Rode várias instâncias do Provisa atrás de um balanceador de carga. Cada instância é um sistema completo. Toda instância deve apontar para o mesmo banco de configuração (defina `CONFIG_DB_HOST` nas máquinas secundárias), e elas podem compartilhar uma instância do Redis (`REDIS_URL`) para um único cache. A maioria das consultas se distribui entre as instâncias sem mudança alguma. Um join entre fontes muito grande pode superar uma única instância, e então você precisa de uma máquina maior ou de um cluster de motor externo.

**Redis compartilhado.** Defina `REDIS_URL` em cada instância para apontar para um Redis externo. As entradas de cache de uma instância ficam então disponíveis para todas elas, o que melhora as taxas de acerto no cluster.

**Traga o seu próprio cluster de motor.** Aponte o Provisa para um cluster de motor externo existente em vez dos workers embutidos. Recomendamos isso para implantações de grande escala ou em nuvem, e [docs/deployment.md](docs/deployment.md) cobre a configuração.

## Contribuindo {: #contributing }

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/simpleishard-llc/provisa?quickstart=1)

Abra o repositório no dev container e você poderá executar os testes sem nenhuma outra configuração. No VS Code, instale a extensão Dev Containers e execute **Dev Containers: Reopen in Container**. No GitHub, escolha **Code → Codespaces → Create codespace**. O contêiner traz as toolchains fixadas de Python, Rust, Go e Node e o Docker para os testes que iniciam os próprios contêineres. É um único contêiner: os testes unitários executam o PostgreSQL (com pgvector) embutido, a partir do wheel do pgserver. Esse wheel não tem build para Linux aarch64 ([docs/cli.md](docs/cli.md)), então, em um contêiner local no Apple silicon, os testes que precisam do PostgreSQL não conseguem iniciá-lo; o Codespaces roda em x86_64 e o tem. A primeira construção sincroniza as dependências Python, compila os codificadores Rust e instala os pacotes da UI.

Quando terminar, este comando executa a suíte unitária:

```bash
pytest tests/unit -n auto
```

Para os testes unitários da UI, execute `npm run test:unit` em `provisa-ui`.

Para trabalhar no Provisa, clone `main`. Para executá-lo, instale uma release. Uma funcionalidade ou correção começa em `main` e entra em `main`, e [docs/release-process.md](docs/release-process.md) explica como as releases são cortadas a partir dela. Veja [CONTRIBUTING.md](https://github.com/simpleishard-llc/provisa/blob/main/CONTRIBUTING.md) para a versão curta.

## Licença {: #license }

Business Source License 1.1 (sem modificações, conforme os pactos de Licenciante da MariaDB). Cada
versão lançada converte-se para a Change License (GPL v2.0 ou posterior) no 4º
aniversário de seu lançamento público; código atual e recente permanece sob BSL.
Uso em produção acima dos limites do Additional Use Grant (menos de 100
funcionários/contratados e menos de US$ 1 milhão de receita do ano anterior) requer uma licença
comercial. Veja [LICENSE](LICENSE).

O Licenciante não consente com o uso deste trabalho para treinamento de IA/ML. Veja
[NOTICE](NOTICE), [ai.txt](ai.txt) e [robots.txt](robots.txt). Para licenças comerciais
ou de treinamento de IA: <support@provisa.dev>
