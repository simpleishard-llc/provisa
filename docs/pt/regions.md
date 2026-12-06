# Regiões {: #regions }

Uma região é uma definição lógica e um cluster vinculado a ela. O cluster tem seu próprio motor e seus próprios armazenamentos; a definição diz para que serve a região.

Fontes, tabelas, relacionamentos, funções, regras de linha e de coluna, visões e configurações de frescor são declaradas uma vez e são as mesmas em todas as regiões. Motor e armazenamentos são por região.

A atribuição de região vincula uma tabela a um cluster específico. A réplica dela é construída e atualizada ali, e as leituras de outras regiões passam por essa réplica. As regras de linha e de coluna que você escreve decidem o que quem lê em outras regiões pode ver.

## Uma região é um motor com seus armazenamentos em um lugar {: #a-region-is-an-engine-and-its-stores-in-a-place }

Cada região guarda seus dados em seis papéis de armazenamento.

| Armazenamento | O que guarda |
| --- | --- |
| `engine` | O motor de federação que executa instruções nesta região |
| `replicas` | Réplicas das tabelas atribuídas aqui e das tabelas sem região que esta região copia |
| `views` | As cópias de visões materializadas desta região |
| `cache` | Respostas em cache |
| `state` | Estado de construção e de atualização |
| `record` | O registro de cada requisição atendida aqui |

Uma mudança no modelo chega a cada região pelo mesmo carimbo. Cada região então converge para ela no seu próprio ritmo.

## Declarando e atribuindo regiões {: #declaring-and-assigning-regions }

As **regiões da plataforma** são declaradas na página Platform pelo admin da plataforma. Cada região tem um `id`, uma `description`, um ou mais `purposes` e uma lista opcional de `data_addresses` para o seletor de nó de dados da UI (tratado abaixo). O id é em minúsculas e tem até 40 caracteres. A descrição e as finalidades aparecem onde quer que a região seja listada, na UI e nas mensagens de erro.

Cinco finalidades descrevem por que uma região existe:

| Finalidade | Significado |
| --- | --- |
| `residency` | Os dados devem ficar em uma jurisdição específica |
| `workload` | Separa uma categoria de carga de trabalho das demais |
| `latency` | Colocada perto de usuários ou fontes para um tempo de resposta menor |
| `resilience` | Um local de failover ou de recuperação |
| `dedicated` | Infraestrutura reservada para uma organização, para a sua própria soberania |

Use esses valores para descrever para que serve cada região. As regras de linha e de coluna que você escreve são onde a distinção vive; as regiões `residency` e `workload` roteiam e armazenam de forma idêntica.

As **regiões da organização** são concedidas pelo admin da plataforma, também na página Platform. O admin da plataforma concede uma ou mais regiões da plataforma a uma organização e define o armazenamento de cada papel em cada região concedida. Toda organização nova recebe uma concessão padrão, então uma organização de autoatendimento começa com uma região funcional sem nenhuma configuração manual.

O admin da organização vê suas regiões e seus armazenamentos somente para leitura em **Admin > Regions**. Dentro dessas regiões concedidas, o admin da organização pode definir onde tabelas e fontes são atribuídas, e pode configurar concessões `data_residency` em funções e a região padrão para objetos recém-registrados.

Um nó inicia em uma região com `provisa run --region <id>` e atende essa região para cada organização que a usa. Com regiões declaradas, um nó iniciado sem `--region` se recusa a iniciar e imprime os ids de região disponíveis.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
    - id: us
      description: "US operations cluster, Virginia"
      purposes: [workload, latency]

stores:
  - { id: eu_engine, url: "${secret:eu-trino-url}", kind: trino }
  - { id: us_engine, url: "${secret:us-trino-url}", kind: trino }
  - { id: eu_data,   url: "${secret:eu-pg-url}" }
  - { id: us_data,   url: "${secret:us-pg-url}" }
  - { id: eu_cache,  url: "${secret:eu-redis-url}" }
  - { id: us_cache,  url: "${secret:us-redis-url}" }

regions:
  - { id: eu, engine: eu_engine, replicas: eu_data, views: eu_data, cache: eu_cache, state: eu_data, record: eu_data }
  - { id: us, engine: us_engine, replicas: us_data, views: us_data, cache: us_cache, state: us_data, record: us_data }
