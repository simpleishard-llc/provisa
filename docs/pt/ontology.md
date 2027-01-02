# Ontologia {: #ontology }

A ontologia é um vocabulário vivo sobre o seu modelo de dados. Cada coluna física se resolve em um termo, e colunas que têm o mesmo significado compartilham um termo, por mais diferente que seja a grafia. Cada termo pode ter uma definição, relacionamentos tipados com outros termos, uma lista de especialistas no assunto e tags como `pii` que toda coluna com esse significado carrega.

É um grafo de conceitos, suas definições e os relacionamentos entre eles. O Provisa o mapeia para as tabelas e colunas que contêm os valores, e é isso que lhe permite responder a perguntas sobre os seus dados. Um termo é um rascunho até que um steward o aprove, e se ele alcança dados é determinado a partir do grafo. A ontologia é separada das métricas. Um termo diz o que um conceito é, e uma métrica diz como um número é calculado.

Esse vocabulário compartilhado conecta a linguagem do negócio aos dados físicos. Um cliente de IA que sabe que "customer" nomeia toda coluna com um identificador de cliente não precisa adivinhar qual de `cust_id`, `customerId` e `CUSTOMER_KEY` é a certa. Todas se resolvem no mesmo termo, e o termo carrega a definição.

## Classes, propriedades e conceitos {: #classes-properties-and-concepts }

Todo termo tem exatamente um papel, derivado do que ele ancora. Você nunca o define.

| Papel | Ancorado em | Exemplo |
| --- | --- | --- |
| **Classe** | Uma ou mais tabelas ou views. Suas instâncias são as linhas delas. | `customer`, ancorando `customers` e `crm_contacts` |
| **Propriedade** | Colunas que não são chaves. | `customer email`, contendo `customers.email` |
| **Conceito** | Nada diretamente. Alcança os dados por meio de seus relacionamentos. | `revenue`, com arestas `PART_OF` a partir de `order amount` e `refund amount` |

Um termo é uma coisa ou outra. O Provisa se recusa a ancorar uma tabela em um termo que contém colunas que não são chaves, e se recusa a mover uma coluna que não é chave para um termo ancorado em tabelas. Cada recusa nomeia o termo e o que ele já contém.

### Toda tabela com chave propõe uma classe {: #every-keyed-table-proposes-a-class }

Quando uma tabela com chave primária é salva, o Provisa a ancora em um termo de classe em rascunho, com o nome do conceito da tabela: `orders` propõe `order`, `order_lines` propõe `order line`. Tabelas do mesmo conceito compartilham uma classe. Uma tabela sem chave primária não pode ser uma classe, e ancorá-la é recusado, nomeando a tabela.

Uma ancoragem que você mesmo faz, na UI, na configuração ou pelo Polly, é curada. A sincronização nunca a move, e ancorar uma tabela em um termo curado substitui a proposta em rascunho. Quando um conceito já é uma propriedade com colunas que não são chaves, suas tabelas não recebem proposta; a ontologia as lista em **Para revisão**.

### As chaves pertencem à classe {: #keys-belong-to-the-class }

Uma chave primária não tem termo próprio. Cada uma de suas colunas, incluindo as partes de uma chave composta, coloca sua referência na classe da sua tabela.

Uma chave estrangeira funciona do mesmo jeito. Cada coluna do lado "muitos" de um relacionamento declarado coloca sua referência na classe da tabela de destino, seja qual for o nome da coluna. `manager_id` em `employees`, apontando de volta para `employees`, vai para `employee`; o papel "manager" fica no nome do relacionamento. Uma coluna sem relacionamento declarado é uma propriedade, mesmo quando o nome coincide com uma classe.

O Provisa posiciona referências de chave apenas por derivação, sempre que uma tabela é sincronizada, um relacionamento muda ou a classe de uma tabela muda. Você não pode mover uma coluna de chave à mão, e a recusa nomeia a coluna, sua tabela e sua classe. Ancore uma tabela em outro termo e as chaves a acompanham na hora.

### Colunas identificadoras que uma classe reivindica {: #identifier-columns-a-class-claims }

Uma coluna com a tag de identificador nomeia uma instância sem ser uma chave declarada. `pets.name` é um exemplo: o nome de um pet identifica um pet, embora dois pets possam ter o mesmo nome. Quando uma coluna marcada não é nem chave nem chave estrangeira, qualquer classe pode reivindicá-la, a partir de qualquer tabela.

Onde ela cai define o que ela é. Em uma das tabelas da própria classe, a coluna reivindicada é um identificador da classe. Em qualquer outra tabela, é uma referência à classe: `visits.pet_name`, reivindicada por `pet`, diz de qual pet trata uma visita. O formulário de edição rotula cada uma como **Identificador** ou **Referência de identificador**.

Para reivindicar uma, abra a classe no formulário de edição e escolha-a em **Reivindicar colunas identificadoras**, que oferece apenas colunas com a tag de identificador. **Mover para termo**, ao lado de uma coluna identificadora, oferece apenas classes. Mover para uma classe uma coluna de valor sem tag é recusado, nomeando a classe e suas tabelas.

Remova a tag de identificador e a coluna deixa a classe. Uma propriedade pode então assumi-la.

### A mesma entidade em várias tabelas {: #the-same-entity-in-several-tables }

Instâncias de tabelas diferentes são distintas por padrão. O Provisa deriva automaticamente a mesma entidade para qualquer relacionamento que seja um para um, direto, do tipo identidade, ancorado na mesma classe nas duas pontas e unido por uma chave de cada tabela. Você confirma o tipo; o fato de mesma entidade decorre dele.

O detalhe de Relacionamentos mostra a mesma entidade como uma propriedade derivada somente leitura. Quando um relacionamento um para um não se qualifica, ele nomeia a condição não atendida: uma classe diferente em uma das pontas, ou um tipo diferente de identidade.

Uma classe ancorada em várias tabelas que os relacionamentos de mesma entidade não conectam todas é sinalizada em **Para revisão** como *tabelas não vinculadas*.

### Entidades fechadas e fontes canônicas {: #closed-entities-and-canonical-sources }

[Resolução de entidades e dados mestres](entity-resolution.md) explica o que é uma entidade, as tabelas que o Provisa constrói para ela, como os registros correspondem e como um MDM externo se encaixa. As seções daqui até [Registros mestres](#golden-records) são a referência das suas configurações.

A linha do hub de uma entidade reúne as linhas que descrevem uma mesma coisa em todas as suas tabelas. Uma fonte canônica é um ancoramento de nome ou de identificador que você classifica por ordem. O primeiro ancoramento classificado vinculado a uma linha do hub dá a ela o nome exibido e os identificadores de referência. Sem nenhum classificado, o nome exibido segue a regra de sobrevivência da entidade.

Uma função só vê o nome de uma linha do hub quando lê a fonte de onde o nome veio. Cada construção registra essa fonte. Um hub construído por uma versão anterior do Provisa mantém as fontes que essa versão registrou até a próxima atualização da entidade, e um upgrade não inicia nenhuma. Atualize a entidade depois de um upgrade para aplicar as regras atuais aos nomes dela.

Uma entidade é **aberta** por padrão: as linhas de qualquer fonte podem criar uma linha do hub. Ative **Fechada** e somente as fontes canônicas criam linhas do hub. As linhas de qualquer outra fonte se vinculam a uma linha do hub de uma fonte canônica ou são listadas como sem correspondência.

[GLEIF e Wikidata](entities-gleif-wikidata.md) mostra os dois registros configurados como fontes canônicas de uma entidade de empresa. A tabela mestre de um MDM é configurada [da mesma forma](entity-resolution.md#use-the-mdms-names), e o crosswalk dele é traduzido para a [tabela de crosswalk de MDM canônica](entity-resolution.md#the-canonical-mdm-crosswalk-table).

### Tipos de identificador e chaves estrangeiras {: #identifier-kinds-and-foreign-keys }

Um ancoramento assume uma função: nome, identificador, alias ou chave autoritativa. Qualquer outra coluna de uma tabela em que a classe da entidade está ancorada é um **Atributo**: o valor dela é mantido no registro mestre e nada é correspondido por ela. **Excluir** não faz nenhuma das duas coisas. Escolher Atributo de novo traz de volta uma coluna que foi excluída. Um ancoramento de identificador assume também um tipo, como `lei` ou `email_address`. Valores de um mesmo tipo correspondem exatamente entre fontes. Escolha um tipo conhecido ou digite um novo para criá-lo. Uma coluna inteira aceita apenas um tipo de código numérico.

Uma coluna que é uma chave estrangeira para a própria linha do hub da entidade não assume função. A página da entidade a lista como referência, pelo relacionamento que carrega a chave.

### Colunas de alias {: #alias-columns }

Um ancoramento de alias guarda outros nomes do nome na mesma linha. Cada alias é normalizado pelas regras de nome da entidade e comparado como um nome.

- Uma coluna de arrays de texto é lida como uma lista: cada elemento é um alias.
- Uma coluna de texto aceita um separador opcional. Cada valor é dividido nesse texto exato, cada trecho é aparado e os trechos vazios são descartados. Sem separador, cada valor é um alias.

Quando uma tabela separada associa cada alias ao nome que ele representa, use em vez disso **Adicionar lista de aliases** no formulário de edição da entidade. Escolha a coluna canônica e a coluna de aliases e, opcionalmente, uma coluna de pontuação com um limite. As linhas dela fornecem apenas aliases e nunca são registros da entidade.

### Sugestões de alias {: #alias-suggestions }

A aba **Revisão de aliases** da página Entidades lista nomes que podem ser outros nomes de uma entidade, com a melhor pontuação primeiro. O Provisa os sugere e não aplica nenhum. Eles vêm de três lugares:

- o nome de uma linha de origem que a correspondência aproximada pontuou em relação ao nome de outro registro;
- um nome encontrado pela análise de texto que se aproxima do nome de um registro, quando o tipo dele [é resolvido contra](#resolve-against) a entidade;
- um alias que as colunas de alias da entidade associam a dois nomes diferentes.

A pontuação é a média geométrica dos sinais por trás da sugestão, então um único sinal fraco a puxa para baixo. Aponte para a pontuação para vê-los.

**Aceitar** torna o nome um alias do nome canônico que você escolher, como se você o tivesse digitado. O analisador de texto passa então a procurá-lo também. **Recusar** pede um motivo e torna o nome um nome que nunca corresponde à entidade em lugar nenhum, então ele não é sugerido de novo. Para desfazer qualquer um dos dois, remova o nome dos aliases da entidade.

Os stewards do domínio Entidades decidem as sugestões. Um nome visto apenas em domínios que você não pode ler é contado e não é exibido.

### Configurações da entidade {: #entity-settings }

Uma entidade não é um objeto à parte. É um termo marcado como entidade. Qualquer termo pode ser uma, seja uma classe, uma propriedade ou um conceito.

As configurações da entidade do termo guardam o tipo da entidade, as funções de ancoramento, a fonte autoritativa, os aliases e aliases negativos, as regras de normalização, os limiares e a opção fechada. Elas são armazenadas e versionadas com o termo, exportadas com ele e o acompanham nos branches de ambiente e nos pacotes de demonstração. No `config.yaml`, ficam sob a chave `entity:` do termo. Retirar ou excluir um termo leva junto as suas configurações da entidade.

#### Entidades resolvidas e com chave {: #resolved-and-keyed-entities }

Um termo se torna uma entidade assim que tem pelo menos um ancoramento de nome ou de identificador. Essa é uma entidade **resolvida**: o Provisa faz a correspondência de registros entre fontes por esses valores, uma linha do hub para cada coisa distinta do mundo real.

Uma entidade **com chave** não tem identificador. O steward designa uma fonte como autoritativa; a chave primária dela passa a ser a identidade da entidade, uma linha do hub para cada linha da fonte autoritativa, sem etapa de correspondência entre fontes. Outra fonte se junta a uma entidade com chave apenas por um relacionamento de identidade com a tabela autoritativa, ou por um nome ou identificador igual ao de uma das suas linhas. Entidades com chave recebem arestas de entidade a partir dos relacionamentos de tabela como qualquer entidade resolvida.

A Saúde do contexto conta as entidades com chave separadamente e nunca as sinaliza como não resolvidas nem suspeitas.

### Registros mestres {: #golden-records }

Cada entidade tem um registro mestre, `<entity>__golden`, no domínio Entidades. Ele é uma view do hub e da tabela de valores, então não armazena nada e sempre mostra as linhas atuais deles. Um atributo adicionado à entidade vira uma coluna na próxima atualização. Se dois dos valores de uma entidade fossem receber o mesmo nome de coluna, a entidade fica sem registro mestre até que um deles seja renomeado, e o log do servidor nomeia a entidade e a coluna.

Cada tabela de origem da entidade tem um relacionamento com o registro mestre por meio da tabela de vínculos do seu domínio, e o hub tem um sobre `hub_key`. Cada um leva o nome da view, como `IS_COMPANY_GOLDEN`, e tem o seu inverso. [Relacionamentos com o registro mestre](entity-resolution.md#relationships-to-the-golden-record) os mostra em uma consulta.

Um domínio adota os registros de uma entidade como registros mestres materializando-os como uma view que pertence a ele. Abra a entidade, escolha **Adotar como registros mestres** em **Registros mestres** e informe o domínio que adota, o nome da view e o intervalo de atualização dela em segundos. Esquemas em estrela, produtos e relatórios desse domínio usam a view. Nada é gravado de volta nas fontes.

As duas views têm uma linha por registro da entidade em serviço. Registros excluídos e retirados ficam de fora. As colunas delas são:

- `hub_key`, a chave do registro e a chave primária da view;
- `display_name`;
- `aliases`, os nomes normalizados que as fontes dele carregam, unidos por `; `;
- `sources`, as tabelas com uma linha correspondente a ele, unidas por `, `;
- uma coluna por tipo de identificador, como `lei`;
- uma coluna por atributo, com o valor sobrevivente dele;
- `authoritative_key`, para uma entidade com chave.

Toda coluna é texto. As colunas de uma view adotada são fixadas quando ela é criada, então um atributo adicionado depois à entidade é adicionado à view editando-a.

A adoção também relaciona a view às tabelas de origem e ao hub da entidade, nos dois sentidos. Os relacionamentos levam o nome da view, precedido do nome do domínio quando uma entidade ou o registro mestre dela já usa esse nome. A página da entidade lista os que você pode ler.

A view registra a escolha: a entidade de que foi criada, quem a criou e quando, ao lado do intervalo de atualização dela. A página da entidade lista cada view criada a partir dela e conta as que estão em domínios que você não pode ler. Editar a view mantém esse registro enquanto ela continuar materializada. Em `config.yaml`, é a chave `golden_record:` da tabela.

Você precisa de acesso ao domínio Entidades e do direito de criar uma view no domínio que adota. A entidade precisa ter sido atualizada pelo menos uma vez. Um nome já em uso é recusado.

### Análise de texto {: #text-scanning }

O Provisa lê prosa em busca de entidades. Um modelo de linguagem estatístico (spaCy) encontra no texto os nomes de pessoas, organizações, lugares e outras coisas, e cada nome vira uma linha de uma entidade embutida como **Pessoa (do texto)**. Não há nada a criar antes. Você escolhe o que acontece com cada tipo e onde o modelo é executado.

Apenas colunas com tag são lidas. Coloque a tag `natural_language` em uma coluna de texto, ou deixe o sistema fazer isso na coluna `body` de uma tabela de documentos da biblioteca. Uma tag simples procura na coluna toda entidade, termo do glossário e nome registrado de tabela e coluna. `natural_language:customer,vendor` a restringe às entidades e termos que você nomear.

#### Identificadores no texto {: #identifiers-in-text }

Se um registro contém um identificador, como um LEI, um CIK, um número de identificação fiscal ou um código de negociação em bolsa, a análise vincula ao registro todo texto que contenha esse identificador. O texto não precisa citar o nome do registro. Isso não exige modelo de linguagem. São lidas as colunas que você confirmou como identificadores de uma entidade.

Maiúsculas e minúsculas, espaços e pontuação são ignorados, então `94-2404110` e `942404110` são o mesmo identificador. Um CIK também corresponde sem os zeros à esquerda.

| Identificador | Corresponde |
| --- | --- |
| Um endereço de e-mail, ou oito ou mais caracteres que misturam letras e dígitos, como um LEI ou um número de IVA | Em qualquer lugar do texto |
| Apenas dígitos, ou um código curto | Logo depois do seu tipo: `CIK 320193`, `EIN: 94-2404110`, `DUNS 060704780` |
| Um código de negociação, em maiúsculas | Logo depois da palavra "ticker", de uma bolsa ou de um cifrão: `NASDAQ: AAPL`, `$AAPL` |

O Provisa conhece os nomes habituais dos tipos comuns. Um tipo que você mesmo nomeia é reconhecido por esse nome: um valor de `supplier_code` corresponde depois de "supplier code".

Um identificador que nenhum registro contém não é vinculado a nada e não cria registro.

#### Manter o texto pesquisável {: #keeping-the-text-searchable }

A mesma tag torna uma coluna pesquisável por significado. O Provisa incorpora o texto dela em segundo plano, começando quando você coloca a tag, e você pode continuar trabalhando enquanto isso. A tabela precisa de uma chave primária.

A cada 15 minutos o Provisa lê as linhas novas ou alteradas. Como ele encontra uma linha editada depende do que a tabela lhe informa:

| O que a tabela tem | Quais edições são encontradas |
| --- | --- |
| Eventos de alteração que carregam a linha (Kafka, Debezium) | Cada linha que os eventos nomeiam |
| Uma coluna com a tag `nl_timestamp` | Cada linha com um horário nessa coluna posterior ao último lido |
| Uma coluna de marca d'água e nenhuma tag `nl_timestamp` | Cada linha com um horário posterior na coluna de marca d'água |
| Nada disso | Nenhuma até uma verificação completa. Linhas novas continuam sendo encontradas, pelas chaves |

Coloque `nl_timestamp` na coluna que diz quando o texto de uma linha mudou pela última vez. Ela aceita uma coluna de data e hora (`timestamp` ou `timestamptz`), e uma tabela tem no máximo uma. A sua aplicação precisa definir a coluna a cada edição: um texto editado sem um horário novo só é encontrado por uma verificação completa. A tag afeta apenas a incorporação. A cópia da tabela continua sendo atualizada pela coluna de marca d'água.

Uma coluna com tag pode receber outro tipo mais tarde, por você ou pela fonte dela. A tag permanece, mas a coluna não diz mais quando um texto mudou, então as edições esperam uma verificação completa e o status de incorporação da coluna nomeia a coluna. Dê a ela de novo um tipo de data e hora, ou mova a tag.

Uma verificação completa lê todo texto da tabela e incorpora o que diferir. Execute-a com o comando `provisa.check_embeddings` e o id da tabela. Para verificar uma tabela com regularidade, crie um gatilho que chame o mesmo comando na programação que quiser.

Linhas excluídas são limpas à parte, uma vez por dia, comparando chaves. Uma linha excluída pode, portanto, ficar nas incorporações por até um dia. A mesma comparação encontra qualquer linha nova que uma atualização anterior deixou passar. Se a tabela não puder ser lida, ou não retornar texto algum, nada é removido e o status da coluna informa o motivo. Uma linha que a sua coluna de exclusão lógica marca como excluída perde a incorporação mais cedo, na primeira atualização que lê a mudança.

As configurações ficam na página Entidades, em **Análise de texto**. Todos que alcançam o domínio Entidades podem lê-las, e os administradores da organização as salvam.

#### Tratamento {: #handling }

Cada tipo tem um tratamento.

| Tratamento | O que acontece com um nome que o modelo encontra |
| --- | --- |
| **Adicionar** | Ele é adicionado na hora, marcado como encontrado pelo modelo, e a menção dele se vincula com a confiança do modelo. Um nome que poderia ser um de várias das suas entidades espera, em vez disso, na aba **Nomes encontrados**. |
| **Revisar** | Ele espera na aba **Nomes encontrados** da página Entidades, com a escolha esperada sugerida. |
| **Ignorar** | Nenhuma menção é mantida. |

O tratamento se aplica a um nome que não corresponde a nada. Um nome que corresponde a uma linha ou a um alias se vincula a ela sem revisão.

Organização, pessoa, lugar e produto começam em Adicionar. Nacionalidade ou grupo, evento, obra de arte, lei e idioma começam em Ignorar. Datas, valores e outros números nunca são oferecidos. Uma tag restrita a algumas entidades usa apenas os tipos cuja entidade de texto, ou entidade contra a qual se resolvem, ela nomeia.

#### Resolver contra {: #resolve-against }

Um tipo também pode ser resolvido contra as suas entidades baseadas em tabelas, listadas em ordem. Organização contra `company` é o caso comum. Um nome que corresponde a um valor ou alias de uma entidade listada se vincula à linha dela. Um nome pode ser uma linha de várias entidades, como uma veterinária que também é cliente, e se vincula a cada uma.

O que acontece com um nome que não corresponde a nenhuma depende da lista:

| A lista | Adicionar | Revisar |
| --- | --- | --- |
| Uma entidade, aberta | O nome vira uma linha dessa entidade | Espera, com essa entidade sugerida |
| Várias entidades, pelo menos uma aberta | Espera, sem sugestão | Espera, sem sugestão |
| Vazia, ou todas as entidades fechadas | O nome vira uma linha da entidade de texto | Espera, com a entidade de texto sugerida |

A ordem decide qual entidade é oferecida primeiro na revisão. Um tipo configurado como Ignorar não tem nada a resolver.

Quando você muda um tipo para **Adicionar**, ou muda a lista dele, a próxima análise aplica esta tabela aos nomes que nenhum steward decidiu, tanto os que esperam quanto os adicionados antes. Uma mudança para **Revisar** devolve apenas os nomes que foram adicionados à entidade de texto e agora são esperados em outra, ou poderiam estar em várias. Um nome que um steward decidiu fica como foi decidido.

#### Nomes encontrados {: #found-names }

A aba **Nomes encontrados** lista todo nome encontrado, os que esperam primeiro. Um steward do domínio Entidades seleciona nomes e escolhe uma destas opções:

| Escolha | O que o nome se torna |
| --- | --- |
| **Aceitar sugestões** | O que a coluna **Resolvido como** sugere |
| **Adicionar a…** | Uma linha de cada entidade aberta que você escolher |
| **Alias de…** | Outro nome de uma linha existente, em uma entidade listada, aberta ou fechada, ou na própria entidade de texto |
| **Manter como seu tipo** | Uma linha da entidade de texto |
| **Rejeitar** | Nada. Ele não é adicionado de novo |

A decisão vale para documentos posteriores: a próxima análise vincula as menções do nome, e o mesmo faz toda análise depois dela. Um nome já decidido pode ser decidido de novo. Tornar nomes da entidade de texto aliases uns dos outros reúne as grafias de uma pessoa em uma única linha.

Um nome adicionado a uma entidade só é mostrado aos leitores que podem ler as colunas de texto de onde ele veio.

#### Menções {: #mentions }

Uma linha cujo texto foi analisado fica relacionada a cada registro de entidade que o texto nomeia. A linha não precisa ser ela mesma um registro de entidade: uma solicitação cuja mensagem nomeia um animal de estimação alcança esse animal. O relacionamento passa pela tabela de vínculos de entidade do domínio e aparece na página Relacionamentos, marcado como gerado. Em Cypher ele é `MENTIONS` da linha para o registro, e `MENTIONED_IN` do registro de volta para cada linha que o nomeia. Quando um domínio adotou os registros mestres da entidade, a linha alcança o registro adotado do mesmo modo, então o domínio vê as menções sem o domínio Entidades. O `score` da correspondência é uma propriedade dele.

Quando as linhas são elas mesmas registros de uma entidade, como documentos, cada menção também vincula os dois registros. Esse vínculo é uma aresta de entidade do tipo `MENTIONS`, do documento para o registro que ele nomeia. Ele é servido como as outras arestas de entidade: em SQL e GraphQL, em Cypher e no grafo de registros. Ele carrega onde no texto está o nome (`span`), como ele está escrito ali (`spelling`) e o `score` da correspondência.

`MENTIONS` é reservado. Ele não vem de nenhum relacionamento de tabela nem de nenhuma aresta de termo, e uma menção nunca propõe uma aresta de termo.

#### Posicionamento e orçamento {: #placement-and-budget }

**Posicionamento** diz onde o modelo é executado. **Servidor Provisa** o executa no processo do Provisa. **Worker remoto pareado** o coloca em um worker.

**Orçamento** é o número de textos que o analisador lê de novo em um ciclo, um número inteiro de pelo menos 1. Cada ciclo alterna entre as colunas com tag, então um corpus grande é coberto ao longo de vários ciclos. O orçamento começa em 200 para o servidor e em 5000 para o worker remoto.

**Minutos entre varreduras** é a frequência com que um ciclo começa, um número inteiro de 1 a 525600 (um ano). Começa em 5. Um novo valor passa a valer quando você o salva, e alterá-lo nunca faz um texto ser analisado de novo. A página **Gatilhos** lista a análise com seu intervalo, quando ela foi executada pela última vez e como terminou, e quando será executada de novo. Lá ela é somente leitura: o intervalo é alterado aqui.

**Analisar agora**, na página Entidades, analisa de uma vez todo item com tag, fora do orçamento. A linha de status ao lado informa o progresso do analisador.

Uma configuração que nomeie um tipo de valor, um tipo, tratamento ou posicionamento desconhecido, uma entidade que não seja baseada em tabelas, um orçamento abaixo de 1 ou um intervalo fora da faixa permitida é recusada com o motivo.

### Tipos de relacionamento {: #relationship-kinds }

Todo relacionamento registrado tem um tipo. O Provisa sugere um a partir da cardinalidade do relacionamento. Um steward o confirma ou o altera com o mesmo direito que o próprio relacionamento.

| Tipo | O que indica | Inferência |
| --- | --- | --- |
| **Identidade** | A coluna que referencia nomeia a mesma coisa que a coluna referenciada. Uma tabela de correspondência, um mapeamento de igualdade ou uma chave estrangeira em que a linha que referencia _é_ essa entidade. | Equivalência: simétrica e transitiva. Uma cadeia de relacionamentos de identidade nomeia uma única coisa. O planejamento de consultas e a linguagem natural tratam a junção como um único sujeito. |
| **Referência** | Muitos para um sobre a chave da tabela referenciada; a linha referenciada descreve um valor da linha que referencia. Uma tabela de códigos de status, uma tabela de referência de países. | As colunas da linha referenciada passam a ser atributos da entidade que referencia; a junção nunca multiplica linhas. |
| **Hierárquico** | O lado um é o pai e o lado muitos é o filho, seja qual for o sentido em que a chave estrangeira é declarada. Hierarquias muitos para muitos se apoiam em uma tabela de junção. Toda hierarquia é transitiva e acíclica; hierarquias muitos para um também têm um único pai. | Ancestrais e descendentes em qualquer profundidade. Um relacionamento um para um não pode ser hierárquico e é recusado pelo nome. |
| **Relacionado** | Duas coisas diferentes, sem implicação estrutural além da aresta. | Nada além da própria junção. |

A cardinalidade diz ao Provisa qual tipo sugerir. Uma coluna que referencia um para um propõe identidade: as linhas descrevem a mesma coisa em dois lugares. Uma coluna muitos para um, uma autojunção e toda proposta de junção ou de dimensão compartilhada sugerem relacionado ou hierárquico. A descoberta sempre propõe um tipo; todo relacionamento existente sem tipo recebe o tipo sugerido na inicialização, não confirmado.

As verificações de tipo rodam quando você abre a Saúde do contexto e de forma agendada. Elas procuram relacionamentos cujo tipo conflita com os dados: uma chave de referência que se repete ou falta, uma hierarquia com ciclos ou um filho com dois pais em uma hierarquia muitos para um, e relacionamentos de tabela de mesmo nome que divergem no tipo. Cada achado nomeia o relacionamento.

#### Arestas de termo propostas a partir dos tipos de relacionamento {: #term-edges-proposed-from-relationship-kinds }

Um relacionamento de tabela hierárquico ou de referência entre duas tabelas ancoradas propõe uma aresta de glossário entre os seus termos. O tipo decide o tipo de aresta:

| Tipo | Aresta proposta |
| --- | --- |
| Hierárquico | `PART_OF`: o termo do lado um é o todo |
| Referência | `VALID_VALUE_OF` |
| Relacionado | Nenhuma. A página do termo lista o próprio relacionamento |
| Identidade | Nenhuma: resolve-se em um único sujeito |

Por mais relacionamentos de tabela que expressem o mesmo par, os dois termos compartilham uma única aresta de cada tipo. Um steward confirma ou rejeita a proposta na lista de arestas do termo; confirmar registra quem decidiu e quando. Um steward nunca escolhe um tipo de aresta de termo para um relacionamento de tabela individual: quem decide é o tipo de relacionamento.

`RELATED_TO` serve para que uma pessoa o declare, ou para que uma importação o traga. Nenhum relacionamento de tabela o propõe.

#### Relacionamentos de tabela na página de um termo {: #table-relationships-on-a-terms-page }

A seção **Relações** de um termo também lista os relacionamentos dos quais as tabelas dele participam, marcados **Dos dados**. Cada um mostra o próprio nome e a tabela ou junção de onde vem: `pet TREATED_BY vet, from pet_visits`. Não há nada a aprovar. Você vê um relacionamento quando pode ler toda tabela por trás dele, a junção incluída.

#### Mapa de entidades {: #entity-map }

O mapa de entidades é o ERD na sua vista **Entidades**. **Ver ERD**, na página Entidades, abre-o, limitado à entidade aberta se houver uma. O ERD das páginas Tabelas, Relacionamentos e Esquema tem o mesmo seletor **Tabelas** e **Entidades**, e cada página lembra a sua própria escolha.

Cada entidade é uma caixa que representa todas as tabelas cujas linhas são essa entidade, seja qual for a fonte ou o domínio. O botão na caixa expande-a para as suas tabelas e volta a recolhê-la. Uma tabela que apenas faz referência a uma entidade, como um pedido com a chave de um cliente, continua a ser uma tabela, desenhada só com contorno e ligada à caixa por uma linha tracejada. Uma tabela que não pertence a nenhuma entidade é desenhada como sempre.

As linhas são os relacionamentos entre tabelas, desenhados a partir da caixa e com o nome do relacionamento. Vários com o mesmo nome entre as mesmas duas caixas são uma só linha com a sua contagem. Uma tabela de junção é recolhida na sua linha, e escolher a linha mostra a tabela de junção e as suas colunas. Uma aresta entre termos, por si só, não desenha nenhuma linha. Você vê apenas as tabelas que pode ler.

O mapa é o esquema de entidades. Para ver um registro, escolha uma entidade e use **Encontrar um registro** no painel dela, como descreve [Encontrar e verificar um registro](entity-resolution.md#find-and-check-a-record).

## Como os termos são derivados {: #how-terms-are-derived }

O Provisa cria automaticamente um termo em rascunho a partir de cada nome de coluna, usando uma regra de normalização determinística: unificação de maiúsculas e minúsculas, separação por separadores e camelCase, expansão de abreviações e remoção de tokens substitutos finais.

**A expansão de abreviações** mapeia abreviações corporativas comuns para a forma completa: `cust` → `customer`, `txn` → `transaction`, `qty` → `quantity` e assim por diante. Tanto `id` quanto `key` se expandem para `identifier`. A tabela é fixa e cautelosa. Abreviações ambíguas como `st`, `min` e `no` ficam como estão, para que nada seja adivinhado errado.

**A remoção de tokens substitutos** retira um token final `identifier`, `code`, `index` ou `reference`. Uma coluna chamada `cust_id` não nomeia o identificador em si; ela nomeia um cliente por meio de um valor substituto. Removendo o substituto, `cust_id` e `customerId` vão parar no termo `customer`. Só tokens finais são removidos, e nunca o último que resta, então uma coluna `id` sozinha se expande para `identifier` e fica assim.

**A deduplicação** é o objetivo. A regra é determinística, então `cust_id`, `customerId` e `CUSTOMER_KEY` produzem todos `customer`. Cada coluna recebe uma referência nesse único termo, e a curadoria tem um só lugar para adicionar a definição, em vez de três.

Colunas de chave pulam essa regra. Suas referências vão para uma classe, como descrito acima.

### Frases genéricas {: #generic-phrases }

Algumas frases normalizadas são genéricas demais para serem um conceito por si só. Uma coluna `name`, `date` ou `identifier` sozinha nomeia um atributo do conceito da sua tabela, que não existe fora dessa tabela. Funcionários têm nomes e produtos têm nomes, mas não são a mesma coisa.

Quando uma frase está no conjunto genérico e há um contexto de tabela disponível, o termo é qualificado como `<table concept> <phrase>`: `employees.first_name` normaliza para `employee first name`.

O conjunto genérico abrange substantivos de atributo (`name`, `date`, `status`, `type`, `amount`, `quantity`), frases de trilha de auditoria (`created_at`, `modified_by`, `submitted_timestamp`) e algumas outras que aparecem em quase toda tabela.

### Os termos seguem o nome de negócio {: #terms-follow-the-business-name }

Um termo derivado segue o **nome de negócio** da coluna: seu alias, quando o modelador definiu um, e seu nome físico, caso contrário. Quando `usr_nm` tem o alias `user name`, o termo derivado é `user name`, onde expandir `usr_nm` poderia ter dado `user number`.

Dar um alias à coluna é a correção mais forte. Um alias chega a toda superfície que lê a coluna (SQL, GraphQL, clientes de IA, o catálogo), então o modelo se descreve corretamente em toda parte. Renomear o termo corrige uma entrada do catálogo e deixa a coluna como `usr_nm` para o próximo leitor. Dê um alias à coluna primeiro, e renomeie o termo só quando o nome da coluna estiver certo e o vocabulário não.

Mudar o alias de uma coluna deriva de novo o seu termo em rascunho, então a ontologia acompanha o modelo e nunca pede a mesma correção duas vezes. Depois que um curador adiciona a um termo uma definição, um relacionamento, um especialista ou uma tag, uma edição de alias deixa a coluna onde está, porque esse trabalho é do curador e permanece.

### Nomes de tabela de caminho de acesso {: #access-path-table-names }

Alguns nomes de tabela descrevem um caminho de acesso em vez de um conceito: `user_by_name` é um usuário alcançado por uma busca por nome, não um tipo separado de entidade. Quando o Provisa deriva o conceito de uma tabela, corta o nome no conector, então `user_by_name` vira `user` e `orders_by_customer` vira `order`.

Sem o corte, `user_by_name` proporia uma classe `user name` que colidiria com o atributo real `users.name`. O corte vale apenas para conceitos de tabela. Em um nome de coluna, `by` faz parte do substantivo composto, então `pet_by_name` e `pet_name` normalizam para o mesmo termo, `pet name`.

## Por que aprovação e ancoragem importam {: #why-approval-and-grounding-matter }

A IA e outras automações encontram os dados com que trabalham pela ontologia, e a citam. A IA começa em um termo que uma pessoa aprovou. Ele segue um caminho até dados cuja confiabilidade consegue ver, ancorados ou ainda aguardando uma aprovação. Chega a tabelas e colunas que lê sob as permissões, regras de linha e máscaras do seu papel. Cada passo desse caminho tem um nome que a IA pode colocar em uma citação.

Então dois fatos sobre um termo decidem o que a IA pode fazer com ele. Pessoas definem o seu **status**. O Provisa calcula a sua **ancoragem**. A página os mostra como dois chips separados, e você filtra por cada um.

## Status {: #status }

Uma pessoa define o status de um termo. Ele tem um de cada vez.

| Status | Significado | Como chega lá |
| --- | --- | --- |
| **Rascunho** | Ainda não aprovado. | Todo termo derivado começa aqui, assim como todo termo que você cria. |
| **Aprovado** | A escolha de um steward: este é vocabulário com que trabalhar. | Um steward o aprova. A aprovação exige uma definição. |
| **Obsoleto** | De saída. | Um curador marca como obsoleto um termo aprovado, ou um termo curado perde sua última coluna. |
| **Retirado** | Fora de serviço, mantido como registro. | Um curador o retira e nomeia um sucessor. |

Uma definição sozinha não aprova nada. Aprove um termo quando a definição disser o que o negócio entende por ele.

## Ancoragem {: #grounding }

A ancoragem diz se um termo alcança dados. Ninguém a define. O Provisa a calcula a partir dos relacionamentos do termo toda vez que o grafo muda.

A ancoragem de um termo olha para baixo pelos seus próprios caminhos até os dados. Um caminho vai do termo, pelos seus relacionamentos, até o primeiro termo que contém uma coluna ou uma tabela, o termo na ponta dos dados, que detém a vinculação. Só contam os termos estritamente entre as duas pontas. O próprio termo nunca conta contra a sua ancoragem, nem nada acima dele.

| Ancoragem | Marca | Significado |
| --- | --- | --- |
| **Ancorado** | ícone ⏚ verde | Algum caminho para baixo não tem termo em rascunho entre o termo e a ponta dos dados. |
| **Ancorado · por meio de um rascunho** | ícone ⏚ esmaecido | Todo caminho para baixo tem um termo em rascunho no meio. Passe o mouse sobre o ícone: ele diz "Alcança dados, mas só por termos ainda não aprovados". |
| **Não ancorado** | nenhuma | Nenhum caminho alcança dados. |

O ícone é o símbolo elétrico de terra. Ele aparece ao lado de **Ancoragem** no painel de um termo, antes do nome do termo nos grafos e na legenda do grafo. Enquanto um termo está aberto, a lista de termos reduzida o mostra depois do nome de cada conceito. Uma classe ou propriedade contém dados próprios, então a lista omite o ícone nelas. Sem nenhum termo aberto, a coluna **Ancorado em** da lista diz isso em palavras. O texto de foco de um termo ancorado diz até onde ele alcança, por exemplo "Ancorado: alcança dados em 3 colunas"; um leitor de tela lê as mesmas palavras.

Alguns casos decorrem diretamente da regra:

- Um conceito em rascunho que você está redigindo sobre uma cadeia aprovada está ancorado. O chip de status continua dizendo Rascunho, e os termos abaixo não mudam.
- Um termo derivado de uma coluna é um rascunho na ponta dos dados. Ele nunca deixa pendente a cadeia acima.
- Um termo em rascunho no meio do único caminho deixa ⏚ esmaecido todo termo acima. Aprovar esse único rascunho os ancora.
- Um segundo caminho limpo basta. Um rascunho ao lado não muda nada.
- Termos obsoletos e retirados quebram a cadeia. Um termo cujo único caminho passava por um deles deixa de estar ancorado, e seus chips e filtros dizem isso.

## O que a IA vê {: #what-an-agent-sees }

A busca de termos do MCP, o vocabulário do SPARQL e toda outra superfície voltada à IA mostram a ela o mesmo recorte da ontologia:

- um termo aprovado em um caminho até dados;
- um termo em rascunho definido em um caminho até dados que contém pelo menos um termo aprovado, marcado como rascunho;
- um termo sem definição em tal caminho só como passo anônimo, sem nome nem definição. Cada passo continua distinto, então a forma do caminho não muda.

Nada mais chega à IA. Uma cadeia sem termo aprovado fica oculta, assim como termos que não alcançam dados e termos obsoletos ou retirados. Pessoas veem todos os termos na página Ontologia, com status e ancoragem.

Cada resultado de busca traz o status e a ancoragem do termo, suas colunas e tabelas, seus especialistas e seus caminhos até os dados. Cada passo de um caminho é um termo nomeado ou um passo anônimo, e a ponta dos dados lista aquilo a que está vinculada. É esse caminho que a IA segue e cita.

### Marcar um termo como obsoleto {: #deprecating-a-term }

Marque como obsoleto um termo aprovado quando ele estiver de saída. Você informa um motivo, que é obrigatório, e opcionalmente uma data de retirada planejada, hoje ou depois. Nessa data o agendador o retira. Um termo obsoleto quebra a cadeia que passa por ele desde o momento em que você o marca, então vale ler antes a prévia de impacto.

Um termo com retirada vencida que ainda contém colunas ou tabelas não pode ser retirado por data, porque só um sucessor pode recebê-las. Ele espera, e **Para revisão** o lista como *retirada bloqueada* até que você o retire com um sucessor.

Um termo curado que perde a última coluna é marcado como obsoleto automaticamente e mantido. Ele sai de serviço, mantém o conteúdo fornecido pelos editores e volta se a mesma coluna reaparecer. Um termo não curado sem colunas é removido.

### Retirar um termo {: #retiring-a-term }

Retirar um termo move tudo o que está ligado a ele para um **sucessor** e então o tira de serviço.

- As colunas de uma propriedade passam para o sucessor. Ele precisa ser uma propriedade ou um conceito.
- As tabelas de uma classe passam para o sucessor, e as chaves as acompanham. Ele precisa ser uma classe ou um conceito.
- Um conceito não contém nada, então seu sucessor é opcional.

A retirada precisa de um motivo, e grava uma aresta `REPLACES` do sucessor para o termo retirado. O termo retirado fica como registro inerte: sua definição, tags, relacionamentos, especialistas e o motivo. Ele não conduz nada. O sucessor mantém o próprio status; uma retirada nunca o aprova.

Como suas colunas agora pertencem ao sucessor, o painel de um termo retirado mostra a que ele **se aplicava por último**: suas colunas e tabelas como o modelo as tinha no commit anterior à retirada. O painel também leva ao termo que o substitui.

### Restaurar um termo {: #restoring-a-term }

**Restaurar** desfaz o que um curador afirmou. Um termo obsoleto volta a ser aprovado. Um termo retirado volta como conceito vazio e em rascunho, já que suas colunas foram para o sucessor, e sua aresta `REPLACES` é removida.

### O que torna um termo curado {: #what-makes-a-term-curated }

Um termo nascido da normalização de colunas começa em branco. Ele se torna curado quando tem qualquer um destes:

- uma definição salva
- uma aresta de relacionamento
- um especialista no assunto atribuído
- uma tag, como `pii`
- uma retirada

Termos curados são mantidos quando suas colunas saem. A sincronização nunca deriva de novo, em outro lugar, as colunas de um termo curado.

## Ressincronizar a partir das tabelas {: #re-syncing-from-tables }

Toda vez que uma tabela é salva ou recarregada, o Provisa reconcilia as colunas dessa tabela com a ontologia. Colunas novas criam ou vinculam termos, colunas que saíram largam suas referências, e qualquer termo que fique sem referências é removido ou marcado como obsoleto pela regra acima. Colunas de chave vão para a sua classe, e uma tabela com chave sem classe propõe uma.

Só termos não curados são derivados de novo. Se você der um alias a uma coluna e o termo em rascunho mudar, a coluna passa para o termo novo. Se o termo for curado, a coluna fica, porque uma edição de alias não se sobrepõe à escolha de um curador.

Quando remover um termo deixaria um conceito sem caminho até os dados, o Provisa marca esse termo como obsoleto em vez disso, para que a estrutura que você construiu sobreviva até você religá-la.

## Relacionamentos {: #relationships }

Termos se relacionam com outros termos por arestas tipadas.

| Tipo | Significado |
| --- | --- |
| `KIND_OF` | O termo de origem é um tipo do termo de destino. |
| `PART_OF` | O termo de origem é um componente do termo de destino. |
| `SYNONYM_OF` | Os dois termos são intercambiáveis neste domínio. |
| `RELATED_TO` | Dois assuntos distintos que andam juntos, quando nenhum outro tipo se encaixa. Guarda um lugar e não ancora. |
| `VALID_VALUE_OF` | A origem é um valor permitido da enumeração ou do domínio de destino. |
| `DERIVED_FROM` | A origem é calculada ou obtida a partir do destino. |
| `REPLACES` | A origem substitui o destino. Retirar um termo grava uma a partir do seu sucessor. |
| `PREFERRED_TERM_FOR` | A origem é o termo preferido em relação ao destino desaconselhado. |
| `TRANSLATION_OF` | A origem é uma tradução do destino para um idioma ou localidade. |
| `ANTONYM_OF` | A origem é o oposto semântico do destino. |

Os relacionamentos têm direção. A UI mostra tanto as arestas de saída (este termo → outro) quanto as de entrada (outro termo → este termo), rotulando cada direção com sua própria frase em linguagem simples.

As arestas ficam em uma tabela associativa declarada como relacionamento de junção. A coluna de tipo de relacionamento é o discriminador, então cada tipo acima é um tipo de relacionamento Cypher distinto entre dois nós de termo. Nada nisso é específico da ontologia: ela é declarada como você declararia uma junção sobre as suas próprias tabelas, e o mesmo código a lê.

## Construir um glossário que ancore {: #building-a-glossary-that-grounds }

Um termo só ajuda a IA quando está ancorado, ou seja, quando algum caminho de relacionamentos leva dele a uma coluna ou tabela. A IA só vê os termos em caminhos assim, como descreve [O que a IA vê](#what-an-agent-sees). Um termo ancorado diz onde estão os seus dados. Um não ancorado nomeia uma ideia e deixa você procurar os dados sozinho.

Os tipos de relacionamento que você escolhe decidem se esse caminho existe. A ancoragem vai de um termo mais amplo para um mais estreito. `revenue` alcança dados porque `order amount` é parte dele e `order amount` contém uma coluna. Ela nunca vai no sentido contrário, então `order amount` não ganha nada por ser parte de `revenue`.

### Teste cada tipo antes de escolhê-lo {: #test-each-type-before-you-pick-it }

Leia uma aresta com X como o termo de onde ela sai e Y como o termo para onde aponta. Depois aplique os testes nesta ordem e fique com o primeiro que passar.

| Tipo | Teste | Exemplo | O que ancora |
| --- | --- | --- | --- |
| **Tipo de** | Todo X é um Y. | Todo cliente corporativo é um cliente. | Y alcança os dados de X. |
| **Parte de** | Um Y tem um X. | Um pedido tem um valor do pedido. | Y alcança os dados de X. |
| **Valor válido de** | X é um dos valores permitidos de Y. | Platina é um nível de cliente. | Y alcança os dados de X. |
| **Sinônimo de** | X e Y significam a mesma coisa. | Cliente e freguês. | Cada um alcança os dados do outro. |
| **Relacionado a** | X e Y são assuntos distintos que andam juntos, e nenhum é um tipo, uma parte ou um valor do outro. | O bolo e as velas. | Nada. |

Derivado de, Substitui, Termo preferido para, Tradução de e Antônimo de registram, cada um, um fato sobre dois termos. Nenhum deles ancora.

Uma propriedade que descreve um conceito é parte dele. O início do turno descreve um turno, então é **Parte de** cobertura de turno. Nunca está apenas relacionado a ela.

Quando você adiciona um relacionamento ou muda o tipo dele, o seletor de tipo lista primeiro Tipo de, Parte de e Valor válido de, cada um com seu teste embaixo. Relacionado a vem por último, com seu teste e o lembrete de que não ancora. O link **Escolher uma relação que ancore** sob o seletor abre esta seção.

### "Relacionado a" guarda um lugar {: #related-to-holds-a-place }

Relacionado a é o último recurso. Como não ancora, um termo cujas únicas ligações são Relacionado a não alcança dados, por mais que tenha. Trate cada uma como um marcador de lugar para um par que você ainda não resolveu.

Para trabalhar os marcadores de lugar, marque **Relacionado a** acima da lista de termos, ao lado de **Ancoragem** e **Visíveis para a IA**. A lista se reduz aos termos com pelo menos uma ligação Relacionado a, em qualquer das pontas. O ícone de livro ao lado da caixa abre esta seção.

Um termo que não alcança dados e só tem ligações Relacionado a mostra uma nota na sua página. A nota diz que pode faltar um termo intermediário ao par e nomeia as formas que o resolveriam. É apenas uma orientação. Nada no termo fica bloqueado.

### Resolva um par com um termo novo {: #resolve-a-pair-with-one-new-term }

À maioria dos pares Relacionado a falta um termo intermediário. Um termo novo transforma o marcador de lugar em duas arestas que ancoram, e cinco formas fazem isso. Aqui estão elas para o bolo e as velas, da mais justa para a mais ampla:

| Forma | Termo novo | Arestas |
| --- | --- | --- |
| **Tipo de componente** | decoração de bolo | velas Tipo de decoração de bolo; decoração de bolo Parte de bolo |
| **Especialização** | bolo de aniversário | velas Parte de bolo de aniversário; bolo de aniversário Tipo de bolo |
| **Todo comum** | festa | bolo Parte de festa; velas Parte de festa |
| **Gênero comum** | artigos de festa | bolo Tipo de artigos de festa; velas Tipo de artigos de festa |
| **Enumeração comum** | tipo de item de festa | bolo Valor válido de tipo de item de festa; velas Valor válido de tipo de item de festa |

Siga a ancoragem para baixo em cada linha. Nas duas primeiras formas, bolo alcança os dados de velas pelo termo novo. Nas três últimas, o termo novo é a ponta mais ampla das duas arestas, então alcança os dados de ambos. Nem bolo nem velas alcança os do outro.

Às vezes o termo intermediário já existe, e basta mudar o tipo das ligações. A demo do abrigo incluída tem um conceito, `shift coverage`, definido como a janela e o local em que um funcionário está escalado para trabalhar. Suas partes `shift start`, `shift end` e `schedule location` contêm uma coluna cada. Ligado a elas por Relacionado a, shift coverage não alcançava dados. Com cada uma das três ligada como Parte de shift coverage, ele fica ancorado pelas três colunas. É um todo comum, que estava lá o tempo todo.

### Prefira a forma mais justa {: #prefer-the-tightest-shape }

Quanto mais amplo o termo novo, menos a sua ancoragem diz a quem lê. Festa conecta o bolo e as velas com a mesma certeza que decoração de bolo. Mas um nó tão amplo também fica acima da lista de convidados, do local e da música, então a sua ancoragem já não diz quais dados respondem a uma pergunta sobre velas. Decoração de bolo dá à IA um caminho curto até as colunas certas. Festa lhe dá um caminho longo até muitas.

Comece pelo tipo de componente e só desça na lista quando uma forma mais justa não se encaixar. Use um gênero comum ou uma enumeração comum quando o par não compartilhar nada mais estreito.

### Quando você escolhe "Relacionado a" {: #when-you-choose-related-to }

Escolher **Relacionado a** para uma ligação que você está adicionando abre uma caixa de diálogo, por exemplo "Ligar velas e bolo com "Relacionado a"?". Mudar o tipo de uma ligação existente para Relacionado a também a abre. A interrupção é proposital, porque este é o momento em que corrigir a ligação custa menos.

A caixa de diálogo primeiro explica por que Relacionado a é a aresta menos útil. Ela não ancora, então o termo continua sem poder alcançar dados por ela. Abaixo disso, desenha as cinco formas para os seus dois termos, da mais justa para a mais ampla. Cada forma mostra um nome para o termo novo, sugerido pelo modelo de IA da sua organização, por exemplo velas → decoração de bolo → bolo. Se o modelo não sugerir nomes, a caixa de diálogo diz por quê, e você digita o nome.

Então você escolhe uma de três ações.

- **Começar** ao lado de uma forma abre o formulário de termo novo. O nome sugerido vem preenchido, e **Ligações adicionadas com ele** lista as duas arestas. Renomeie o termo, adicione uma definição e seus domínios e clique em **Criar**. Criar adiciona o termo. A aresta que toca o termo que você está editando entra no seu formulário e é salva com ele. A outra aresta é gravada na hora.
- **Adicionar "Relacionado a" mesmo assim** adiciona a ligação com um clique. Ela se junta aos marcadores de lugar que o filtro **Relacionado a** lista.
- **Cancelar** não muda nada.

### Como o assistente de relacionamentos escolhe {: #how-the-relationship-assistant-chooses }

**Relações** no menu ✨ pede ao modelo de IA da sua organização relacionamentos entre todos os termos dos seus domínios. As instruções do modelo levam os mesmos testes. Ele prefere Tipo de, Parte de e Valor válido de sempre que um se encaixa, e liga uma propriedade ao conceito que ela descreve com Parte de. Só propõe Relacionado a quando dois termos claramente andam juntos e nenhum outro tipo se encaixa.

O assistente liga termos que já existem e nunca adiciona um termo. Para cada Relacionado a que adiciona, ele nomeia termos candidatos para cada forma que se encaixa. Quando termina, **Ligações "Relacionado a" para revisar** lista cada um desses pares com suas formas, da mais justa para a mais ampla, e os candidatos de cada uma. Clique em qualquer dos dois termos para abri-lo. Se um par precisa de um termo novo, e como chamá-lo, é você quem decide.

### Meça o glossário {: #measure-the-glossary }

O relatório **Ontology quality** mede o glossário a partir do modelo, por domínio e por steward. Abra-o no [visualizador de relatórios](admin.md#reports-viewer). Ele informa:

- a parcela dos termos em serviço que estão ancorados, contando à parte os totalmente ancorados e os pendentes de aprovação;
- a parcela dos aprovados e ancorados, que são os termos que a IA pode usar;
- os marcadores de lugar não resolvidos, ou seja, as ligações Relacionado a e os termos cujas únicas ligações são Relacionado a;
- a precisão da ancoragem, como os passos de cada termo até os dados e o número de caminhos que passam por um termo central amplo;
- os termos ancorados só por rascunhos, cada um com o termo cuja aprovação o ancoraria por completo;
- os termos sem definição em caminhos até os dados;
- a deriva, os termos que perderam ou ganharam ancoragem desde o período anterior.

Cada linha leva ao seu termo, e cada linha de marcador de lugar às ligações Relacionado a desse termo, para revisão. Como todo relatório, ele é lido pelo pipeline governado sob o seu papel, e você pode exportá-lo.

A deriva é mostrada abaixo do relatório e é calculada a partir do histórico de versões do modelo, em vez de lida de uma view, então não é exportada com as linhas do relatório. O período anterior é o último mês civil completo: a linha de base é o commit mais recente no branch do ambiente em ou antes do primeiro dia do mês passado (UTC), e ela é comparada com o modelo atual. Um termo presente na linha de base que passou entre ancorado, ancorado com o caminho pendente de aprovação e não ancorado aparece como perdido ou ganho, e um termo que não existia então aparece como novo. Os termos são casados pelo nome, então uma renomeação aparece como um perdido e um novo. Se o branch não tem um commit tão antigo, a deriva aparece como sem histórico, não como zero. Só os termos que você pode ler são listados, e um termo que foi excluído desde então só é listado se o seu acesso não tem limite de domínio.

## Conceitos {: #concepts }

Um conceito não tem colunas nem tabelas próprias. Use um para uma ideia de negócio que abrange vários termos concretos, e depois ligue-o aos termos que contêm dados. `revenue`, por exemplo, poderia ser um conceito, com arestas `PART_OF` a partir de `order amount`, `adjustment amount` e `refund amount`.

Um conceito que não consegue alcançar nenhuma coluna ou tabela pelo grafo de relacionamentos não nomeia dados. Ele não aparece na busca de termos da IA nem na exportação de metadados, e **Para revisão** o lista como *sem dados*. Domínios se aplicam somente a um conceito. Todo outro termo herda os domínios das tabelas que ancora ou das colunas que contém.

## PII pelo significado {: #pii-on-meanings }

PII é uma propriedade do que uma coluna significa, então o Provisa permite marcá-la uma vez, no termo, e cobre toda coluna com esse significado, incluindo as registradas depois.

A tag `pii` vai em uma coluna ou em um termo de propriedade, nunca em uma fonte, uma tabela, uma classe ou um conceito. Um termo precisa estar definido e não retirado para recebê-la. Marcar um termo em rascunho é recusado com "Defina *termo* para marcá-lo", e você não pode apagar a definição de um termo marcado até desmarcá-lo.

Toda coluna de um termo marcado carrega `pii`, e `sensitive` junto, onde quer que tags sejam lidas: governança, mascaramento, sensibilidade, exportação e as views de tags. Nada é copiado para as colunas. Uma coluna movida para o termo carrega a tag na hora, e uma movida para fora não carrega mais. Cada coluna diz de onde vem a sua tag: definida na coluna, com o motivo, ou por meio de um termo, que ela nomeia.

Quando você marca uma coluna cujo termo é uma propriedade, a UI pergunta se deve marcar as outras colunas que significam a mesma coisa.

- **Sim** coloca a tag no termo.
- **Só esta** marca apenas a coluna, e pergunta por quê.

Uma coluna que é PII pelo seu termo não pode ser desmarcada sozinha. Desmarque o termo, ou mova a coluna para o termo que corresponde ao que ela contém.

### Movimentos que perdem tags {: #moves-that-lose-tags }

Mover uma coluna para outro termo pode tirar uma tag dela. Mover `customers.email` de `customer email` (com a tag `pii`) para um termo sem tag deixaria a coluna de e-mail desprotegida. Todo movimento feito por uma pessoa é verificado antes. Isso inclui reivindicar ou mover uma coluna, retirar um termo, e salvar ou excluir um relacionamento que realoca colunas de chave.

Quando uma coluna deixaria de carregar `pii` por completo, o movimento é recusado até você decidir. A UI mostra um resumo do que cada coluna movida perde e ganha, perdas primeiro.

- **Mover** segue adiante, com cada tag perdida confirmada.
- **Mover e marcar** leva as tags perdidas para o termo para onde as colunas vão, na mesma alteração.
- **Cancelar** não move nada.

Uma coluna que mantém a tag pela própria marca não precisa de confirmação. Movimentos que o próprio modelo faz, como derivar de novo as colunas de um rascunho, nunca mudam uma tag herdada.

## Para revisão {: #to-review }

A ontologia informa o que precisa da sua atenção como achados. Um termo com qualquer achado está **Para revisão**, e a lista de termos filtra por isso. Um simples rascunho não é um achado; rascunhos são o estado comum da ontologia. Um termo que alcança dados só por rascunhos é um achado, porque uma única aprovação o colocaria diante da IA.

| Achado | O que significa | A correção |
| --- | --- | --- |
| Tabelas não vinculadas | Uma classe ancora várias tabelas que os relacionamentos de mesma entidade não unem todas. | Marque relacionamentos de mesma entidade entre elas. |
| Classe e atributo | Uma classe contém colunas que não são suas chaves, ou uma tabela com chave não tem classe porque o seu conceito é uma propriedade. | Mova as colunas para uma propriedade, ou ancore a tabela de novo. |
| Tag no tipo errado | Um termo que não é uma propriedade carrega uma tag que só uma propriedade transmite às colunas. | Remova a tag. |
| Retirada bloqueada | Um termo obsoleto passou da data de retirada planejada, mas ainda contém colunas ou tabelas. | Retire-o com um sucessor. |
| Sem dados | Um conceito em rascunho não alcança dados. | Relacione-o a um termo que contenha dados. |
| Aprovado, não ancorado | Um termo aprovado não alcança dados, então a IA não o vê. | Relacione-o a um termo que contenha dados. |
| Ancorado · caminho pendente de aprovação | Todo caminho até os dados passa por um rascunho. O achado nomeia o rascunho cuja aprovação ancora o termo. | Abra esse termo e aprove-o. |

Achados informam; não mudam nada até você agir.

## Exportação de metadados {: #metadata-export }

A ontologia é publicada em catálogos de dados externos como parte da exportação de metadados. Termos aprovados são publicados, cada um com a sua ancoragem: `grounded`, `grounded_pending` ou `not_grounded`. Um rascunho nunca sai do Provisa. A ancoragem para exportação é avaliada sobre as colunas e tabelas que de fato são publicadas. Um termo cujas colunas são todas retidas da exportação, porque suas tabelas não são produtos de dados ou porque filtros técnicos as excluem, é retido junto com elas.

Um termo aprovado que um curador depois marcou como obsoleto é publicado com status, motivo e data de retirada planejada, para que cada catálogo possa mapeá-lo para o seu próprio marcador de obsolescência.

Arestas de relacionamento só são publicadas quando os dois termos das pontas são publicados. Ativos de coluna são exportados de forma independente, então excluir um termo não esconde os dados subjacentes.

### Excluir um termo da exportação {: #excluding-a-term-from-export }

Algumas colunas carregam controles internos do pipeline, como identificadores de lote de ETL, versões de linha e carimbos de data e hora de ingestão. Um termo derivado de uma coluna assim pode ter uma definição exata e ainda assim não ser vocabulário de negócio. O controle **Excluir da exportação de metadados** retém o termo, e qualquer aresta de relacionamento que termine nele, dos catálogos em que o Provisa publica. As colunas em si continuam sendo exportadas como ativos.

O que conta é se o negócio usa a palavra. Um identificador de lote de ETL tem um significado claro que pertence à ontologia para os engenheiros, mas não a um catálogo de negócio ao lado de `customer` e `revenue`.

## Trabalhar com a ontologia {: #working-with-the-ontology }

Abra **Contexto** na barra de navegação, depois **Ontologia**. Sem nenhum termo aberto, a lista de termos ocupa toda a largura da página:

| Coluna | O que mostra |
| --- | --- |
| **Termo** | O ícone do papel do termo e o nome dele, com um ícone de olho quando o termo está Para revisão. |
| **Definição** | A primeira linha da definição. |
| **Status** | Rascunho, Aprovado, Obsoleto ou Retirado. |
| **Ancorado em** | A tabela ou coluna em que o termo está ancorado, como link, e quantas mais existem, por exemplo `+2`. Um termo sem tabela ou coluna própria mostra, em vez disso, a ancoragem dele: Ancorado, Ancorado · por meio de um rascunho ou Não ancorado. |
| **Relações** | Quantos relacionamentos o termo tem. |

Quando a página é estreita demais para todas as colunas, **Definição** é ocultada primeiro, depois **Relações**.

Estes controles reduzem a lista, e se combinam:

- **Pesquisar** encontra qualquer texto que uma linha mostre, e a definição inteira.
- As pílulas de status ao lado da caixa de pesquisa contam os termos em cada status. Clique em uma para listar apenas aquele status.
- A pílula **Para revisão**, depois das pílulas de status, reduz a lista a termos com achados. Ela só aparece quando há algum, ou enquanto está ativa.
- **Ancoragem** reduz a lista a uma ancoragem.
- **Visíveis para a IA** a reduz aos termos que a IA pode ver.
- **Relacionado a** a reduz a termos com uma ligação Relacionado a.

Clique em um termo para abrir o painel dele à direita. A lista se reduz aos nomes, e um termo obsoleto ou retirado mantém o status ao lado do nome. Clique em outro nome para trocar de termo. Feche o painel, ou clique de novo no termo aberto, e a lista completa volta com a mesma página, ordenação e filtros.

Clique em um termo relacionado no painel para abri-lo ali. **Voltar para** e o nome do termo anterior, no topo do painel, levam você de volta ao termo de onde veio. O endereço da página sempre nomeia o termo aberto, então você pode copiá-lo como link. Se houver edições não salvas, o Provisa pergunta antes de sair do termo.

O painel mostra o papel, o status e a ancoragem do termo. Para uma propriedade, o botão PII no topo do painel mostra se o termo está marcado, e a dica dele informa o número de colunas que a marca cobre. Um termo ⏚ esmaecido nomeia os rascunhos cuja aprovação o ancoraria. Um termo obsoleto ou retirado mostra quem mudou o status e por quê. Um termo com achados abre com uma seção **Para revisão**: clique em um achado para ver o que foi encontrado e a ação que o corrige.

### Resumo de stewardship {: #stewardship-summary }

O resumo de stewardship fica no topo de **Contexto**, depois **Saúde do contexto**. Ele tem três listas: os termos que a IA pode ver, os termos ⏚ esmaecidos que esperam cada um uma aprovação, com o termo a aprovar, e os termos aprovados que não alcançam dados. Cada lista tem o próprio filtro, e cada termo leva ao painel dele na página Ontologia.

**Aprovar rascunhos definidos e ancorados** lista todo rascunho que tem definição e está ancorado; desmarque os que tiverem definição errada e aprove o restante de uma vez. Você precisa da capability `glossary_rw` para ver o botão.

### Ver o impacto primeiro {: #seeing-the-impact-first }

Aprovar, retirar e vincular um termo mudam, cada um, o que alcança dados. Antes de qualquer um deles, a página mostra o que a ação mudaria: quantos termos ficam ancorados, ⏚ esmaecidos ou não ancorados, e para quantas tabelas a IA ganha ou perde um caminho. Por exemplo, "Aprovar region ancora 3 termos e dá à IA um caminho para mais 2 tabelas". **Aprovar** abre a prévia com seu botão de confirmação, **Retirar** a mostra sob o sucessor que você escolher, e ancorar uma tabela no formulário de edição a mostra sob a tabela antes de salvar.

**Editar** abre o termo inteiro como um formulário. Salvar aplica todas as alterações juntas.

- **Renomeie** o termo para mudar a redação sem mover as colunas. O nome de um termo deve ser único dentro de cada um dos seus domínios; criar ou renomear um termo só é recusado quando outro termo com o mesmo nome já pertence a um dos seus domínios. Dois termos podem ter o mesmo nome quando pertencem a domínios diferentes.
- **Adicione uma definição** digitando-a, ou clique no botão de rascunho de IA para gerar um ponto de partida. O assistente recebe a descrição e o tipo de cada coluna vinculada, o nome e a descrição da sua tabela e alguns valores de amostra lidos como você pelo caminho governado (máscaras e redação aplicadas, nenhum para uma coluna sensível). Ele recebe também as definições dos termos relacionados que têm uma. O rascunho define o conceito de negócio, não a coluna, e só é salvo quando você salva o formulário. Onde a tabela de uma coluna vinculada não pode ser lida para amostras (a fonte está inalcançável, ou o seu papel não pode lê-la), o assistente redige sem as amostras dessa tabela e nomeia as tabelas que não deram nenhuma.
- **Reivindique colunas** para mover colunas de outros termos para este, ou escolha **Mover para termo** ao lado de uma das suas próprias colunas. Cada coluna pertence a um termo. Colunas de chave seguem a sua classe e não podem ser movidas. Uma classe reivindica, em vez disso, as colunas com a tag de identificador, em **Reivindicar colunas identificadoras**, como descreve [Colunas identificadoras que uma classe reivindica](#identifier-columns-a-class-claims).
- **Ancore tabelas** em uma classe, ou remova-as.
- **Marque PII** em uma propriedade.
- **Adicione um relacionamento**, escolhendo o tipo. Mude o tipo de uma aresta existente no lugar, em vez de excluí-la e adicioná-la de novo.
- **Atribua especialistas** por ID de usuário, como `expert` ou `author`.

Ao lado de Editar, o painel oferece as ações de status que o termo permite: **Aprovar** um rascunho definido, **Marcar obsoleto** um termo aprovado, **Retirar** qualquer termo em serviço, e **Restaurar** um obsoleto ou retirado.

No menu ✨, **Definições** preenche toda definição em branco em uma passada e nunca sobrescreve o texto de uma pessoa. **Relações** adiciona arestas tipadas em toda a lista de termos; propostas que nomeiam termos desconhecidos, o mesmo termo duas vezes ou um tipo não reconhecido são descartadas. Cada Relacionado a que ele adiciona é listado para revisão, como descreve [Como o assistente de relacionamentos escolhe](#how-the-relationship-assistant-chooses). Os dois assistentes trabalham dentro dos domínios selecionados no momento no filtro de domínio: o que leem, propõem e escrevem fica limitado a esses domínios.

Passe o mouse sobre o status **Rascunho** no painel de um termo para ver se o termo ainda precisa de uma definição (dê um alias à coluna ou adicione uma) ou só da sua aprovação. Quando um termo em rascunho ou aprovado não alcança dados, uma nota em **Ancoragem** diz isso. Relacione o termo a um que tenha dados.

### Encontrar termos em documentos e tabelas {: #finding-terms-in-documents-and-tables }

**Find terms**, no menu ✨, propõe termos novos a partir de uma fonte em que a sua organização já escreve as suas definições. Toda proposta cai em uma fila de revisão como rascunho, com as passagens de onde veio. Nada entra na ontologia até você aceitar. Você precisa do direito de curar o glossário.

Escolha de onde vêm os termos e depois os domínios em que você está trabalhando. Os termos novos são colocados nesses domínios.

| Fonte | O que é lido | Modelo de IA |
| --- | --- | --- |
| **Um documento**, da biblioteca de referência | Um documento que já está na biblioteca | Sim |
| **Um documento**, como um arquivo novo | PDF, Word (`.docx`), Markdown, HTML, texto simples ou XML do eCFR. Ele entra na biblioteca de referência como proposto | Sim |
| **Um documento**, como uma URL | Uma página ou arquivo servido por `http` ou `https`, buscado uma vez. Ele entra na biblioteca de referência como proposto | Sim |
| **Uma tabela**, Termos e definições | Uma linha por termo: uma coluna de termo e uma coluna de definição | Não |
| **Uma tabela**, Texto a ler | Uma passagem por linha: uma coluna de ID e uma coluna de texto | Sim |

**Documentos.** O modelo de IA lê as passagens do documento em busca dos conceitos que ele define e usa, como conceitos de negócio, papéis, políticas e regulamentos. Ele nunca propõe uma pessoa ou empresa nomeada. Variantes de um conceito viram sinônimos de um candidato. A definição de um candidato recebe o selo **Defined in the document** quando uma passagem a define de forma explícita, ou **Synthesized** quando é tirada de várias passagens. Um regulamento publicado no eCFR pode ser lido direto da sua API XML, citado por seção e por cada termo definido:

```text
https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml?part=1010&section=1010.311
```

**Uma tabela de termos e definições.** Use para um dicionário de dados, um glossário de negócio mantido como linhas, ou qualquer tabela registrada que já pareie um termo com a sua definição. Escolha o seu domínio, a tabela, a coluna de termo e a coluna de definição. Nenhum modelo é consultado, então nenhum precisa ser definido e nada conta contra o orçamento de IA do seu papel. Cada linha é oferecida como um termo cuja definição recebe o selo **Defined in the table**. Linhas que nomeiam o mesmo termo viram um candidato: a definição da primeira linha é a sua definição, e as outras são mantidas como passagens de apoio. A varredura termina assim que você a inicia.

**Uma tabela de texto.** Use para documentação mantida como linhas, como texto de políticas ou artigos de base de conhecimento. Escolha o domínio, a tabela, uma coluna de ID e uma coluna de texto. O modelo lê cada linha como uma passagem, e toda proposta cita as linhas de onde veio pelo seu ID. Deixe de fora texto transacional, como chamados de suporte. Ele raramente define um termo.

De qualquer forma, uma tabela é lida como o seu papel atuante a lê, então as regras de linha e as máscaras dela se aplicam, e nenhum texto que você não possa ler chega ao modelo. Uma varredura de tabela não acrescenta nada à biblioteca de referência. Se um limite de linhas corta a leitura, a varredura é recusada e nomeia o limite, porque uma varredura de parte de uma tabela deixaria linhas de fora sem avisar.

**O modelo e o seu orçamento.** Uma varredura que lê texto usa o modelo de IA que a sua organização escolheu para **Find terms** em **Admin → AI Models**. Até que um seja escolhido, a varredura é recusada e a mensagem diz onde defini-lo. Uma varredura de texto conta contra o orçamento de IA do seu papel, e uma tabela cujas linhas não caberiam no orçamento é recusada antes de a varredura começar. Uma varredura em andamento mostra o seu modelo e o seu progresso, e **Cancel scan** a interrompe.

**Revisão.** A fila de revisão de cada varredura lista todo candidato como um termo novo, um duplicado de um termo existente, ou outro nome para um. **Accept** adiciona um termo novo, **Merge** incorpora um candidato ao termo com que ele corresponde e **Reject** o descarta. **Accept selected** decide vários de uma vez, como cada um propõe. **Propose relationships** então executa o assistente de relacionamentos sobre a ontologia, inclusive os termos que você acabou de aceitar. **Scan again** relê o documento ou a tabela. As decisões anteriores permanecem, e a nova varredura mostra apenas o que a ontologia ainda não tem e o que corresponde aos seus termos.

## Consultar a ontologia {: #querying-the-ontology }

A ontologia é um esquema que você pode consultar, chamado `ontology`, ao lado do esquema `meta` que descreve a estrutura do modelo. Suas tabelas começam com sublinhado, então a tabela própria de uma classe nunca compartilha nome com uma delas.

| Tabela | Uma linha por |
|---|---|
| `_terms` | Termo, com seu status, sua ancoragem, sua definição e se é uma classe, uma propriedade ou ambos |
| `_term_refs` | Vinculação de uma propriedade a uma coluna, com a tabela e o domínio da coluna |
| `_term_edges` | Relacionamento entre dois termos, com o tipo dele |
| `_domains` | Domínio a que um termo pertence |
| `_experts` | Especialista ou autor atribuído a um termo |
| `_axioms` | Declaração da ontologia em RDFS, OWL e SKOS |
| `_closure` | Termo pareado com cada termo do qual é um tipo, em qualquer profundidade, e consigo mesmo |

Uma vinculação liga um termo a uma coluna no esquema `meta`, então você pode unir `ontology._term_refs` a `meta.table_columns` e `meta.registered_tables`. As tabelas da ontologia são somente leitura. Elas mudam conforme você faz a curadoria dos termos.

Você só lê um termo quando alcança um dos seus domínios. Um termo sem domínio é visível para todos, assim como um termo corporativo (`*`). Um relacionamento ou um axioma é visível quando os dois termos são.

### A ontologia em SPARQL {: #the-ontology-in-sparql }

O SPARQL responde a ontologia nos vocabulários padrão, então uma ferramenta RDF a lê como lê qualquer ontologia OWL:

- uma classe é uma `owl:Class`, e um relacionamento de tipo entre classes é `rdfs:subClassOf`;
- uma propriedade é uma `owl:DatatypeProperty`, ou uma `owl:ObjectProperty` quando toda coluna que ela vincula é uma chave para uma tabela com classe;
- o `rdfs:domain` de uma propriedade é a classe de cada tabela de que ela vincula uma coluna, e o seu `rdfs:range` é a classe a que as chaves levam ou o tipo XML Schema das colunas;
- um relacionamento de tipo entre propriedades é `rdfs:subPropertyOf`;
- todo termo tem seu nome como `skos:prefLabel` e sua definição como `skos:definition`.

Um termo é nomeado pela sua IRI de vocabulário, `<your Provisa address>/vocab/term/<name>`, a IRI que tipa as linhas das tabelas que ele ancora. Um termo retirado deixa de ser ali uma classe ou uma propriedade. Ele mantém seu rótulo e sua definição, declara `owl:deprecated` com o valor `true` e aponta para o sucessor com `dcterms:isReplacedBy` quando um curador nomeou um.

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl:  <http://www.w3.org/2002/07/owl#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>

SELECT ?class ?parent ?label WHERE {
  ?class a owl:Class ; rdfs:subClassOf ?parent .
  ?parent skos:prefLabel ?label .
}
```

Uma consulta pode unir a ontologia às linhas que você lê. As instâncias de uma classe incluem as de toda classe que é um tipo dela, em qualquer profundidade:

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX term: <https://your-provisa/vocab/term/>

SELECT ?party ?class WHERE {
  ?party a ?class .
  ?class rdfs:subClassOf* term:Party .
}
```

Uma propriedade funciona do mesmo jeito: `?x ?p ?v . ?p rdfs:subPropertyOf* term:amount` lê os valores de toda propriedade que é um tipo de `amount`. Você obtém as instâncias das tabelas que lê, então uma classe cujas tabelas você não pode ler não acrescenta nenhuma.

As mesmas declarações são linhas de `ontology._axioms` em SQL, e os pares de tipo, fechados em qualquer profundidade, são linhas de `ontology._closure`. GraphQL, Cypher e as outras linguagens de consulta não oferecem essas duas tabelas.

### Filtro de domínio e curingas {: #domain-filter-and-wildcards }

O filtro de domínio, na barra superior de cada superfície de consulta, seleciona os domínios em que uma sessão trabalha. Ele tem dois efeitos distintos, conforme a forma como você faz referência aos objetos.

Um curinga (um padrão de nó ou de relacionamento do Cypher sem rótulo nem tipo, um caminho de comprimento variável (`[*]` ou `[*1..n]`), uma tripla SPARQL com predicado ou classe não vinculados, uma busca, ou uma listagem de esquema ou de catálogo) alcança apenas os objetos dos domínios selecionados (incluindo os domínios do sistema). O que a sua função pode ler em outros domínios fica fora do escopo.

Uma referência explícita (um rótulo, tipo de relacionamento, tabela, coluna, classe ou predicado nomeado) alcança tudo o que a sua função pode ler, independentemente dos domínios selecionados. O filtro nunca amplia o acesso; ele só restringe o que os curingas alcançam.

Uma consulta gerada pelo produto não contém curingas. Quando você abre uma visão como consulta, ou quando a Polly ou a superfície de linguagem natural escreve uma, cada rótulo, tipo de relacionamento, tabela e predicado é expandido a partir da visão ou do filtro no momento da geração. A consulta retorna o mesmo resultado para qualquer pessoa cuja função possa ler esses nomes, seja qual for o seu filtro de domínio.

## Veja também {: #see-also }

- [Resolução de entidades e dados mestres](entity-resolution.md) trata de entidades, registros mestres e sistemas de MDM externos.
- [Exportação de metadados](metadata-export.md) explica como termos e relacionamentos são publicados em catálogos de dados externos.
- [Linhagem em nível de coluna](lineage.md) explica o explorador de linhagem e como uma coluna física informa os termos vinculados a ela.

## O esquema da ontologia {: #the-ontology-schema }

O esquema de sistema `ontology` torna o vocabulário consultável por SQL, GraphQL, Cypher, REST e MCP, as mesmas superfícies que você usa para os seus próprios dados. Ele fica ao lado de `meta`, que contém a estrutura do modelo; `ontology` contém o seu significado.

Duas partes compõem o esquema: views de definição e tabelas de classe.

### Views de definição {: #definition-views }

Cinco views expõem o conteúdo do glossário:

| View | Conteúdo |
| --- | --- |
| `_terms` | Todo termo: nome, papel (classe, propriedade, conceito), definição, status e ancoragem. |
| `_term_refs` | Toda vinculação de termo a coluna: o nome do termo, a fonte, a tabela e a coluna. |
| `_term_edges` | Toda aresta de relacionamento: termo de origem, tipo de aresta e termo de destino. |
| `_domains` | Pertencimento a domínios: o nome do termo e cada domínio a que pertence. |
| `_experts` | Atribuições de especialistas: o nome do termo, o ID de usuário e o papel (`expert` ou `author`). |

Uma sexta view, `_axioms`, contém toda tripla RDFS/OWL/SKOS que o esquema consegue expressar, uma linha por tripla, com as colunas `subject`, `predicate`, `object`, `object_iri` e `object_literal`. `object` nomeia o objeto quando ele é um termo; `object_iri` o contém quando é uma IRI, e `object_literal` quando é um literal. Uma das três contém o valor em cada linha. Ferramentas que preferem triplas a linhas tabulares leem daqui.

Uma **vinculação de termo**, isto é, um termo vinculado a uma coluna e registrado em `_term_refs`, é diferente de uma vinculação de comando. Uma vinculação de termo diz o que uma coluna significa; uma vinculação de comando liga uma função ao pipeline de consultas.

### Tabelas de classe {: #class-tables }

Todo termo de classe que não está retirado vira uma view no esquema `ontology` com o nome desse termo, com espaços trocados por sublinhados. Uma classe ancorada em uma tabela gera uma view; uma classe ancorada em várias tabelas gera a união dessas tabelas.

Uma tabela que exige um parâmetro fica fora da view, porque não pode ser lida sem um valor. Você ainda pode consultá-la pelo próprio nome. Uma tabela cujos parâmetros são todos opcionais é incluída. Uma classe ancorada apenas em tabelas que exigem um parâmetro não tem view; `GET /admin/glossary/terms` retorna o motivo no campo `class_refused` do termo.

Em uma view de união, aparecem as linhas de toda tabela incluída. A coluna `_source_table` identifica de qual tabela veio cada linha ao conter o nome qualificado da tabela, `domain.table`. Uma coluna de propriedade que uma tabela de origem não vincula é `NULL` para as linhas dela. Uma propriedade vinculada a várias colunas de uma mesma tabela vira uma coluna de array.

Toda coluna de uma view de classe corresponde a uma propriedade vinculada. A view é governada pelo mesmo pipeline que qualquer outra leitura.

**Exemplo.** Uma classe `customer` ancorada em `sales.customers` e `crm.contacts`, com uma propriedade `name` vinculada a `customers.name` e `contacts.full_name`, e uma propriedade `segment` vinculada só a `customers.segment`:

```sql
-- rows from both tables; segment is NULL for crm.contacts rows
SELECT _source_table, name, segment
FROM ontology.customer
WHERE segment = 'enterprise';
```

### Direitos de leitura {: #read-rights }

As mesmas regras de governança que valem para as suas próprias tabelas valem aqui.

Um termo só aparece nas views de definição se você alcança pelo menos um dos seus domínios. Um termo sem domínio é visível para todos. Uma linha de vinculação só aparece quando a coluna dela é servida a você. Uma aresta só aparece quando os dois termos são visíveis para você. Uma coluna de propriedade em uma view de classe só aparece quando as colunas subjacentes são servidas.

Nenhum acesso especial é necessário. Se você pode consultar uma tabela, pode consultar os termos de classe que a incluem, em toda linguagem de consulta. A capability `glossary_read` abre as views de definição, não as tabelas de classe.

### SPARQL {: #sparql }

O endpoint SPARQL serve o esquema `ontology` como uma ontologia RDFS/OWL/SKOS padrão. Todo termo de classe vira uma `owl:Class`, toda aresta de tipo vira `rdfs:subClassOf`, todo termo de propriedade vira `owl:DatatypeProperty` ou `owl:ObjectProperty` com `rdfs:domain` e `rdfs:range`, arestas de subpropriedade viram `rdfs:subPropertyOf`, nomes viram `skos:prefLabel` e definições viram `skos:definition`. Os mesmos direitos de leitura valem.

A IRI base de todos os termos é derivada da configuração `server.public_url`, sob o caminho `/vocab/term/`. Um termo de classe chamado `customer` tem a IRI `{public_url}/vocab/term/customer`.

Três consultas que um ontologista escreveria:

**Encontrar todos os subtipos de Party, em qualquer profundidade:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?c WHERE {
  ?c rdfs:subClassOf* :Party .
}
```

**Encontrar clientes com um valor de segmento, usando a IRI do termo:**

```sparql
PREFIX : <{public_url}/vocab/term/>

SELECT ?x ?s WHERE {
  ?x a :Customer ;
     :segment ?s .
}
```

**Listar todas as propriedades declaradas em Customer com seus intervalos:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?p ?range WHERE {
  ?p rdfs:domain :Customer ;
     rdfs:range ?range .
}
```

Substitua `{public_url}` pelo endereço público da sua implantação, conforme configurado em `server.public_url`.