```

Ao ser carregada, a configuração é recusada, nomeando o problema, se as regiões não se encaixam. Uma região precisa nomear um armazenamento declarado para cada papel. Seus `replicas` e `views` precisam ser o mesmo armazenamento, e seu armazenamento de motor precisa nomear um `kind` de motor. Com mais de uma região de plataforma, um arquivo de motor embutido é recusado porque as outras regiões não conseguem alcançá-lo.

Várias regiões podem compartilhar o mesmo banco de dados ou armazenamento de objetos. Todo esquema e toda chave que uma região guarda leva a região, então os armazenamentos não colidem.

Uma implantação que não declara regiões tem uma região implícita e não mostra regiões em lugar nenhum. Nenhum campo de região aparece na UI e nenhuma opção `--region` é necessária. Uma configuração que nomeia uma região é recusada.

**Em um sandbox de demonstração** a página Platform fica visível e somente para leitura, com uma nota explicando que as regiões não podem ser alteradas ali. Abra-a para ver como as regiões são definidas antes das consultas de residência.

## Admin > Federation {: #admin-federation }

Quando uma organização usa regiões, **Admin > Federation** mostra uma aba por região. Cada aba é o formulário de configuração do motor do armazenamento de motor dessa região. Sem regiões, a página não tem abas e edita o único motor como antes.

## Para onde a UI de administração de um coordenador envia as requisições de dados {: #where-a-coordinators-admin-ui-sends-data-requests }

Um nó iniciado com `provisa run --mode coordinator` atende a UI de administração, mas nenhuma requisição de dados. Uma UI que ele atende envia, portanto, toda requisição de dados (tudo sob `/data`) a um nó de dados que você escolhe, levando junto o seu login. Escolha-o em **Data node** na barra de navegação. O menu lista os endereços que o coordenador oferece para a região da organização, e você pode digitar outro endereço `http` ou `https` no lugar. A sua escolha é mantida neste navegador para a organização. Uma UI atendida por um nó `every`, o modo padrão, envia as requisições de dados ao seu próprio endereço e não mostra o menu **Data node**.

Liste os endereços a oferecer em cada região da plataforma como `data_addresses`. Cada um é uma URL `http` ou `https` absoluta, sem query string, como um balanceador de carga ou o endereço de um único nó.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
      data_addresses:
        - "https://data.eu.provisa.example"
        - "https://eu-node-2.provisa.example:8001"
```

Uma região sem endereços declarados oferece em seu lugar os seus nós `query` e `every` ao vivo registrados. Cada nó é listado em seu `PROVISA_NODE_URL`; nós sem um não são oferecidos. Em uma implantação sem regiões declaradas, o coordenador oferece os próprios nós da mesma forma.

As requisições de dados então passam de um endereço para outro. Um nó de dados responde ao preflight de origem cruzada do navegador antes de verificar o login, e as suas recusas continuam legíveis entre origens.

## Atribuição de região: uma tabela nomeia sua região de origem {: #region-homing-a-table-names-its-home }

Uma tabela pode nomear uma das regiões da sua organização como região de origem. Só a região de origem constrói e atualiza a réplica da tabela, e só ela pode mantê-la quente. A partir de todas as outras regiões, as leituras vão para a réplica da região de origem, no endereço de armazenamento que o modelo nomeia. As regras de linha e de coluna de quem lê entram nessa instrução; a filtragem acontece na região de origem, e só atravessa o que quem lê pode ver.

```yaml
tables:
  - source_id: eu-shop
    schema_name: public
    table_name: customers
    region: eu
```

Algumas consequências decorrem disso:

- Nenhuma outra região lê a fonte da tabela; elas leem só a réplica da região de origem. As fontes replicadas para protegê-las de carga continuam protegidas.
- Quando a réplica não foi construída ou a região de origem não está acessível, a requisição é recusada, nomeando a região de origem. Só a réplica da região de origem pode responder à leitura.
- Uma tabela atribuída com `replicate` Never é lida ao vivo da sua fonte por todas as regiões, como qualquer tabela não replicada.
- A contagem quente de uma tabela é só o tráfego da sua região de origem.
- Uma visão materializada também pode nomear uma região. Ela é então construída só ali, e todas as outras regiões leem essa cópia da mesma forma.

Para ler a réplica de outra região, o motor da região deve ser `duckdb`, `motherduck`, `pg`, `trino` ou `trino-byo`. O armazenamento `replicas` da região de origem precisa ser um servidor PostgreSQL. A configuração nomeia ambos quando não se encaixam.

Uma fonte pode ter um nome de região. Essa região pré-preenche o formulário quando você registra uma nova tabela, e é só isso que ela faz. Mudá-la depois não move nenhuma tabela existente.

## Tabelas sem região são copiadas onde são lidas {: #unhomed-tables-are-copied-where-they-are-read }

Uma tabela que não nomeia região pode ser copiada em todas as regiões. Quando sua configuração `replicate` pede uma cópia, a região a que quem lê se conectou constrói uma no próprio armazenamento. Nas visões materializadas que não nomeiam região, cada região constrói a própria cópia no seu armazenamento de visões.

Cada região constrói as visões materializadas como o administrador da organização agindo naquela região. Assim, a cópia de cada região contém só o que um administrador ali pode ver.

## Por que usar regiões {: #why-use-regions }

### Desempenho {: #performance }

Para desempenho, não declare regras entre regiões. O modelo é o mesmo de uma única região; a atribuição de região decide onde o trabalho acontece.

- **Latência.** Quem lê se conecta à região próxima; o motor dela e as cópias locais respondem rápido.
- **Frescor.** Uma tabela atribuída onde ela muda é atualizada ali, perto da sua fonte.
- **Adequação do motor.** Cada região roda seu próprio motor. Ajuste-o ao seu data center e ao seu perfil de hardware.
- **Escala.** Duas regiões idênticas em data centers diferentes, sem atribuir tabelas, atendem cada uma os usuários mais próximos e dividem a carga.

**Exemplo: duas regiões idênticas.** Declare `east` em US-East-1 e `west` em US-West-2, ambas rodando Trino sobre armazenamento de objetos. Cada região atende quem lê mais perto dela. Ela constrói as próprias cópias e guarda as respostas em cache. Há um único cronograma de atualização; as duas regiões começam a atualizar por ele, mas seus motores podem não terminar ao mesmo tempo. Em um dado momento não há garantia de que as duas estejam no mesmo estado; quem lê e passa de uma região para a outra pode ver dados de frescor diferente. O failover entre regiões é trabalho do balanceador de carga.

### Custo {: #cost }

Regiões de custo também não carregam regras entre regiões. Mantenha uma região no local para as tabelas e os leitores que estão ali e rode outra na nuvem para o resto. Ou rode um motor grande em uma região para trabalho pesado ocasional e um pequeno em outra para as leituras do dia a dia; quem lê escolhe pelo endereço de dados a que se conecta. Atribuir uma tabela grande a uma região evita copiá-la em todo lugar. Quem lê em outras regiões recebe só as suas linhas filtradas da réplica de origem.

### Soberania {: #sovereignty }

As regiões de soberania carregam, sim, regras entre regiões. Uma subsidiária atribui suas tabelas à própria região, mantendo-as processadas e armazenadas na própria infraestrutura. O que o resto do grupo lê é controlado por regras comuns de linha e de coluna, escritas sobre atributos que dizem onde está quem lê, ou o nó que faz o trabalho.

`current_setting('provisa.region')` é a região do nó que responde à requisição, quando a plataforma declara regiões. Um filtro de linha escrito sobre ele mantém as linhas de uma região naquela região.

O atributo `region` de um membro faz com que ele detenha as funções derivadas `region` e `region__<value>`. Uma entrada de máscara ou de concessão pode exigir `analyst+region__eu`. O trabalho em segundo plano do próprio nó carrega sua região da mesma forma. Veja [Funções: concedidas, derivadas e meta](security.md#roles-granted-derived-and-meta).

Para uma tabela atribuída, os dados pessoais são armazenados e processados na região de origem, e quem lê em outro lugar recebe só o que suas regras permitem, filtrado na origem. Para uma visão sem região, a cópia de cada região contém o que um administrador daquela região pode ver. As cópias podem diferir. Dados permitidos em uma jurisdição podem não poder ser mantidos em outra; a cópia da região da UE de uma visão agregada pode legitimamente devolver números diferentes dos da região dos EUA.

## Quem pode atribuir uma tabela {: #who-may-home-a-table }

Mudar a região de origem de qualquer objeto registrado exige o direito `data_residency` além de ser dono do objeto pelo seu domínio. A concessão lista as regiões da organização a que se aplica, e se cobre também "sem região". Uma mudança entre duas regiões específicas exige uma concessão que cubra as duas, e um salvamento fora da concessão é recusado, nomeando o valor não coberto.

O direito existe só quando a plataforma declara regiões. A propriedade do domínio continua decidindo quem pode editar todo o resto do objeto. Uma região não confere direito próprio; uma organização que quer que as tabelas de uma região sejam administradas pelas pessoas daquela região dá a elas domínios próprios.

Você também pode pôr uma tabela ou visão em **rascunho**. Um rascunho fica fora de serviço e nenhum leitor o recebe. Uma tabela registrada pela administração começa como rascunho. A pré-visualização roda na região de origem da tabela. As tabelas sem região são pré-visualizadas onde o responsável estiver. A cópia que essa pré-visualização grava fica nessa região, pronta para a liberação da tabela. Quando a região de uma tabela muda, toda cópia que outra região construiu antes da mudança é retirada e removida. O rascunho dá a uma mudança entre regiões um intervalo limpo. O lado da primeira região a põe em rascunho. O titular da segunda região a assume definindo a sua região, e a tabela não é servida em lugar nenhum entre os dois momentos.

Veja também a [demo de duas regiões](regions-demo.md).
